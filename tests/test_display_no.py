"""展示用批次编号 ``display_no`` 的测试（2026-11-15，方案 B）。

编号格式 ``YYYYMMDD-NNN``，只用于界面展示与口头沟通；主键 ``job_id`` 仍是
数据库主键 / 目录名 / ZIP 文件名前缀 / 下载 URL 段，一个字符都不改。
"""

from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from city_data_governance import exporter
from server import database as database_module
from server import store


class DisplayNoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-display-no-")
        self.db_patch = mock.patch.object(
            database_module, "DB_PATH", Path(self._tmp.name) / "test.db"
        )
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def _jobs(self) -> dict[str, str]:
        with database_module.get_conn() as conn:
            return {
                row["job_id"]: row["display_no"]
                for row in conn.execute("SELECT job_id, display_no FROM jobs")
            }

    def test_format_and_daily_sequence(self):
        nos = [store.record_job(f"job-{i}", "alice", [], "") for i in range(3)]
        for no in nos:
            self.assertRegex(no, r"^\d{8}-\d{3}$")
        day = nos[0][:8]
        self.assertEqual(nos, [f"{day}-001", f"{day}-002", f"{day}-003"])
        # 主键完全不变：展示编号只是新增的一列
        self.assertEqual(set(self._jobs()), {"job-0", "job-1", "job-2"})

    def test_cross_day_resets_and_same_day_continues(self):
        a = store.record_job("a", "alice", [], "", created_at="2026-01-01T09:00:00+08:00")
        b = store.record_job("b", "alice", [], "", created_at="2026-01-02T09:00:00+08:00")
        c = store.record_job("c", "alice", [], "", created_at="2026-01-01T10:00:00+08:00")
        self.assertEqual([a, b, c], ["20260101-001", "20260102-001", "20260101-002"])

    def test_reuse_keeps_number_uploader_and_created_at(self):
        first = store.record_job("same", "alice", [{"filename": "a"}], "",
                                 created_at="2026-05-06T08:00:00+08:00")
        second = store.record_job("same", "bob", [{"filename": "a"}], "")
        third = store.record_job("other", "bob", [], "",
                                 created_at="2026-05-06T09:00:00+08:00")
        self.assertEqual(first, second, "重跑分类/保存修正不能换编号，也不能消耗新序号")
        self.assertEqual(third, "20260506-002")
        with database_module.get_conn() as conn:
            row = conn.execute("SELECT uploader, created_at FROM jobs WHERE job_id='same'").fetchone()
        self.assertEqual(row["uploader"], "alice", "复用时不能把批次转移到别人名下")
        self.assertTrue(row["created_at"].startswith("2026-05-06T08"))

    def test_concurrent_allocations_are_unique(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            nos = list(pool.map(
                lambda i: store.record_job(f"c{i}", "alice", [], ""), range(16)
            ))
        self.assertEqual(len(nos), 16)
        self.assertEqual(len(set(nos)), 16, "并发上传不能拿到同一个批次编号")
        day = nos[0][:8]
        self.assertEqual(sorted(nos), [f"{day}-{i:03d}" for i in range(1, 17)])

    def test_backfill_old_rows_is_idempotent(self):
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO jobs (job_id, created_at, uploader, file_count, zip_path) "
                "VALUES (?, ?, ?, ?, ?)",
                ("legacy", "2026-03-04T10:00:00+08:00", "", 0, ""),
            )
        database_module.init_db()
        self.assertEqual(self._jobs()["legacy"], "20260304-001")

        # 再跑一次不能重新编号，也不能让序号表回退
        database_module.init_db()
        self.assertEqual(self._jobs()["legacy"], "20260304-001")
        fresh = store.record_job("new", "alice", [], "", created_at="2026-03-04T11:00:00+08:00")
        self.assertEqual(fresh, "20260304-002", "新批次必须接着历史序号，不能回到 001")

    def test_list_and_get_job_expose_display_no(self):
        no = store.record_job("visible", "alice", [], "")
        self.assertEqual(store.list_jobs()[0]["display_no"], no)
        self.assertEqual(store.get_job("visible")["job"]["display_no"], no)

    def test_bad_created_at_still_produces_valid_number(self):
        no = store.record_job("odd", "alice", [], "", created_at="not-a-date")
        self.assertRegex(no, r"^\d{8}-\d{3}$")

    def test_download_label_uses_display_no_with_internal_fallback(self):
        from server import app as app_module

        no = store.record_job("dl", "alice", [], "")
        self.assertEqual(app_module._download_label("dl"), no)
        self.assertEqual(app_module._download_label("missing"), "missing",
                         "查不到编号时回退内部 ID，不能让下载失败")


class ExportDirCollisionTest(unittest.TestCase):
    """job_id 同时是目录名：占用时重试，避免 INSERT OR IGNORE 静默合并两个批次。"""

    def test_retries_when_directory_already_taken(self):
        with tempfile.TemporaryDirectory(prefix="civiclens-export-") as tmp:
            root = Path(tmp)
            taken = "deadbeef1234"
            (root / taken).mkdir()
            with mock.patch.object(exporter.uuid, "uuid4") as fake:
                fake.side_effect = [
                    SimpleNamespace(hex=taken),
                    SimpleNamespace(hex="cafebabe5678"),
                ]
                info = exporter.create_export_zip([], root)
            self.assertEqual(info["job_id"], "cafebabe5678")
            self.assertTrue((root / "cafebabe5678" / "manifest.json").exists())

    def test_explicit_job_id_still_reuses_directory(self):
        with tempfile.TemporaryDirectory(prefix="civiclens-export-") as tmp:
            root = Path(tmp)
            first = exporter.create_export_zip([], root, job_id="reuse-me")
            second = exporter.create_export_zip([], root, job_id="reuse-me")
            self.assertEqual(first["job_id"], second["job_id"])
            self.assertTrue((root / "reuse-me" / "manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
