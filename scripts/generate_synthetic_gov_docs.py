#!/usr/bin/env python3
"""Generate fictional Chinese document scan images/PDFs with full-fidelity ground truth.

Uses Pillow only. It creates synthetic content and does not use real agency forms,
people, seals, signatures, or source documents.

Since every glyph position is known at draw time, this script also emits a
schema-aligned ``ground_truth.json`` (page blocks with bbox, business fields and
table cells). That turns the smoke samples into a usable, self-describing
benchmark for the evaluation harness (``scripts/evaluate_vision_baseline.py``).

Ground-truth caveats:
- Perspective pages are rotated AFTER drawing, so recorded bboxes live in the
  unrotated coordinate space and are flagged ``geometry_reliable: false``.
- Text is exact; treat it as reference ground truth for CER / field / table
  metrics, not as a substitute for a licensed real-document benchmark.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

UNITS = ["星河区城市服务中心", "青禾市公共事务局", "云桥区项目管理办公室", "白鹭市综合服务中心"]
PROJECTS = ["云桥社区便民服务提升项目", "星河路公共照明更新工程", "青禾市档案数字化整理项目", "白鹭区公共空间无障碍改造"]
ITEMS = ["方案编制", "现场勘查", "设备材料", "质量验收", "资料归档"]
PAGE = (1275, 1800)
GENERATOR_VERSION = "2.0.0"
SCHEMA_VERSION = "0.1.0"
CAPTURE_SCENES = ["clean_scan", "perspective", "low_light", "soft_blur"]


def resolve_font(explicit: str | None) -> str | None:
    candidates = [explicit] if explicit else []
    candidates += [
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    return next((p for p in candidates if p and Path(p).is_file()), None)


def get_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size=size, index=0)
    except Exception as exc:
        raise RuntimeError(f"无法使用字体 {path}: {exc}") from exc


def wrap_chars(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = char
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def draw_paragraph(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font: ImageFont.FreeTypeFont,
                   max_width: int, fill: str = "#202832", line_gap: int = 12) -> int:
    x, y = xy
    for line in wrap_chars(draw, text, font, max_width):
        draw.text((x, y), line, font=font, fill=fill)
        y += font.size + line_gap
    return y


class BlockRecorder:
    """Collects page blocks in reading order for ground-truth emission."""

    def __init__(self) -> None:
        self.blocks: list[dict] = []
        self._order = 0

    def add(self, btype: str, text: str, bbox: tuple[float, float, float, float],
            table: dict | None = None, parent_id: str | None = None) -> str:
        self._order += 1
        block_id = f"b{self._order:03d}"
        block = {
            "block_id": block_id,
            "type": btype,
            "text": text,
            "bbox": [round(float(v), 1) for v in bbox],
            "confidence": 1.0,
            "reading_order": self._order,
            "source": "human",
        }
        if table is not None:
            block["table"] = table
        if parent_id is not None:
            block["parent_id"] = parent_id
        self.blocks.append(block)
        return block_id


def build_page(seed: int, font_path: str, capture: str) -> tuple[Image.Image, dict]:
    rng = random.Random(seed)
    image = Image.new("RGB", PAGE, "#FAFAF7")
    draw = ImageDraw.Draw(image)
    title_font = get_font(font_path, 48)
    body_font = get_font(font_path, 29)
    small_font = get_font(font_path, 23)
    bold_font = get_font(font_path, 30)
    left, right = 105, PAGE[0] - 105
    rec = BlockRecorder()

    draw.rectangle((55, 55, PAGE[0] - 55, PAGE[1] - 55), outline="#263746", width=3)
    title = "虚构政务材料测试样本"
    draw.text((left, 105), title, font=title_font, fill="#182A3A")
    rec.add("title", title, draw.textbbox((left, 105), title, font=title_font))
    draw.line((left, 180, right, 180), fill="#48647D", width=3)

    usage = "用途说明：本文件为程序生成的合成样本，仅用于内部解析流程测试，不对应真实机构、项目或个人。"
    y0 = 205
    y_end = draw_paragraph(draw, (left, y0), usage, small_font, right - left, "#536170", 8)
    rec.add("paragraph", usage, (left, y0, right, y_end - 8))

    unit, project = rng.choice(UNITS), rng.choice(PROJECTS)
    month, day = rng.randint(1, 12), rng.randint(1, 28)
    amount = rng.randint(8, 860) * 1000 + rng.choice([0, 500])
    fields = [
        ("申请单位", unit),
        ("项目名称", project),
        ("申报日期", f"2026年{month}月{day}日"),
        ("申请金额", f"人民币{amount:,}元"),
    ]
    y = 340
    for label, value in fields:
        draw.text((left, y), f"{label}：", font=bold_font, fill="#263746")
        draw.text((left + 190, y), value, font=body_font, fill="#202832")
        value_bbox = draw.textbbox((left + 190, y), value, font=body_font)
        rec.add("paragraph", f"{label}：{value}", (left, y, value_bbox[2], value_bbox[3]))
        y += 88

    y += 30
    desc = "项目说明：拟开展公共服务设施维护与资料整理工作。实施单位应按内部流程提交阶段记录、验收说明及归档清单。"
    d0 = y
    d_end = draw_paragraph(draw, (left, y), desc, body_font, right - left, line_gap=14)
    rec.add("paragraph", desc, (left, d0, right, d_end - 14))
    y = d_end + 48

    rows = [["序号", "事项", "数量", "金额（元）"]]
    for i, item in enumerate(rng.sample(ITEMS, 4), start=1):
        rows.append([str(i), item, str(rng.randint(1, 8)), f"{rng.randint(2, 90) * 1000:,}"])
    widths = [125, 480, 180, 280]
    row_h = 78
    x_positions = [left]
    for width in widths:
        x_positions.append(x_positions[-1] + width)
    table_top = y
    table_bottom = y + row_h * len(rows)
    table_id = rec.add("table", "", (left, table_top, left + sum(widths), table_bottom))
    for row_idx, row in enumerate(rows):
        top = y + row_idx * row_h
        bottom = top + row_h
        bg = "#E7EDF5" if row_idx == 0 else "#FFFFFF"
        draw.rectangle((left, top, left + sum(widths), bottom), fill=bg, outline="#738292", width=2)
        for col, text in enumerate(row):
            if col:
                draw.line((x_positions[col], top, x_positions[col], bottom), fill="#738292", width=2)
            font = bold_font if row_idx == 0 else body_font
            box = draw.textbbox((0, 0), text, font=font)
            text_w = box[2] - box[0]
            text_x = x_positions[col] + (widths[col] - text_w) // 2
            draw.text((text_x, top + 19), text, font=font, fill="#263746")
            rec.add("table_cell", text, (x_positions[col], top, x_positions[col + 1], bottom),
                    table={"row_index": row_idx, "column_index": col, "row_span": 1, "column_span": 1},
                    parent_id=table_id)
    y += row_h * len(rows) + 60

    annex = "附件：项目实施说明（合成占位内容）"
    draw.text((left, y), annex, font=body_font, fill="#202832")
    rec.add("paragraph", annex, draw.textbbox((left, y), annex, font=body_font))

    handler = "经办人：虚构经办人　　联系电话：000-0000-0000"
    draw.text((left, y + 80), handler, font=small_font, fill="#536170")
    rec.add("paragraph", handler, draw.textbbox((left, y + 80), handler, font=small_font))

    footer = f"合成样本编号：SYN-{seed}　|　场景：{capture}"
    draw.text((left, PAGE[1] - 105), footer, font=small_font, fill="#697784")
    rec.add("footer", footer, draw.textbbox((left, PAGE[1] - 105), footer, font=small_font))

    geometry_reliable = True
    if capture == "perspective":
        # Mild deterministic crop/rotation simulates a handheld capture, not a real photo.
        image = image.rotate(rng.choice([-2.0, 1.6, 2.4]), resample=Image.Resampling.BICUBIC, expand=False, fillcolor="#D9DDE0")
        geometry_reliable = False
    elif capture == "low_light":
        image = image.point(lambda value: int(value * 0.72))
    elif capture == "soft_blur":
        from PIL import ImageFilter
        image = image.filter(ImageFilter.GaussianBlur(radius=0.7))

    ground_truth = {
        "sample_id": f"syn-{seed % 1000:03d}",
        "capture_condition": capture,
        "geometry_reliable": geometry_reliable,
        "width": PAGE[0],
        "height": PAGE[1],
        "coordinate_space": "original_pixel",
        "expected_markers": [
            "虚构政务材料测试样本", "用途说明", "申请单位", "项目名称", "申报日期",
            "申请金额", "项目说明", "序号", "事项", "数量", "金额（元）", "附件", "经办人",
        ],
        "fields": ["department", "project_name", "date", "amount", "table"],
        "business_fields": {
            "department": unit,
            "project_name": project,
            "date": f"2026年{month}月{day}日",
            "amount": f"人民币{amount:,}元",
            "amount_value": amount,
        },
        "blocks": rec.blocks,
        "table": {
            "rows": len(rows),
            "columns": len(rows[0]),
            "header": rows[0],
            "cells": [
                {"row_index": r, "column_index": c, "text": cell}
                for r, row in enumerate(rows)
                for c, cell in enumerate(row)
            ],
        },
    }
    return image, ground_truth


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/vision_baseline/synthetic"))
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--font", help="可选 TTF/TTC 字体路径；请先确认字体许可")
    parser.add_argument("--ground-truth", type=Path, default=None,
                        help="真值清单输出路径；默认 <output>/ground_truth.json")
    args = parser.parse_args()
    if not 1 <= args.count <= 100:
        parser.error("--count 范围为 1 到 100")
    font = resolve_font(args.font)
    if font is None:
        raise SystemExit("找不到可用中文字体；请用 --font 指定已获授权字体。")
    args.output.mkdir(parents=True, exist_ok=True)
    gt_path = args.ground_truth or (args.output / "ground_truth.json")

    pages: list[Image.Image] = []
    gt_pages: list[dict] = []
    for i in range(args.count):
        capture = CAPTURE_SCENES[i % 4]
        seed = 20261012 + i
        page, page_gt = build_page(seed, font, capture)
        image_name = f"synthetic_gov_form_{i + 1:03d}.png"
        page.save(args.output / image_name, format="PNG", optimize=True)
        pages.append(page.convert("RGB"))
        page_gt["image_file"] = image_name
        gt_pages.append(page_gt)
        print(image_name)

    pdf_path = args.output / "synthetic_gov_forms.pdf"
    pages[0].save(pdf_path, "PDF", save_all=True, append_images=pages[1:], resolution=150.0)
    print(f"{pdf_path.name} ({len(pages)} pages); font={Path(font).name}")

    manifest = {
        "dataset_id": "synthetic-gov-forms-v1",
        "schema_version": SCHEMA_VERSION,
        "notice": "Fictional generated content; exact text is reference ground truth for CER/field/table metrics. "
                  "Perspective pages have geometry_reliable=false (bboxes are pre-rotation). Not a real-data benchmark.",
        "generator": {"name": "generate_synthetic_gov_docs.py", "version": GENERATOR_VERSION},
        "pages": gt_pages,
    }
    gt_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{gt_path.name} ({len(gt_pages)} pages, full-fidelity ground truth)")


if __name__ == "__main__":
    main()
