from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.inventory_vision_samples import inventory


class P0VisionBaselineTest(unittest.TestCase):
    def test_inventory_reports_metadata_without_reading_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "page-01.png").write_bytes(b"not-decoded-image")
            (root / "material.pdf").write_bytes(b"pdf-placeholder")
            (root / "notes.txt").write_text("敏感正文不应被脚本读取", encoding="utf-8")
            (root / "ignored.bin").write_bytes(b"binary")

            result = inventory(root)

        self.assertEqual(result["total_files"], 4)
        self.assertEqual(result["document_files"], 3)
        self.assertEqual(result["image_files"], 1)
        self.assertEqual(result["pdf_files"], 1)
        self.assertEqual({row["extension"] for row in result["extensions"]}, {".bin", ".pdf", ".png", ".txt"})

    def test_parse_schema_is_valid_json_with_expected_contract(self):
        schema_path = Path(__file__).parents[1] / "docs" / "schemas" / "document-parse-result.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertIn("pages", schema["required"])
        self.assertEqual(schema["properties"]["schema_version"]["const"], "0.1.0")


if __name__ == "__main__":
    unittest.main()
