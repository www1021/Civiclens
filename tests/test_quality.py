"""识别与分类质量指标测试（P3 第 6 条）：聚合 OCR 低置信 / 置信度 / 时延。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server.database as database_module
import server.quality as quality


class QualityMetricsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-quality-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def _insert_task(self, task_id, result_files):
        with database_module.get_conn() as conn:
            conn.execute(
                """
                INSERT INTO async_tasks
                    (task_id, task_type, status, params_json, result_json, owner,
                     created_at, started_at, finished_at)
                VALUES (?, 'ocr_parse', 'succeeded', '{}', ?, 'alice',
                        '2026-10-17T00:00:00', '2026-10-17T00:00:01', '2026-10-17T00:00:11')
                """,
                (task_id, json.dumps({"files": result_files}, ensure_ascii=False)),
            )

    def test_aggregates_ocr_quality(self):
        self._insert_task("t1", [
            {"filename": "a.png", "block_count": 4, "low_confidence_count": 2,
             "low_confidence_ratio": 0.5, "mean_confidence": 0.6},
            {"filename": "b.png", "block_count": 2, "low_confidence_count": 0,
             "low_confidence_ratio": 0.0, "mean_confidence": 0.9},
        ])
        metrics = quality.ocr_quality_metrics()
        self.assertEqual(metrics["task_count"], 1)
        self.assertEqual(metrics["file_count"], 2)
        self.assertEqual(metrics["total_blocks"], 6)
        self.assertEqual(metrics["low_confidence_blocks"], 2)
        self.assertAlmostEqual(metrics["low_confidence_block_ratio"], 2 / 6, places=4)
        self.assertEqual(metrics["mean_confidence"], 0.75)
        self.assertEqual(metrics["low_confidence_files"], 1)  # a.png 占比 0.5 ≥ 0.3
        self.assertAlmostEqual(metrics["avg_latency_seconds"], 10.0, places=1)

    def test_empty_state(self):
        metrics = quality.ocr_quality_metrics()
        self.assertEqual(metrics["task_count"], 0)
        self.assertEqual(metrics["file_count"], 0)
        self.assertEqual(metrics["mean_confidence"], 0.0)
        self.assertEqual(metrics["low_confidence_block_ratio"], 0.0)

    def test_ignores_failed_and_non_ocr_tasks(self):
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, owner, created_at) "
                "VALUES ('failed_ocr', 'ocr_parse', 'failed', 'alice', 'x')"
            )
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, owner, created_at) "
                "VALUES ('pdf_task', 'pdf_render', 'succeeded', 'alice', 'x')"
            )
        metrics = quality.ocr_quality_metrics()
        self.assertEqual(metrics["task_count"], 0)


if __name__ == "__main__":
    unittest.main()
