"""P5 标注复核：风险排序、规则建议、抽样计划、金标准导出。

数据事实（2026-10-19 分析）：``data/gd_demo_public/标注样本表.xlsx`` 的 180 条只有 4/9
个类别（科教 106、文化 29、科技金融 24、经济统计 21），且是系统初标而非金标准。
因此复核页不只是「确认/改类」，还要：

- **规则建议**：用 ``DEFAULT_TOPIC_PROFILES`` 关键词独立判类，给出 Top3 +
  命中词，作为第二意见；与现标签不一致的排前面（``disagreement``）。
- **抽样计划**：高优先级全审，中/低按稳定哈希抽样（默认 30% / 10%），
  避免把 180 条全部当成必须逐条精修。
- **部门规范化**：源表「正确部门」混了角色名、真实机构名和正文片段；统一成
  角色或机构，无法判断的归「未识别部门」，导出时按规范值写。
- **补充样本**：``补充样本候选.xlsx`` 是第二份数据源（从匿名语料按关键词检索，
  待从零标注），用于补齐 5 个缺失类别；与基础样本共用复核表，但 ``source`` 区分。

源表只读；复核结论落 SQLite ``label_review_decisions``，可撤销、可审计。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

from city_data_governance.config import DEFAULT_TOPIC_PROFILES
from city_data_governance.taxonomy import COARSE_CLASSES, OTHER_TOPIC, coarsen_topic, is_known_topic

from . import database

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = Path(os.environ.get(
    "CITY_LABEL_SOURCE", PROJECT_ROOT / "data" / "gd_demo_public" / "标注样本表.xlsx"
))
SUPPLEMENT_PATH = Path(os.environ.get(
    "CITY_LABEL_SUPPLEMENT",
    PROJECT_ROOT / "data" / "gd_demo_public" / "补充样本候选.xlsx",
))
EXPORT_DIR = PROJECT_ROOT / "outputs" / "label_review"

SOURCES = {"base": "基础样本（纠错）", "supplement": "补充候选（新增）"}
ACTIONS = {"confirm", "correct", "skip"}
PRIORITY_ORDER = {"高": 0, "中": 1, "低": 2}

# 部门角色字典：既有角色名，也接受真实机构名（以机构后缀结尾且不过长）。
DEPARTMENT_ROLES = [
    "教育科研部门",
    "统计部门",
    "文化文物部门",
    "科技部门",
    "住房城乡建设部门",
    "工业和信息化部门",
    "发展改革部门",
    "政务服务和数据管理部门",
    "财政金融部门",
    "生态环境部门",
    "市场监督管理部门",
    "民生服务部门",
    "未识别部门",
]
_ROLE_HINTS = [
    ("教育科研部门", ("教育", "高校", "大学", "科研", "学校", "学院")),
    ("统计部门", ("统计",)),
    ("文化文物部门", ("文化", "文物", "旅游", "版权", "博物馆")),
    ("科技部门", ("科技", "科学技术")),
    ("住房城乡建设部门", ("住房", "城乡建设", "住建", "公积金")),
    ("工业和信息化部门", ("工业和信息化", "工信", "工业")),
    ("发展改革部门", ("发展改革", "发改")),
    ("政务服务和数据管理部门", ("政务服务和数据管理", "政务服务", "数据管理", "数据局")),
    ("财政金融部门", ("财政", "金融")),
    ("生态环境部门", ("生态环境", "环保")),
    ("市场监督管理部门", ("市场监督管理", "市场监管")),
    ("民生服务部门", ("民政", "人社", "交通运输", "卫生健康", "民生")),
]
_AGENCY_SUFFIX = re.compile(
    r"(局|厅|委员会|委|办公室|办|中心|研究院|学院|大学|学校|医院|协会|公司)$"
)

_cache: dict[str, dict[str, Any]] = {}


def clear_cache() -> None:
    _cache.clear()


def categories() -> list[str]:
    """对外类别：6 个主题类 + 其他/综合材料（与 taxonomy 保持一致）。"""
    return list(COARSE_CLASSES)


def _path_for(source: str) -> Path:
    return SUPPLEMENT_PATH if source == "supplement" else SOURCE_PATH


def _stable_ratio(sample_id: str) -> int:
    """稳定哈希，用于确定性抽样（同一修订版数据每次得到同一批）。"""
    return int(hashlib.md5(sample_id.encode("utf-8")).hexdigest()[:8], 16)


# --------------------------------------------------------------------------- #
# 规则建议 & 部门规范化
# --------------------------------------------------------------------------- #
def keyword_scores(text: str) -> list[dict]:
    """按类别关键词打分，返回 Top3（按分数降序）。

    标题区（前 60 字）命中额外 ×2，因为政务材料的标题最能代表主题；
    长关键词比短关键词更具区分度，权重 2 vs 1。
    """
    raw = str(text or "")
    body = raw.lower()
    title = body[:60]
    scored = []
    for category, keywords in DEFAULT_TOPIC_PROFILES.items():
        hits = [kw for kw in keywords if kw in body]
        if not hits:
            continue
        score = sum(2.0 if len(kw) >= 3 else 1.0 for kw in hits)
        score += sum(1.0 for kw in hits if kw in title)
        scored.append({
            "category": category,
            "score": round(score, 2),
            "keywords": hits[:8],
        })
    scored.sort(key=lambda item: (-item["score"], item["category"]))
    return scored[:3]


def is_agency_name(value: str) -> bool:
    """判断是否为**真实机构名**（而非正文片段被误填）。

    机构名判据：以机构后缀结尾、长度合理、不含句读，且**不含动词/虚词**。

    「不含虚词」这条是踩过坑的：源数据里`要积极布局`、`加强科技局` 这类**正文片段**
    被误填进了「正确部门」列，它们以「局」结尾、长度也合规，只看后缀+长度会**误判为
    真实机构名**（实测 `normalize_department` 曾把「要积极布局」原样返回）。
    因此虚词表除「的/了/在/是/为」外，还须含「要/加/强/推/建/促/搞/抓/实/加」等动词——
    机构名不会出现这些字。

    前端 ``departmentOptions`` 的 ``looksLikeAgency`` 必须与此保持一致，
    否则脏值会作为「真实机关名」候选出现在复核界面上（等于把噪声合法化）。
    """
    d = str(value or "").strip()
    if not (4 <= len(d) <= 16):
        return False
    if not _AGENCY_SUFFIX.search(d):
        return False
    if re.search(r"[，。；、！？,.;!?]", d):
        return False
    # 虚词 + 常见动词/副词：任何一项出现都不像机构名
    return not re.search(r"[的得了在是为要加強强推建促搞抓实]", d)


def normalize_department(value: str, text: str = "") -> str:
    """统一部门口径：角色名 / 真实机构名 / 未识别。"""
    d = str(value or "").strip()
    if not d:
        return "未识别部门"
    if d in DEPARTMENT_ROLES:
        return d
    # 真实机构：以机构后缀结尾、长度合理、无句读/虚词
    if is_agency_name(d):
        return d
    for role, hints in _ROLE_HINTS:
        if any(hint in d for hint in hints):
            return role
    return "未识别部门"


def _advice(category: str, strength: float, dept_bad: bool, rule: list[dict],
            disagreement: bool, source: str) -> str:
    if source == "supplement":
        top = rule[0]["category"] if rule else "无法判断"
        return f"补充样本：请从零标注；规则建议 {top}（仅供参考）"
    tips = []
    if disagreement and rule:
        tips.append(f"规则建议为「{rule[0]['category']}」，与现标签不一致")
    if category == "经济产业与科技金融材料":
        tips.append("经济统计与科技金融的边界是已知难点，请重点判断")
    if dept_bad:
        tips.append("部门名疑似错误（未识别/像正文片段/含标点）")
    if strength < 0.55:
        tips.append(f"系统初标置信度低（{strength:.2f}）")
    return "；".join(tips)


def _priority(category: str, strength: float, dept_bad: bool, source: str,
              disagreement: bool) -> str:
    if source == "supplement":
        return "高"
    if category == "经济产业与科技金融材料" or dept_bad:
        return "高"
    # 规则与现标签分歧不直接提升优先级（否则高优先级会从 46 膨胀到 95），
    # 但会参与排序与「仅看分歧」筛选；强度低或分歧都归中优先级。
    if strength < 0.53 or disagreement:
        return "中"
    return "低"


def _dept_suspect(dept: str, text: str) -> bool:
    d = str(dept or "").strip()
    if not d or d == "未识别部门":
        return True
    if len(d) > 12:
        return True
    if re.search(r"[，。；、！？,.!?]", d):
        return True
    if _AGENCY_SUFFIX.search(d):
        return False
    t = str(text or "").strip()
    if t and d in t[:20]:
        return True
    return False


# --------------------------------------------------------------------------- #
# 数据加载
# --------------------------------------------------------------------------- #
def _read_xlsx(path: Path, source: str) -> list[dict]:
    if not path.exists():
        return []
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    header = [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]
    index = {name: i for i, name in enumerate(header)}
    rows: list[dict] = []
    for raw in ws.iter_rows(min_row=2, values_only=True):
        if not raw:
            continue

        def get(name: str, default: Any = "") -> Any:
            pos = index.get(name)
            return raw[pos] if pos is not None and pos < len(raw) else default

        sample_id = str(get("文件名") or "").strip()
        if not sample_id:
            continue
        try:
            strength = float(get("模型归属强度") or 0)
        except (TypeError, ValueError):
            strength = 0.0
        text = str(get("正文片段") or "")
        raw_dept = str(get("正确部门") or "")
        raw_category = str(get("正确类别") or "")
        category = coarsen_topic(raw_category)
        rule = keyword_scores(text)
        rule_top1 = rule[0]["category"] if rule else ""
        disagreement = bool(category and rule_top1 and rule_top1 != category)
        dept = normalize_department(raw_dept, text)
        dept_bad = _dept_suspect(raw_dept, text) or dept == "未识别部门"
        rows.append({
            "sample_id": sample_id,
            "source": source,
            "text": text,
            "department": dept,
            "raw_department": raw_dept,
            "department_issue": bool(raw_dept and dept != raw_dept),
            "category": category,
            "raw_category": raw_category,
            "need_review": str(get("是否需要复核") or ""),
            "label_source": str(get("标注来源") or ""),
            "strength": round(strength, 4),
            "note": str(get("备注") or ""),
            "dept_suspect": dept_bad,
            "priority": _priority(category, strength, dept_bad, source, disagreement),
            "advice": _advice(category, strength, dept_bad, rule, disagreement, source),
            "rule_top1": rule_top1,
            "rule_top3": rule,
            "disagreement": disagreement,
        })
    wb.close()
    return rows


def load_source(source: str = "base") -> list[dict]:
    path = _path_for(source)
    if not path.exists():
        return []
    mtime = path.stat().st_mtime
    cached = _cache.get(source)
    if cached and cached["mtime"] == mtime:
        return cached["rows"]
    rows = _read_xlsx(path, source)
    _cache[source] = {"mtime": mtime, "rows": rows}
    return rows


def _decisions() -> dict[str, dict]:
    with database.get_conn() as conn:
        rows = conn.execute("SELECT * FROM label_review_decisions").fetchall()
    return {row["sample_id"]: dict(row) for row in rows}


# --------------------------------------------------------------------------- #
# 队列
# --------------------------------------------------------------------------- #
def _plan_keep(item: dict) -> bool:
    """抽样计划：高全审；中 1/4；低 1/3（稳定哈希，可复现）。"""
    if item["priority"] == "高":
        return True
    ratio = _stable_ratio(item["sample_id"])
    if item["priority"] == "中":
        return ratio % 4 == 0
    return ratio % 3 == 0


def items(
    *,
    source: str = "base",
    status: str = "pending",
    priority: str = "",
    category: str = "",
    query: str = "",
    disagreement: bool = False,
    sample_plan: bool = False,
    limit: int = 30,
    offset: int = 0,
) -> dict:
    rows = load_source(source)
    decisions = _decisions()
    merged = []
    for row in rows:
        decision = decisions.get(row["sample_id"])
        item = dict(row)
        item["reviewed"] = bool(decision)
        item["decision"] = decision
        if decision:
            item["department"] = decision["department"] or row["department"]
            item["category"] = coarsen_topic(decision["category"] or row["category"])
            item["action"] = decision["action"]
        if status == "pending" and decision:
            continue
        if status == "reviewed" and not decision:
            continue
        if priority and row["priority"] != priority:
            continue
        if category and item["category"] != category:
            continue
        if disagreement and not row["disagreement"]:
            continue
        if sample_plan and not _plan_keep(row):
            continue
        if query:
            needle = query.strip().lower()
            haystack = (item["sample_id"] + item["text"] + item["department"]).lower()
            if needle and needle not in haystack:
                continue
        merged.append(item)

    # 排序：高优先级+分歧 → 高优先级 → 其他分歧 → 剩余；同组内强度低者靠前。
    merged.sort(key=lambda it: (
        0 if (it["priority"] == "高" and it["disagreement"]) else
        1 if it["priority"] == "高" else
        2 if it["disagreement"] else 3,
        PRIORITY_ORDER.get(it["priority"], 9),
        it["strength"],
        it["sample_id"],
    ))
    total = len(merged)
    page = merged[max(0, offset): max(0, offset) + max(1, min(int(limit), 200))]
    return {"total": total, "offset": offset, "limit": limit, "items": page, "source": source}


def stats(source: str = "base") -> dict:
    rows = load_source(source)
    decisions = _decisions()
    by_priority = {"高": 0, "中": 0, "低": 0}
    by_category: dict[str, int] = {}
    disagreements = 0
    department_issues = 0
    plan_total = 0
    plan_reviewed = 0
    for row in rows:
        by_priority[row["priority"]] = by_priority.get(row["priority"], 0) + 1
        decision = decisions.get(row["sample_id"]) or {}
        category_value = coarsen_topic(decision.get("category") or row["category"])
        if category_value:
            by_category[category_value] = by_category.get(category_value, 0) + 1
        disagreements += 1 if row["disagreement"] else 0
        department_issues += 1 if row["department_issue"] else 0
        if _plan_keep(row):
            plan_total += 1
            plan_reviewed += 1 if decision else 0
    actions = {"confirm": 0, "correct": 0, "skip": 0}
    for decision in decisions.values():
        actions[decision["action"]] = actions.get(decision["action"], 0) + 1
    reviewed = sum(1 for row in rows if row["sample_id"] in decisions)
    missing = [row["sample_id"] for row in rows if row["sample_id"] not in decisions]

    all_sources = {}
    for key in SOURCES:
        source_rows = load_source(key)
        all_sources[key] = {
            "label": SOURCES[key],
            "total": len(source_rows),
            "reviewed": sum(1 for row in source_rows if row["sample_id"] in decisions),
            "available": _path_for(key).exists(),
        }

    coverage = {
        category: by_category.get(category, 0) for category in categories()
    }
    high_total = by_priority.get("高", 0)
    medium_total = by_priority.get("中", 0)
    low_total = by_priority.get("低", 0)
    return {
        "source": source,
        "source_label": SOURCES.get(source, source),
        "source_path": str(_path_for(source)),
        "sources": all_sources,
        "total": len(rows),
        "reviewed": reviewed,
        "remaining": len(rows) - reviewed,
        "actions": actions,
        "by_priority": by_priority,
        "by_category": by_category,
        "coverage": coverage,
        "missing_categories": [c for c, n in coverage.items() if n == 0 and c != OTHER_TOPIC],
        "disagreement": disagreements,
        "department_issues": department_issues,
        "department_roles": DEPARTMENT_ROLES,
        "sampling": {
            "high": {"total": high_total, "target": high_total},
            "medium": {"total": medium_total,
                       "target": min(medium_total, max(30, math.ceil(medium_total * 0.3)))},
            "low": {"total": low_total,
                    "target": min(low_total, max(8, math.ceil(low_total * 0.1)))},
            "plan_total": plan_total,
            "plan_reviewed": plan_reviewed,
        },
        "next_sample_id": missing[0] if missing else "",
        "categories": categories(),
    }


def save_decision(
    sample_id: str,
    department: str,
    category: str,
    action: str,
    operator: str,
    reason: str = "",
    source: str = "base",
) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"不支持的动作：{action}")
    if category and not is_known_topic(category):
        raise ValueError(f"未知类别：{category}")
    category = coarsen_topic(category)
    if action != "skip":
        if category not in categories():
            raise ValueError(f"未知类别：{category}")
        if not str(department or "").strip():
            raise ValueError("部门不能为空")
        if len(str(department)) > 60:
            raise ValueError("部门名过长")
    known = {row["sample_id"] for row in load_source(source)}
    if sample_id not in known:
        raise KeyError(sample_id)

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with database.get_conn() as conn:
        conn.execute(
            "INSERT INTO label_review_decisions "
            "(sample_id, department, category, action, reason, operator, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sample_id) DO UPDATE SET "
            " department = excluded.department, category = excluded.category, "
            " action = excluded.action, reason = excluded.reason, "
            " operator = excluded.operator, updated_at = excluded.updated_at",
            (
                sample_id,
                str(department or "").strip()[:60],
                str(category or "").strip()[:60],
                action,
                str(reason or "").strip()[:500],
                operator,
                now,
            ),
        )
    return {"sample_id": sample_id, "action": action, "updated_at": now, "source": source}


def batch_decision(
    sample_ids: list[str],
    department: str,
    category: str,
    action: str,
    operator: str,
    reason: str = "",
    source: str = "base",
) -> dict:
    """分组批量确认/改类（最多 50 条），任一条失败则整体不写。"""
    ids = [str(x) for x in sample_ids if str(x).strip()]
    if not ids:
        raise ValueError("未选择样本")
    if len(ids) > 50:
        raise ValueError("批量最多 50 条")
    rows = {row["sample_id"]: row for row in load_source(source)}
    missing = [x for x in ids if x not in rows]
    if missing:
        raise KeyError(f"样本不存在：{missing[:3]}")
    if action not in {"confirm", "correct"}:
        raise ValueError("批量仅支持确认或改类")
    if not is_known_topic(category):
        raise ValueError(f"未知类别：{category}")
    category = coarsen_topic(category)
    if category not in categories():
        raise ValueError(f"未知类别：{category}")
    # 部门允许为空：批量按类别分组时保留每条样本自己的部门，避免张冠李戴。

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with database.get_conn() as conn:
        for sample_id in ids:
            conn.execute(
                "INSERT INTO label_review_decisions "
                "(sample_id, department, category, action, reason, operator, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(sample_id) DO UPDATE SET "
                " department = excluded.department, category = excluded.category, "
                " action = excluded.action, reason = excluded.reason, "
                " operator = excluded.operator, updated_at = excluded.updated_at",
                (
                    sample_id,
                    str(department or rows[sample_id]["department"] or "未识别部门")[:60],
                    category,
                    action,
                    str(reason or "批量按规则建议确认")[:500],
                    operator,
                    now,
                ),
            )
    return {"count": len(ids), "action": action, "category": category, "source": source}


def delete_decision(sample_id: str) -> bool:
    with database.get_conn() as conn:
        cur = conn.execute("DELETE FROM label_review_decisions WHERE sample_id = ?", (sample_id,))
    return cur.rowcount > 0


def export_gold(path: str | Path | None = None) -> Path:
    """导出复核结果：金标准（confirm/correct）+ 全部记录 + 类别覆盖。

    ``path`` 缺省写 ``outputs/label_review/``（本地工作副本，不入库）；
    传入 ``data/gd_demo_public/gold_labeled_samples.xlsx`` 可产出受版本控制的训练用金标准。
    """
    path = Path(path) if path else EXPORT_DIR / "gold_labeled_samples.xlsx"
    path.parent.mkdir(parents=True, exist_ok=True)
    decisions = _decisions()
    wb = Workbook()
    gold = wb.active
    gold.title = "金标准"
    gold.append(["数据集", "文件名", "正文片段", "正确部门", "正确类别",
                 "复核动作", "复核人", "复核时间", "备注"])
    record = wb.create_sheet("全部复核记录")
    record.append(["数据集", "文件名", "正文片段", "原部门", "原类别",
                   "复核后部门", "复核后类别", "复核动作", "复核人",
                   "复核时间", "复核理由"])
    coverage_sheet = wb.create_sheet("类别覆盖")
    # 只统计金标准（confirm/correct）。此前统计全部源行，未复核样本的旧标签也会被计入，
    # 导致覆盖数虚高——这份 sheet 的用途是判断「够不够训练/切分」，必须是金标准口径。
    coverage_sheet.append(["类别", "基础样本（金标准）", "补充样本（金标准）", "合计"])
    counts = {category: {"base": 0, "supplement": 0} for category in categories()}
    gold_count = 0
    for source in SOURCES:
        for row in load_source(source):
            decision = decisions.get(row["sample_id"])
            if decision and decision["action"] in {"confirm", "correct"}:
                category_value = decision["category"] or row["category"]
                if category_value in counts:
                    counts[category_value][source] += 1
                gold.append([SOURCES[source], row["sample_id"], row["text"],
                             decision["department"] or row["department"],
                             category_value,
                             decision["action"], decision["operator"],
                             decision["updated_at"], decision["reason"]])
                gold_count += 1
            if decision:
                record.append([SOURCES[source], row["sample_id"], row["text"],
                               row["raw_department"] or row["department"], row.get("raw_category", row["category"]),
                               decision["department"], decision["category"],
                               decision["action"], decision["operator"],
                               decision["updated_at"], decision["reason"]])
    for category in categories():
        item = counts[category]
        coverage_sheet.append([category, item["base"], item["supplement"],
                               item["base"] + item["supplement"]])
    for ws in (gold, record, coverage_sheet):
        ws.freeze_panes = "A2"
        for col, width in {"A": 18, "B": 12, "C": 80, "D": 24, "E": 30}.items():
            ws.column_dimensions[col].width = width
    wb.save(path)
    return path
