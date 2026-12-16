from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import unquote

import pandas as pd
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from city_data_governance.department_detector import DepartmentDetector
from city_data_governance.classification_service import ClassificationService
from city_data_governance.exporter import create_export_zip, sanitize_path_part, unique_target_path
from city_data_governance.meta import SOFTWARE_FULL_NAME, SOFTWARE_SHORT_NAME, TECH_STACK, VERSION
from city_data_governance.supervised_classifier import append_labeled_samples
from city_data_governance.vision.preprocessing import preprocess as preprocess_image
from city_data_governance.vision.pdf_render import render_pdf_pages
from city_data_governance.vision.pdf_parse import page_filename, prepare_pdf_pages, text_page_entry
from city_data_governance.vision.ocr import compute_ocr_quality, ocr_image
from city_data_governance.vision.ocr_prepare import prepare_ocr_input
from city_data_governance.vision.layout import (
    apply_layout,
    extract_layout_batch,
    layout_available,
)
from city_data_governance.vision import export as vision_export
from city_data_governance import assistant, assistant_router, conversation, llm, rag, retrieval
from city_data_governance import material_agent, ollama_supervisor
from city_data_governance import assistant_general, assistant_intent

from . import annotations, assistant_index, assistant_logs, corrections, label_review, quality, scheduler, store, tasks
from . import accounts, audit, file_packager, object_storage as objstore, ratelimit, upload_guard
from .auth import (
    ROLE_LABELS,
    create_user,
    decode_token,
    delete_user,
    get_current_user,
    init_users,
    issue_token,
    list_users,
    login_subject,
    require_role,
    reset_password,
    verify_login,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "configs" / "gd_city_governance_demo.json"
DEPARTMENT_RULES_PATH = PROJECT_ROOT / "configs" / "department_rules.json"
UPLOAD_ROOT = Path(os.environ.get("CITY_UPLOAD_ROOT", "").strip() or (PROJECT_ROOT / "outputs" / "upload_jobs"))
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"

# 上传限制：单文件最大 20MB，单次最多 50 个文件
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_COUNT = 50

# 预处理预览支持的图片扩展名
PREPROCESS_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}

# 预处理文件访问登记：单机/单进程时放内存；配置了 CITY_REDIS_URL（多 API 实例）
# 时同步写入 Redis（TTL 1 小时），这样预览 URL 被负载均衡打到任意 API 实例都能命中。
_preprocess_registry: dict[str, dict] = {}
_PREPROCESS_REDIS_TTL = 3600


def _preprocess_state_key(file_id: str) -> str:
    prefix = os.environ.get("CITY_REDIS_PREFIX", "civiclens").strip() or "civiclens"
    return f"{prefix}:preprocess:{file_id}"


def _redis_for_state():
    if not os.environ.get("CITY_REDIS_URL", "").strip():
        return None
    try:
        from . import queue_rq

        return queue_rq.get_redis()
    except Exception:
        return None


def _save_preprocess_entry(file_id: str, entry: dict) -> None:
    _preprocess_registry[file_id] = entry
    client = _redis_for_state()
    if client is None:
        return
    try:
        client.setex(_preprocess_state_key(file_id), _PREPROCESS_REDIS_TTL, json.dumps(entry, ensure_ascii=False))
    except Exception:
        pass  # Redis 暂时不可用时仍保留进程内副本，不阻断预览


def _load_preprocess_entry(file_id: str) -> Optional[dict]:
    entry = _preprocess_registry.get(file_id)
    if entry:
        return entry
    client = _redis_for_state()
    if client is None:
        return None
    try:
        raw = client.get(_preprocess_state_key(file_id))
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        entry = json.loads(raw)
        if isinstance(entry, dict):
            _preprocess_registry[file_id] = entry
            return entry
    except Exception:
        return None
    return None


def _pdf_render_handler(params: dict, progress) -> dict:
    """后台任务处理器：PDF 逐页渲染缩略图。params={'paths': [pdf路径, ...]}。

    多实例部署下源文件可能只在对象存储里：执行前按需拉回本地，完成后镜像产物。
    """
    upload_root = params.get("upload_root") or str(UPLOAD_ROOT)
    results: list[dict] = []
    for path in params.get("paths", []):
        p = Path(path)
        objstore.ensure_path(p, upload_root)
        pages = render_pdf_pages(str(p), str(p.parent / "pdf_pages"), progress=progress)
        results.append({
            "filename": p.name,
            "page_count": len(pages),
            "pages": [
                {"page_number": pg["page_number"], "width": pg["width"], "height": pg["height"]}
                for pg in pages
            ],
        })
    for parent in {Path(raw).parent for raw in params.get("paths", [])}:
        objstore.mirror_tree(parent, upload_root)
    return {"files": results, "total_pages": sum(r["page_count"] for r in results)}


def _failed_file_entry(filename: str, error: str) -> dict:
    return {
        "filename": filename,
        "source_filename": filename,
        "ocr_available": False,
        "block_count": 0,
        "full_text": "",
        "blocks": [],
        "tables": [],
        "table_error": "",
        **compute_ocr_quality([]),
        "error": error,
    }


