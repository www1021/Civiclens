#!/usr/bin/env python3
"""表格结构识别（P2）：SLANet 识别表格结构 + 单元格 OCR，输出 HTML 与单元格文本。

输入整图 + 表格区域 bbox（或直接是表格图），输出：
  - ``html``: 表格结构 HTML（含 rowspan/colspan）
  - ``cells``: 按结构顺序的单元格 [{index, text, bbox}]

用法:
    .venv-vision/bin/python scripts/table_recognize.py --image input.png --bbox x1,y1,x2,y2 --out out.json

环境：需 ``.venv-vision``（paddlex + rapidocr）。首次运行自动下载 SLANet（6.9MB）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _init_table_model(model_spec: str = "SLANet"):
    import os
    os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "modelscope")
    from paddlex import create_model
    return create_model(model_spec)


def _init_rapidocr():
    from rapidocr import RapidOCR
    return RapidOCR()


def quad_to_rect(quad) -> list[float]:
    """四点坐标 [x1,y1,x2,y2,x3,y3,x4,y4] → 轴对齐矩形 [x1,y1,x2,y2]."""
    xs = quad[0::2]
    ys = quad[1::2]
    return [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))]


def structure_to_html(structure) -> str:
    """SLANet 返回的 structure 是 HTML token 列表，拼成完整 HTML 字符串."""
    if isinstance(structure, list):
        return "".join(structure)
    return str(structure)


def _ocr_cell(ocr, region, cell_bbox: list[float]) -> str:
    import cv2
    x1, y1, x2, y2 = [max(0, int(v)) for v in cell_bbox]
    cell = region[y1:y2, x1:x2]
    if cell.size == 0:
        return ""
    res = ocr(cell)
    texts = list(res.txts) if res.txts else []
    return "\n".join(t for t in texts if t)


def recognize_table(table_model, ocr, image_path: str, bbox=None) -> dict:
    """识别表格结构 + 单元格文本。返回 {html, cells, structure_score, cell_count}."""
    import cv2
    import os
    import tempfile

    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"cannot read image: {image_path}")

    region = img
    img_arg = image_path
    tmp = None
    if bbox is not None:
        x1, y1, x2, y2 = [max(0, int(v)) for v in bbox]
        region = img[y1:y2, x1:x2]
        if region.size == 0:
            return {"html": "", "cells": [], "structure_score": None, "cell_count": 0}
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(tmp, region)
        img_arg = tmp

    try:
        structure, boxes, score = [], [], None
        for r in table_model.predict(img_arg, batch_size=1):
            structure = r.get("structure", [])
            boxes = r.get("bbox", []) or []
            score = r.get("structure_score")
            break
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.remove(tmp)

    cells = []
    for i, quad in enumerate(boxes):
        rect = quad_to_rect(quad)
        text = _ocr_cell(ocr, region, rect)
        cells.append({"index": i, "text": text, "bbox": [round(v, 1) for v in rect]})

    return {
        "html": structure_to_html(structure),
        "cells": cells,
        "structure_score": round(float(score), 4) if score is not None else None,
        "cell_count": len(cells),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True, help="input image path")
    p.add_argument("--bbox", default=None, help="table region as x1,y1,x2,y2 (optional; whole image if omitted)")
    p.add_argument("--out", required=True, help="output JSON path")
    a = p.parse_args()

    bbox = None
    if a.bbox:
        bbox = [float(v) for v in a.bbox.split(",")]

    table_model = _init_table_model()
    ocr = _init_rapidocr()
    result = recognize_table(table_model, ocr, a.image, bbox)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    non_empty = sum(1 for c in result["cells"] if c["text"].strip())
    print(f"{out}: {result['cell_count']} 单元格（{non_empty} 非空），结构分 {result['structure_score']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
