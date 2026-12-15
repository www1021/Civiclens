from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from city_data_governance.vision.preprocessing import (
    ImagePreprocessor,
    cv2_available,
    four_point_transform,
    order_points,
    preprocess,
    quality_warnings,
)


def _corners_close(a, b, tol=25.0) -> bool:
    """比较两组 4 角点是否逐点接近（顺序已对齐）。"""
    for (x1, y1), (x2, y2) in zip(order_points(a), order_points(b)):
        if ((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 > tol:
            return False
    return True


class QualityWarningsTest(unittest.TestCase):
    def test_blurry_warning(self):
        self.assertIn("blurry", quality_warnings(blur=30, brightness=120))

    def test_underexposed(self):
        self.assertIn("underexposed", quality_warnings(blur=100, brightness=40))

    def test_overexposed(self):
        self.assertIn("overexposed", quality_warnings(blur=100, brightness=220))

    def test_no_warning(self):
        self.assertEqual(quality_warnings(blur=100, brightness=120), [])

    def test_overexposed_takes_priority(self):
        self.assertEqual(quality_warnings(blur=100, brightness=250), ["overexposed"])


class OrderPointsTest(unittest.TestCase):
    def test_orders_corners(self):
        # 故意打乱顺序输入
        shuffled = [[10, 10], [90, 10], [90, 60], [10, 60]]  # tl, tr, br, bl
        result = order_points([shuffled[2], shuffled[0], shuffled[3], shuffled[1]])
        self.assertEqual(result, [[10.0, 10.0], [90.0, 10.0], [90.0, 60.0], [10.0, 60.0]])


class DegradedNoCv2Test(unittest.TestCase):
    """cv2 缺失时的降级路径——用 mock 强制，任何环境均可运行。"""

    def test_preprocess_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            from PIL import Image
            path = Path(tmp) / "doc.jpg"
            Image.new("RGB", (100, 200), "white").save(path)

            with mock.patch("city_data_governance.vision.preprocessing._load_cv2", return_value=None):
                result = preprocess(str(path))

            self.assertFalse(result["cv2_available"])
            self.assertIn("cv2_unavailable", result["warnings"])
            self.assertIsNone(result["processed_image"])
            self.assertEqual(result["quality"]["blur_score"], None)
            # PIL 仍能读到原始尺寸
            self.assertEqual(result["original_width"], 100)
            self.assertEqual(result["original_height"], 200)


@unittest.skipUnless(cv2_available(), "cv2 not installed")
class Cv2IntegrationTest(unittest.TestCase):
    """需要 .venv-vision（cv2）环境的集成测试。"""

    @classmethod
    def setUpClass(cls):
        import cv2
        import numpy as np
        cls.cv2 = cv2
        cls.np = np

    def _paper_image(self, size=(800, 600), corners=None):
        """合成一张黑底 + 白色透视纸张（内含深色横线）的图，返回 (img, corners)。"""
        cv2, np = self.cv2, self.np
        corners = corners or [[120, 100], [680, 80], [760, 520], [80, 540]]
        img = np.zeros((size[1], size[0], 3), dtype=np.uint8)
        pts = np.asarray(corners, dtype=np.int32).reshape(-1, 1, 2)
        cv2.fillConvexPoly(img, pts, (255, 255, 255))
        for y in range(160, 520, 60):
            cv2.line(img, (150, y), (730, y - 10), (30, 30, 30), 4)
        return img, corners

    def test_detect_document_contour(self):
        from city_data_governance.vision.preprocessing import detect_document_contour

        img, corners = self._paper_image()
        gray = self.cv2.cvtColor(img, self.cv2.COLOR_BGR2GRAY)
        detected = detect_document_contour(gray, self.cv2)
        self.assertIsNotNone(detected)
        self.assertTrue(_corners_close(detected, corners), f"detected={detected} corners={corners}")

    def test_detect_skips_content_box(self):
        """内容框（如表格框）外部仍有文字时，不得误判为纸张边界。"""
        from city_data_governance.vision.preprocessing import detect_document_contour

        cv2, np = self.cv2, self.np
        img = np.ones((600, 800, 3), dtype=np.uint8) * 255
        # 中间一个大表格框（面积占比 > 阈值）
        cv2.rectangle(img, (100, 150), (700, 550), (0, 0, 0), 3)
        # 表格框外部（上方）模拟文字：深色横线
        for y in range(20, 120, 20):
            cv2.line(img, (100, y), (600, y), (0, 0, 0), 4)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        self.assertIsNone(detect_document_contour(gray, cv2))

    def test_four_point_transform_size(self):
        # 已知矩形 100x200 → 透视映射后应还原为 200 高 x 100 宽
        np = self.np
        rect = [[0, 0], [100, 0], [100, 200], [0, 200]]
        img = np.ones((400, 400, 3), dtype=np.uint8) * 255
        warped, _ = four_point_transform(img, rect, self.cv2)
        self.assertEqual((warped.shape[0], warped.shape[1]), (200, 100))

    def test_preprocess_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            img, corners = self._paper_image()
            path = Path(tmp) / "scan.jpg"
            self.cv2.imwrite(str(path), img)

            result = preprocess(str(path), out_dir=tmp)
            self.assertTrue(result["cv2_available"])
            self.assertTrue(result["document_detected"])
            self.assertIn("perspective", result["operations"])
            self.assertIsNotNone(result["transform_matrix"])
            self.assertIsNotNone(result["corners"])
            # 处理图已落盘
            self.assertIsNotNone(result["processed_image"])
            self.assertTrue(Path(result["processed_image"]).exists())

    def test_preprocess_no_document(self):
        # 纯白无边框图：应检测不到纸张，document_detected=False，且不落盘处理图
        np = self.np
        blank = np.ones((400, 400, 3), dtype=np.uint8) * 255
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blank.jpg"
            self.cv2.imwrite(str(path), blank)
            result = preprocess(str(path), out_dir=tmp)
            self.assertFalse(result["document_detected"])
            self.assertIn("document_not_detected", result["warnings"])
            self.assertIsNone(result["processed_image"])


if __name__ == "__main__":
    unittest.main()
