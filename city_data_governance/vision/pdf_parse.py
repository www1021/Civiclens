"""PDF 主流程解析（P2 · 接入产品闭环）。

与 ``pdf_render.py`` 的分工：

- ``pdf_render``：低分辨率缩略图，供 `pdf_render` 后台任务使用（前端逐页预览已移除）；
- 本模块：按 ``scale``（默认 2.0）渲染每页为解析用图，判断页面类型：
  - 文本层可用（字符数 ≥ ``TEXT_THRESHOLD``）→ 直接提取文本，不跑 OCR；
  - 文本层不足（扫描页/混合型 PDF）→ 交给主环境的 RapidOCR。

输出为「每页一个文件条目」的形状，直接复用于现有 ``ocr_parse`` 结果结构：
每页带 ``page_number``、``source_filename``、``page_image``（相对上传根目录的路径），
使前端预览、图文复核、导出和助手页码引用都能按页工作。

文本型页按「文本行」切 block：用 pypdfium2 的字符框（charbox）把每行首尾字符的
包围盒换算成页面像素坐标，因此图文复核高亮、引用回跳和检索切块都能落到行级，
而不是整页一个块。
"""
from __future__ import annotations

import re
from pathlib import Path

from .ocr import compute_ocr_quality

TEXT_THRESHOLD = 30
DEFAULT_RENDER_SCALE = 2.0
# 超大页面（A0/工程图）限制渲染长边，避免生成几十 MP 的图片拖垮 OCR 与磁盘
MAX_RENDER_SIDE = 4000


def pdf_page_count(pdf_path: str) -> int:
    """返回 PDF 页数（损坏/加密文件抛异常，由调用方降级）。"""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        return len(pdf)
    finally:
        pdf.close()


