from __future__ import annotations

import unittest
from unittest import mock

from scripts import layout_analyze
from scripts.layout_analyze import LABEL_TO_TYPE, _NON_OCR_TYPES


class LayoutAnalyzeTest(unittest.TestCase):
    def test_label_to_type_mapping(self):
        self.assertEqual(LABEL_TO_TYPE["document_title"], "title")
        self.assertEqual(LABEL_TO_TYPE["paragraph_title"], "title")
        self.assertEqual(LABEL_TO_TYPE["text"], "paragraph")
        self.assertEqual(LABEL_TO_TYPE["table"], "table")
        self.assertEqual(LABEL_TO_TYPE["header"], "header")
        self.assertEqual(LABEL_TO_TYPE["footer"], "footer")
        self.assertEqual(LABEL_TO_TYPE["seal"], "stamp_candidate")
        self.assertEqual(LABEL_TO_TYPE["formula"], "formula")

    def test_unknown_label_not_in_mapping(self):
        self.assertNotIn("nonexistent_label", LABEL_TO_TYPE)

    def test_non_ocr_types(self):
        self.assertIn("image", _NON_OCR_TYPES)
        self.assertIn("stamp_candidate", _NON_OCR_TYPES)
        self.assertIn("formula", _NON_OCR_TYPES)

    def test_analyze_image_uses_shared_order_and_separates_confidence(self):
        """单图 CLI 用主流程的 order_regions；OCR 分与版面分互不覆盖。"""
        boxes = [
            {"label": "text", "score": 0.90, "bbox": [10, 10, 900, 50]},
            {"label": "table", "score": 0.95, "bbox": [0, 600, 900, 1900]},
            {"label": "text", "score": 0.92, "bbox": [10, 2000, 900, 2040]},
            {"label": "image", "score": 0.80, "bbox": [10, 100, 200, 300]},
        ]
        with mock.patch.object(layout_analyze, "detect_layout", return_value=boxes), \
                mock.patch.object(layout_analyze, "ocr_region",
                                  side_effect=[("标题", 0.41), ("表格文字", 0.99), ("页脚", 0.88)]):
            blocks = layout_analyze.analyze_image(None, None, "x.png")

        self.assertEqual([b["block_id"] for b in blocks], ["b0", "b3", "b1", "b2"])
        self.assertEqual([b["reading_order"] for b in blocks], [1, 2, 3, 4])
        title, image, table, _ = blocks
        self.assertEqual((title["confidence"], title["layout_confidence"]), (0.41, 0.90))
        self.assertEqual((table["confidence"], table["layout_confidence"]), (0.99, 0.95))
        self.assertEqual((image["confidence"], image["layout_confidence"]), (0.0, 0.80))
        self.assertNotIn("low_confidence", image, "无文字区域不应因 0.0 的 OCR 分被标低置信")
        self.assertTrue(title["low_confidence"], "有文字且 OCR 均分 0.41 应标低置信")


if __name__ == "__main__":
    unittest.main()
