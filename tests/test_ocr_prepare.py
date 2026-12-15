"""OCR 预处理编排测试（P1 第 1.2 项）：策略、降级、坐标一致性。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from city_data_governance.vision import ocr_prepare, preprocessing

IMAGE = Path(__file__).resolve().parents[1] / "docs" / "vision_baseline" / "synthetic" / "synthetic_gov_form_001.png"


class PrepareOcrInputTest(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.get("CITY_OCR_PREPROCESS")
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-prep-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        if self._env is None:
            os.environ.pop("CITY_OCR_PREPROCESS", None)
        else:
            os.environ["CITY_OCR_PREPROCESS"] = self._env
        self._tmp.cleanup()

    def test_off_mode_skips(self):
        os.environ["CITY_OCR_PREPROCESS"] = "off"
        result = ocr_prepare.prepare_ocr_input(str(IMAGE), self.root)
        self.assertEqual(result["used"], "original")
        self.assertEqual(result["ocr_path"], str(IMAGE))
        self.assertFalse(result["preprocess"]["applied"])
        self.assertEqual(result["reason"], "disabled")

    def test_cv2_unavailable_degrades(self):
        os.environ["CITY_OCR_PREPROCESS"] = "auto"
        with mock.patch.object(preprocessing, "cv2_available", return_value=False):
            result = ocr_prepare.prepare_ocr_input(str(IMAGE), self.root)
        self.assertEqual(result["used"], "original")
        self.assertEqual(result["reason"], "cv2_unavailable")
        self.assertFalse(result["preprocess"]["available"])

    def test_preprocess_failure_does_not_raise(self):
        os.environ["CITY_OCR_PREPROCESS"] = "auto"
        with mock.patch.object(preprocessing, "preprocess", side_effect=RuntimeError("boom")):
            result = ocr_prepare.prepare_ocr_input(str(IMAGE), self.root)
        self.assertEqual(result["used"], "original")
        self.assertIn("preprocess_failed", result["reason"])

    def test_real_preprocess_keeps_coordinates_consistent(self):
        if not IMAGE.exists() or not preprocessing.cv2_available():
            self.skipTest("需要合成样本与 cv2")
        os.environ["CITY_OCR_PREPROCESS"] = "auto"
        local = self.root / IMAGE.name
        local.write_bytes(IMAGE.read_bytes())
        result = ocr_prepare.prepare_ocr_input(str(local), self.root)
        self.assertTrue(result["preprocess"]["available"])
        meta = result["preprocess"]
        self.assertIsInstance(meta["original_image"], str)
        if result["used"] == "processed":
            self.assertTrue(Path(result["ocr_path"]).exists())
            self.assertTrue(meta["applied"])
            self.assertTrue(meta["operations"])
            self.assertEqual(meta["processed_image"], f"preprocess/{Path(result['ocr_path']).name}")
            self.assertGreater(result["width"], 0)
            self.assertGreater(result["height"], 0)
        else:
            self.assertEqual(result["ocr_path"], str(local))
            self.assertFalse(meta["applied"])

    def test_mode_env_fallback(self):
        os.environ["CITY_OCR_PREPROCESS"] = "bogus"
        self.assertEqual(ocr_prepare.mode(), "auto")
        os.environ["CITY_OCR_PREPROCESS"] = "full"
        self.assertEqual(ocr_prepare.mode(), "full")


class AutoEnhanceTest(unittest.TestCase):
    def test_white_page_not_enhanced(self):
        """白底正常公文亮度 >200，不应被当成过曝而灰度化/CLAHE。"""
        if not IMAGE.exists() or not preprocessing.cv2_available():
            self.skipTest("需要合成样本与 cv2")
        with tempfile.TemporaryDirectory() as tmp:
            info = preprocessing.preprocess(
                str(IMAGE), tmp, auto_orient=True, detect_document=False,
                auto_enhance=True,
            )
        self.assertIn("overexposed", info["quality"]["warnings"])
        self.assertNotIn("enhance", info["operations"])


if __name__ == "__main__":
    unittest.main()