def _relative_to_upload(path: Path, upload_root: str | Path) -> str:
    """文件路径 → 相对上传根目录的 POSIX 路径；不在根目录下返回空串。"""
    try:
        return path.resolve().relative_to(Path(upload_root).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


def _ocr_parse_handler(params: dict, progress) -> dict:
    """后台任务处理器：OCR 解析图片与 PDF。params={'paths': [...], 'upload_root': ...}。

    - 图片：逐图调用 RapidOCR；
    - PDF：逐页渲染（scale=2.0），文本层可用的页直接提取文本，扫描页走 OCR；
      每页单独成条结果，带 ``page_number`` / ``source_filename`` / ``page_image``，
      便于前端按页复核、导出与助手页码引用。

    分三段跑（阶段 1.3）：① 逐页预处理 + OCR（主环境）→ ② **整批一次**子进程做
    版面检测 + 表格结构（``.venv-vision``，模型只加载一次）→ ③ 按版面区域给行级
    block 打 ``type`` 并重排阅读顺序。版面/表格不可用时优雅降级为「几何顺序 +
    全 paragraph」，不影响纯文字 OCR。
    """
    paths = params.get("paths", [])
    upload_root = params.get("upload_root") or str(UPLOAD_ROOT)
    display_names = params.get("display_names") or {}
    # 多实例部署：worker 容器本地不一定有上传原件，按需从对象存储拉回
    for raw_path in paths:
        objstore.ensure_path(Path(raw_path), upload_root)
    vision_ready = layout_available()

    def shown_name(p: Path) -> str:
        """结果里给人看的文件名：优先用上传时的原始名，历史任务回退到落盘名。"""
        return display_names.get(str(p)) or p.name

    # 先把 PDF 展开成「页单元」，图片各算一个单元；同时收集失败项
    units: list[dict] = []
    failures: list[dict] = []
    for path in paths:
        p = Path(path)
        if p.suffix.lower() == ".pdf":
            try:
                metas = prepare_pdf_pages(
                    str(p), str(p.parent / "pdf_pages" / p.stem), upload_root=upload_root
                )
            except Exception as exc:  # 损坏/加密 PDF：逐文件降级，不中断其他材料
                failures.append(_failed_file_entry(shown_name(p), f"pdf_render_failed: {str(exc)[:200]}"))
                continue
            if not metas:
                failures.append(_failed_file_entry(shown_name(p), "pdf_empty"))
                continue
            units.extend({"path": p, "meta": meta} for meta in metas)
        else:
            units.append({"path": p, "meta": None})

    # ---- ① 逐页预处理 + OCR（主环境 RapidOCR）------------------------------ #
    scanned: list[dict] = []  # 需要版面/表格的页单元
    for idx, unit in enumerate(units, start=1):
        p: Path = unit["path"]
        meta = unit["meta"]
        if meta is None:  # 普通图片
            # 预处理（方向校正/纸张检测/透视/增强）后再 OCR：bbox 与 page_image 同一坐标系
            prep = prepare_ocr_input(str(p), upload_root)
            r = ocr_image(prep["ocr_path"])
            entry = {
                "kind": "image",
                "unit": unit,
                "prep": prep,
                "ocr": r,
                "blocks": list(r.get("blocks", [])),
                "page_image": prep["preprocess"]["processed_image"] or _relative_to_upload(p, upload_root),
            }
            scanned.append(entry)
        elif meta["is_text_page"]:
            entry = text_page_entry(meta, p.name)
            # filename 仍是落盘名（内部键，修正记录按它匹配）；只把展示名换成人能读的。
            entry["source_filename"] = shown_name(p)
            scanned.append({"kind": "text", "unit": unit, "entry": entry})
        else:  # PDF 扫描页
            prep = prepare_ocr_input(meta["image_path"], upload_root)
            r = ocr_image(prep["ocr_path"])
            blocks = list(r.get("blocks", []))
            for block in blocks:
                block["page_number"] = meta["page_number"]
            scanned.append({
                "kind": "scan",
                "unit": unit,
                "prep": prep,
                "ocr": r,
                "blocks": blocks,
                "page_image": prep["preprocess"]["processed_image"] or meta["page_image"],
            })
        progress(idx, len(units) + 1, f"逐页识别 {idx}/{len(units)}")

    # ---- ② 整批一次子进程：版面检测 + 表格结构（模型只加载一次）------------ #
    layout_batch = {"available": False, "pages": {}, "model_name": "", "timing": {},
                    "error": "vision_env_unavailable"}
    layout_keys: dict[int, str] = {}
    if vision_ready:
        targets = []
        for i, item in enumerate(scanned):
            if item["kind"] == "text":
                continue
            key = str(i)
            layout_keys[i] = key
            targets.append({"key": key, "image": item["prep"]["ocr_path"]})
        if targets:
            # 这一段是整批一次的子进程（timeout 900s），期间没有任何逐页回调。
            # 旧实现把最后一次逐页进度留在 total-1（49 页即 98%），用户会以为卡死；
            # 现在明确上报阶段，前端据此把进度条切成不确定态并说明在做什么。
            progress(len(units), len(units) + 1, "正在分析版面与表格结构（整批一次，可能需要几分钟）")
            layout_batch = extract_layout_batch(targets)
    progress(len(units) + 1, len(units) + 1, "整理解析结果")

    # ---- ③ 装配结果：套用版面类型 / 阅读顺序 / 表格结构 -------------------- #
    results: list[dict] = []
    for i, item in enumerate(scanned):
        if item["kind"] == "text":
            results.append(item["entry"])
            continue

        p: Path = item["unit"]["path"]
        meta = item["unit"]["meta"]
        prep, r = item["prep"], item["ocr"]
        blocks = item["blocks"]

        layout_page = (layout_batch.get("pages") or {}).get(layout_keys.get(i, ""), {})
        regions = layout_page.get("regions") or []
        tables = layout_page.get("tables") or []
        if regions:
            blocks, layout_info = apply_layout(blocks, regions)
            layout_info["error"] = layout_page.get("error", "")
        else:
            # 版面不可用/该页检测为空 → 回退几何顺序（与阶段 1.2 口径一致）
            blocks, layout_info = apply_layout(blocks, [])
            layout_info["error"] = layout_page.get("error", "") or (
                "" if layout_batch.get("available") else layout_batch.get("error", ""))
        layout_info.update({
            "available": bool(layout_batch.get("available")),
            "model_name": layout_batch.get("model_name", ""),
        })

        page_image = item["page_image"]
        page_width = prep.get("width") or (meta or {}).get("width")
        page_height = prep.get("height") or (meta or {}).get("height")
        common = {
            "preprocess": prep["preprocess"],
            "layout": layout_info,
            "ocr_available": r["available"],
            "block_count": len(blocks),
            "full_text": "\n".join(str(b.get("text") or "") for b in blocks) if blocks
            else r.get("full_text", ""),
            "blocks": blocks,
            "low_confidence_count": r.get("low_confidence_count", 0),
            "low_confidence_ratio": r.get("low_confidence_ratio", 0.0),
            "mean_confidence": r.get("mean_confidence", 0.0),
            "tables": tables,
            "table_error": layout_page.get("error", "") if layout_batch.get("available") else
            layout_batch.get("error", ""),
            "error": r.get("error", ""),
        }
        if meta is None:
            results.append({
                "filename": p.name,
                "source_filename": shown_name(p),
                "source_type": "image",
                "page_image": page_image,
                "page_width": page_width,
                "page_height": page_height,
                **common,
            })
        else:
            results.append({
                "filename": page_filename(p.name, meta["page_number"]),
                "source_filename": shown_name(p),
                "page_number": meta["page_number"],
                "page_count": meta["page_count"],
                "page_image": page_image,
                "page_width": page_width,
                "page_height": page_height,
                "source_type": "scan",
                **common,
            })

    results.extend(failures)
    # 产物（页面图/预处理图等）镜像到对象存储，供其他 API 实例读取与下载
    for parent in {Path(raw).parent for raw in paths}:
        objstore.mirror_tree(parent, upload_root)
    return {
        "files": results,
        "total_blocks": sum(r.get("block_count", 0) for r in results),
        "layout": {
            "available": bool(layout_batch.get("available")),
            "model_name": layout_batch.get("model_name", ""),
            "timing": layout_batch.get("timing") or {},
            "error": layout_batch.get("error", ""),
        },
    }


def _merge_corrected_text(blocks: list[dict], filename: str, correction_map: dict) -> str:
    """用修正记录替换 block 文本，拼出修正后的全文。correction_map: (filename, block_id) -> corrected_text"""
    lines = []
    for block in blocks:
        corrected = correction_map.get((filename, block["block_id"]))
        lines.append(corrected if corrected is not None else block.get("text", ""))
    return "\n".join(lines)


def _group_task_files(files: list[dict], correction_map: dict) -> list[dict]:
    """把 OCR 任务结果按「源文件」聚合后交给分类器。

    PDF 在任务结果里按页拆条；如果逐页分类，同一份 54 页公文会得到 54 个互相
    矛盾的主题，复核队列和要件检查也会被页数放大。这里把同一 ``source_filename``
    的页面按页序拼成一份文档，图片仍各自成一份。
    """
    groups: dict[str, list[dict]] = {}
    for file_ in files:
        key = str(file_.get("source_filename") or file_.get("filename") or "")
        if key:
            groups.setdefault(key, []).append(file_)

    documents = []
    for source, pages in groups.items():
        pages = sorted(
            pages,
            key=lambda f: (f.get("page_number") is not None, int(f.get("page_number") or 0)),
        )
        parts: list[str] = []
        blocks: list[dict] = []
        for page in pages:
            page_blocks = page.get("blocks") or []
            if page_blocks:
                parts.append(_merge_corrected_text(page_blocks, page["filename"], correction_map))
            else:
                parts.append(str(page.get("full_text") or ""))
            blocks.extend(page_blocks)
        suffix = Path(source).suffix.lower().lstrip(".")
        quality = compute_ocr_quality(blocks)
        quality.update({
            "page_count": max(
                int(page.get("page_count") or page.get("page_number") or 1) for page in pages
            ),
            "has_table": int(any(page.get("tables") for page in pages)),
        })
        documents.append({
            "filename": source,
            "title": Path(source).stem or source,
            "content": "\n".join(part for part in parts if part),
            "file_type": suffix or "png",
            "ocr": quality,
        })
    return documents


def register_task_handlers() -> None:
    """注册后台任务处理器。

    独立 worker 进程（``python -m server.worker``）导入本模块后调用同一个函数，
    保证 API 进程与 worker 进程看到同一份任务类型表；放在 lifespan 外，避免
    worker 启动 HTTP 服务才能注册。
    """
    tasks.register_handler("pdf_render", _pdf_render_handler)
    tasks.register_handler("ocr_parse", _ocr_parse_handler)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_users()
    # 限流器是进程内内存状态，应用启动即代表新的时间窗口。放在这里而不是
    # 各测试的 setUp：测试通过 ``with TestClient(app)`` 启动同一个 lifespan，
    # 天然做到用例之间互不串味；生产重启时清空也符合预期。
    ratelimit.reset()
    store.backfill_from_upload_root(UPLOAD_ROOT)
    register_task_handlers()
    tasks.recover_on_startup()
    # 本地模型服务托管：没在跑就后台拉起 ollama serve，让助手「打开就能用」。
    # non-blocking——模型首次加载可能十几秒，不能拖慢平台启动；助手就绪状态
    # 由 /api/assistant/status 暴露，前端徽标自行轮询。
    # manage=True：登记进程句柄，平台退出时由下面的 shutdown 清理；
    # status 端点里的自愈调用不传 manage，避免抢走 lifespan 的所有权。
    ollama_supervisor.ensure_running(blocking=False, manage=True)
    try:
        yield
    finally:
        # 只终止本平台拉起的进程，不碰用户手动起的
        ollama_supervisor.shutdown()


app = FastAPI(
    title=SOFTWARE_FULL_NAME,
    description=f"{SOFTWARE_SHORT_NAME} · 版本号 V{VERSION} · 技术栈：{TECH_STACK}",
    version=VERSION,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CorrectedResult(BaseModel):
    filename: str
    department: str | None = None
    classification_code: str | None = None
    topic_name: str | None = None
    suggest_manual_review: int | None = None
    review_reason: str | None = None


class CorrectionPayload(BaseModel):
    results: list[CorrectedResult]


class BlockCorrection(BaseModel):
    filename: str
    block_id: str
    original_text: str = ""
    corrected_text: str = ""


class BlockCorrectionPayload(BaseModel):
    corrections: list[BlockCorrection]


class BlockTypeAnnotation(BaseModel):
    filename: str
    block_id: str
    corrected_type: str


class BlockTypeAnnotationPayload(BaseModel):
    annotations: list[BlockTypeAnnotation]


class FieldAnnotation(BaseModel):
    filename: str
    field_name: str
    field_value: str = ""


class FieldAnnotationPayload(BaseModel):
    annotations: list[FieldAnnotation]


class ClassificationCorrection(BaseModel):
    filename: str
    original_department: str = ""
    corrected_department: str = ""
    original_topic_name: str = ""
    corrected_topic_name: str = ""


class ClassificationCorrectionPayload(BaseModel):
    corrections: list[ClassificationCorrection]


class TableCellCorrection(BaseModel):
    filename: str
    table_index: int = 0
    cell_index: int = 0
    original_text: str = ""
    corrected_text: str = ""


class TableCellCorrectionPayload(BaseModel):
    corrections: list[TableCellCorrection]


class CompletenessPayload(BaseModel):
    results: list[dict] = Field(default_factory=list)
    profile_name: str = "工程建设审批材料包"


class AssistantQuery(BaseModel):
    task_id: str = ""
    filename: str = ""
    query: str = ""


class AssistantAskPayload(BaseModel):
    """自然语言问答（P4 第二步）。

    ``scope``：``task``（仅当前任务）/ ``all``（全部可见材料）/ 空=自动
    （有 task_id 则 task，否则 all）。
    """

    task_id: str = ""
    question: str = ""
    scope: str = ""
    top_k: int = Field(6, ge=1, le=12)
    stream: bool = False
    # 多轮追问：客户端携带最近若干轮（服务端无状态）。追问会先被改写成自包含问题。
    history: list[dict] = Field(default_factory=list)


class SemanticSearchPayload(BaseModel):
    task_id: str = ""
    query: str = ""
    scope: str = ""
    limit: int = Field(8, ge=1, le=30)


class AgentAskPayload(BaseModel):
    """Agent 版问答：字段与 ``AssistantAskPayload`` 一致，但没有 ``stream``/``top_k``
    （Agent 是多轮工具调用，整轮跑完才有答案，SSE 逐 token 流式对它没意义）。
    """

    task_id: str = ""
    question: str = ""
    scope: str = ""
    history: list[dict] = Field(default_factory=list)


class LoginPayload(BaseModel):
    # 字段名沿用 username 以兼容现有前端；值可以是账号名，也可以是注册手机号
    username: str
    password: str


class CreateUserPayload(BaseModel):
    username: str
    password: str
    role: str


class ResetPasswordPayload(BaseModel):
    password: str


class UserStatusPayload(BaseModel):
    status: str  # active | disabled，具体校验在 accounts.set_status


class RegisterPayload(BaseModel):
    """注册申请。故意不含密码与角色：密码由审批时生成，角色由管理员指定。"""

    username: str
    real_name: str
    employee_no: str = ""
    department: str
    phone: str
    reason: str = ""


class ApproveRegistrationPayload(BaseModel):
    role: str = "operator"
    note: str = ""


class RejectRegistrationPayload(BaseModel):
    note: str


class ChangePasswordPayload(BaseModel):
    # 首次登录（must_change_password=1）不需要旧密码，前端不传即可；
    # 已改过密的账号仍必须带，校验在 accounts.change_password 里（服务端状态判定）
    old_password: str = ""
    new_password: str


class ReviewPayload(BaseModel):
    filenames: list[str]
    target_status: str


@lru_cache(maxsize=1)
def get_service() -> ClassificationService:
    return ClassificationService(CONFIG_PATH, DEPARTMENT_RULES_PATH)


# ---------- 限流（演示防刷，非公网防护） ----------
def _client_ip(request: Request) -> str:
    """取客户端 IP。反代场景下优先用 ``X-Forwarded-For`` 的第一段。"""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(category: str):
    """限流依赖工厂。

    按「用户名 + 端点类别」分桶——登录用户各限各的，不会因为一个人在跑 OCR
    就把另一个人挡住。匿名请求（如登录接口）退化为按 IP。
    """
    def _dependency(request: Request) -> None:
        if not ratelimit.enabled():
            return
        username = ""
        try:
            # 已登录则用用户名（更稳定，IP 可能因代理变化）；否则回退 IP
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                username = decode_token(auth[7:].strip()).get("sub", "")
        except Exception:
            username = ""
        key = username or _client_ip(request)
        verdict = ratelimit.check(key, category)
        if not verdict["allowed"]:
            raise HTTPException(
                status_code=429,
                detail=ratelimit.describe(category),
                headers={"Retry-After": str(verdict["retry_after"])},
            )
    return _dependency


# ---------- 公开接口 ----------

@app.get("/api/health")
def health():
    info = dict(get_service().health())
    info["software"] = {
        "full_name": SOFTWARE_FULL_NAME,
        "short_name": SOFTWARE_SHORT_NAME,
        "version": VERSION,
        "tech_stack": TECH_STACK,
    }
    return info


def _check_login_rate(ip: str, subject: str) -> None:
    """登录两级限流。

    为什么不直接复用 ``rate_limit("login")``：那个依赖在匿名请求时只能按 IP
    分桶，而登录接口恰好永远是匿名的。一个办公室走同一个出口 IP，几个人
    早上同时登录就会互相踩到限流。

    因此拆成两层：
    - ``login_ip``：同一 IP 每分钟最多 60 次，挡扫号；
    - ``login``：同一「IP + 登录主体」每分钟最多 10 次，挡定向爆破。
    同 IP 的不同账号互不影响，猜单个账号仍然受限。

    ``subject`` 必须是**脱敏后**的标识（手机号只留 ``138****8000``）：
    限流键常驻内存，明文号码没必要留在那里。
    """
    if not ratelimit.enabled():
        return
    checks = (
        (f"ip:{ip}", "login_ip"),
        (f"ip:{ip}|user:{subject.strip().lower()}", "login"),
    )
    for key, category in checks:
        verdict = ratelimit.check(key, category)
        if not verdict["allowed"]:
            raise HTTPException(
                status_code=429,
                detail=ratelimit.describe(category),
                headers={"Retry-After": str(verdict["retry_after"])},
            )


@app.post("/api/auth/login")
def login(payload: LoginPayload, request: Request):
    """登录。以前这里是唯一没有限流的写接口——可无限试密码，现在补上。

    ``payload.username`` 字段名沿用以兼容前端，实际接受「账号名或注册手机号」。
    """
    ip = _client_ip(request)
    subject = login_subject(payload.username)
    _check_login_rate(ip, subject)
    user = verify_login(payload.username, payload.password, ip=ip)
    row = accounts.get_user_row(user["username"]) or {}
    token = issue_token(user["username"], user["role"], int(row.get("token_version") or 0))
    accounts.record_login_success(user["username"], ip=ip)
    return {
        "token": token,
        "username": user["username"],
        "role": user["role"],
        "role_label": ROLE_LABELS.get(user["role"], user["role"]),
        # 首次登录时前端据此强制跳转改密页（服务端同时有硬校验）
        "must_change_password": bool(user["must_change_password"]),
    }


# ---------- 注册申请（匿名，需限流） ----------

@app.post("/api/auth/register")
def register(
    payload: RegisterPayload,
    request: Request,
    _rl: Annotated[None, Depends(rate_limit("register"))] = None,
):
    """提交注册申请。

    **只落申请单，不建账号**：审批通过前无法登录。这是「注册」与「授权」的分离点。
    """
    return accounts.submit_registration(
        username=payload.username,
        real_name=payload.real_name,
        employee_no=payload.employee_no,
        department=payload.department,
        phone=payload.phone,
        reason=payload.reason,
        ip=_client_ip(request),
    )


@app.get("/api/auth/register-status")
def register_status(
    phone: str,
    request: Request,
    _rl: Annotated[None, Depends(rate_limit("register_query"))] = None,
):
    """按手机号查审批进度（匿名）。

    只回状态与（审批通过后的）初始密码，不回姓名与申请理由。手机号是唯一
    查询凭据：申请人记得住，不必抄一串随机受理号。
    """
    return accounts.get_registration_status(phone)


# ---------- 需登录接口 ----------

@app.get("/api/auth/me")
def me(user: Annotated[dict, Depends(get_current_user)]):
    """当前登录态。``must_change_password`` 让前端刷新页面后仍能拦到改密页。"""
    return {
        "username": user["username"],
        "role": user["role"],
        "role_label": ROLE_LABELS.get(user["role"], user["role"]),
        "must_change_password": bool(user.get("must_change_password")),
    }


@app.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordPayload,
    request: Request,
    user: Annotated[dict, Depends(get_current_user)],
):
    """改密。成功后返回新 token（旧 token 因 token_version 变化立即失效）。

    首次登录的强制改密**不校验旧密码**（用户刚用初始密码登录过，再抄一遍只是徒增
    失败率）；豁免条件由服务端的 ``must_change_password`` 决定，不接受前端传参。
    """
    version = accounts.change_password(
        user["username"], payload.old_password, payload.new_password, ip=_client_ip(request)
    )
    token = issue_token(user["username"], user["role"], version)
    return {
        "token": token,
        "username": user["username"],
        "must_change_password": False,
        "message": "密码已修改，其他设备上的登录状态已失效",
    }


# ---------- 管理员：注册审批 ----------

@app.get("/api/admin/registrations")
def api_list_registrations(
    status: str = "",
    _: Annotated[dict, Depends(require_role("admin"))] = None,
):
    return {"registrations": accounts.list_registrations(status=status)}


@app.post("/api/admin/registrations/{request_id}/approve")
def api_approve_registration(
    request_id: int,
    payload: ApproveRegistrationPayload,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    """批准申请并建号。初始密码在此响应里回一次，同时以密文随申请记录保存，
    申请人可在「查询申请进度」页输入手机号自助查看。"""
    return accounts.approve_registration(
        request_id,
        actor=user["username"],
        role=payload.role,
        note=payload.note,
        ip=_client_ip(request),
    )


@app.post("/api/admin/registrations/{request_id}/reject")
def api_reject_registration(
    request_id: int,
    payload: RejectRegistrationPayload,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    return accounts.reject_registration(
        request_id, actor=user["username"], note=payload.note, ip=_client_ip(request)
    )


@app.post("/api/admin/registrations/{request_id}/phone")
def api_reveal_phone(
    request_id: int,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    """按需解密手机号（电话核验用），每次调用都留审计。"""
    return accounts.reveal_phone(request_id, actor=user["username"], ip=_client_ip(request))


@app.get("/api/users")
def api_list_users(_: Annotated[dict, Depends(require_role("admin"))]):
    return {"users": list_users()}


@app.post("/api/users")
def api_create_user(
    payload: CreateUserPayload,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    return create_user(
        payload.username, payload.password, payload.role,
        actor=user["username"], ip=_client_ip(request),
    )


@app.post("/api/users/{username}/password")
def api_reset_password(
    username: str,
    payload: ResetPasswordPayload,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    reset_password(username, payload.password, actor=user["username"], ip=_client_ip(request))
    return {"username": username, "message": "密码已重置"}


@app.put("/api/users/{username}/status")
def api_set_user_status(
    username: str,
    payload: UserStatusPayload,
    request: Request,
    user: Annotated[dict, Depends(require_role("admin"))],
):
    """启用/停用账号。

    停用优先于删除：账号行还在，``auth_events`` / 任务归属等审计关联不会断，
    而且停用会自增 ``token_version``，在线会话立即失效。
    """
    accounts.set_status(username, payload.status, actor=user["username"], ip=_client_ip(request))
    return {"username": username, "status": payload.status, "message": "账号已启用" if payload.status == "active" else "账号已停用"}


@app.delete("/api/users/{username}")
def api_delete_user(
    username: str,
    request: Request,
    operator: Annotated[dict, Depends(require_role("admin"))],
):
    delete_user(username, operator["username"], ip=_client_ip(request))
    return {"username": username, "message": "用户已删除"}


@app.get("/api/admin/auth-events")
def api_auth_events(
    _: Annotated[dict, Depends(require_role("admin"))],
    username: str = "",
    event: str = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    """登录与账号事件审计（只读，仅管理员）。

    数据来自 ``auth_events``（append-only）。删除账号不会删除事件，因此这里
    能看到已删账号的历史行为——这正是审计与账号管理分开的原因。
    """
    rows = audit.recent_events(username=username.strip(), event=event.strip(), limit=limit)
    return {"events": rows, "count": len(rows)}


@app.get("/api/model/summary")
def model_summary(_: Annotated[dict, Depends(get_current_user)]):
    return get_service().model_summary()


@app.get("/api/departments/rules")
def department_rules(_: Annotated[dict, Depends(get_current_user)]):
    return get_service().department_detector.summary()


@app.get("/api/categories")
def categories(_: Annotated[dict, Depends(get_current_user)]):
    return {
        "categories": [
            {"classification_code": code, "topic_name": name}
            for name, code in get_service().topic_code_by_name.items()
        ]
    }


def _stats_scope(user: dict) -> Optional[str]:
    """统计口径：管理员/复核员看全库，其余角色只算自己上传的。

    与 ``_require_job_access`` / ``_require_task_access`` 保持同一口径，
    否则普通用户能在统计里看到别人的任务量。
    """
    if user["role"] in {"admin", "reviewer"}:
        return None
    return user["username"]


def _redact_schedule_preview(schedule: dict) -> dict:
    """去掉调度队列里的材料正文片段。

    队列来自配置指定的数据源（默认是脱敏演示数据集），但真实部署会把数据源指向
    真实材料，因此对非复核角色一律不回正文——只留规划指标与编号。
    注意不能原地修改：``compute_review_schedule`` 的结果是进程内缓存对象。
    """
    redacted = {**schedule}
    redacted["queues"] = {
        name: [{**item, "content_preview": ""} for item in items]
        for name, items in (schedule.get("queues") or {}).items()
    }
    return redacted


@app.get("/api/review-schedule")
def review_schedule(user: Annotated[dict, Depends(get_current_user)]):
    """复核资源调度：基于配置数据源重算优先级队列与资源场景（进程内缓存）。"""
    schedule = scheduler.compute_review_schedule(str(CONFIG_PATH))
    if user["role"] in {"admin", "reviewer"}:
        return schedule
    return _redact_schedule_preview(schedule)


@app.get("/api/jobs/stats")
def jobs_stats(user: Annotated[dict, Depends(get_current_user)]):
    return store.overall_stats(_stats_scope(user))


@app.get("/api/quality/metrics")
def quality_metrics(user: Annotated[dict, Depends(get_current_user)]):
    """识别与分类质量指标（OCR 低置信 / 平均置信度 / 处理时延 / 复核状态）。"""
    return quality.ocr_quality_metrics(_stats_scope(user))


@app.post("/api/classify")
async def classify(files: Annotated[list[UploadFile], File(...)], _: Annotated[dict, Depends(get_current_user)]):
    paths = await save_uploads(files)
    results = get_service().classify_paths(paths)
    return {"results": strip_internal_paths(results), "file_count": len(results)}


@app.post("/api/export")
async def export(files: Annotated[list[UploadFile], File(...)], _: Annotated[dict, Depends(get_current_user)]):
    paths = await save_uploads(files)
    results = get_service().classify_paths(paths)
    completeness = get_service().check_completeness(results)
    lifecycle = get_service().lifecycle_summary(results, completeness)
    export_info = create_export_zip(results, UPLOAD_ROOT, completeness=completeness, lifecycle=lifecycle)
    # 镜像到对象存储（单机/未配置时为 no-op），供下载端点或其它实例读取
    objstore.mirror_file(export_info["zip_path"], UPLOAD_ROOT)
    objstore.mirror_tree(export_info["job_dir"], UPLOAD_ROOT)
    return FileResponse(
        export_info["zip_path"],
        media_type="application/zip",
        filename=f"{export_info['job_id']}_classified.zip",
    )


def _cleanup_package_files(zip_path: Path, upload_dir: Path | None) -> None:
    """响应发送完毕后清理临时 ZIP 与本次上传的临时目录。

    必须挂在 FileResponse 的 background 上，不能写在 finally 里：那样会在响应体
    还没发完时把文件删掉，客户端随后读盘就是空文件。
    """
    try:
        zip_path.unlink(missing_ok=True)
    except OSError:
        pass
    if upload_dir is not None:
        shutil.rmtree(upload_dir, ignore_errors=True)


@app.post("/api/package-by-format")
async def package_by_format(
    files: Annotated[list[UploadFile], File(...)],
    _: Annotated[dict, Depends(get_current_user)],
):
    """上传即按文件格式分目录打包 —— 不跑识别分类。

    文件格式是确定性事实（扩展名 + magic bytes），不需要 OCR / 分类模型，也不会
    因为主题分不出而落进拒判桶。因此这条链路更快，且能接收解析链路暂不支持的
    ppt/pptx/doc：能「整理」不等于能「识别」，两条链路的扩展名白名单刻意分开。
    """
    paths = await save_uploads(
        files,
        allowed=upload_guard.PACKAGING_ALLOWED_EXTS,
        kind_map=upload_guard.PACKAGING_EXT_TO_KINDS,
    )
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = UPLOAD_ROOT / f"format_{uuid.uuid4().hex[:12]}.zip"
    info = file_packager.build_format_zip(paths, zip_path, allowed_root=UPLOAD_ROOT)
    upload_dir = paths[0].parent if paths else None
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename="按格式整理.zip",
        headers={
            "X-File-Count": str(info["file_count"]),
            "X-Skipped-Count": str(len(info["skipped"])),
        },
        background=BackgroundTask(_cleanup_package_files, zip_path, upload_dir),
    )


@app.post("/api/classify-and-export")
async def classify_and_export(
    files: Annotated[list[UploadFile], File(...)],
    user: Annotated[dict, Depends(get_current_user)],
):
    paths = await save_uploads(files)
    results = get_service().classify_paths(paths)
    completeness = get_service().check_completeness(results)
    lifecycle = get_service().lifecycle_summary(results, completeness)
    export_info = create_export_zip(results, UPLOAD_ROOT, completeness=completeness, lifecycle=lifecycle)
    objstore.mirror_file(export_info["zip_path"], UPLOAD_ROOT)
    objstore.mirror_tree(export_info["job_dir"], UPLOAD_ROOT)
    display_no = store.record_job(export_info["job_id"], user["username"], results, export_info["zip_path"])
    return {
        "job_id": export_info["job_id"],
        "display_no": display_no,
        "download_url": f"/api/download/{export_info['job_id']}",
        "file_count": len(results),
        "results": strip_internal_paths(results),
        "completeness": completeness,
        "lifecycle": lifecycle,
    }


@app.post("/api/check-completeness")
def api_check_completeness(payload: CompletenessPayload, _: Annotated[dict, Depends(get_current_user)]):
    completeness = get_service().check_completeness(payload.results, payload.profile_name)
    lifecycle = get_service().lifecycle_summary(payload.results, completeness)
    return {"completeness": completeness, "lifecycle": lifecycle}


@app.post("/api/jobs/{job_id}/corrections")
def save_corrections(
    job_id: str,
    payload: CorrectionPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    safe_job_id = sanitize_path_part(job_id)
    _require_job_access(safe_job_id, user)
    manifest_path = UPLOAD_ROOT / safe_job_id / "manifest.json"
    # 多实例部署：manifest 与原件可能只存在于对象存储（任务由另一实例/worker 生成）
    objstore.ensure_path(manifest_path, UPLOAD_ROOT)
    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail="未找到该任务的 manifest.json")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    original_results = list(manifest.get("results", []))
    for original in original_results:
        source_path = original.get("source_path")
        if source_path:
            objstore.ensure_path(source_path, UPLOAD_ROOT)
    corrections_by_filename = {item.filename: item for item in payload.results}
    correction_rows = []
    merged_results = []

    for original in original_results:
        merged = dict(original)
        correction = corrections_by_filename.get(str(original.get("filename", "")))
        if correction:
            before = {
                "department": merged.get("department", ""),
                "classification_code": merged.get("classification_code", ""),
                "topic_name": merged.get("topic_name", ""),
                "suggest_manual_review": merged.get("suggest_manual_review", ""),
                "review_reason": merged.get("review_reason", ""),
            }
            for key in before:
                value = getattr(correction, key)
                if value is not None:
                    merged[key] = value
            after = {key: merged.get(key, "") for key in before}
            if before != after:
                correction_rows.append({
                    "文件名": merged.get("filename", ""),
                    "原部门": before["department"],
                    "修正部门": after["department"],
                    "原分类号": before["classification_code"],
                    "修正分类号": after["classification_code"],
                    "原分类名称": before["topic_name"],
                    "修正分类名称": after["topic_name"],
                    "原复核建议": before["suggest_manual_review"],
                    "修正复核建议": after["suggest_manual_review"],
                    "原复核原因": before["review_reason"],
                    "修正复核原因": after["review_reason"],
                    "操作人": user["username"],
                })
        merged_results.append(merged)

    correction_path = UPLOAD_ROOT / safe_job_id / "人工修正记录.xlsx"
    pd.DataFrame(correction_rows).to_excel(correction_path, index=False)
    completeness = get_service().check_completeness(merged_results)
    lifecycle = get_service().lifecycle_summary(merged_results, completeness)
    export_info = create_export_zip(
        merged_results, UPLOAD_ROOT, correction_rows, completeness, lifecycle, job_id=safe_job_id
    )
    objstore.mirror_file(export_info["zip_path"], UPLOAD_ROOT)
    objstore.mirror_tree(export_info["job_dir"], UPLOAD_ROOT)
    appended_count = append_labeled_samples(
        get_service().cfg.labeled_samples_path,
        [row for row in merged_results if row.get("filename") in corrections_by_filename],
    )
    candidates = DepartmentDetector.mine_unrecognized(
        [item.get("department_raw_matches", []) for item in merged_results],
        known_departments={item["name"] for item in get_service().department_detector.summary()["departments"]},
    )
    store.sync_corrections(safe_job_id, merged_results)
    return {
        "correction_count": len(correction_rows),
        "job_id": export_info["job_id"],
        "download_url": f"/api/download/{export_info['job_id']}",
        "unrecognized_department_candidates": candidates,
        "labeled_sample_append_count": appended_count,
        "completeness": completeness,
        "lifecycle": lifecycle,
    }


@app.get("/api/jobs")
def api_list_jobs(user: Annotated[dict, Depends(get_current_user)]):
    uploader = None if user["role"] in {"admin", "reviewer"} else user["username"]
    return {"jobs": store.list_jobs(uploader=uploader)}


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str, user: Annotated[dict, Depends(get_current_user)]):
    return _require_job_access(job_id, user)


@app.post("/api/jobs/{job_id}/review")
def api_update_review(
    job_id: str,
    payload: ReviewPayload,
    user: Annotated[dict, Depends(require_role("admin", "reviewer"))],
):
    updated = store.update_review_status(sanitize_path_part(job_id), payload.filenames, payload.target_status, user["username"])
    return {"updated_count": updated, "target_status": payload.target_status}


def _download_label(job_id: str) -> str:
    """下载文件名用可读的批次编号；磁盘路径仍按内部 ID 找，两者刻意分离。

    查不到编号（老库 / 目录补录失败）就回退内部 ID，绝不让下载因为展示层失败。
    """
    try:
        return store.get_display_no(job_id) or job_id
    except Exception:
        return job_id


@app.get("/api/download/{job_id}")
def download(
    job_id: str,
    request: Request,
    token: Annotated[Optional[str], Query()] = None,
    authorization: Annotated[Optional[str], Header()] = None,
):
    user = get_current_user(request, authorization=authorization, token=token)
    _require_job_access(job_id, user)
    safe_job_id = sanitize_path_part(job_id)
    zip_path = UPLOAD_ROOT / f"{safe_job_id}_classified.zip"
    objstore.ensure_path(zip_path, UPLOAD_ROOT)
    if not zip_path.exists():
        raise HTTPException(status_code=404, detail="未找到该任务的 ZIP 文件")
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"任务{_download_label(job_id)}_归档.zip",
    )


@app.get("/api/jobs/{job_id}/package-by-format")
def package_job_by_format(
    job_id: str,
    request: Request,
    token: Annotated[Optional[str], Query()] = None,
    authorization: Annotated[Optional[str], Header()] = None,
):
    """把历史任务里已上传的文件按格式重新分目录打包。

    与 ``/api/download/{job_id}`` 并列：那个下载的是按主题归档的复核产物，这个只做
    确定性整理。原始文件被清理策略删除时，自动改用 classified_files/ 下的归档副本，
    并在包内「整理说明.txt」里交代来源。
    """
    user = get_current_user(request, authorization=authorization, token=token)
    _require_job_access(job_id, user)
    safe_job_id = sanitize_path_part(job_id)
    # 多实例：本地没有该任务目录时从对象存储整目录拉回
    objstore.ensure_dir(UPLOAD_ROOT / safe_job_id, UPLOAD_ROOT)
    files, notes = file_packager.files_from_job(UPLOAD_ROOT / safe_job_id, UPLOAD_ROOT)
    if not files:
        raise HTTPException(
            status_code=404,
            detail="该任务的原始文件与归档副本都已不存在，无法按格式打包",
        )
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = UPLOAD_ROOT / f"{safe_job_id}_by_format.zip"
    info = file_packager.build_format_zip(files, zip_path, allowed_root=UPLOAD_ROOT, notes=notes)
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"任务{_download_label(job_id)}_按格式整理.zip",
        headers={"X-File-Count": str(info["file_count"])},
        background=BackgroundTask(_cleanup_package_files, zip_path, None),
    )


@app.post("/api/preprocess/preview")
async def preprocess_preview(
    files: Annotated[list[UploadFile], File(...)],
    user: Annotated[dict, Depends(get_current_user)],
    _rl: Annotated[None, Depends(rate_limit("upload"))] = None,
):
    """上传图片 → 同步预处理（质量评估/纸张检测/透视校正），返回质量与处理图访问 URL。"""
    paths = await save_uploads(files)
    results: list[dict] = []
    for path in paths:
        if path.suffix.lower() not in PREPROCESS_IMAGE_EXTS:
            results.append({
                "filename": path.name,
                "is_image": False,
                "cv2_available": False,
                "quality": {"blur_score": None, "brightness_score": None, "warnings": []},
                "document_detected": False,
                "operations": [],
                "corners": None,
                "rotation_applied_deg": 0,
                "original_image_url": None,
                "processed_image_url": None,
                "warnings": ["unsupported_type"],
            })
            continue
        out_dir = path.parent / "preprocessed"
        result = await run_in_threadpool(preprocess_image, str(path), str(out_dir))
        file_id = uuid.uuid4().hex
        _save_preprocess_entry(file_id, {
            "original": str(path),
            "processed": result.get("processed_image"),
            "owner": user["username"],
        })
        # 预处理产物（原图已在上传时镜像）同步写入对象存储，供其他实例读取
        if result.get("processed_image"):
            objstore.mirror_file(result["processed_image"], UPLOAD_ROOT)
        results.append({
            "filename": path.name,
            "is_image": True,
            "cv2_available": result["cv2_available"],
            "quality": result["quality"],
            "document_detected": result["document_detected"],
            "operations": result["operations"],
            "corners": result["corners"],
            "rotation_applied_deg": result["rotation_applied_deg"],
            "original_image_url": f"/api/preprocess/file/{file_id}?kind=original",
            "processed_image_url": (f"/api/preprocess/file/{file_id}?kind=processed"
                                    if result["processed_image"] else None),
            "warnings": result["warnings"],
        })
    return {"results": results, "file_count": len(results)}


@app.get("/api/preprocess/file/{file_id}")
def preprocess_file(
    file_id: str,
    request: Request,
    kind: str = Query("processed"),
    token: Annotated[Optional[str], Query()] = None,
    authorization: Annotated[Optional[str], Header()] = None,
):
    """鉴权返回预处理原图或处理图（kind=original|processed）。

    支持 ``?token=`` 查询参数，便于前端 ``<img>`` 标签直接引用（无法带 Authorization 头）。
    """
    # get_current_user 需要 request（首次改密白名单按 request.url.path 判定）。
    # 这里不是 FastAPI 依赖注入，必须显式传入，否则每个 <img> 缩略图都会 500。
    user = get_current_user(request, authorization=authorization, token=token)
    entry = _load_preprocess_entry(file_id)
    if not entry:
        raise HTTPException(status_code=404, detail="未找到该预处理文件")
    if entry["owner"] != user["username"] and user["role"] not in {"admin", "reviewer"}:
        raise HTTPException(status_code=403, detail="无权访问该文件")
    target = entry["processed"] if kind == "processed" else entry["original"]
    if target:
        # 多实例：请求可能落到没有本地缓存的实例，按需从对象存储拉回
        objstore.ensure_path(target, UPLOAD_ROOT)
    if not target or not Path(target).exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    suffix = Path(target).suffix.lower().lstrip(".")
    media_type = {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "bmp": "image/bmp", "tif": "image/tiff", "tiff": "image/tiff",
    }.get(suffix, "application/octet-stream")
    return FileResponse(target, media_type=media_type)


@app.post("/api/tasks/{task_type}")
async def submit_async_task(
    task_type: str,
    request: Request,
    files: Annotated[list[UploadFile], File(...)],
    user: Annotated[dict, Depends(get_current_user)],
    _rl: Annotated[None, Depends(rate_limit("ocr_task"))] = None,
):
    """提交后台任务（上传文件 → 入队），立即返回 task_id。

    多人在线相关：``Idempotency-Key`` 头可避免网络重试/连点重复建任务（同一用户
    同键返回同一 task_id）；每用户并发/每日配额与全局限流超限返回 429 + Retry-After。
    """
    # 先做只读配额预检，避免配额已满还把上传文件写进磁盘（临时文件会堆积）。
    idempotency_key = request.headers.get("Idempotency-Key", "")
    try:
        tasks.ensure_user_quota(user["username"], idempotency_key=idempotency_key)
    except tasks.QuotaExceeded as exc:
        raise HTTPException(
            status_code=429, detail=str(exc), headers={"Retry-After": str(exc.retry_after)}
        )
    display_names: dict[str, str] = {}
    paths = await save_uploads(files, display_names=display_names)
    try:
        task_id = tasks.submit_task(
            task_type,
            user["username"],
            {
                "paths": [str(p) for p in paths],
                "upload_root": str(UPLOAD_ROOT),
                "display_names": display_names,
            },
            idempotency_key=idempotency_key,
        )
    except tasks.QuotaExceeded as exc:
        raise HTTPException(
            status_code=429, detail=str(exc), headers={"Retry-After": str(exc.retry_after)}
        )
    except tasks.QueueUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"task_id": task_id, "status_url": f"/api/tasks/{task_id}"}


@app.get("/api/tasks")
def list_async_tasks(user: Annotated[dict, Depends(get_current_user)]):
    """列出后台任务；普通用户只看自己的，管理员/复核员看全部。"""
    owner = None if user["role"] in {"admin", "reviewer"} else user["username"]
    return {"tasks": tasks.list_tasks(owner=owner)}


def _require_task_access(task_id: str, user: dict) -> dict:
    """取任务并做 owner 权限检查：不存在 404，普通用户访问他人任务 403，通过返回 task。"""
    try:
        task = tasks.get_task(task_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="未找到该任务")
    if user["role"] not in {"admin", "reviewer"} and task.get("owner") != user["username"]:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    return task


def _require_job_access(job_id: str, user: dict) -> dict:
    """批量分类任务（jobs）的 owner 检查，口径与 task 端点一致。

    历史任务没有 uploader（回填为「历史任务」），普通用户一律不可见；
    管理员/复核员可跨用户查看与下载。
    """
    detail = store.get_job(sanitize_path_part(job_id))
    uploader = (detail.get("job") or {}).get("uploader") or ""
    if user["role"] not in {"admin", "reviewer"} and uploader != user["username"]:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    return detail


@app.get("/api/tasks/{task_id}")
def get_async_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    return _require_task_access(task_id, user)


@app.get("/api/tasks/{task_id}/page-image/{file_index}")
def get_task_page_image(
    task_id: str,
    file_index: int,
    user: Annotated[dict, Depends(get_current_user)],
):
    """返回解析结果对应的可视图（PDF 页面图或图片原图）。

    鉴权 + 目录约束，供复核/助手证据直接 ``<img>`` 引用（支持 ``?token=``）。
    """
    task = _require_task_access(task_id, user)
    files = (task.get("result") or {}).get("files") or []
    if file_index < 0 or file_index >= len(files):
        raise HTTPException(status_code=404, detail="未找到该页")
    file_ = files[file_index]
    root = UPLOAD_ROOT.resolve()
    rel = str(file_.get("page_image") or "")
    path = None
    if rel:
        path = (root / rel).resolve()
    else:
        # 兼容旧任务：图片结果没有 page_image 字段，按源文件名回查上传路径
        source = str(file_.get("source_filename") or file_.get("filename") or "")
        for raw in (task.get("params") or {}).get("paths") or []:
            candidate = Path(raw)
            if candidate.name == source:
                path = candidate.resolve()
                break
    if path is not None and path.is_relative_to(root):
        # 多实例：页面图由 worker 实例生成并镜像到对象存储，本实例按需拉回
        objstore.ensure_path(path, UPLOAD_ROOT)
    if path is None or not path.is_relative_to(root) or not path.exists():
        raise HTTPException(status_code=404, detail="页面图不存在")
    return FileResponse(path)


@app.post("/api/tasks/{task_id}/retry")
def retry_async_task(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_task_access(task_id, user)
    try:
        return {"task_id": tasks.retry_task(task_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="未找到该任务")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except tasks.QueueUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/api/tasks/{task_id}/corrections")
def save_task_corrections(
    task_id: str,
    payload: BlockCorrectionPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    """保存 block 级人工修正（留痕：前后值 + 操作人 + 时间）。"""
    _require_task_access(task_id, user)
    saved = corrections.save_block_corrections(
        task_id, [item.model_dump() for item in payload.corrections], user["username"]
    )
    return {"saved_count": saved}


@app.get("/api/tasks/{task_id}/corrections")
def list_task_corrections(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """读回某任务的全部人工修正（含 block 与表格单元格），供复核弹窗回填。

    三类修正分开存表，但页面回填总是一起用，所以合并成一次请求返回，避免
    打开弹窗发三次请求。
    """
    _require_task_access(task_id, user)
    return {
        "corrections": corrections.list_block_corrections(task_id),
        "table_cells": corrections.list_table_cell_corrections(task_id),
    }


@app.post("/api/tasks/{task_id}/annotations/types")
def save_block_types(
    task_id: str,
    payload: BlockTypeAnnotationPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    """保存 block 级类型标注（title/paragraph/table/...），供金标准导出。"""
    _require_task_access(task_id, user)
    saved = annotations.save_block_types(
        task_id, [item.model_dump() for item in payload.annotations], user["username"]
    )
    return {"saved_count": saved}


@app.post("/api/tasks/{task_id}/annotations/fields")
def save_field_annotations(
    task_id: str,
    payload: FieldAnnotationPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    """保存文件级字段标注（department/project_name/date/amount）。"""
    _require_task_access(task_id, user)
    saved = annotations.save_field_annotations(
        task_id, [item.model_dump() for item in payload.annotations], user["username"]
    )
    return {"saved_count": saved}


@app.get("/api/tasks/{task_id}/annotations")
def list_annotations(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    _require_task_access(task_id, user)
    return {
        "block_types": annotations.list_block_types(task_id),
        "fields": annotations.list_field_annotations(task_id),
    }


@app.get("/api/tasks/{task_id}/annotations/export")
def export_ground_truth(task_id: str, user: Annotated[dict, Depends(get_current_user)]):
    """把 OCR 结果 + 人工修正/标注合并成金标准 JSON（对齐 synthetic ground_truth 结构）。"""
    task = _require_task_access(task_id, user)
    result = task.get("result") or {}
    files = result.get("files") or []
    if not files:
        raise HTTPException(status_code=400, detail="该任务尚未产出解析结果")

    correction_rows = corrections.list_block_corrections(task_id)
    corrections_map = {
        (row["filename"], row["block_id"]): row["corrected_text"] for row in correction_rows
    }
    block_types_map = {
        (row["filename"], row["block_id"]): row["corrected_type"]
        for row in annotations.list_block_types(task_id)
    }
    field_annotations_map: dict[str, dict[str, str]] = {}
    for row in annotations.list_field_annotations(task_id):
        field_annotations_map.setdefault(row["filename"], {})[row["field_name"]] = row["field_value"]

    params = task.get("params") or {}
    image_dims: dict[str, tuple[int, int]] = {}
    from PIL import Image

    for p in (params.get("paths") or []):
        if not p:
            continue
        try:
            with Image.open(p) as img:
                image_dims[Path(p).name] = (img.width, img.height)
        except Exception:
            image_dims[Path(p).name] = (0, 0)

    ground_truth = annotations.build_ground_truth(
        task_id, files, image_dims, corrections_map, block_types_map, field_annotations_map
    )
    return ground_truth


@app.post("/api/tasks/{task_id}/classify")
def classify_task_result(
    task_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    _rl: Annotated[None, Depends(rate_limit("classify"))] = None,
):
    """把某 OCR 任务的识别文本（含人工修正）接入分类，返回部门/主题/风险/复核。

    分类结果中 ``suggest_manual_review=1``（低置信块 / 模型冲突 / 关键字段不确定）会
    落库进复核队列（jobs/job_items 的「待复核」），不静默丢弃（P3 第 4 条）。
    """
    task = _require_task_access(task_id, user)
    result = task.get("result") or {}
    files = result.get("files") or []
    if not files:
        raise HTTPException(status_code=400, detail="该任务尚未产出解析结果")

    correction_map = {
        (row["filename"], row["block_id"]): row["corrected_text"]
        for row in corrections.list_block_corrections(task_id)
    }
    texts = _group_task_files(files, correction_map)
    results = get_service().classify_texts(texts)
    completeness = get_service().check_completeness(results)
    results = strip_internal_paths(results)
    job_id = f"ocr_{task_id}"
    display_no = store.record_job(job_id, user["username"], results, "")
    return {"results": results, "completeness": completeness,
            "job_id": job_id, "display_no": display_no}


@app.post("/api/tasks/{task_id}/classify-corrections")
def save_task_classification_corrections(
    task_id: str,
    payload: ClassificationCorrectionPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    """保存 OCR 任务的文件级分类修正（部门/主题，留痕前后值 + 操作人 + 时间），
    并回填到复核队列（job_items）的对应明细。"""
    _require_task_access(task_id, user)
    saved = corrections.save_classification_corrections(
        task_id, [item.model_dump() for item in payload.corrections], user["username"]
    )
    # 回填 job_items（若该任务已 classify 落库）；分类号按改判后的类别重新解析
    code_by_topic = get_service().topic_code_by_name
    merged = []
    for item in payload.corrections:
        merged.append({
            "filename": item.filename,
            "department": item.corrected_department,
            "topic_name": item.corrected_topic_name,
            "classification_code": code_by_topic.get(item.corrected_topic_name, ""),
        })
    if merged:
        store.sync_corrections(f"ocr_{task_id}", merged)
    return {"saved_count": saved}


@app.post("/api/tasks/{task_id}/table-cell-corrections")
def save_table_cell_corrections(
    task_id: str,
    payload: TableCellCorrectionPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    """保存表格单元格修正（留痕前后值 + 操作人 + 时间）。"""
    _require_task_access(task_id, user)
    saved = corrections.save_table_cell_corrections(
        task_id, [item.model_dump() for item in payload.corrections], user["username"]
    )
    return {"saved_count": saved}


def _classify_map_for_task(task_id: str) -> dict[str, dict]:
    """取 OCR 任务对应的分类结果（job_id=ocr_{task_id}）的 filename→item 映射；无则空。"""
    try:
        job = store.get_job(f"ocr_{task_id}")
    except HTTPException:
        return {}
    return {item["filename"]: item for item in job.get("items", [])}


def _classify_for(file_: dict, classify_map: dict[str, dict]) -> dict:
    """按页文件取分类结果：PDF 页没有独立条目，回退到源文件（source_filename）。"""
    return (
        (classify_map or {}).get(str(file_.get("filename") or ""))
        or (classify_map or {}).get(str(file_.get("source_filename") or ""))
        or {}
    )


def _assistant_files(task: dict) -> list[dict]:
    """从任务结果取 OCR files；未产出则空。"""
    result = task.get("result") or {}
    return result.get("files") or []


@app.post("/api/assistant/summary")
def assistant_summary(payload: AssistantQuery, user: Annotated[dict, Depends(get_current_user)]):
    """当前任务的结构化摘要（每个文件：标题/部门/主题/风险/字段/关键段落 + 引用）。"""
    task = _require_task_access(payload.task_id, user)
    classify_map = _classify_map_for_task(payload.task_id)
    summaries = [
        assistant.summarize_file(f, _classify_for(f, classify_map))
        for f in _assistant_files(task)
    ]
    return {"summaries": summaries}


@app.post("/api/assistant/fields")
def assistant_fields(payload: AssistantQuery, user: Annotated[dict, Depends(get_current_user)]):
    """关键字段问答（部门/文号/日期/金额 + 来源引用）。filename 可选，缺省返回全部文件。"""
    task = _require_task_access(payload.task_id, user)
    classify_map = _classify_map_for_task(payload.task_id)
    files = _assistant_files(task)
    if payload.filename:
        files = [f for f in files if f.get("filename") == payload.filename]
    answers = [assistant.answer_fields(f, _classify_for(f, classify_map)) for f in files]
    return {"fields": answers}


@app.post("/api/assistant/missing")
def assistant_missing(payload: AssistantQuery, user: Annotated[dict, Depends(get_current_user)]):
    """审批要件缺项解释（材料包维度，需先对任务执行「接入分类」）。"""
    task = _require_task_access(payload.task_id, user)
    # 复用 classify 流程得到 completeness（不落库副作用，只读）
    files = _assistant_files(task)
    if not files:
        return {"available": False, "missing": [], "suggestion": "该任务尚未产出解析结果。"}
    classify_map = _classify_map_for_task(payload.task_id)
    results = []
    for f in files:
        filename = f.get("filename", "")
        item = _classify_for(f, classify_map)
        results.append({
            "filename": filename,
            "department": item.get("department", ""),
            "topic_name": item.get("topic_name", ""),
            "content_preview": f.get("full_text", "")[:200],
        })
    completeness = get_service().check_completeness(results)
    return assistant.explain_missing(completeness)


@app.post("/api/assistant/search")
def assistant_search(payload: AssistantQuery, user: Annotated[dict, Depends(get_current_user)]):
    """跨材料检索：query 分词 AND 匹配当前用户可见任务的 OCR 文本，返回带来源命中块。"""
    owner = None if user["role"] in {"admin", "reviewer"} else user["username"]
    documents = []
    for task in tasks.list_tasks(owner=owner, limit=200):
        for f in _assistant_files(task):
            documents.append({
                "task_id": task["task_id"],
                "filename": f.get("filename", ""),
                "blocks": f.get("blocks") or [],
            })
    hits = assistant.search_blocks(documents, payload.query)
    return {"query": payload.query, "hits": hits, "hit_count": len(hits)}


def _assistant_documents(task_id: str, user: dict, scope: str = "") -> list[dict]:
    """装配检索文档，并做与其余助手端点一致的权限过滤。

    - ``scope="task"``：必须给 ``task_id``，只取该任务（叠加人工修正后的文本）；
    - ``scope="all"``：当前用户可见的全部任务（管理员/复核员可见全部）；
    - 空：有 ``task_id`` 走 task，否则 all。
    """
    scope = (scope or "").strip().lower()
    # 前端「未选择材料」状态：材料类问题必须先由用户点选，通用问答在此之前已被分流，
    # 不会走到这里。用人话提示，不把技术参数错误抛给普通使用者。
    if scope == "none":
        raise HTTPException(status_code=400, detail="请先选一份要查的材料，再问材料里的内容")
    if scope not in {"", "task", "all"}:
        raise HTTPException(status_code=400, detail="scope 只支持 task / all / none")
    if scope == "":
        scope = "task" if task_id else "all"
    if scope == "task":
        if not task_id:
            raise HTTPException(status_code=400, detail="scope=task 时必须提供 task_id")
        task = _require_task_access(task_id, user)
        correction_map = {
            (row["filename"], row["block_id"]): row["corrected_text"]
            for row in corrections.list_block_corrections(task_id)
        }
        documents = assistant_index.documents_from_task(
            task, correction_map, classify_map=_classify_map_for_task(task_id)
        )
        if not documents:
            raise HTTPException(status_code=400, detail="该任务尚未产出解析结果")
        return documents

    owner = None if user["role"] in {"admin", "reviewer"} else user["username"]
    task_list = tasks.list_tasks(owner=owner, limit=200)
    classify_maps = {task["task_id"]: _classify_map_for_task(task["task_id"]) for task in task_list}
    documents = assistant_index.documents_from_tasks(task_list, classify_maps)
    if not documents:
        raise HTTPException(status_code=400, detail="暂无可检索的 OCR 材料")
    return documents


_MATERIAL_PAGE_SUFFIX = re.compile(r"_第\d+页(?=\.|$)")
_INCOMPLETE_PCT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _readable_filename(file: dict) -> str:
    """材料包展示名：优先 source_filename，历史任务解 percent-encoding。

    老版本落盘时把 80 字符截断在半个 UTF-8 编码中间，unquote 后会残留残缺 ``%``
    和乱码字节。服务端宁可返回空（由调用方显示「未命名材料」），也不把乱码给使用者；
    ``file_names`` 保留原始值，由前端 ``displayFilename()`` 逐段还原可读前缀。
    """
    raw = str(file.get("source_filename") or file.get("filename") or "")
    if not raw:
        return ""
    if "%" in raw:
        decoded = unquote(raw)
        if "%" in decoded or _INCOMPLETE_PCT.search(decoded):
            return ""
        raw = decoded
    return _MATERIAL_PAGE_SUFFIX.sub("", raw)


@app.get("/api/assistant/materials")
def assistant_materials(user: Annotated[dict, Depends(get_current_user)]):
    """当前用户可点选的材料包列表（只读）。

    只返回 ``succeeded`` 且含可检索文本的任务，口径与 ``_assistant_documents()`` 一致：
    列表里出现的每一项都真的能问，不列「仅分类、未解析」的批次（用户已明确不显示）。
    普通用户只看自己的，管理员/复核员看全库——与 ``GET /api/tasks`` 同一 owner 规则。
    """
    owner = None if user["role"] in {"admin", "reviewer"} else user["username"]
    packs: list[dict] = []
    for task in tasks.list_tasks(owner=owner, limit=200):
        if task.get("status") != "succeeded":
            continue
        files = (task.get("result") or {}).get("files") or []
        if not files:
            continue
        if not any(str(f.get("full_text") or "").strip() or (f.get("blocks") or []) for f in files):
            continue
        names: list[str] = []
        for file in files:
            readable = _readable_filename(file)
            if readable and readable not in names:
                names.append(readable)
        packs.append({
            "task_id": task.get("task_id", ""),
            "display_name": names[0] if names else "未命名材料",
            "file_names": names[:3],
            "file_count": len(files),
            "page_count": sum(int(file.get("page_count") or 1) for file in files),
            "created_at": task.get("created_at", ""),
            "status": task.get("status", ""),
            "askable": True,
        })
    return {"materials": packs, "count": len(packs)}


@app.get("/api/assistant/status")
def assistant_status(user: Annotated[dict, Depends(get_current_user)]):
    """模型与向量索引状态（只读，不含路径/密钥）。"""
    # 服务没起来时顺带触发一次托管（幂等：已在跑就直接复用），
    # 这样用户不必重启平台——打开助手页时如果服务刚被关掉，能自愈。
    # 云端 provider 下也托管本机 Ollama：它仍是向量与失败回退的端点。
    health = llm.health()
    if not health.get("available") or not health.get(
            "fallback_ready", health.get("chat_ready", False)):
        ollama_supervisor.ensure_running(blocking=False)
        health = llm.health()
    local_only = health.get("local_only", True)
    return {
        **health,
        "ollama": ollama_supervisor.status(),
        "embedding_cache": assistant_index.cache_stats(),
        "privacy": ("默认仅连接本机模型服务，材料不出本机" if local_only
                    else f"注意：当前对话模型为 {health.get('chat_model', '')}"
                         f"（{health.get('provider_label', '云端')}），检索到的材料原文会发送到"
                         f" {health.get('base_url', '')}；需先脱敏并获审批"),
    }


@app.get("/api/assistant/history")
def assistant_history(
    user: Annotated[dict, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    task_id: str = "",
):
    """问答审计：普通用户只看自己的，管理员/复核员可看全部。"""
    owner = None if user["role"] in {"admin", "reviewer"} else user["username"]
    logs = assistant_logs.list_logs(username=owner, task_id=task_id, limit=limit)
    return {"logs": logs, "count": len(logs)}


@app.post("/api/assistant/semantic-search")
def assistant_semantic_search(
    payload: SemanticSearchPayload, user: Annotated[dict, Depends(get_current_user)]
):
    """语义 + 关键词混合检索；向量模型不可用时自动退化为纯关键词。"""
    query = payload.query.strip()[:500]
    if not query:
        raise HTTPException(status_code=400, detail="检索词不能为空")
    documents = _assistant_documents(payload.task_id, user, payload.scope)
    result = retrieval.retrieve(
        documents,
        query,
        limit=payload.limit,
        embed=assistant_index.embedding_callable(),
        cache=assistant_index.SqliteVectorCache(),
        embed_model=llm.config()["embed_model"],
    )
    return {
        "query": query,
        "hits": result["hits"],
        "hit_count": len(result["hits"]),
        "retrieval_mode": result["mode"],
        "dense_error": result["dense_error"],
        "scope": assistant_index.document_stats(documents),
    }


def _sse_event(event: dict) -> str:
    return f"event: {event.get('type', 'message')}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


def _documents_text(documents: list[dict]) -> str:
    return "".join(
        str(block.get("text") or "")
        for doc in documents
        for block in (doc.get("blocks") or [])
    )


def _task_completeness(documents: list[dict], classify_map: dict[str, dict]) -> dict:
    """按任务内文件视为一个材料包，计算审批要件完整性（只读）。

    PDF 页先按源文件聚合，避免把一份 54 页公文算成 54 份材料。
    """
    groups: dict[str, list[dict]] = {}
    for doc in documents:
        key = str(doc.get("source_filename") or doc.get("filename") or "")
        groups.setdefault(key, []).append(doc)
    results = []
    for filename, docs in groups.items():
        item = _classify_for(docs[0], classify_map)
        results.append({
            "filename": filename,
            "department": item.get("department", ""),
            "topic_name": item.get("topic_name", ""),
            "content_preview": _documents_text(docs)[:200],
        })
    return get_service().check_completeness(results)


def _classify_map_for_documents(documents: list[dict], scope: str, task_id: str) -> dict[str, dict]:
    """filename→分类结果。任务内取分类任务条目，跨任务只能用文档自带的分类快照。"""
    if scope == "task" and task_id:
        return _classify_map_for_task(task_id)
    return {
        str(doc.get("filename") or ""): (doc.get("classify") or {})
        for doc in documents
    }


def _annotate_followup(result: dict, conv: dict) -> dict:
    """把多轮改写信息附加到回答上（前端展示「已按追问改写」，审计可追溯）。"""
    out = dict(result or {})
    out["original_question"] = conv.get("original") or out.get("question") or ""
    out["resolved_question"] = conv.get("question") or out.get("question") or ""
    out["followup"] = bool(conv.get("rewritten"))
    if conv.get("rewritten"):
        out["followup_reason"] = conv.get("reason") or ""
        out["focus_filename"] = conv.get("focus_filename") or ""
    return out


@app.post("/api/assistant/ask")
def assistant_ask(
    payload: AssistantAskPayload,
    user: Annotated[dict, Depends(get_current_user)],
    _rl: Annotated[None, Depends(rate_limit("assistant"))] = None,
):
    """自然语言问答：通用通道 → 多轮追问 → 结构化路由 → RAG。

    - 通用问题（问候/平台用法/与材料无关的简单问题）在装配任何材料**之前**分流，
      走模板或受控 LLM，不带引用、标 ``answer_channel="general"``；
    - 材料问题保持原链路：追问改写、确定性路由、RAG、引用校验，一行语义未改；
    - 判不准一律走材料通道（fail-safe），宁可拒答也不让通用话冒充材料结论。
    ``stream=false`` 返回一次性 JSON；``stream=true`` 返回 SSE（retrieval/delta/done）。
    """
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    started = time.perf_counter()
    scope = (payload.scope or ("task" if payload.task_id else "all")).strip().lower()

    # 通用通道：不检索材料，因此「未选择材料」状态不会挡住问候与通用问题。
    if assistant_general.general_enabled():
        kind = assistant_intent.classify(question, payload.history)
        if kind != "material":
            general = assistant_general.answer(question, kind)
            general["resolved_question"] = question
            assistant_logs.record(
                user["username"], payload.task_id, scope, question, general,
                (time.perf_counter() - started) * 1000, resolved_question=question,
            )
            if not payload.stream:
                return general

            def general_stream():
                yield _sse_event({"type": "retrieval", "mode": "general", "count": 0, "dense_error": ""})
                yield _sse_event({"type": "delta", "text": general["answer"]})
                yield _sse_event({"type": "done", **general})

            return StreamingResponse(
                general_stream(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

    documents = _assistant_documents(payload.task_id, user, payload.scope)
    # 多轮追问：把指代/省略改写成自包含问题（下游路由与 RAG 无需感知历史）
    conv = conversation.resolve(question, payload.history, documents)
    effective_question = conv["question"]

    # 追问点名了某份材料时，在「全部材料」范围下把上下文收敛到该材料，
    # 否则「它的金额」会在全库里命中别的文件。对比题不收敛。
    route = assistant_router.detect_route(effective_question, len(documents))
    focus = str(conv.get("focus_filename") or "")
    if focus and route != "compare":
        focused = [doc for doc in documents if str(doc.get("filename") or "") == focus]
        if focused:
            documents = focused

    classify_map = _classify_map_for_documents(documents, scope, payload.task_id)

    structured = None
    # 单文件结构化路由：任务内，或追问已把范围收敛到一份材料
    can_structure = (scope == "task" and bool(payload.task_id)) or bool(focus)
    if can_structure and route.startswith("field:"):
        structured = assistant_router.answer_field(
            effective_question, route.split(":", 1)[1], documents, classify_map
        )
    elif can_structure and route == "compare":
        structured = assistant_router.compare_files(effective_question, documents, classify_map)
    elif can_structure and route == "summary":
        structured = assistant_router.summarize_files(effective_question, documents, classify_map)
    elif can_structure and route == "missing":
        structured = assistant_router.format_missing(
            effective_question, _task_completeness(documents, classify_map)
        )
    elif route == "materials":
        # 跨文档清单/筛选：确定性遍历可见材料
        structured = assistant_router.list_materials(effective_question, documents, classify_map)

    if structured:
        structured = _annotate_followup(structured, conv)
        assistant_logs.record(
            user["username"], payload.task_id, scope, question, structured,
            (time.perf_counter() - started) * 1000, resolved_question=effective_question,
        )
        if not payload.stream:
            return structured

        def structured_stream():
            yield _sse_event({"type": "retrieval", "mode": "structured",
                              "count": 0, "dense_error": ""})
            yield _sse_event({"type": "delta", "text": structured["answer"]})
            yield _sse_event({"type": "done", **structured})

        return StreamingResponse(
            structured_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    kwargs = {
        "embed": assistant_index.embedding_callable(),
        "cache": assistant_index.SqliteVectorCache(),
        "embed_model": llm.config()["embed_model"],
        "top_k": payload.top_k,
    }
    if not payload.stream:
        result = _annotate_followup(rag.ask(effective_question, documents, **kwargs), conv)
        assistant_logs.record(
            user["username"], payload.task_id, scope, question, result,
            (time.perf_counter() - started) * 1000, resolved_question=effective_question,
        )
        return result

    def event_stream():
        final = None
        try:
            for event in rag.ask_stream(effective_question, documents, **kwargs):
                if event.get("type") == "done":
                    final = _annotate_followup(event, conv)
                    yield _sse_event(final)
                    continue
                yield _sse_event(event)
        except Exception as exc:  # pragma: no cover - 流式异常兜底
            yield _sse_event({"type": "error", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if final is None:
                final = {"answer": "", "route": "rag", "retrieval_mode": "", "degraded": True}
            assistant_logs.record(
                user["username"], payload.task_id, scope, question, final,
                (time.perf_counter() - started) * 1000, resolved_question=effective_question,
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------- #
# Agent 版问答（LangGraph + tool calling，见 city_data_governance.material_agent）
# --------------------------------------------------------------------------- #
def _agent_context(documents: list[dict], classify_map: dict[str, dict],
                   task_id: str, scope: str) -> material_agent.AgentContext:
    """把服务端能力注入 Agent。

    要件完整性复用平台同一份实现（``_task_completeness``），向量检索复用 SQLite 缓存，
    保证 Agent 用到的事实与确定性主路径看到的是同一套数据。
    """
    return material_agent.AgentContext(
        documents=documents,
        classify_map=classify_map,
        task_id=task_id,
        scope=scope,
        completeness_fn=_task_completeness,
        embed=assistant_index.embedding_callable(),
        vector_cache=assistant_index.SqliteVectorCache(),
        embed_model=llm.config()["embed_model"],
    )


@app.get("/api/agent/status")
def agent_status(user: Annotated[dict, Depends(get_current_user)]):
    """Agent 就绪状态：依赖是否齐全、模型端点、工具清单与步数上限（不含密钥）。"""
    status = material_agent.status()
    return {
        **status,
        "privacy": ("工具只读本机已解析材料，默认端点为本机模型服务"
                    if status["local_only"] else "注意：端点不在本机，检索到的原文会送出本机"),
    }


@app.post("/api/agent/ask")
def agent_ask(
    payload: AgentAskPayload,
    user: Annotated[dict, Depends(get_current_user)],
    _rl: Annotated[None, Depends(rate_limit("assistant"))] = None,
):
    """Agent 版问答：由模型自己决定调用哪几个工具，多步组合后作答。

    与 ``/api/assistant/ask`` 的分工：确定性路由仍是产品主路径（字段与算术由代码算、
    引用编号在固定证据集里映射，可审计不会串）；这里面向「先检索 → 再抽字段 → 再查要件」
    的开放式探索。答案同样只允许来自工具结果，模型自造的 ``[cN]`` 会被删除，
    完整工具轨迹在 ``trace`` 里原样返回，并写入问答审计。
    """
    question = payload.question.strip()[:500]
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    ready, reason = material_agent.available()
    if not ready:
        raise HTTPException(status_code=503, detail=reason)
    started = time.perf_counter()
    documents = _assistant_documents(payload.task_id, user, payload.scope)
    scope = (payload.scope or ("task" if payload.task_id else "all")).strip().lower()
    # 追问沿用主链路的确定性改写：把「那它的缺项呢」补全成自包含问题再交给模型
    conv = conversation.resolve(question, payload.history, documents)
    result = material_agent.run_agent(
        conv["question"],
        _agent_context(
            documents,
            _classify_map_for_documents(documents, scope, payload.task_id),
            payload.task_id,
            scope,
        ),
    )
    result = _annotate_followup(result, conv)
    assistant_logs.record(
        user["username"], payload.task_id, scope, question, result,
        (time.perf_counter() - started) * 1000, resolved_question=conv["question"],
    )
    return result


class LabelDecisionPayload(BaseModel):
    sample_id: str
    department: str = ""
    category: str = ""
    action: str = "confirm"
    reason: str = ""
    source: str = "base"


class LabelBatchPayload(BaseModel):
    sample_ids: list[str] = Field(default_factory=list)
    department: str = ""
    category: str = ""
    action: str = "confirm"
    reason: str = ""
    source: str = "base"


def _require_label_reviewer(user: dict) -> None:
    """标注复核影响训练数据质量，仅管理员/复核员可操作。"""
    if user.get("role") not in {"admin", "reviewer"}:
        raise HTTPException(status_code=403, detail="仅管理员或复核员可进行标签复核")


@app.get("/api/label-review/stats")
def label_review_stats(
    user: Annotated[dict, Depends(get_current_user)],
    source: Annotated[str, Query()] = "base",
):
    _require_label_reviewer(user)
    return label_review.stats(source)


@app.get("/api/label-review/items")
def label_review_items(
    user: Annotated[dict, Depends(get_current_user)],
    source: Annotated[str, Query()] = "base",
    status: Annotated[str, Query()] = "pending",
    priority: Annotated[str, Query()] = "",
    category: Annotated[str, Query()] = "",
    q: Annotated[str, Query()] = "",
    disagreement: Annotated[bool, Query()] = False,
    sample_plan: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    _require_label_reviewer(user)
    return label_review.items(
        source=source, status=status, priority=priority, category=category,
        query=q, disagreement=disagreement, sample_plan=sample_plan,
        limit=limit, offset=offset,
    )


@app.post("/api/label-review/decision")
def label_review_decision(
    payload: LabelDecisionPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_label_reviewer(user)
    try:
        result = label_review.save_decision(
            payload.sample_id, payload.department, payload.category,
            payload.action, user["username"], payload.reason, payload.source,
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, **result, "stats": label_review.stats(payload.source)}


@app.post("/api/label-review/batch")
def label_review_batch(
    payload: LabelBatchPayload,
    user: Annotated[dict, Depends(get_current_user)],
):
    _require_label_reviewer(user)
    try:
        result = label_review.batch_decision(
            payload.sample_ids, payload.department, payload.category,
            payload.action, user["username"], payload.reason, payload.source,
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, **result, "stats": label_review.stats(payload.source)}


@app.delete("/api/label-review/decision/{sample_id}")
def label_review_undo(
    sample_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    source: Annotated[str, Query()] = "base",
):
    _require_label_reviewer(user)
    removed = label_review.delete_decision(sample_id)
    return {"ok": removed, "sample_id": sample_id, "stats": label_review.stats(source)}


@app.get("/api/label-review/export")
def label_review_export(user: Annotated[dict, Depends(get_current_user)]):
    _require_label_reviewer(user)
    path = label_review.export_gold()
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="gold_labeled_samples.xlsx",
    )


EXPORT_FORMATS = ("markdown", "json", "xlsx", "pdf")


@app.get("/api/tasks/{task_id}/export")
def export_task_artifacts(
    task_id: str,
    user: Annotated[dict, Depends(get_current_user)],
    format: Annotated[str, Query()] = "all",
):
    """导出 OCR 任务的识别结果为 Markdown / 结构化 JSON / 表格 XLSX / 可搜索 PDF。

    ``format=all``（默认）返回 ZIP（含全部四种）；指定 ``markdown/json/xlsx/pdf`` 返回单个文件。
    """
    task = _require_task_access(task_id, user)
    result = task.get("result") or {}
    files = result.get("files") or []
    if not files:
        raise HTTPException(status_code=400, detail="该任务尚未产出解析结果")

    if format not in (*EXPORT_FORMATS, "all"):
        raise HTTPException(status_code=400, detail=f"不支持的导出格式：{format}")

    params = task.get("params") or {}
    image_path_map = {Path(p).name: p for p in (params.get("paths") or []) if p}
    # PDF 逐页结果：把每页的渲染图映射到结果 filename，供 JSON 尺寸与可搜索 PDF 使用
    for file_ in files:
        rel = str(file_.get("page_image") or "")
        if rel:
            page_path = (Path(UPLOAD_ROOT) / rel).resolve()
            objstore.ensure_path(page_path, UPLOAD_ROOT)
            if page_path.exists():
                image_path_map[str(file_.get("filename", ""))] = str(page_path)
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    out_dir = Path(tempfile.mkdtemp(prefix="export_", dir=UPLOAD_ROOT))

    if format == "all":
        produced = vision_export.export_task_result(files, image_path_map, out_dir, document_id=task_id)
        zip_path = out_dir.parent / f"{task_id}_ocr_export.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in produced.values():
                zf.write(path, Path(path).name)
        return FileResponse(zip_path, media_type="application/zip", filename=f"{task_id}_识别导出.zip")

    produced = vision_export.export_task_result(files, image_path_map, out_dir, formats=[format], document_id=task_id)
    path = produced[format]
    media_type = {
        "markdown": "text/markdown",
        "json": "application/json",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pdf": "application/pdf",
    }[format]
    return FileResponse(path, media_type=media_type, filename=Path(path).name)


def _display_upload_name(raw: str) -> str:
    """还原浏览器上传时被 percent-encode 的文件名。

    从网页下载的文件常带着 ``%28C063%29...pdf`` 这类名字。旧实现直接把它交给
    ``sanitize_path_part``，80 字符截断会切在半个 UTF-8 编码中间（``%E5%86%``），
    于是落盘名、任务结果里的 source_filename、界面上 49 页的标题全变成乱码。
    必须在清洗/截断**之前**解码；解码失败保留原值，不猜测。
    """
    name = raw
    for _ in range(2):  # 兼容 %2520 这类双重编码，最多两轮
        decoded = unquote(name)
        if decoded == name:
            break
        name = decoded
    return name


async def save_uploads(
    files: list[UploadFile],
    *,
    allowed: set[str] | None = None,
    kind_map: dict[str, set[str]] | None = None,
    display_names: dict[str, str] | None = None,
) -> list[Path]:
    """落盘上传文件，并做扩展名白名单 / 内容一致性 / 图像尺寸校验（P6）。

    校验必须在**写完之后**才能做——magic bytes 要读文件头，而文件此刻已落在随机
    临时目录里（不是用户指定的路径），即便校验失败也不会污染业务目录。失败时把
    临时目录整体删掉，避免残留半截文件。

    ``allowed`` / ``kind_map`` 默认沿用解析链路的白名单；按格式归档打包链路会传入
    ``upload_guard.PACKAGING_*`` 这套更宽的集合。校验强度不降低（magic bytes 一致性
    与图像像素上限仍然执行），只是放宽「哪些格式允许进来」。
    ``display_names`` 由调用方传入空字典，函数回填「落盘路径 → 可展示原名」，
    供 OCR 任务结果里的 source_filename 使用；返回值不变，其他调用方无感。
    """
    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个文件")
    if len(files) > MAX_UPLOAD_COUNT:
        raise HTTPException(status_code=400, detail=f"单次最多上传 {MAX_UPLOAD_COUNT} 个文件")
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    upload_dir = Path(tempfile.mkdtemp(prefix="uploads_", dir=UPLOAD_ROOT))

    paths: list[Path] = []
    try:
        for upload in files:
            raw_name = upload.filename or "未命名文件"
            display_name = _display_upload_name(raw_name)
            filename = sanitize_path_part(display_name, keep_ext=True)
            # 先按扩展名快速筛一遍：明显不支持的没必要落盘
            ext_check = upload_guard.check_extension(filename, allowed)
            if not ext_check.ok:
                raise HTTPException(status_code=400, detail=ext_check.reason)
            # 同一批里出现同名文件时不要互相覆盖；落盘名与展示名分开保存。
            target_path = unique_target_path(upload_dir / filename)
            written = 0
            with target_path.open("wb") as f:
                while chunk := await upload.read(1024 * 1024):
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=400,
                            detail=f"文件「{filename}」超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上传限制",
                        )
                    f.write(chunk)
            # 内容校验：扩展名与真实内容是否一致 + 图像像素上限
            check = upload_guard.validate_upload(target_path, target_path.name, allowed, kind_map)
            if not check.ok:
                raise HTTPException(status_code=400, detail=check.reason)
            paths.append(target_path)
            if display_names is not None:
                display_names[str(target_path)] = display_name
    except HTTPException:
        # 校验失败不留下垃圾文件
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    # 多实例部署：上传原件同步写入对象存储（MinIO/S3），worker/其它 API 实例按需拉取。
    # 未配置对象存储（单机模式）时 enabled()=False，这里是空操作。
    if objstore.enabled():
        try:
            for path in paths:
                objstore.fput(path, UPLOAD_ROOT)
        except Exception as exc:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise HTTPException(
                status_code=503, detail="对象存储暂不可用，上传失败，请稍后重试"
            ) from exc
    return paths


def strip_internal_paths(results: list[dict]) -> list[dict]:
    public_results = []
    for item in results:
        public = dict(item)
        public.pop("source_path", None)
        public_results.append(public)
    return public_results


# ---------- 前端静态托管（单服务化） ----------

if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
else:

    @app.get("/", include_in_schema=False)
    def index_hint():
        return HTMLResponse(
            "<html lang='zh-CN'><meta charset='utf-8'><body style='font-family:sans-serif;padding:48px'>"
            f"<h2>{SOFTWARE_FULL_NAME}</h2>"
            "<p>后端服务已启动，但前端尚未构建。请在项目根目录运行：</p>"
            "<pre>bash scripts/build_frontend.sh</pre>"
            "<p>构建完成后刷新本页面即可进入工作台。</p>"
            "</body></html>"
        )
