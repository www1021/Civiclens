from __future__ import annotations

import unittest

from scripts.pdf_to_parse import TEXT_THRESHOLD, classify_page


class PdfToParseTest(unittest.TestCase):
    def test_classify_text_page(self):
        self.assertEqual(classify_page("测试" * 20), "text")

    def test_classify_scan_page(self):
        self.assertEqual(classify_page(""), "scan")
        self.assertEqual(classify_page("   "), "scan")
        self.assertEqual(classify_page("短"), "scan")

    def test_threshold_boundary(self):
        self.assertEqual(classify_page("字" * TEXT_THRESHOLD), "text")
        self.assertEqual(classify_page("字" * (TEXT_THRESHOLD - 1)), "scan")


if __name__ == "__main__":
    unittest.main()
