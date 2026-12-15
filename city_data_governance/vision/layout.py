"""版面分析接入主流程（P2 阶段 1.3）。

主环境只有 RapidOCR（onnxruntime），没有 PP-DocLayout（Paddle 重依赖，锁
``.venv-vision``）。本模块通过 subprocess 调 ``.venv-vision`` 里的
``scripts/vision_pipeline_subprocess.py``，**整批页面一次进程**完成版面检测与表格
结构识别：模型只加载一次，逐页只做推理（解决阶段 1.2 遗留的「每页重载模型 ~3s/页」
性能问题）。

职责边界（重要）：

- **文字仍由主环境 RapidOCR 出**。``blocks`` 的粒度（行级）、``block_id``、``bbox``、
  ``confidence`` 全部不变，复核 / 导出 / 分类 / 检索 / 助手引用沿用既有契约。
- 本模块只做三件事：
  1. ``apply_layout``：按版面区域给行级 block **打 ``type``**（title/paragraph/table/
     header/footer/...）、把**区域检测分数**落到 ``layout_confidence``，并按「区域阅读
     顺序 + 区域内几何顺序」**重排 ``reading_order``**；
  2. ``extract_layout_batch``：顺带带回表格结构（替代逐页 ``extract_tables``）；
  3. ``order_regions``：区域排序判据的唯一实现，单图 CLI 与主流程共用。

置信度语义（避免混用）：``confidence`` 始终是 **OCR 识别置信度**；``layout_confidence``
是 **PP-DocLayout 对该区域的检测分数**。二者来源不同，不能互相替代——版面分高不代表
字认得对，反之亦然。

降级契约：``.venv-vision`` 缺失、子进程失败/超时 → ``available=False``，调用方保留
原有几何顺序与全 ``paragraph`` 类型，不影响纯文字 OCR。所有映射逻辑都是纯函数，
无引擎依赖，可在主环境单测。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_VISION_PY = _PROJECT_ROOT / ".venv-vision" / "bin" / "python"
_SUBPROCESS_SCRIPT = _PROJECT_ROOT / "scripts" / "vision_pipeline_subprocess.py"

# 行级 block 落在区域内的判定：交集 / block 面积 ≥ 该值才算「属于该区域」。
# 低于阈值说明该行被版面模型漏检（PP-DocLayout 在暗光/拍摄页会漏块），此时保留原
# 类型并按几何位置插入，避免整页退化成 unknown。
REGION_COVERAGE_MIN = 0.5
# 版面区域里这些类型没有正文语义，行级 block 不继承（保留 paragraph）
_INHERIT_TYPES = {"title", "paragraph", "table", "header", "footer", "list"}
# 表格区域的行级 block 不标成 table：表格文本由 tables[].cells 单独承载，
# 标table 会让下游把它当结构化表格重复消费。
_NO_INHERIT_REGION_TYPES = {"table"}
# 参与「区域分组重排」的类型。印章/图片/公式区域与正文大面积重叠且彼此不构成
# 上下关系，把块绑上去重排只会打乱顺序（实测处罚决定书落款页逆序 +15），
# 因此它们只提供归属与类型标记，块本身按几何位置排。
_ORDERING_TYPES = {"title", "paragraph", "header", "footer", "list"}


def layout_available() -> bool:
    """判断 .venv-vision 环境与批量子进程脚本是否就绪（不实际推理）。"""
    return _VISION_PY.exists() and _SUBPROCESS_SCRIPT.exists()


# --------------------------------------------------------------------------- #
# 子进程调用
# --------------------------------------------------------------------------- #
def extract_layout_batch(
    pages: list[dict],
    with_tables: bool = True,
    timeout: int = 900,
) -> dict[str, Any]:
    """整批页面一次子进程调用做版面（+表格）检测。

    ``pages`` 元素为 ``{"key": <任务内唯一键>, "image": <图片路径>}``。

    返回 ``{available, pages: {key: {regions, tables, error}}, model_name, timing, error}``。
    - ``available=True``：子进程成功返回（某页可能 0 区域或带 ``error``）；
    - ``available=False``：环境不可用 / 子进程失败 / 超时（调用方应保留几何顺序）。
    """
    if not pages:
        return {"available": True, "pages": {}, "model_name": "", "timing": {},
                "error": ""}
    if not layout_available():
        return {"available": False, "pages": {}, "model_name": "", "timing": {},
                "error": "vision_env_unavailable"}

    fd_manifest, manifest_path = tempfile.mkstemp(suffix=".json")
    os.close(fd_manifest)
    fd_out, out_path = tempfile.mkstemp(suffix=".json")
    os.close(fd_out)
    try:
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump({"pages": pages, "tables": bool(with_tables)}, f, ensure_ascii=False)
        cmd = [str(_VISION_PY), str(_SUBPROCESS_SCRIPT),
               "--manifest", manifest_path, "--out", out_path]
        if not with_tables:
            cmd.append("--no-tables")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            return {"available": False, "pages": {}, "model_name": "", "timing": {},
                    "error": "subprocess_failed"}
        with open(out_path, encoding="utf-8") as f:
            data = json.load(f)
        return {
            "available": bool(data.get("available", False)),
            "pages": data.get("pages") or {},
            "model_name": str(data.get("model_name") or ""),
            "timing": data.get("timing") or {},
            "error": "",
        }
    except subprocess.TimeoutExpired:
        return {"available": False, "pages": {}, "model_name": "", "timing": {},
                "error": "timeout"}
    except Exception as exc:  # pragma: no cover - 环境相关
        return {"available": False, "pages": {}, "model_name": "", "timing": {},
                "error": str(exc)[:200]}
    finally:
        for p in (manifest_path, out_path):
            if os.path.exists(p):
                os.remove(p)


# --------------------------------------------------------------------------- #
# 纯函数：区域归属与阅读顺序
# --------------------------------------------------------------------------- #
def _area(bbox: list[float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def _intersect(a: list[float], b: list[float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _valid_bbox(bbox: Any) -> bool:
    return isinstance(bbox, (list, tuple)) and len(bbox) == 4 and _area(list(bbox)) > 0


def geometric_order(blocks: list[dict]) -> list[dict]:
    """几何阅读顺序：自上而下分行，同一行自左而右（与评测框架同一判据）。

    版面不可用时的回退顺序；口径与 ``scripts/evaluate_vision_baseline.geometric_order``
    一致（行高 0.6 阈值），保证「有版面 vs 无版面」的顺序可比。
    """
    def yc(b):
        return (b["bbox"][1] + b["bbox"][3]) / 2 if _valid_bbox(b.get("bbox")) else None

    def xc(b):
        return (b["bbox"][0] + b["bbox"][2]) / 2 if _valid_bbox(b.get("bbox")) else None

    def hgt(b):
        bb = b.get("bbox")
        return (bb[3] - bb[1]) if _valid_bbox(bb) else 0.0

    if not blocks:
        return []
    if any(yc(b) is None for b in blocks):
        return sorted(blocks, key=lambda b: b.get("reading_order", 0))

    rows: list[list[dict]] = []
    for b in sorted(blocks, key=lambda b: (yc(b), xc(b))):
        if not rows or abs(yc(b) - yc(rows[-1][0])) > max(hgt(b), hgt(rows[-1][0])) * 0.6:
            rows.append([b])
        else:
            rows[-1].append(b)
    out: list[dict] = []
    for row in rows:
        out.extend(sorted(row, key=xc))
    return out


def _region_of_block(block: dict, regions: list[dict]) -> dict | None:
    """行级 block 归属的版面区域（覆盖率最大且 ≥ 阈值）；无则 None。"""
    bbox = block.get("bbox")
    if not _valid_bbox(bbox):
        return None
    block_area = _area(list(bbox))
    best, best_cov = None, 0.0
    for region in regions:
        rb = region.get("bbox")
        if not _valid_bbox(rb):
            continue
        cov = _intersect(list(bbox), list(rb)) / block_area
        if cov > best_cov:
            best, best_cov = region, cov
    return best if best_cov >= REGION_COVERAGE_MIN else None


def layout_summary(blocks: list[dict], regions: list[dict]) -> dict[str, Any]:
    """类型分布 / 覆盖率 / 区域检测分数汇总，写进任务结果供前端与质量页展示。"""
    types: dict[str, int] = {}
    for b in blocks:
        t = str(b.get("type") or "paragraph")
        types[t] = types.get(t, 0) + 1
    assigned = sum(1 for b in blocks if b.get("region_id"))
    scores = [s for s in (_region_score(r) for r in regions) if s is not None]
    return {
        "region_count": len(regions),
        "type_counts": types,
        "assigned_blocks": assigned,
        "assigned_ratio": round(assigned / len(blocks), 4) if blocks else 0.0,
        "region_confidence_mean": round(sum(scores) / len(scores), 4) if scores else 0.0,
        "region_confidence_min": round(min(scores), 4) if scores else 0.0,
        "region_confidence_count": len(scores),
    }


def _region_score(region: dict) -> float | None:
    """区域检测分数；缺失或非数值时返回 None（不伪造 0 分）。"""
    try:
        return round(float(region.get("score")), 4)
    except (TypeError, ValueError):
        return None


def _y1(bbox: list[float]) -> float:
    return float(bbox[1])


def _x_center(bbox: list[float]) -> float:
    return (float(bbox[0]) + float(bbox[2])) / 2


def order_regions(regions: list[dict]) -> list[dict]:
    """文字型区域排序：全部带正整数 ``reading_order`` 时按它，否则按「顶边 + 同带内横向」。

    **不能用文字行的几何排序**：那套判据（行高 0.6 阈值）是给文字行设计的，用在区域
    框上会崩——一个 1300px 高的表格框会把 800px 之外的页脚段落也吞进同一「行」，
    页脚因此排到表格前面（2026-10-19 真实表格页实测，逆序 +48）。

    这里用「顶边升序 + 顶边相近的归为一带、带内按横向位置」：
    - 顶边排序天然正确处理**包含关系**（表格框顶边在其内部行之上）；
    - 顶边相近才横向排序，覆盖并排的题注/图注这类读法。
    """
    if regions and all(
        isinstance(r.get("reading_order"), int) and r["reading_order"] > 0 for r in regions
    ):
        return sorted(regions, key=lambda r: r["reading_order"])

    ordered = sorted(regions, key=lambda r: (_y1(r["bbox"]), _x_center(r["bbox"])))
    # 带的容差按「页面内容高度」的比例取，而不是区域高度——区域高度方差极大
    # （一个表格框和一个短段落差两个数量级），用它会把相距甚远的区域并进同一带。
    extent = max((float(r["bbox"][3]) for r in regions), default=0.0)
    tol = max(8.0, min(48.0, extent * 0.02))
    result: list[dict] = []
    band: list[dict] = []
    for r in ordered:
        if band and _y1(r["bbox"]) - _y1(band[-1]["bbox"]) > tol:
            result.extend(sorted(band, key=lambda x: _x_center(x["bbox"])))
            band = []
        band.append(r)
    result.extend(sorted(band, key=lambda x: _x_center(x["bbox"])))
    for i, r in enumerate(result, start=1):
        r["reading_order"] = i
    return result


def apply_layout(blocks: list[dict], regions: list[dict]) -> tuple[list[dict], dict[str, Any]]:
    """把版面区域应用到行级 OCR blocks：打 ``type`` + 重排 ``reading_order``。

    返回 ``(new_blocks, summary)``。输入 block 不被修改（浅拷贝 + 覆盖字段）。

    - 有区域：按「区域阅读顺序 → 区域内几何顺序」排序，块类型继承自区域
      （``table`` 区域不继承，行级文本仍标 ``paragraph``，表格结构走 ``tables``）；
    - 无区域 / 全部未命中：回退 ``geometric_order``（与阶段 1.2 口径一致）。

    已知边界：区域顺序由批量子进程给出，当前是**几何序**（自上而下、同一行自左而右）。
    对单栏政务材料这是正确读法；**多栏排版**（左右两栏）会被按行交错，此时版面序退化
    为几何序——不会比原有几何排序更差，但要真正按栏读完需要版面模型输出栏结构，
    属于后续项。
    """
    blocks = [dict(b) for b in blocks]
    if not blocks:
        return [], layout_summary([], regions)

    regions = order_regions([dict(r) for r in (regions or []) if _valid_bbox(r.get("bbox"))])
    regions_by_order = {r["reading_order"]: r for r in regions}

    if not regions:
        ordered = geometric_order(blocks)
        for i, b in enumerate(ordered, start=1):
            b["reading_order"] = i
            b.setdefault("type", "paragraph")
            b["layout_assigned"] = False
        return ordered, layout_summary(ordered, [])

    buckets: dict[int, list[dict]] = {}
    for b in blocks:
        region = _region_of_block(b, regions)
        if region is None:
            b["layout_assigned"] = False
            continue
        b["layout_assigned"] = True
        b["region_id"] = str(region.get("region_id") or f"r{region['reading_order']}")
        b["_region_order"] = region["reading_order"]
        score = _region_score(region)
        if score is not None:
            b["layout_confidence"] = score
        rtype = str(region.get("type") or "")
        if rtype in _INHERIT_TYPES and rtype not in _NO_INHERIT_REGION_TYPES:
            b["type"] = rtype
        buckets.setdefault(region["reading_order"], []).append(b)

    # 印章/图片/表格这类区域与正文大面积重叠，把块「绑」到它上面重排会把顺序打乱
    # （实测处罚决定书落款页：两枚印章框互不上下序，却把落款文字切碎，逆序 +15）。
    # 因此只有**文字型区域**参与排序分组；其余区域的块走「几何通道」，但仍保留
    # 归属（region_id）与类型标记——既不丢块，也不让非文字区域搅乱阅读顺序。
    sort_regions = [r for r in regions if r["type"] in _ORDERING_TYPES]
    sort_orders = {r["reading_order"] for r in sort_regions}
    sort_buckets = {order: buckets[order] for order in sort_orders if order in buckets}

    orphan_rows = geometric_order(
        [b for b in blocks if not b.get("layout_assigned")
         or regions_by_order[b.get("_region_order", -1)]["reading_order"] not in sort_orders]
    )
    orphan_idx = 0
    ordered: list[dict] = []
    for region in sort_regions:
        while orphan_idx < len(orphan_rows) and _y_center(orphan_rows[orphan_idx]) < _y_center(region):
            ordered.append(orphan_rows[orphan_idx])
            orphan_idx += 1
        ordered.extend(sort_buckets.get(region["reading_order"], []))
    ordered.extend(orphan_rows[orphan_idx:])

    for i, b in enumerate(ordered, start=1):
        b["reading_order"] = i
        b.setdefault("type", "paragraph")
        b.pop("_region_order", None)  # 内部字段，不进任务结果/导出/schema
    return ordered, layout_summary(ordered, regions)


def _y_center(block: dict) -> float:
    bb = block.get("bbox")
    if not _valid_bbox(bb):
        return float(block.get("reading_order", 0))
    return (bb[1] + bb[3]) / 2


def type_distribution(blocks: list[dict]) -> dict[str, int]:
    """块类型分布（评测脚本与质量页共用）。"""
    out: dict[str, int] = {}
    for b in blocks:
        t = str(b.get("type") or "paragraph")
        out[t] = out.get(t, 0) + 1
    return out