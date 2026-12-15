#!/usr/bin/env python3
"""Convert XFUND annotation JSON into the vision harness ground-truth manifest.

XFUND (https://github.com/doc-analysis/XFUND) Chinese form annotations use
``documents[].document[]`` blocks with labels {header, question, answer, other}
and question->answer ``linking`` pairs. This converter maps them into the same
ground-truth manifest shape emitted by ``generate_synthetic_gov_docs.py`` so the
unified harness (``scripts/evaluate_vision_baseline.py``) can score any engine on
real Chinese forms. Key/value pairs from ``linking`` become ``business_fields``,
where each value is ``{"value": answer_text, "bbox": answer_union_bbox}`` so the
harness can score answer recognition at known field locations (bbox-anchored
field metric).

License boundary: XFUND is CC BY-NC-SA 4.0. Internal, non-commercial technical
evaluation only. Keep source + license records; do not redistribute, train, or
use for commercial/competition purposes. Annotations and images are separate
release assets (``<lang>.val.json`` + ``<lang>.val.zip``).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

_LABEL_TO_TYPE = {"header": "title", "question": "paragraph", "answer": "paragraph", "other": "paragraph"}
GENERATOR_VERSION = "1.0.0"


def _union_bbox(words: list) -> list[float]:
    boxes = [w["box"] for w in words
             if isinstance(w, dict) and isinstance(w.get("box"), list) and len(w["box"]) == 4]
    if not boxes:
        return [0.0, 0.0, 0.0, 0.0]
    return [float(min(b[0] for b in boxes)), float(min(b[1] for b in boxes)),
            float(max(b[2] for b in boxes)), float(max(b[3] for b in boxes))]


def _block_text(block: dict) -> str:
    text = block.get("text")
    if isinstance(text, str) and text.strip():
        return text
    words = block.get("words") or []
    return "".join(w.get("text", "") for w in words if isinstance(w, dict))


def convert(data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        raise ValueError("XFUND JSON must contain a top-level 'documents' array")
    pages = []
    for doc in data["documents"]:
        if not isinstance(doc, dict):
            continue
        blocks_src = [b for b in (doc.get("document") or []) if isinstance(b, dict)]
        id_to_label, id_to_text, id_to_bbox, blocks = {}, {}, {}, []
        for order, b in enumerate(blocks_src, start=1):
            bid = b.get("id")
            label = b.get("label") if isinstance(b.get("label"), str) else "other"
            text = _block_text(b)
            if bid is not None:
                id_to_label[bid] = label
                id_to_text[bid] = text
                id_to_bbox[bid] = _union_bbox(b.get("words") or [])
            blocks.append({
                "block_id": f"x{bid if bid is not None else order}",
                "type": _LABEL_TO_TYPE.get(label, "paragraph"),
                "text": text,
                "bbox": _union_bbox(b.get("words") or []),
                "confidence": 1.0,
                "reading_order": order,
                "source": "human",
                "xfund_label": label,
            })
        business_fields: dict[str, dict] = {}
        for b in blocks_src:
            for pair in (b.get("linking") or []):
                if not (isinstance(pair, list) and len(pair) == 2):
                    continue
                a, c = pair
                la, lc = id_to_label.get(a), id_to_label.get(c)
                if la == "question" and lc == "answer":
                    q_id, ans_id = a, c
                elif la == "answer" and lc == "question":
                    q_id, ans_id = c, a
                else:
                    continue
                q, ans = id_to_text.get(q_id, ""), id_to_text.get(ans_id, "")
                if q and q not in business_fields:
                    business_fields[q] = {
                        "value": ans,
                        "bbox": id_to_bbox.get(ans_id, [0.0, 0.0, 0.0, 0.0]),
                    }
        img = (doc.get("img") or {}).get("fname", "")
        pages.append({
            "image_file": Path(img).name if img else "",
            "capture_condition": "xfund_form",
            "geometry_reliable": True,
            "width": (doc.get("img") or {}).get("width", 0),
            "height": (doc.get("img") or {}).get("height", 0),
            "coordinate_space": "original_pixel",
            "blocks": blocks,
            "business_fields": business_fields,
        })
    return {
        "dataset_id": "xfund-zh-val",
        "schema_version": "0.1.0",
        "notice": "Converted from XFUND zh.val annotations (CC BY-NC-SA 4.0). Internal non-commercial technical evaluation only.",
        "generator": {"name": "xfund_to_gt.py", "version": GENERATOR_VERSION},
        "pages": pages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("annotation_json", type=Path, help="XFUND <lang>.val.json annotation file")
    parser.add_argument("--out", type=Path, required=True, help="输出 ground-truth 清单 JSON 路径")
    args = parser.parse_args()
    data = json.loads(args.annotation_json.read_text(encoding="utf-8"))
    manifest = convert(data)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    kv = sum(len(p["business_fields"]) for p in manifest["pages"])
    print(f"{args.out}: {len(manifest['pages'])} pages, {kv} key/value fields")


if __name__ == "__main__":
    main()
