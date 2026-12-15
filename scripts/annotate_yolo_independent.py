#!/usr/bin/env python3
"""独立生成 YOLO 版面真值（不调用 PP-DocLayout 教师模型）。

流程：RapidOCR 行框 → 表格检测（长直线形态学）→ 印章检测（紧凑红色色块）
→ 按行高与几何关系归并成 5 类区域（body_text/title/header/table/seal）。

这样得到的框与教师模型无关，可用于检验「学生复现教师」之外的真实版面能力。
坐标与页面原始像素一致，输出 schema 与 `data/yolo_layout/teacher_regions.json` 兼容，
方便复用既有数据集构建与训练脚本。

用法:
    .venv/bin/python scripts/annotate_yolo_independent.py
    .venv/bin/python scripts/annotate_yolo_independent.py --only gwygb_2026_26
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from city_data_governance.vision.ocr import is_page_number, ocr_image  # noqa: E402

OUT_DIR = ROOT / "data" / "yolo_layout_v2"
CLASSES = ["body_text", "title", "header", "table", "seal"]


def _bbox_overlap(a: list[float], b: list[float]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    return inter / max(1.0, min((a[2] - a[0]) * (a[3] - a[1]),
                                (b[2] - b[0]) * (b[3] - b[1])))


def _inside(box: list[float], outer: list[float], ratio: float = 0.6) -> bool:
    return _bbox_overlap(box, outer) >= ratio


def _x_overlap(a: list[float], b: list[float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) / max(1.0, min(a[2] - a[0], b[2] - b[0]))


def detect_tables(arr: np.ndarray, inner_min: int = 1) -> list[list[float]]:
    """由长横线/竖线定位表格；返回页面像素坐标框。"""
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                   cv2.THRESH_BINARY_INV, 15, 10)
    height, width = binary.shape
    horizontal = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, width // 18), 1)))
    vertical = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, height // 30))))
    mask = cv2.dilate(cv2.add(horizontal, vertical),
                      cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[list[float]] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < width * 0.18 or h < height * 0.05:
            continue
        if w * h > width * height * 0.80:
            continue  # 页面边框/透视图边缘，不是表格
        row_profile = (horizontal[y:y + h, x:x + w] > 0).mean(axis=1)
        col_profile = (vertical[y:y + h, x:x + w] > 0).mean(axis=0)
        rows = int((row_profile > 0.3).sum())
        cols = int((col_profile > 0.3).sum())
        # 至少一条内部竖线；只有外框的「专栏」框不是表格
        inner = col_profile[int(w * 0.08):int(w * 0.92)]
        inner_cols = int((inner > 0.3).sum())
        if rows >= 3 and cols >= 2 and inner_cols >= inner_min:
            boxes.append([float(x), float(y), float(x + w), float(y + h)])
    # 合并高度重叠的候选框
    merged: list[list[float]] = []
    for box in sorted(boxes, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
        if any(_bbox_overlap(box, other) > 0.5 for other in merged):
            continue
        merged.append(box)
    return merged


def detect_seals(arr: np.ndarray, sat_min: int = 60,
                 kernel_ratio: float = 0.012) -> list[list[float]]:
    """红色印章：HSV 红色 → 闭运算连笔画 → 凸包面积/近方形/墨色筛选。

    用凸包面积而非红色像素面积，空心圆章与矩形框章都能闭合；再用红色像素占比、
    亮度、笔画最大厚度排除封面上大号红色标题（笔画粗、红色占比高）。
    """
    height, width = arr.shape[:2]
    page_area = float(height * width)
    hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
    hue, saturation, value = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    mask = (((hue <= 12) | (hue >= 168)) &
            (saturation >= sat_min) & (value >= 50)).astype(np.uint8) * 255
    kernel_size = max(9, int(round(min(width, height) * kernel_ratio)) | 1)
    closed = cv2.morphologyEx(
        mask, cv2.MORPH_CLOSE,
        np.ones((kernel_size, kernel_size), np.uint8))
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates: list[list[float]] = []
    for contour in contours:
        hull = cv2.convexHull(contour)
        hull_area = cv2.contourArea(hull)
        if not (0.0008 <= hull_area / page_area <= 0.035):
            continue
        _, (rect_w, rect_h), _ = cv2.minAreaRect(contour)
        if rect_w < 5 or rect_h < 5:
            continue
        if max(rect_w, rect_h) / max(1.0, min(rect_w, rect_h)) > 2.6:
            continue
        if hull_area / max(1.0, rect_w * rect_h) < 0.55:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if w < width * 0.035 or h < height * 0.025:
            continue
        region = mask[y:y + h, x:x + w] > 0
        if not region.any():
            continue
        red_ratio = float(region.mean())
        if not (0.04 <= red_ratio <= 0.40):
            continue
        if float(value[y:y + h, x:x + w][region].mean()) < 120:
            continue
        # 封面大号红字：笔画最大厚度约 50px；印章最粗笔画约 16px（2 倍渲染）
        thickness = cv2.distanceTransform(region.astype(np.uint8), cv2.DIST_L2, 5)
        if float(thickness.max()) / min(width, height) > 0.010:
            continue
        candidates.append([float(x), float(y), float(x + w), float(y + h)])

    merged: list[list[float]] = []
    for box in sorted(candidates, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
        if any(_bbox_overlap(box, other) > 0.5 for other in merged):
            continue
        merged.append(box)
    # 红头文件的一排红色大字：同一行 ≥4 个等宽块，整体位于页面上部
    kept: list[list[float]] = []
    for box in merged:
        center_y = (box[1] + box[3]) / 2 / height
        box_w = box[2] - box[0]
        row = [other for other in merged
               if abs((other[1] + other[3]) / 2 / height - center_y) < 0.02
               and abs((other[2] - other[0]) - box_w) < 0.15 * width]
        if len(row) >= 4 and center_y < 0.32:
            continue
        kept.append(box)
    return kept


def _line_boxes(ocr: dict) -> list[dict]:
    lines = []
    for block in ocr.get("blocks") or []:
        text = str(block.get("text") or "").strip()
        if not text or is_page_number(text):
            continue
        lines.append({
            "text": text,
            "bbox": [float(v) for v in block["bbox"]],
            "height": float(block["bbox"][3] - block["bbox"][1]),
        })
    return lines


def _group(lines: list[dict], gap_ratio: float, median_h: float) -> list[list[float]]:
    blocks: list[list[float]] = []
    for line in sorted(lines, key=lambda item: item["bbox"][1]):
        box = list(line["bbox"])
        merged = False
        for block in blocks:
            gap = box[1] - block[3]
            if gap <= gap_ratio * median_h and _x_overlap(box, block) > 0.25:
                block[0] = min(block[0], box[0])
                block[1] = min(block[1], box[1])
                block[2] = max(block[2], box[2])
                block[3] = max(block[3], box[3])
                merged = True
                break
        if not merged:
            blocks.append(box)
    return blocks


COLORS = {
    "body_text": (0, 160, 0),
    "title": (220, 60, 0),
    "header": (200, 0, 200),
    "table": (0, 140, 255),
    "seal": (0, 0, 255),
}


def write_overlay(image_path: Path, result: dict, out_path: Path) -> None:
    image = cv2.imread(str(image_path))
    if image is None:
        return
    for region in result["regions"]:
        x1, y1, x2, y2 = (int(v) for v in region["bbox"])
        color = COLORS.get(region["label"], (128, 128, 128))
        cv2.rectangle(image, (x1, y1), (x2, y2), color, 3)
        cv2.putText(image, region["label"], (x1 + 4, max(14, y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), image)


def annotate(image_path: Path, variant: str = "a") -> dict:
    """variant=b 用更严的表内竖线/印章饱和度与更松的行间距，作为一致性二遍。"""
    with Image.open(image_path) as image:
        arr = np.asarray(image.convert("RGB"))
    height, width = arr.shape[:2]
    ocr = ocr_image(str(image_path))
    lines = _line_boxes(ocr)

    second = variant == "b"
    table_boxes = detect_tables(arr, inner_min=2 if second else 1)
    seal_boxes = detect_seals(arr, sat_min=75 if second else 60,
                              kernel_ratio=0.009 if second else 0.012)

    remaining = []
    for line in lines:
        if any(_inside(line["bbox"], box) for box in table_boxes + seal_boxes):
            continue
        remaining.append(line)

    heights = sorted(line["height"] for line in remaining) or [10.0]
    median_h = heights[len(heights) // 2] if heights else 10.0

    header, title, body = [], [], []
    for line in remaining:
        x1, y1, x2, y2 = line["bbox"]
        if y1 < height * 0.08 and line["height"] <= median_h * 1.6:
            header.append(line)
        elif line["height"] >= median_h * (1.25 if second else 1.35) and y1 < height * 0.82:
            title.append(line)
        elif y2 > height * 0.965 and len(line["text"]) <= 12:
            continue  # 页脚页码/装饰
        else:
            body.append(line)

    regions: list[dict] = []
    for box in table_boxes:
        regions.append({"label": "table", "bbox": box, "score": 1.0, "method": "rule_lines"})
    for box in seal_boxes:
        regions.append({"label": "seal", "bbox": box, "score": 1.0, "method": "red_compact"})
    gap_scale = 1.25 if second else 1.0
    for label, items, gap in (("header", header, 0.8), ("title", title, 1.1), ("body_text", body, 1.5)):
        for box in _group(items, gap * gap_scale, median_h):
            if box[2] - box[0] < 4 or box[3] - box[1] < 4:
                continue
            if any(_inside(box, outer) for outer in table_boxes):
                continue
            regions.append({"label": label, "bbox": [round(v, 1) for v in box],
                            "score": 1.0, "method": "ocr_geometry"})
    regions.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
    return {
        "width": width,
        "height": height,
        "regions": regions,
        "ocr_available": bool(ocr.get("available")),
        "ocr_lines": len(lines),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default=str(OUT_DIR / "manifest.json"))
    parser.add_argument("--out", default=str(OUT_DIR / "independent_regions.json"))
    parser.add_argument("--only", default="", help="只处理某个文档 id")
    parser.add_argument("--overlays", action="store_true", help="输出带框预览图供 agent 复核")
    parser.add_argument("--variant", choices=["a", "b"], default="a",
                        help="b 为参数扰动的第二遍，用于一致性审计")
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    pages = {}
    counts: Counter[str] = Counter()
    for item in manifest["pages"]:
        if args.only and item["doc_id"] != args.only:
            continue
        result = annotate(Path(item["image"]), variant=args.variant)
        result["doc_id"] = item["doc_id"]
        pages[item["key"]] = result
        if args.overlays:
            write_overlay(Path(item["image"]), result,
                          OUT_DIR / "overlays" / item["doc_id"] / item["key"])
        counts.update(region["label"] for region in result["regions"])
        print(f"{item['key']}: {len(result['regions'])} regions")

    payload = {
        "available": True,
        "model_name": f"independent_ocr_geometry_{args.variant}",
        "note": "OCR 行框 + 表格线 + 红色印章检测，未调用 PP-DocLayout 教师模型",
        "classes": CLASSES,
        "pages": pages,
        "class_counts": dict(counts),
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"pages": len(pages), "class_counts": dict(counts)}, ensure_ascii=False))
    print(f"out: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
