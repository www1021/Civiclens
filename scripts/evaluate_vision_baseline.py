#!/usr/bin/env python3
"""Unified, engine-agnostic evaluation harness for the vision document pipeline.

Compares a parser prediction (conforming to
``docs/schemas/document-parse-result.schema.json``) against a ground-truth
manifest (as emitted by ``scripts/generate_synthetic_gov_docs.py``) and reports:

- OCR: character error rate (CER), overall and grouped by capture condition;
- Fields: exact-match accuracy for business fields (after NFKC + whitespace
  normalization), scored by bbox anchor (answer recognition at a known location)
  when the ground truth carries field bboxes, or by key match otherwise;
- Tables: cell text accuracy matched by (row_index, column_index);
- System: p50/p95 per-page latency, timed-page count and failure count
  (from an optional timing sidecar).

The harness has no opinion about which OCR/layout engine produced the
prediction. Run ``--self-test`` to validate the metric math end-to-end without
any OCR engine or dataset installed.

Usage:
    # Validate the harness itself (no engine / no data required)
    python scripts/evaluate_vision_baseline.py --self-test

    # Score a real prediction
    python scripts/evaluate_vision_baseline.py \\
        --ground-truth docs/vision_baseline/synthetic/ground_truth.json \\
        --prediction path/to/prediction.json \\
        [--timing path/to/timing.json] \\
        [--report-out artifacts/vision_eval/report.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Text utilities
# ---------------------------------------------------------------------------


def strip_ws(text: str) -> str:
    """Remove all whitespace; CER is computed on whitespace-free text."""
    return "".join((text or "").split())


def normalize_field(value: Any) -> str:
    """NFKC-normalize (full-width digits/punctuation -> half-width) and drop whitespace."""
    if value is None:
        return ""
    return "".join(unicodedata.normalize("NFKC", str(value)).split())


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance (two-row DP)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[lb]


def cer(gt_text: str, pred_text: str) -> float | None:
    """Character error rate = editdistance(gt, pred) / len(gt). None if gt is empty."""
    gt = strip_ws(gt_text)
    pred = strip_ws(pred_text)
    if not gt:
        return None
    return edit_distance(gt, pred) / len(gt)


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), round((pct / 100.0) * len(ordered) + 0.5)))
    return ordered[rank - 1]


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


_NON_TEXT_TYPES = {"table_cell", "table", "image"}


def geometric_order(blocks: list[dict]) -> list[dict]:
    """Order blocks into reading order: top-to-bottom rows, left-to-right in a row.

    Ground-truth ``reading_order`` and prediction ``reading_order`` are NOT mutually
    comparable (XFUND annotations carry a non-geometric original order — ~29% of
    adjacent blocks are vertically out of order), so running-text CER must sort BOTH
    sides geometrically. Blocks without a usable bbox fall back to ``reading_order``
    (keeps the bbox-free self-test fixtures working)."""
    def yc(b):
        bb = b.get("bbox")
        return (bb[1] + bb[3]) / 2 if isinstance(bb, list) and len(bb) == 4 else None
    def xc(b):
        bb = b.get("bbox")
        return (bb[0] + bb[2]) / 2 if isinstance(bb, list) and len(bb) == 4 else None
    def hgt(b):
        bb = b.get("bbox")
        return (bb[3] - bb[1]) if isinstance(bb, list) and len(bb) == 4 else 0.0

    if not blocks:
        return []
    if any(yc(b) is None for b in blocks):
        return sorted(blocks, key=lambda b: b.get("reading_order", 0))

    ordered = sorted(blocks, key=lambda b: (yc(b), xc(b)))
    rows: list[list[dict]] = []
    for b in ordered:
        if not rows or abs(yc(b) - yc(rows[-1][0])) > max(hgt(b), hgt(rows[-1][0])) * 0.6:
            rows.append([b])
        else:
            rows[-1].append(b)
    out: list[dict] = []
    for row in rows:
        out.extend(sorted(row, key=xc))
    return out


def page_text(blocks: list[dict]) -> str:
    """Concatenate transcript block texts (title/paragraph/list/header/footer/...) in
    geometric reading order. Table cells and images are excluded: cells are scored by
    the dedicated table-cell metric, not by running-text CER."""
    ordered = geometric_order(blocks)
    return "\n".join(b.get("text", "") for b in ordered
                     if b.get("text") and b.get("type") not in _NON_TEXT_TYPES)


def doc_text(doc: dict) -> str:
    parts = [page_text(p.get("blocks", [])) for p in doc.get("pages", [])]
    return "\n".join(x for x in parts if x)


def doc_cells(doc: dict) -> dict[tuple[Any, Any], str]:
    cells: dict[tuple[Any, Any], str] = {}
    for page in doc.get("pages", []):
        for b in page.get("blocks", []):
            if b.get("type") == "table_cell" and isinstance(b.get("table"), dict):
                t = b["table"]
                cells[(t.get("row_index"), t.get("column_index"))] = b.get("text", "")
    return cells


def iter_gt_fields(pg: dict) -> list[tuple[str, str, list[float] | None]]:
    """Yield ``(key, gt_value, value_bbox)`` for each business field.

    Supports two ground-truth shapes:
      - ``{"key": "value"}``                          -> bbox=None (key exact-match path)
      - ``{"key": {"value": str, "bbox": [..]}}``     -> bbox-anchored path

    Fields whose value is neither a plain string nor a ``{"value": ...}`` object
    are skipped, matching the previous strict-string behavior.
    """
    out: list[tuple[str, str, list[float] | None]] = []
    for k, v in (pg.get("business_fields") or {}).items():
        if isinstance(v, str):
            out.append((k, v, None))
        elif isinstance(v, dict) and isinstance(v.get("value"), str):
            bb = v.get("bbox")
            if isinstance(bb, list) and len(bb) == 4 and all(isinstance(x, (int, float)) for x in bb):
                out.append((k, v["value"], [float(x) for x in bb]))
            else:
                out.append((k, v["value"], None))
    return out


def bbox_overlap_ratio(block_bbox: Any, target_bbox: list[float]) -> float:
    """Intersection area / target area in [0, 1]; 0 on invalid shapes.

    The denominator is the ground-truth field box (target), not the prediction
    block. This avoids unfairly penalising line-level OCR boxes that legitimately
    span several word-level fields: what matters is how much of the answer region
    is covered, not how tight the OCR line happens to be."""
    if not (isinstance(block_bbox, list) and len(block_bbox) == 4):
        return 0.0
    try:
        bx1, by1, bx2, by2 = (float(v) for v in block_bbox)
        tx1, ty1, tx2, ty2 = target_bbox
    except (TypeError, ValueError):
        return 0.0
    ix1, iy1 = max(bx1, tx1), max(by1, ty1)
    ix2, iy2 = min(bx2, tx2), min(by2, ty2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    tarea = max(0.0, tx2 - tx1) * max(0.0, ty2 - ty1)
    return inter / tarea if tarea > 0 else 0.0


def extract_text_at_bbox(doc: dict, target_bbox: list[float], min_overlap: float = 0.3) -> str | None:
    """Concatenate (in reading order) the text of prediction blocks that cover at
    least ``min_overlap`` of ``target_bbox``. Returns None when no block overlaps
    enough. This is the bbox-anchored field path: it measures answer recognition at
    a known field location, NOT end-to-end key/value discovery."""
    matched: list[dict] = []
    for page in doc.get("pages", []):
        for b in page.get("blocks", []):
            if b.get("type") in _NON_TEXT_TYPES:
                continue
            if bbox_overlap_ratio(b.get("bbox"), target_bbox) >= min_overlap:
                matched.append(b)
    if not matched:
        return None
    ordered = sorted(matched, key=lambda b: b.get("reading_order", 0))
    return "".join(b.get("text", "") for b in ordered)


def index_predictions(pred: Any) -> dict[str, dict]:
    """Map prediction docs by document_id and by original_name basename."""
    if isinstance(pred, dict) and "results" in pred and isinstance(pred["results"], list):
        pred = pred["results"]
    docs = pred if isinstance(pred, list) else [pred]
    index: dict[str, dict] = {}
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        did = doc.get("document_id")
        if did:
            index[str(did)] = doc
        src = doc.get("source") or {}
        name = src.get("original_name")
        if name:
            index[Path(name).name] = doc
    return index


# ---------------------------------------------------------------------------
# Metric computation
# ---------------------------------------------------------------------------


def compute_metrics(gt: dict, prediction: Any, timing: dict | None = None) -> dict:
    pages = gt.get("pages", [])
    pred_index = index_predictions(prediction)
    timing_index: dict[str, dict] = {}
    if timing:
        for t in timing.get("pages", []):
            timing_index[Path(t["image_file"]).name] = t

    per_page: list[dict] = []
    group_cer: dict[str, list[float]] = defaultdict(list)
    total_dist = 0
    total_chars = 0
    field_correct = field_total = field_missing = 0
    cell_correct = cell_total = 0
    missing_pred = 0

    for pg in pages:
        key = Path(pg["image_file"]).name
        capture = pg.get("capture_condition", "unknown")
        gt_text = page_text(pg.get("blocks", []))
        gt_cells = {(c["row_index"], c["column_index"]): c["text"]
                    for c in pg.get("table", {}).get("cells", [])}

        doc = pred_index.get(key)
        if doc is None:
            missing_pred += 1
            per_page.append({"image_file": key, "capture": capture, "cer": None, "status": "no_prediction"})
            group_cer[capture].append(1.0)  # count as fully wrong for group coverage
            continue

        value = cer(gt_text, doc_text(doc))
        gt_chars = len(strip_ws(gt_text))
        dist = 0 if value is None else round(value * gt_chars)
        total_dist += dist
        total_chars += gt_chars
        if value is not None:
            group_cer[capture].append(value)

        pred_fields = doc.get("business_fields", {}) or {}
        for k, gv, vbbox in iter_gt_fields(pg):
            field_total += 1
            if vbbox is not None:
                pv = extract_text_at_bbox(doc, vbbox)
            else:
                pv = pred_fields.get(k)
            if pv is None or normalize_field(pv) == "":
                field_missing += 1
            elif normalize_field(pv) == normalize_field(gv):
                field_correct += 1

        pred_cells = doc_cells(doc)
        for (r, c), gv in gt_cells.items():
            cell_total += 1
            pv = pred_cells.get((r, c))
            if pv is not None and normalize_field(pv) == normalize_field(gv):
                cell_correct += 1

        t = timing_index.get(key) or {}
        per_page.append({
            "image_file": key,
            "capture": capture,
            "cer": None if value is None else round(value, 4),
            "gt_chars": gt_chars,
            "edit_distance": dist,
            "seconds": t.get("seconds"),
            "peak_memory_mb": t.get("peak_memory_mb"),
            "error": t.get("error"),
            "status": "ok",
        })

    seconds = [p["seconds"] for p in per_page if isinstance(p.get("seconds"), (int, float))]
    failures = sum(1 for p in per_page if p.get("error"))
    worst = sorted((p for p in per_page if p.get("cer") is not None),
                   key=lambda p: p["cer"], reverse=True)[:5]

    return {
        "dataset": gt.get("dataset_id"),
        "pages_total": len(pages),
        "pages_with_prediction": len(pages) - missing_pred,
        "missing_predictions": missing_pred,
        "ocr": {
            "cer_overall": (total_dist / total_chars) if total_chars else None,
            "total_gt_chars": total_chars,
            "total_edit_distance": total_dist,
            "cer_by_capture": {g: (sum(v) / len(v)) for g, v in sorted(group_cer.items())},
        },
        "fields": {
            "accuracy": (field_correct / field_total) if field_total else None,
            "correct": field_correct,
            "total": field_total,
            "missing": field_missing,
        },
        "table": {
            "cell_accuracy": (cell_correct / cell_total) if cell_total else None,
            "correct": cell_correct,
            "total": cell_total,
        },
        "system": {
            "p50_seconds": percentile(seconds, 50),
            "p95_seconds": percentile(seconds, 95),
            "pages_timed": len(seconds),
            "failures": failures,
        },
        "worst_pages": worst,
    }


def format_report(report: dict) -> str:
    ocr = report["ocr"]
    lines = [
        f"数据集: {report['dataset']}",
        f"页数: {report['pages_total']} (有预测 {report['pages_with_prediction']}, 缺预测 {report['missing_predictions']})",
        f"OCR CER 总体: {_fmt(ocr['cer_overall'])}  (字符 {ocr['total_gt_chars']}, 编辑距离 {ocr['total_edit_distance']})",
        "  按场景 CER:",
    ]
    for g, v in ocr["cer_by_capture"].items():
        lines.append(f"    {g}: {_fmt(v)}")
    f = report["fields"]
    lines.append(f"字段准确率: {_fmt(f['accuracy'])}  ({f['correct']}/{f['total']}, 缺失 {f['missing']})")
    tb = report["table"]
    lines.append(f"表格单元格准确率: {_fmt(tb['cell_accuracy'])}  ({tb['correct']}/{tb['total']})")
    s = report["system"]
    lines.append(f"系统: p50={_fmt(s['p50_seconds'])}s p95={_fmt(s['p95_seconds'])}s 计时页 {s['pages_timed']} 失败 {s['failures']}")
    if report["worst_pages"]:
        lines.append("  最差页 (CER):")
        for p in report["worst_pages"]:
            lines.append(f"    {p['image_file']} [{p['capture']}]: {_fmt(p['cer'])}")
    return "\n".join(lines)


def _fmt(v):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v)


# ---------------------------------------------------------------------------
# Self-test (validates metric math with no engine / no dataset)
# ---------------------------------------------------------------------------


def _selftest_ground_truth() -> dict:
    return {
        "dataset_id": "selftest",
        "pages": [{
            "image_file": "selftest.png",
            "capture_condition": "clean_scan",
            "blocks": [
                {"block_id": "b1", "type": "title", "text": "测试标题", "reading_order": 1},
                {"block_id": "b2", "type": "paragraph", "text": "甲乙丙丁戊", "reading_order": 2},
            ],
            "business_fields": {"department": "某单位", "date": "2026年1月1日", "amount": "人民币1,000元"},
            "table": {"rows": 2, "columns": 2, "cells": [
                {"row_index": 0, "column_index": 0, "text": "序号"},
                {"row_index": 0, "column_index": 1, "text": "事项"},
                {"row_index": 1, "column_index": 0, "text": "1"},
                {"row_index": 1, "column_index": 1, "text": "勘查"},
            ]},
        }],
    }


def _selftest_prediction() -> dict:
    def cell(bid, order, text, r, c, parent="p3"):
        return {"block_id": bid, "type": "table_cell", "text": text, "bbox": [0, 0, 1, 1],
                "confidence": 0.9, "reading_order": order, "source": "ocr",
                "table": {"row_index": r, "column_index": c, "row_span": 1, "column_span": 1},
                "parent_id": parent}
    return {
        "document_id": "selftest.png",
        "source": {"media_type": "image/png", "sha256": "0" * 64, "original_name": "selftest.png"},
        "parser": {"name": "selftest", "version": "0"},
        "pages": [{"page_number": 1, "width": 10, "height": 10,
                   "coordinate_space": "original_pixel", "blocks": [
                       {"block_id": "p1", "type": "title", "text": "测试标题", "bbox": [0, 0, 1, 1],
                        "confidence": 0.9, "reading_order": 1, "source": "ocr"},
                       {"block_id": "p2", "type": "paragraph", "text": "甲乙X丁戊", "bbox": [0, 0, 1, 1],
                        "confidence": 0.9, "reading_order": 2, "source": "ocr"},
                       {"block_id": "p3", "type": "table", "text": "", "bbox": [0, 0, 1, 1],
                        "confidence": 0.9, "reading_order": 3, "source": "ocr"},
                       cell("p4", 4, "序号", 0, 0),
                       cell("p5", 5, "事项", 0, 1),
                       cell("p6", 6, "1", 1, 0),
                       cell("p7", 7, "勘查X", 1, 1),
                   ]}],
        "business_fields": {"department": "某单位", "date": "2026年01月01日", "amount": "人民币1000元"},
    }


def run_self_test() -> int:
    import unittest

    class _H(unittest.TestCase):
        def test_edit_distance_and_cer(self):
            self.assertEqual(edit_distance("", ""), 0)
            self.assertEqual(edit_distance("abc", "abc"), 0)
            self.assertEqual(edit_distance("甲乙丙丁", "甲乙X丁"), 1)
            self.assertEqual(edit_distance("abcd", "abc"), 1)
            self.assertEqual(edit_distance("abc", "abcd"), 1)
            self.assertEqual(edit_distance("kitten", "sitting"), 3)
            self.assertAlmostEqual(cer("甲乙丙丁", "甲乙X丁"), 1 / 4, places=6)
            self.assertAlmostEqual(cer("abc", "abc"), 0.0, places=6)
            self.assertIsNone(cer("", "x"))

        def test_field_normalization(self):
            self.assertEqual(normalize_field("人民币1,000元"), "人民币1,000元")
            self.assertNotEqual(normalize_field("2026年1月1日"), normalize_field("2026年01月01日"))
            self.assertEqual(normalize_field(" ＡＢＣ "), "ABC")  # full-width -> half-width

        def test_compute_metrics_end_to_end(self):
            gt = _selftest_ground_truth()
            pred = _selftest_prediction()
            report = compute_metrics(gt, [pred])
            self.assertEqual(report["pages_total"], 1)
            self.assertEqual(report["pages_with_prediction"], 1)
            # CER: 1 substitution over 9 GT chars
            self.assertAlmostEqual(report["ocr"]["cer_overall"], 1 / 9, places=4)
            self.assertAlmostEqual(report["ocr"]["cer_by_capture"]["clean_scan"], 1 / 9, places=4)
            # Fields: only department matches -> 1/3
            self.assertEqual(report["fields"]["correct"], 1)
            self.assertEqual(report["fields"]["total"], 3)
            self.assertAlmostEqual(report["fields"]["accuracy"], 1 / 3, places=4)
            # Table: 3/4 cells correct
            self.assertEqual(report["table"]["correct"], 3)
            self.assertEqual(report["table"]["total"], 4)
            self.assertAlmostEqual(report["table"]["cell_accuracy"], 0.75, places=4)

        def test_missing_prediction_counts(self):
            gt = _selftest_ground_truth()
            report = compute_metrics(gt, [])  # no predictions
            self.assertEqual(report["missing_predictions"], 1)
            self.assertEqual(report["pages_with_prediction"], 0)

        def test_bbox_anchored_field(self):
            gt = {
                "dataset_id": "selftest-bbox",
                "pages": [{
                    "image_file": "bbox.png",
                    "capture_condition": "clean_scan",
                    "blocks": [],
                    "business_fields": {"部门": {"value": "某单位", "bbox": [0, 0, 100, 40]}},
                }],
            }
            pred = {
                "document_id": "bbox.png",
                "source": {"media_type": "image/png", "sha256": "0" * 64, "original_name": "bbox.png"},
                "parser": {"name": "selftest", "version": "0"},
                "pages": [{"page_number": 1, "width": 200, "height": 200,
                           "coordinate_space": "original_pixel", "blocks": [
                               {"block_id": "a", "type": "paragraph", "text": "某单位",
                                "bbox": [10, 10, 90, 30], "confidence": 0.9,
                                "reading_order": 1, "source": "ocr"},
                           ]}],
                "business_fields": {},
            }
            report = compute_metrics(gt, [pred])
            self.assertEqual(report["fields"]["correct"], 1)
            self.assertEqual(report["fields"]["total"], 1)

        def test_bbox_anchored_field_missing(self):
            gt = {
                "dataset_id": "selftest-bbox-missing",
                "pages": [{
                    "image_file": "bbox.png",
                    "capture_condition": "clean_scan",
                    "blocks": [],
                    "business_fields": {"部门": {"value": "某单位", "bbox": [0, 0, 100, 40]}},
                }],
            }
            pred = {
                "document_id": "bbox.png",
                "source": {"media_type": "image/png", "sha256": "0" * 64, "original_name": "bbox.png"},
                "parser": {"name": "selftest", "version": "0"},
                "pages": [{"page_number": 1, "width": 200, "height": 200,
                           "coordinate_space": "original_pixel", "blocks": [
                               {"block_id": "a", "type": "paragraph", "text": "别的",
                                "bbox": [150, 150, 190, 190], "confidence": 0.9,
                                "reading_order": 1, "source": "ocr"},
                           ]}],
                "business_fields": {},
            }
            report = compute_metrics(gt, [pred])
            self.assertEqual(report["fields"]["correct"], 0)
            self.assertEqual(report["fields"]["missing"], 1)

        def test_percentile(self):
            self.assertEqual(percentile([1, 2, 3, 4, 5], 50), 3)
            self.assertIsNone(percentile([], 50))

    suite = unittest.TestLoader().loadTestsFromTestCase(_H)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.wasSuccessful():
        print("\nSELF-TEST PASS")
        return 0
    print("\nSELF-TEST FAIL")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="验证评测指标计算，无需 OCR 引擎或数据集")
    parser.add_argument("--ground-truth", type=Path, help="真值清单 JSON")
    parser.add_argument("--prediction", type=Path, help="解析器预测 JSON（单文档或数组）")
    parser.add_argument("--timing", type=Path, help="可选耗时 sidecar JSON")
    parser.add_argument("--report-out", type=Path, help="可选：将报告写为 JSON")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    if not args.ground_truth or not args.prediction:
        parser.error("需要 --ground-truth 与 --prediction，或使用 --self-test")

    gt = json.loads(args.ground_truth.read_text(encoding="utf-8"))
    prediction = json.loads(args.prediction.read_text(encoding="utf-8"))
    timing = json.loads(args.timing.read_text(encoding="utf-8")) if args.timing else None
    report = compute_metrics(gt, prediction, timing)
    print(format_report(report))
    if args.report_out:
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n报告已写入: {args.report_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
