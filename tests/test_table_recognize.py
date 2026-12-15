from __future__ import annotations

import unittest

from scripts.table_recognize import quad_to_rect, structure_to_html


class TableRecognizeTest(unittest.TestCase):
    def test_quad_to_rect(self):
        quad = [19, 17, 1250, 19, 1250, 445, 19, 433]
        self.assertEqual(quad_to_rect(quad), [19.0, 17.0, 1250.0, 445.0])

    def test_structure_to_html_list(self):
        self.assertEqual(
            structure_to_html(["<html>", "<body>", "<td", ' colspan="2"', ">", "</td>", "</body>", "</html>"]),
            '<html><body><td colspan="2"></td></body></html>',
        )

    def test_structure_to_html_string(self):
        self.assertEqual(structure_to_html("<html></html>"), "<html></html>")


if __name__ == "__main__":
    unittest.main()
