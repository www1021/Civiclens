from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.inspect_public_doc_dataset import inspect, inspect_omnidocbench, inspect_xfund


class PublicDatasetInspectorTest(unittest.TestCase):
    def test_xfund_aggregate_does_not_return_text_or_identifiers(self):
        fixture = {
            "documents": [{
                "id": "private-document-id",
                "img": {"fname": "private-image.png"},
                "document": [
                    {"id": 0, "text": "PRIVATE TEXT", "label": "question", "linking": [[0, 1]], "words": [{"text": "secret"}]},
                    {"id": 1, "text": "PRIVATE VALUE", "label": "answer", "linking": [], "words": []},
                ],
            }]
        }
        result = inspect_xfund(fixture)
        encoded = json.dumps(result)
        self.assertEqual(result["documents"], 1)
        self.assertEqual(result["blocks"], 2)
        self.assertEqual(result["word_boxes"], 1)
        self.assertEqual(result["linking_entries"], 1)
        self.assertEqual(result["labels"], {"answer": 1, "question": 1})
        self.assertNotIn("PRIVATE", encoded)
        self.assertNotIn("private-document-id", encoded)
        self.assertNotIn("private-image.png", encoded)

    def test_omnidocbench_aggregate_does_not_return_text_or_paths(self):
        fixture = [{
            "page_info": {"page_no": 0, "image_path": "private/path.png"},
            "layout_dets": [
                {"category_type": "title", "text": "PRIVATE TITLE"},
                {"category_type": "table", "html": "PRIVATE TABLE"},
            ],
        }]
        result = inspect_omnidocbench(fixture)
        encoded = json.dumps(result)
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["blocks"], 2)
        self.assertEqual(result["categories"], {"table": 1, "title": 1})
        self.assertNotIn("PRIVATE", encoded)
        self.assertNotIn("private/path.png", encoded)

    def test_local_inspect_reads_only_annotation_json_and_reports_size(self):
        fixture = {"documents": [{"document": []}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "annotation.json"
            path.write_text(json.dumps(fixture), encoding="utf-8")
            result = inspect(path, "xfund")
        self.assertEqual(result["documents"], 1)
        self.assertGreater(result["input_bytes"], 0)

    def test_rejects_wrong_top_level_shapes(self):
        with self.assertRaises(ValueError):
            inspect_xfund([])
        with self.assertRaises(ValueError):
            inspect_omnidocbench({})


if __name__ == "__main__":
    unittest.main()
