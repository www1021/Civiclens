"""OCR 适配层测试：可选依赖降级 + RapidOCR 实际推理。"""

from __future__ import annotations

import unittest
from unittest import mock

from city_data_governance.vision.ocr import ocr_available, ocr_image


class OcrDegradedTest(unittest.TestCase):
    def test_ocr_image_degrades_when_unavailable(self):
        with mock.patch("city_data_governance.vision.ocr.ocr_available", return_value=False):
            result = ocr_image("/nonexistent.png")
        self.assertFalse(result["available"])
        self.assertEqual(result["block_count"], 0)
        self.assertEqual(result["full_text"], "")


@unittest.skipUnless(ocr_available(), "rapidocr 未安装")
class OcrIntegrationTest(unittest.TestCase):
    def test_ocr_synthetic_form(self):
        result = ocr_image("docs/vision_baseline/synthetic/synthetic_gov_form_001.png")
        self.assertTrue(result["available"])
        self.assertGreater(result["block_count"], 0)
        self.assertIn("虚构政务材料", result["full_text"])
        # 每个 block 含 bbox/confidence/reading_order 结构
        for block in result["blocks"]:
            self.assertEqual(len(block["bbox"]), 4)
            self.assertIsInstance(block["confidence"], float)


if __name__ == "__main__":
    unittest.main()
