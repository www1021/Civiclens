"""标注工具后端测试：block 类型标注 + 文件级字段标注 + 金标准导出。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server.annotations as annotations
import server.database as database_module


class _DbTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-anno-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()


class BlockTypeAnnotationTest(_DbTest):
    def test_save_and_list_types(self):
        saved = annotations.save_block_types("t1", [
            {"filename": "a.png", "block_id": "l0", "corrected_type": "title"},
            {"filename": "a.png", "block_id": "l1", "corrected_type": "stamp_candidate"},
        ], "alice")
        self.assertEqual(saved, 2)
        rows = annotations.list_block_types("t1")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["corrected_type"], "title")
        self.assertEqual(rows[0]["operator"], "alice")

    def test_invalid_type_rejected(self):
        saved = annotations.save_block_types("t1", [
            {"filename": "a.png", "block_id": "l0", "corrected_type": "not_a_type"},
        ], "alice")
        self.assertEqual(saved, 0)


class FieldAnnotationTest(_DbTest):
    def test_save_and_list_fields(self):
        saved = annotations.save_field_annotations("t1", [
            {"filename": "a.png", "field_name": "department", "field_value": "某部门"},
            {"filename": "a.png", "field_name": "amount", "field_value": "100元"},
        ], "bob")
        self.assertEqual(saved, 2)
        rows = annotations.list_field_annotations("t1")
        self.assertEqual(len(rows), 2)

    def test_invalid_field_name_rejected(self):
        saved = annotations.save_field_annotations("t1", [
            {"filename": "a.png", "field_name": "hacker_field", "field_value": "x"},
        ], "alice")
        self.assertEqual(saved, 0)


class GroundTruthBuildTest(unittest.TestCase):
    def test_build_ground_truth_merges_annotations(self):
        files = [{
            "filename": "a.png",
            "blocks": [{
                "block_id": "l0", "type": "paragraph", "text": "原文",
                "bbox": [0, 0, 10, 10], "confidence": 0.9,
                "reading_order": 1, "source": "ocr",
            }],
        }]
        gt = annotations.build_ground_truth(
            task_id="t1",
            files=files,
            image_dims={"a.png": (100, 200)},
            corrections_map={("a.png", "l0"): "修正文本"},
            block_types_map={("a.png", "l0"): "title"},
            field_annotations_map={"a.png": {"department": "某部门", "amount": "100元"}},
        )
        self.assertEqual(gt["dataset_id"], "t1")
        self.assertEqual(gt["schema_version"], "0.1.0")
        page = gt["pages"][0]
        self.assertEqual((page["width"], page["height"]), (100, 200))
        self.assertEqual(page["coordinate_space"], "original_pixel")
        block = page["blocks"][0]
        self.assertEqual(block["text"], "修正文本")
        self.assertEqual(block["type"], "title")
        self.assertEqual(block["source"], "human")
        self.assertEqual(page["business_fields"], {"department": "某部门", "amount": "100元"})
        self.assertEqual(set(page["fields"]), {"department", "amount"})

    def test_build_ground_truth_without_annotations_keeps_ocr(self):
        files = [{
            "filename": "a.png",
            "blocks": [{
                "block_id": "l0", "type": "paragraph", "text": "原文",
                "bbox": [0, 0, 10, 10], "confidence": 0.9,
                "reading_order": 1, "source": "ocr",
            }],
        }]
        gt = annotations.build_ground_truth(
            task_id="t2", files=files, image_dims={"a.png": (50, 50)},
            corrections_map={}, block_types_map={}, field_annotations_map={},
        )
        block = gt["pages"][0]["blocks"][0]
        self.assertEqual(block["text"], "原文")
        self.assertEqual(block["source"], "ocr")
        self.assertEqual(gt["pages"][0]["business_fields"], {})


if __name__ == "__main__":
    unittest.main()
