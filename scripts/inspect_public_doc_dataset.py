#!/usr/bin/env python3
"""Read-only, privacy-conscious summary inspector for local XFUND/OmniDocBench JSON.

This tool does not download, extract, modify, or copy dataset files. It prints only
aggregate structural counts, never annotation text, sample IDs, or image paths.
Use only after dataset-specific permission has been confirmed.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def inspect_xfund(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        raise ValueError("XFUND JSON must contain a top-level 'documents' array")
    docs = data["documents"]
    labels: Counter[str] = Counter()
    blocks = links = word_boxes = 0
    for doc in docs:
        if not isinstance(doc, dict) or not isinstance(doc.get("document", []), list):
            raise ValueError("Each XFUND document must contain a 'document' array")
        for block in doc.get("document", []):
            if not isinstance(block, dict):
                continue
            blocks += 1
            label = block.get("label")
            if isinstance(label, str):
                labels[label] += 1
            linking = block.get("linking", [])
            if isinstance(linking, list):
                links += len(linking)
            words = block.get("words", [])
            if isinstance(words, list):
                word_boxes += len(words)
    return {
        "dataset": "xfund",
        "documents": len(docs),
        "blocks": blocks,
        "word_boxes": word_boxes,
        "linking_entries": links,
        "labels": dict(sorted(labels.items())),
    }


def inspect_omnidocbench(data: Any) -> dict[str, Any]:
    if not isinstance(data, list):
        raise ValueError("OmniDocBench JSON must be a top-level page array")
    categories: Counter[str] = Counter()
    blocks = 0
    pages_with_page_info = 0
    for page in data:
        if not isinstance(page, dict):
            continue
        if isinstance(page.get("page_info"), dict):
            pages_with_page_info += 1
        detections = page.get("layout_dets", [])
        if not isinstance(detections, list):
            continue
        for block in detections:
            if not isinstance(block, dict):
                continue
            blocks += 1
            category = block.get("category_type")
            if isinstance(category, str):
                categories[category] += 1
    return {
        "dataset": "omnidocbench",
        "pages": len(data),
        "pages_with_page_info": pages_with_page_info,
        "blocks": blocks,
        "categories": dict(sorted(categories.items())),
    }


def inspect(path: Path, dataset: str) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if dataset == "xfund":
        result = inspect_xfund(data)
    elif dataset == "omnidocbench":
        result = inspect_omnidocbench(data)
    else:  # argparse restricts this, retained for direct callers.
        raise ValueError(f"Unsupported dataset: {dataset}")
    result["input_bytes"] = path.stat().st_size
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("xfund", "omnidocbench"))
    parser.add_argument("annotation_json", type=Path, help="Existing local annotation JSON; no download/extraction is performed")
    args = parser.parse_args()
    print(json.dumps(inspect(args.annotation_json, args.dataset), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
