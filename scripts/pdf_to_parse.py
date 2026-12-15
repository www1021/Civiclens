#!/usr/bin/env python3
"""按页解析 PDF（P2 扫描输入）：文本型页直接提取文本，扫描页渲染成图走 OCR。

输出 ``document-parse-result`` schema 兼容的 JSON：每页保留 ``page_number``；
文本型页走直接提取（``source=text_extraction``），扫描页走 RapidOCR（``source=ocr``）。
单页文本量低于 ``TEXT_THRESHOLD`` 判为扫描页，可正确处理「混合型」PDF（部分页有文本层、部分页为扫描图）。

用法:
    .venv-vision/bin/python scripts/pdf_to_parse.py --pdf input.pdf --out out.json

环境：需 ``.venv-vision``（pypdfium2 + rapidocr）。文本型 PDF 页只提取文本、不渲染，无需 OCR。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

TEXT_THRESHOLD = 30   # 单页文本字符数低于此值视为扫描页，走 OCR
RENDER_SCALE = 2.0    # 扫描页渲染倍率（决定 OCR 分辨率）


def classify_page(stripped_text: str, threshold: int = TEXT_THRESHOLD) -> str:
    """Return 'text' if the page has a usable text layer, else 'scan'."""
    return "text" if len((stripped_text or "").strip()) >= threshold else "scan"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _init_rapidocr():
    from rapidocr import RapidOCR
    return RapidOCR()


def parse_pdf(pdf_path: str, out_path: str) -> int:
    import numpy as np
    import pypdfium2 as pdfium

    ocr = _init_rapidocr()
    pdf = pdfium.PdfDocument(pdf_path)
    pages = []
    for i, page in enumerate(pdf, start=1):
        w_pt, h_pt = page.get_size()
        w_px, h_px = w_pt * RENDER_SCALE, h_pt * RENDER_SCALE
        raw_text = page.get_textpage().get_text_range()
        stripped = (raw_text or "").strip()

        if classify_page(stripped) == "text":
            blocks = [{
                "block_id": f"p{i}_text",
                "type": "paragraph",
                "text": stripped,
                "bbox": [0.0, 0.0, round(w_px, 1), round(h_px, 1)],
                "confidence": 1.0,
                "reading_order": 1,
                "source": "text_extraction",
            }]
        else:
            img = np.asarray(page.render(scale=RENDER_SCALE).to_pil())
            res = ocr(img)
            texts = list(res.txts) if res.txts else []
            scores = [float(s) for s in (res.scores or [])]
            blocks = []
            for j, (t, s, quad) in enumerate(zip(texts, scores, res.boxes if res.boxes is not None else [])):
                xs = [float(v) for v in quad[:, 0]]
                ys = [float(v) for v in quad[:, 1]]
                blocks.append({
                    "block_id": f"p{i}_ocr{j}",
                    "type": "paragraph",
                    "text": t,
                    "bbox": [round(min(xs), 1), round(min(ys), 1),
                             round(max(xs), 1), round(max(ys), 1)],
                    "confidence": round(s, 4),
                    "reading_order": j + 1,
                    "source": "ocr",
                })

        pages.append({
            "page_number": i,
            "width": round(w_px, 1),
            "height": round(h_px, 1),
            "coordinate_space": "original_pixel",
            "blocks": blocks,
        })

    result = {
        "schema_version": "0.1.0",
        "document_id": Path(pdf_path).name,
        "source": {
            "media_type": "application/pdf",
            "sha256": _sha256(pdf_path),
            "original_name": Path(pdf_path).name,
        },
        "parser": {"name": "pdf_to_parse", "version": "0.1.0"},
        "pages": pages,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    n_text = sum(1 for p in pages if any(b["source"] == "text_extraction" for b in p["blocks"]))
    n_ocr = sum(1 for p in pages if any(b["source"] == "ocr" for b in p["blocks"]))
    print(f"{out}: {len(pages)} 页（文本型 {n_text} 页，扫描/OCR {n_ocr} 页）")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pdf", required=True, help="input PDF path")
    p.add_argument("--out", required=True, help="output parse-result JSON path")
    a = p.parse_args()
    return parse_pdf(a.pdf, a.out)


if __name__ == "__main__":
    sys.exit(main())
