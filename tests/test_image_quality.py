from __future__ import annotations

import unittest

from scripts.image_quality import quality_warnings


class ImageQualityTest(unittest.TestCase):
    def test_blurry_warning(self):
        self.assertIn("blurry", quality_warnings(blur=30, brightness=120))

    def test_underexposed(self):
        self.assertIn("underexposed", quality_warnings(blur=100, brightness=40))

    def test_overexposed(self):
        self.assertIn("overexposed", quality_warnings(blur=100, brightness=220))

    def test_no_warning(self):
        self.assertEqual(quality_warnings(blur=100, brightness=120), [])

    def test_overexposed_takes_priority_over_underexposed(self):
        self.assertEqual(quality_warnings(blur=100, brightness=250), ["overexposed"])


if __name__ == "__main__":
    unittest.main()
