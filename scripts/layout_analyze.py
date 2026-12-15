#!/usr/bin/env python3
"""版面分析 + 分区 OCR（P2）：PP-DocLayout 检测版面区域 → 每区域 RapidOCR → 结构化 blocks。

输出 ``document-parse-result`` schema 兼容的 blocks：每个版面区域一个 block（type + bbox +
text + reading_order）。表格区域仅标类型与文本，不还原内部单元格结构（属后续表格识别阶段）。

阅读顺序与主流程共用 ``city_data_governance.vision.layout.order_regions``
（「顶边升序 + 同带内横向」），不再使用为文字行设计的 ``geometric_order``——后者会把
高表格框和远处段落并成一行（2026-10-19 实测逆序 +48）。离线 CLI 与 ``ocr_parse``
主流程因此用同一套判据。

用法:
    .venv-vision/bin/python scripts/layout_analyze.py --image input.png --out out.json

环境：需 ``.venv-vision``（paddlex + rapidocr + onnxruntime）。首次运行自动下载 PP-DocLayout-S（4.8MB）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from city_data_governance.vision.layout import order_regions  # noqa: E402

# PP-DocLayout label → schema block type（未列出的归 unknown）
# 标签集以 PP-DocLayout-M 在 36 页真实政务材料上的实测输出为准：
# paragraph_title/text/number/abstract/doc_title/header/table/seal（2026-10-19）。
# 注意 ``doc_title``（文档主标题）与 ``paragraph_title``（段落小标题）都映射为 title。
LABEL_TO_TYPE = {
    "doc_title": "title",
    "document_title": "title",
    "paragraph_title": "title",
    "text": "paragraph",
    "content": "paragraph",
    "abstract": "paragraph",
    "aside_text": "paragraph",
    "reference": "paragraph",
    "reference_content": "paragraph",
    "footnote": "paragraph",
    "vertical_text": "paragraph",
    "number": "paragraph",
    "algorithm": "paragraph",
    "table": "table",
    "header": "header",
    "footer": "footer",
    "image": "image",
    "figure": "image",
    "chart": "image",
    "header_image": "image",
    "footer_image": "image",
    "figure_title": "image",
    "seal": "stamp_candidate",
    "formula": "formula",
    "display_formula": "formula",
    "inline_formula": "formula",
    "formula_number": "formula",
}

# 这些区域通常无文字，跳过 OCR（保留版面框与类型即可）
_NON_OCR_TYPES = {"image", "stamp_candidate", "formula"}

LOW_CONF_THRESHOLD = 0.5  # OCR 区域平均分低于此值标记低置信（只对有文字的 block）


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _init_layout_model(model_spec: str = "M"):
    import os
    os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "modelscope")
    from paddlex import create_model
    return create_model(f"PP-DocLayout-{model_spec}")


def _init_rapidocr():
    from rapidocr import RapidOCR
    return RapidOCR()


def detect_layout(layout_model, image_path: str) -> list[dict]:
    """Run PP-DocLayout and return ``[{label, score, bbox:[x1,y1,x2,y2]}, ...]``."""
    boxes: list[dict] = []
    for r in layout_model.predict(image_path, batch_size=1):
        for b in (r.get("boxes") if isinstance(r, dict) else getattr(r, "boxes", []) or []):
            boxes.append({
                "label": b.get("label"),
                "score": float(b.get("score", 0.0)),
                "bbox": [float(v) for v in b.get("coordinate", [])],
            })
        break
    return boxes


def ocr_region(ocr, image_path: str, bbox: list[float]) -> tuple[str, float]:
    """Crop ``bbox`` from the image and OCR it; return (text, mean_confidence)."""
    import cv2
    img = cv2.imread(image_path)
    if img is None:
        return "", 0.0
    x1, y1, x2, y2 = [max(0, int(v)) for v in bbox]
    region = img[y1:y2, x1:x2]
    if region.size == 0:
        return "", 0.0
    res = ocr(region)
    texts = list(res.txts) if res.txts else []
    scores = [float(s) for s in (res.scores or [])]
    text = "\n".join(t for t in texts if t)
    conf = (sum(scores) / len(scores)) if scores else 0.0
    return text, conf


def analyze_image(layout_model, ocr, image_path: str) -> list[dict]:
    """Detect layout regions, OCR each, and return structured blocks in reading order.

    ``confidence`` 只表示 OCR 识别置信度（无文字的 region 记 0.0）；版面检测分数
    单独放在 ``layout_confidence``，两者语义不混用。
    """
    boxes = detect_layout(layout_model, image_path)
    blocks: list[dict] = []
    for i, b in enumerate(boxes):
        btype = LABEL_TO_TYPE.get(b["label"], "unknown")
        if btype in _NON_OCR_TYPES:
            text, confidence = "", 0.0
        else:
            text, confidence = ocr_region(ocr, image_path, b["bbox"])
        blk = {
            "block_id": f"b{i}",
            "type": btype,
            "text": text,
            "bbox": [round(v, 1) for v in b["bbox"]],
            "confidence": round(confidence, 4),
            "layout_confidence": round(float(b["score"]), 4),
            "reading_order": 0,
            "source": "layout_model",
        }
        if text and confidence < LOW_CONF_THRESHOLD:
            blk["low_confidence"] = True
        blocks.append(blk)

    return order_regions(blocks)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True, help="input image path")
    p.add_argument("--out", required=True, help="output parse-result JSON path")
    p.add_argument("--layout-model", choices=["S", "M", "L"], default="M",
                   help="PP-DocLayout model spec (default M; S 在真实扫描件上漏检严重，不推荐)")
    a = p.parse_args()

    layout_model = _init_layout_model(a.layout_model)
    ocr = _init_rapidocr()
    blocks = analyze_image(layout_model, ocr, a.image)

    import cv2
    from image_quality import assess_quality
    img = cv2.imread(a.image)
    h, w = img.shape[:2] if img is not None else (0, 0)

    name = Path(a.image).name
    result = {
        "schema_version": "0.1.0",
        "document_id": name,
        "source": {"media_type": "image/jpeg", "sha256": _sha256(a.image),
                   "original_name": name},
        "parser": {"name": "layout_analyze", "version": "0.1.0",
                   "model_name": f"PP-DocLayout-{a.layout_model}"},
        "pages": [{"page_number": 1, "width": w, "height": h,
                   "coordinate_space": "original_pixel", "blocks": blocks,
                   "preprocess": {"quality": assess_quality(a.image)}}],
    }
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    types = [b["type"] for b in blocks]
    print(f"{out}: {len(blocks)} 个区域，类型分布 { {t: types.count(t) for t in sorted(set(types))} }")
    return 0


if __name__ == "__main__":
    sys.exit(main())
