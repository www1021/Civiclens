from __future__ import annotations

import unittest

from scripts.evaluate_vision_baseline import (
    cer,
    compute_metrics,
    edit_distance,
    normalize_field,
    page_text,
    run_self_test,
)


class VisionEvalHarnessTest(unittest.TestCase):
    def test_edit_distance_and_cer_basics(self):
        self.assertEqual(edit_distance("kitten", "sitting"), 3)
        self.assertEqual(edit_distance("甲乙丙丁", "甲乙X丁"), 1)
        self.assertAlmostEqual(cer("甲乙丙丁", "甲乙X丁"), 0.25, places=6)
        self.assertIsNone(cer("", "x"))

    def test_field_normalization_nfkc_and_whitespace(self):
        self.assertEqual(normalize_field(" ＡＢＣ "), "ABC")
        self.assertNotEqual(normalize_field("2026年1月1日"), normalize_field("2026年01月01日"))

    def test_cer_excludes_table_cells_and_images(self):
        blocks = [
            {"block_id": "t", "type": "title", "text": "标题", "reading_order": 1},
            {"block_id": "c", "type": "table_cell", "text": "单元格不应计入CER",
             "reading_order": 2, "table": {"row_index": 0, "column_index": 0}},
            {"block_id": "i", "type": "image", "text": "图片占位", "reading_order": 3},
            {"block_id": "p", "type": "paragraph", "text": "正文", "reading_order": 4},
        ]
        self.assertEqual(page_text(blocks), "标题\n正文")

    def _gt_with_cells_in_blocks(self):
        return {
            "dataset_id": "fixture",
            "pages": [{
                "image_file": "page.png",
                "capture_condition": "clean_scan",
                "blocks": [
                    {"block_id": "b1", "type": "title", "text": "申请表", "reading_order": 1},
                    {"block_id": "b2", "type": "paragraph", "text": "正文内容", "reading_order": 2},
                    {"block_id": "b3", "type": "table", "text": "", "reading_order": 3},
                    {"block_id": "b4", "type": "table_cell", "text": "序号", "reading_order": 4,
                     "table": {"row_index": 0, "column_index": 0}},
                    {"block_id": "b5", "type": "table_cell", "text": "事项", "reading_order": 5,
                     "table": {"row_index": 0, "column_index": 1}},
                ],
                "business_fields": {"department": "某单位"},
                "table": {"rows": 1, "columns": 2, "cells": [
                    {"row_index": 0, "column_index": 0, "text": "序号"},
                    {"row_index": 0, "column_index": 1, "text": "事项"},
                ]},
            }],
        }

    def _identity_prediction(self):
        def cell(bid, order, text, r, c):
            return {"block_id": bid, "type": "table_cell", "text": text, "bbox": [0, 0, 1, 1],
                    "confidence": 1.0, "reading_order": order, "source": "ocr",
                    "table": {"row_index": r, "column_index": c, "row_span": 1, "column_span": 1}}
        return {
            "document_id": "page.png",
            "source": {"media_type": "image/png", "sha256": "0" * 64, "original_name": "page.png"},
            "parser": {"name": "identity", "version": "0"},
            "pages": [{"page_number": 1, "width": 10, "height": 10,
                       "coordinate_space": "original_pixel", "blocks": [
                           {"block_id": "p1", "type": "title", "text": "申请表", "bbox": [0, 0, 1, 1],
                            "confidence": 1.0, "reading_order": 1, "source": "ocr"},
                           {"block_id": "p2", "type": "paragraph", "text": "正文内容", "bbox": [0, 0, 1, 1],
                            "confidence": 1.0, "reading_order": 2, "source": "ocr"},
                           cell("p3", 3, "序号", 0, 0),
                           cell("p4", 4, "事项", 0, 1),
                       ]}],
            "business_fields": {"department": "某单位"},
        }

    def test_identity_prediction_scores_perfect(self):
        report = compute_metrics(self._gt_with_cells_in_blocks(), [self._identity_prediction()])
        self.assertEqual(report["pages_with_prediction"], 1)
        self.assertAlmostEqual(report["ocr"]["cer_overall"], 0.0, places=6)
        self.assertAlmostEqual(report["fields"]["accuracy"], 1.0, places=6)
        self.assertAlmostEqual(report["table"]["cell_accuracy"], 1.0, places=6)

    def test_builtin_self_test_passes(self):
        self.assertEqual(run_self_test(), 0)


if __name__ == "__main__":
    unittest.main()
