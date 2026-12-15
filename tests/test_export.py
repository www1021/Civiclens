"""OCR 结果导出模块测试（P3 第 5 条）：Markdown / JSON / XLSX / 可搜索 PDF。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd
from PIL import Image

from city_data_governance.vision.export import (
    markdown_from_files,
    schema_from_files,
    write_blocks_xlsx,
    write_searchable_pdf,
)

BLOCKS_A = [
    {"block_id": "l0", "type": "paragraph", "text": "你好", "bbox": [0, 0, 10, 10],
     "confidence": 0.9, "low_confidence": False, "reading_order": 1, "source": "ocr"},
    {"block_id": "l1", "type": "paragraph", "text": "低置信文本", "bbox": [0, 10, 10, 20],
     "confidence": 0.3, "low_confidence": True, "reading_order": 2, "source": "ocr"},
]
FILES = [
    {"filename": "a.png", "blocks": BLOCKS_A},
    {"filename": "b.png", "blocks": [], "full_text": "整页文本兜底"},
]


class MarkdownExportTest(unittest.TestCase):
    def test_markdown_sections_and_flags(self):
        md = markdown_from_files(FILES)
        self.assertIn("# 文档识别结果", md)
        self.assertIn("## a.png", md)
        self.assertIn("你好", md)
        self.assertIn("[低置信]", md)

    def test_markdown_full_text_fallback(self):
        md = markdown_from_files(FILES)
        self.assertIn("整页文本兜底", md)


class SchemaExportTest(unittest.TestCase):
    def test_schema_structure(self):
        schema = schema_from_files(FILES, {"a.png": (100, 200), "b.png": (50, 50)}, document_id="t1")
        self.assertEqual(schema["schema_version"], "0.1.0")
        self.assertEqual(schema["document_id"], "t1")
        self.assertEqual(len(schema["pages"]), 2)
        page0 = schema["pages"][0]
        self.assertEqual(page0["coordinate_space"], "original_pixel")
        self.assertEqual((page0["width"], page0["height"]), (100, 200))
        self.assertEqual(len(page0["blocks"]), 2)
        self.assertEqual(page0["blocks"][1]["confidence"], 0.3)


class XlsxExportTest(unittest.TestCase):
    def test_xlsx_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_blocks_xlsx(FILES, Path(tmp) / "blocks.xlsx")
            df = pd.read_excel(path)
            self.assertEqual(len(df), 2)  # a.png 两个 block；b.png 无 block
            self.assertEqual(df.iloc[1]["文本"], "低置信文本")
            self.assertEqual(df.iloc[1]["低置信"], "是")


class SearchablePdfTest(unittest.TestCase):
    def test_pdf_has_searchable_text_layer(self):
        from pypdf import PdfReader

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            img_path = tmp / "page.png"
            Image.new("RGB", (120, 80), "white").save(img_path)
            pdf_path = write_searchable_pdf([str(img_path)], [FILES[0]], tmp / "out.pdf")

            self.assertTrue(pdf_path.endswith(".pdf"))
            text = PdfReader(pdf_path).pages[0].extract_text()
            self.assertIn("你好", text)
            self.assertIn("低置信文本", text)


class PathSanitizeTest(unittest.TestCase):
    """上传/任务名拼路径前必须挡住目录跳转。"""

    def test_dot_segments_become_placeholder(self):
        from city_data_governance.exporter import sanitize_path_part

        self.assertEqual(sanitize_path_part(".."), "未命名")
        self.assertEqual(sanitize_path_part("."), "未命名")
        self.assertEqual(sanitize_path_part("..."), "未命名")

    def test_separators_are_replaced(self):
        from city_data_governance.exporter import sanitize_path_part

        for raw in ("../etc/passwd", "a/b", "a\\b", "C:\\tmp\\x"):
            safe = sanitize_path_part(raw)
            self.assertNotIn("/", safe)
            self.assertNotIn("\\", safe)
            self.assertNotEqual(safe, "..")

    def test_keep_ext_preserves_suffix_but_sanitizes_stem(self):
        from city_data_governance.exporter import sanitize_path_part

        self.assertEqual(sanitize_path_part("..", keep_ext=True), "未命名")
        self.assertEqual(sanitize_path_part("../a.pdf", keep_ext=True), "a.pdf")


if __name__ == "__main__":
    unittest.main()
