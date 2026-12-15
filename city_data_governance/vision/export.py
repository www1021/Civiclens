"""OCR 任务结果导出（P3 第 5 条）：Markdown / 结构化 JSON / 表格 XLSX / 可搜索 PDF。

职责边界：
- 只做「结构重建 / 文本层叠加」，不做像素级复刻（DOCX 同理，见 todo）。
- ``write_searchable_pdf`` 依赖 reportlab（可选）：原图铺底 + 隐形文本层（text render mode 3），
  视觉上仍是原图，但文字可选中 / 搜索 / 复制。中文用 reportlab 内置 CID 字体
  ``STSong-Light``，无需外部字体文件。
- 其余函数为纯函数，便于无引擎 / 无图片环境下测试。

``files`` 约定为 ``ocr_parse`` 任务 ``result.files`` 的列表，元素含 ``filename`` /
``blocks``（每个 block 含 ``block_id/type/text/bbox/confidence/low_confidence/
reading_order/source``）与可选 ``full_text``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

SCHEMA_VERSION = "0.1.0"
PARSER_NAME = "RapidOCR"
PARSER_VERSION = "3.10.0"


def _iter_blocks(files: list[dict]) -> list[tuple[str, list[dict]]]:
    """展开 ``files`` 为 ``[(filename, blocks), ...]``，blocks 缺失时用空列表。"""
    return [(str(f.get("filename", "")), list(f.get("blocks") or [])) for f in files]


def markdown_from_files(files: list[dict]) -> str:
    """把 OCR blocks 渲染为 Markdown 文本（按文件分节）。"""
    lines = ["# 文档识别结果", ""]
    for f in files:
        filename = str(f.get("filename", ""))
        blocks = list(f.get("blocks") or [])
        lines.append(f"## {filename}")
        lines.append("")
        if blocks:
            for block in blocks:
                text = str(block.get("text") or "").replace("\n", " ").strip()
                conf = block.get("confidence")
                conf_txt = f"{float(conf):.2f}" if conf not in (None, "") else "—"
                flag = " **[低置信]**" if block.get("low_confidence") else ""
                lines.append(f"- 置信度 `{conf_txt}`：{text}{flag}")
        elif f.get("full_text"):
            lines.append(str(f["full_text"]))
        else:
            lines.append("（无识别内容）")
        lines.append("")
    return "\n".join(lines)


def schema_from_files(
    files: list[dict],
    image_dims: dict[str, tuple[int, int]],
    document_id: str = "",
) -> dict[str, Any]:
    """把 OCR 结果映射为 ``document-parse-result`` schema 结构（coordinate_space=original_pixel）。

    ``image_dims`` 为 ``{filename: (width, height)}``，用于页面尺寸；缺省回退 (0, 0)。
    """
    pages = []
    for idx, (filename, blocks) in enumerate(_iter_blocks(files), start=1):
        width, height = image_dims.get(filename, (0, 0))
        schema_blocks = []
        for block in blocks:
            schema_blocks.append({
                "block_id": str(block.get("block_id", "")),
                "type": str(block.get("type", "paragraph")),
                "text": str(block.get("text", "")),
                "bbox": [float(v) for v in (block.get("bbox") or [0, 0, 0, 0])][:4],
                "confidence": block.get("confidence"),
                "reading_order": int(block.get("reading_order", 0) or 0),
                "source": str(block.get("source", "ocr")),
            })
        pages.append({
            "page_number": idx,
            "width": int(width),
            "height": int(height),
            "coordinate_space": "original_pixel",
            "blocks": schema_blocks,
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "document_id": document_id,
        "parser": {"name": PARSER_NAME, "version": PARSER_VERSION},
        "pages": pages,
    }


def write_blocks_xlsx(files: list[dict], out_path: str | Path) -> str:
    """把 blocks 展开为每块一行的 XLSX，返回写出路径。"""
    rows = []
    for filename, blocks in _iter_blocks(files):
        for block in blocks:
            bbox = block.get("bbox") or [0, 0, 0, 0]
            rows.append({
                "文件名": filename,
                "block_id": block.get("block_id", ""),
                "类型": block.get("type", ""),
                "文本": str(block.get("text", "")),
                "置信度": block.get("confidence", ""),
                "低置信": "是" if block.get("low_confidence") else "否",
                "x1": bbox[0] if len(bbox) > 0 else "",
                "y1": bbox[1] if len(bbox) > 1 else "",
                "x2": bbox[2] if len(bbox) > 2 else "",
                "y2": bbox[3] if len(bbox) > 3 else "",
                "阅读顺序": block.get("reading_order", ""),
                "来源": block.get("source", ""),
            })
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_excel(out, index=False)
    return str(out)


def write_searchable_pdf(
    image_paths: list[str],
    files: list[dict],
    out_path: str | Path,
) -> str:
    """生成「原图 + 隐形文本层」的多页可搜索 PDF（每文件一页）。

    ``image_paths`` 与 ``files`` 按索引一一对应（顺序须一致）。reportlab 不可用时抛
    ``RuntimeError``，由调用方降级提示。
    """
    try:
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    except ImportError as exc:  # pragma: no cover - 取决于部署环境
        raise RuntimeError("可搜索 PDF 需要 reportlab，请先安装") from exc

    font_name = "STSong-Light"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))

    # 先取每页尺寸，统一 pagesize（reportlab 单 Canvas 用同一 page size，故取最大页）
    from PIL import Image

    sizes: list[tuple[int, int]] = []
    for path in image_paths:
        try:
            with Image.open(path) as img:
                sizes.append((img.width, img.height))
        except Exception:  # 图片损坏则用占位尺寸
            sizes.append((0, 0))
    max_w = max((w for w, _ in sizes), default=0) or 1
    max_h = max((h for _, h in sizes), default=0) or 1

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(out), pagesize=(max_w, max_h))
    c.setTitle("OCR 识别结果（可搜索）")

    for path, (filename, blocks), (w, h) in zip(image_paths, _iter_blocks(files), sizes):
        if w > 0 and h > 0:
            c.drawImage(str(path), 0, max_h - h, width=w, height=h)
        text_obj = c.beginText()
        text_obj.setTextRenderMode(3)  # 隐形文本：可选中/搜索，但不覆盖原图
        for block in blocks:
            text = str(block.get("text") or "").replace("\n", " ").strip()
            if not text:
                continue
            bbox = block.get("bbox") or [0, 0, 0, 0]
            x1, y1, y2 = bbox[0], bbox[1], bbox[3]
            font_size = max(6, min(24, int((y2 - y1) or 12)))
            text_obj.setFont(font_name, font_size)
            # PDF 原点在左下、y 轴向上，而 bbox 为图像坐标（y 从上往下）→ 翻转
            text_obj.setTextOrigin(float(x1), float(max_h - (h - y1) if h else (max_h - y1)))
            text_obj.textLine(text)
        c.drawText(text_obj)
        c.showPage()
    c.save()
    return str(out)


def export_task_result(
    files: list[dict],
    image_path_map: dict[str, str],
    out_dir: str | Path,
    formats: list[str] | None = None,
    document_id: str = "",
) -> dict[str, str]:
    """批量导出 OCR 任务结果到 ``out_dir``，返回 ``{format: path}``。

    ``image_path_map`` 为 ``{filename: 原图路径}``，用于 JSON 页面尺寸与可搜索 PDF。
    ``formats`` 默认全部：markdown / json / xlsx / pdf。
    """
    formats = list(formats or ["markdown", "json", "xlsx", "pdf"])
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    image_dims: dict[str, tuple[int, int]] = {}
    ordered_paths: list[str] = []
    for filename, _blocks in _iter_blocks(files):
        path = image_path_map.get(filename)
        ordered_paths.append(path or "")
        if path:
            try:
                from PIL import Image

                with Image.open(path) as img:
                    image_dims[filename] = (img.width, img.height)
            except Exception:
                image_dims[filename] = (0, 0)

    produced: dict[str, str] = {}
    if "markdown" in formats:
        p = out_dir / "识别结果.md"
        p.write_text(markdown_from_files(files), encoding="utf-8")
        produced["markdown"] = str(p)
    if "json" in formats:
        p = out_dir / "识别结果.schema.json"
        p.write_text(
            json.dumps(schema_from_files(files, image_dims, document_id), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        produced["json"] = str(p)
    if "xlsx" in formats:
        produced["xlsx"] = write_blocks_xlsx(files, out_dir / "识别文本块.xlsx")
    if "pdf" in formats:
        produced["pdf"] = write_searchable_pdf(ordered_paths, files, out_dir / "可搜索文档.pdf")
    return produced