def _relative_to_upload(path: Path, upload_root: str | Path | None) -> str:
    """把页面图路径转成相对上传根目录的 POSIX 路径；不在根目录下则返回空串。"""
    if not upload_root:
        return ""
    try:
        return path.resolve().relative_to(Path(upload_root).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


_PAGE_NUMBER_RE = re.compile(r"^[—\-–\s]*\d{1,4}[—\-–\s]*$|^第\s*\d{1,4}\s*页$")


def _text_lines(
    textpage,
    text: str,
    width: int,
    height: int,
    page_width: float,
    page_height: float,
) -> list[dict]:
    """把文本层按行切成 ``{text, bbox}``，bbox 为页面像素坐标（左上原点）。

    PDF 字符框是左下原点、以 point 为单位；这里按实际渲染尺寸换算，
    保证与 ``page_image`` 同坐标系（图文复核高亮不会错位）。
    """
    # 必须用 textpage 的原始字符串切分：字符框按字符索引取值，先做换行归一化
    # 会让后面的行索引整体偏移，导致 bbox 落到别的行上。
    if not str(text or "").strip():
        return []
    sx = width / page_width if page_width else 1.0
    sy = height / page_height if page_height else 1.0
    raw_lines: list[dict] = []
    pos = 0
    for raw in str(text).split("\n"):
        start = pos
        pos += len(raw) + 1
        raw = raw.rstrip("\r")
        body = raw.strip()
        if not body:
            continue
        lead = len(raw) - len(raw.lstrip())
        first = start + lead
        last = first + len(body) - 1
        # 取整行所有非空白字符的并集：只取首尾字符时，若行首/行尾是破折号等
        # 扁平字形，bbox 高度会塌成 1~2px（实测页码行），高亮和引用都看不见。
        boxes = []
        for index in range(first, last + 1):
            if raw[index - start].isspace():
                continue
            try:
                boxes.append(textpage.get_charbox(index))
            except Exception:  # 个别 PDF 字符索引越界：跳过该字符
                continue
        if not boxes:  # 整行取不到字符框：跳过该行而不是整页失败
            continue
        left = min(box[0] for box in boxes) * sx
        right = max(box[2] for box in boxes) * sx
        bottom = min(box[1] for box in boxes) * sy
        top = max(box[3] for box in boxes) * sy
        x0 = max(0.0, min(float(width), left))
        x1 = max(0.0, min(float(width), right))
        y0 = max(0.0, min(float(height), height - top))
        y1 = max(0.0, min(float(height), height - bottom))
        if x1 <= x0 or y1 <= y0:
            continue
        raw_lines.append({"text": body, "bbox": [x0, y0, x1, y1]})
    # 单栏公文的自然读法是从上到下；同一视觉行（顶边相差 <6px）按横向排。
    raw_lines.sort(key=lambda item: (round(item["bbox"][1] / 6), item["bbox"][0]))
    return [
        {"text": item["text"], "bbox": [round(v, 1) for v in item["bbox"]]}
        for item in raw_lines
    ]


def prepare_pdf_pages(
    pdf_path: str,
    out_dir: str,
    upload_root: str | Path | None = None,
    scale: float = DEFAULT_RENDER_SCALE,
) -> list[dict]:
    """渲染每一页并提取文本层，返回页面元数据列表（不做 OCR）。

    每项：``{page_number, page_count, width, height, image_path, page_image,
    text, is_text_page}``。``image_path`` 供 OCR/表格使用；``page_image`` 是相对
    上传根目录的路径，可安全地放进任务结果供鉴权接口读取。
    """
    import pypdfium2 as pdfium

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages: list[dict] = []
    try:
        total = len(pdf)
        for i, page in enumerate(pdf, start=1):
            w_pt, h_pt = page.get_size()
            effective_scale = min(scale, MAX_RENDER_SIDE / max(w_pt, h_pt, 1.0))
            bitmap = page.render(scale=effective_scale)
            try:
                pil = bitmap.to_pil()
                target = out / f"page_{i:04d}.png"
                pil.save(str(target))
                width, height = pil.size
            finally:
                bitmap.close()
            textpage = page.get_textpage()
            raw_text = textpage.get_text_range() or ""
            text = raw_text.strip()
            is_text_page = len(text) >= TEXT_THRESHOLD
            pages.append({
                "page_number": i,
                "page_count": total,
                "width": width,
                "height": height,
                "image_path": str(target),
                "page_image": _relative_to_upload(target, upload_root),
                "text": text,
                "lines": _text_lines(textpage, raw_text, width, height, *page.get_size())
                if is_text_page else [],
                "is_text_page": is_text_page,
            })
    finally:
        pdf.close()
    return pages


def page_filename(source_filename: str, page_number: int) -> str:
    """每页结果的唯一键/展示名，如 ``通知_第3页.png``。"""
    stem = Path(source_filename).stem or "document"
    return f"{stem}_第{page_number}页.png"


def text_page_entry(meta: dict, source_filename: str) -> dict:
    """文本型页：按行切块（source=text_extraction），不跑 OCR。"""
    from .layout import layout_summary

    page = int(meta["page_number"])
    lines = [line for line in (meta.get("lines") or []) if str(line.get("text") or "").strip()]
    if not lines:  # 字符框提取失败时退回整页一块，至少不丢文本
        lines = [{
            "text": meta.get("text", ""),
            "bbox": [0.0, 0.0, float(meta["width"]), float(meta["height"])],
        }]
    blocks = [
        {
            "block_id": f"p{page}_l{index}",
            "type": "footer" if _PAGE_NUMBER_RE.match(str(line["text"]).strip()) else "paragraph",
            "text": line["text"],
            "bbox": [float(v) for v in line["bbox"]],
            "confidence": 1.0,
            "low_confidence": False,
            "reading_order": index,
            "source": "text_extraction",
            "page_number": page,
        }
        for index, line in enumerate(lines, start=1)
    ]
    summary = layout_summary(blocks, [])
    summary.update({"available": False, "model_name": "", "error": "text_layer_page"})
    return {
        "filename": page_filename(source_filename, page),
        "source_filename": source_filename,
        "page_number": page,
        "page_count": int(meta.get("page_count", page)),
        "page_image": meta.get("page_image", ""),
        "page_width": meta["width"],
        "page_height": meta["height"],
        "source_type": "text",
        "ocr_available": True,
        "block_count": len(blocks),
        "full_text": "\n".join(block["text"] for block in blocks),
        "blocks": blocks,
        "layout": summary,
        "tables": [],
        "table_error": "",
        **compute_ocr_quality(blocks),
        "error": "",
    }
