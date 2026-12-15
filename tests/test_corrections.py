"""修正留痕测试：保存/查询、upsert 保留原值、操作人时间留痕。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server.corrections as corrections
import server.database as database_module


class BlockCorrectionsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-corr-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def test_save_and_list(self):
        saved = corrections.save_block_corrections("task1", [
            {"filename": "a.png", "block_id": "l0", "original_text": "错字", "corrected_text": "正确"},
        ], "alice")
        self.assertEqual(saved, 1)
        rows = corrections.list_block_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_text"], "错字")
        self.assertEqual(rows[0]["corrected_text"], "正确")
        self.assertEqual(rows[0]["operator"], "alice")
        self.assertTrue(rows[0]["corrected_at"])

    def test_upsert_keeps_original_and_updates_latest(self):
        corrections.save_block_corrections("task1", [
            {"filename": "a.png", "block_id": "l0", "original_text": "原始", "corrected_text": "改1"},
        ], "alice")
        corrections.save_block_corrections("task1", [
            {"filename": "a.png", "block_id": "l0", "original_text": "原始", "corrected_text": "改2"},
        ], "bob")
        rows = corrections.list_block_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_text"], "原始")
        self.assertEqual(rows[0]["corrected_text"], "改2")
        self.assertEqual(rows[0]["operator"], "bob")

    def test_empty_list(self):
        self.assertEqual(corrections.list_block_corrections("nonexistent"), [])


class ClassificationCorrectionsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-clscorr-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def test_save_and_list(self):
        saved = corrections.save_classification_corrections("task1", [
            {"filename": "a.png", "original_department": "原部门", "corrected_department": "新部门",
             "original_topic_name": "原主题", "corrected_topic_name": "新主题"},
        ], "alice")
        self.assertEqual(saved, 1)
        rows = corrections.list_classification_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_department"], "原部门")
        self.assertEqual(rows[0]["corrected_department"], "新部门")
        self.assertEqual(rows[0]["operator"], "alice")

    def test_upsert_keeps_original(self):
        corrections.save_classification_corrections("task1", [
            {"filename": "a.png", "original_department": "原始", "corrected_department": "改1",
             "original_topic_name": "T", "corrected_topic_name": "T1"},
        ], "alice")
        corrections.save_classification_corrections("task1", [
            {"filename": "a.png", "original_department": "不应覆盖", "corrected_department": "改2",
             "original_topic_name": "不应覆盖", "corrected_topic_name": "T2"},
        ], "bob")
        rows = corrections.list_classification_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_department"], "原始")
        self.assertEqual(rows[0]["corrected_department"], "改2")
        self.assertEqual(rows[0]["operator"], "bob")

    def test_empty(self):
        self.assertEqual(corrections.list_classification_corrections("nonexistent"), [])


class TableCellCorrectionsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-cellcorr-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def test_save_and_list(self):
        saved = corrections.save_table_cell_corrections("task1", [
            {"filename": "a.png", "table_index": 0, "cell_index": 2,
             "original_text": "原", "corrected_text": "改"},
        ], "alice")
        self.assertEqual(saved, 1)
        rows = corrections.list_table_cell_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_text"], "原")
        self.assertEqual(rows[0]["corrected_text"], "改")
        self.assertEqual(rows[0]["operator"], "alice")

    def test_upsert_keeps_original(self):
        corrections.save_table_cell_corrections("task1", [
            {"filename": "a.png", "table_index": 1, "cell_index": 3,
             "original_text": "原始", "corrected_text": "改1"},
        ], "alice")
        corrections.save_table_cell_corrections("task1", [
            {"filename": "a.png", "table_index": 1, "cell_index": 3,
             "original_text": "不应覆盖", "corrected_text": "改2"},
        ], "bob")
        rows = corrections.list_table_cell_corrections("task1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["original_text"], "原始")
        self.assertEqual(rows[0]["corrected_text"], "改2")
        self.assertEqual(rows[0]["operator"], "bob")

    def test_empty(self):
        self.assertEqual(corrections.list_table_cell_corrections("nonexistent"), [])


if __name__ == "__main__":
    unittest.main()
