"""任务清理策略测试（P6 · 任务清理策略）。

核心是验证那条硬规则：**有人工痕迹的任务永不删除**。
测试用临时目录 + 临时 SQLite，**不碰真实数据**，也不实际删任何仓库文件。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import server.database as database_module
from server import retention


def _aged(path: Path, days: int) -> None:
    """把路径的 mtime 往回拨 days 天（不依赖 sleep）。"""
    ts = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    import os

    os.utime(path, (ts, ts))


def _mk(root: Path, name: str, days: int, content: bytes = b"x" * 2048) -> Path:
    """建测试产物。名字以 ``/`` 结尾表示目录，否则是文件。

    目录也会写入 ``content``（放进一个内部文件）——否则建出来是 0 字节，
    配额相关用例就永远触发不了（曾因此让一个用例假通过）。
    """
    p = root / name
    if name.endswith("/"):
        p.mkdir(parents=True, exist_ok=True)
        if content:
            (p / "payload.bin").write_bytes(content)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
    _aged(p, days)
    return p


class PlanCleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-retention-")
        self.root = Path(self.tmp.name)
        self.db = self.root / "test.db"
        self.db_patch = mock.patch.object(database_module, "DB_PATH", self.db)
        self.db_patch.start()
        from server.database import init_db

        init_db()
        # 默认无任何人工痕迹
        self.protect_patch = mock.patch.object(retention, "protected_task_ids", return_value=set())
        self.protect_patch.start()

    def tearDown(self):
        self.protect_patch.stop()
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_nothing_deleted_without_apply(self):
        _mk(self.root, "uploads_old/", days=90)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(len(plan.removable), 1)
        # 计划阶段不碰文件
        self.assertTrue((self.root / "uploads_old").exists())

    def test_old_unprotected_is_removable(self):
        _mk(self.root, "uploads_old/", days=90)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual([i["name"] for i in plan.removable], ["uploads_old"])

    def test_within_protection_window_kept(self):
        """保护期内（默认 7 天）不删——给「刚传错」留反悔窗口。"""
        _mk(self.root, "uploads_fresh", days=2)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(plan.removable, [])
        self.assertIn("uploads_fresh", plan.protected_dirs)

    def test_between_protect_and_expire_kept(self):
        """未超删龄（30 天）也不删。"""
        _mk(self.root, "uploads_mid", days=15)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(plan.removable, [])

    def test_protected_dir_never_removable(self):
        """**核心规则**：有人工痕迹的任务永不进入可删列表。"""
        _mk(self.root, "job_with_edits/", days=90)
        self.protect_patch.stop()
        patch = mock.patch.object(retention, "protected_task_ids",
                                 return_value={"job_with_edits"})
        patch.start()
        self.addCleanup(patch.stop)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(plan.removable, [])
        self.assertIn("job_with_edits", plan.protected_dirs)
        self.assertIn("job_with_edits", plan.stale_dirs)

    def test_old_protected_counted_separately(self):
        _mk(self.root, "kept_a", days=90)
        _mk(self.root, "kept_b", days=200)
        self.protect_patch.stop()
        patch = mock.patch.object(retention, "protected_task_ids",
                                 return_value={"kept_a", "kept_b"})
        patch.start()
        self.addCleanup(patch.stop)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(plan.removable, [])
        self.assertIn("kept_a", plan.protected_dirs)
        self.assertIn("kept_b", plan.protected_dirs)

    def test_zip_artifacts_included(self):
        _mk(self.root, "abc_classified.zip", days=90)
        plan = retention.plan_cleanup(self.root)
        self.assertIn("abc_classified.zip", [i["name"] for i in plan.removable])

    def test_protected_zip_kept(self):
        _mk(self.root, "job1_classified.zip", days=90)
        self.protect_patch.stop()
        patch = mock.patch.object(retention, "protected_task_ids", return_value={"job1"})
        patch.start()
        self.addCleanup(patch.stop)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual(plan.removable, [])

    def test_missing_root_is_graceful(self):
        plan = retention.plan_cleanup(self.root / "nope")
        self.assertEqual(plan.removable, [])
        self.assertTrue(plan.notes)

    def test_sorted_oldest_first(self):
        _mk(self.root, "uploads_newer/", days=60)
        _mk(self.root, "uploads_older/", days=120)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual([i["name"] for i in plan.removable], ["uploads_older", "uploads_newer"])


class RunCleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-retention-run-")
        self.root = Path(self.tmp.name)
        patch = mock.patch.object(retention, "protected_task_ids", return_value=set())
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_run_deletes_and_reports(self):
        _mk(self.root, "uploads_a/", days=90)
        _mk(self.root, "uploads_b/", days=90)
        plan = retention.plan_cleanup(self.root)
        result = retention.run_cleanup(plan)
        self.assertEqual(result["deleted_count"], 2)
        self.assertFalse((self.root / "uploads_a").exists())

    def test_quota_widens_set_when_not_yet_over_retention_age(self):
        """超配额时**放宽删龄**：未超 30 天但已过保护期的项也会纳入可删。"""
        # b 更旧（20 天），a 较新（10 天）；两者都未超 30 天删龄
        _mk(self.root, "uploads_b/", days=20, content=b"x" * 3_000_000)
        _mk(self.root, "uploads_a/", days=10, content=b"x" * 3_000_000)
        # 不给配额：按保留窗口一项都不可删
        self.assertEqual(retention.plan_cleanup(self.root).removable, [])
        # 给 4MB 配额：6MB 超出 → 纳入**最旧的** b 补足
        plan = retention.plan_cleanup(self.root, max_total_mb=4)
        self.assertEqual([i["name"] for i in plan.removable], ["uploads_b"])
        self.assertTrue(any("超出配额" in n for n in plan.notes))

    def test_quota_never_touches_protected_even_when_over(self):
        """超配额也不动人工痕迹与保护期内项——配额只放宽删龄，不放宽保护。"""
        _mk(self.root, "keep_new/", days=1, content=b"x" * 3_000_000)   # 保护期内
        _mk(self.root, "keep_edited/", days=120, content=b"x" * 3_000_000)
        patch = mock.patch.object(retention, "protected_task_ids",
                                 return_value={"keep_edited"})
        patch.start()
        self.addCleanup(patch.stop)
        plan = retention.plan_cleanup(self.root, max_total_mb=1)
        self.assertEqual(plan.removable, [])
        self.assertIn("keep_new", plan.protected_dirs)
        self.assertIn("keep_edited", plan.protected_dirs)

    def test_quota_no_effect_when_within_budget(self):
        """未超配额时不影响保留窗口的结果。"""
        _mk(self.root, "uploads_old/", days=90, content=b"x" * 2_000_000)
        _mk(self.root, "uploads_mid/", days=15, content=b"x" * 2_000_000)
        plan = retention.plan_cleanup(self.root, max_total_mb=9999)
        self.assertEqual([i["name"] for i in plan.removable], ["uploads_old"])

    def test_single_failure_does_not_block_batch(self):
        _mk(self.root, "uploads_a/", days=90)
        _mk(self.root, "uploads_bad/", days=120)   # 更旧 → 先删，模拟它失败
        _mk(self.root, "uploads_c/", days=90)
        plan = retention.plan_cleanup(self.root)
        self.assertEqual([i["name"] for i in plan.removable],
                         ["uploads_bad", "uploads_a", "uploads_c"])
        real_rmtree = shutil.rmtree

        def flaky(path, *a, **kw):
            if "uploads_bad" in str(path):
                raise OSError("permission denied")
            return real_rmtree(path, *a, **kw)

        with mock.patch.object(retention.shutil, "rmtree", side_effect=flaky):
            result = retention.run_cleanup(plan)
        # 前一个失败不应阻断后面的删除
        self.assertEqual(result["deleted_count"], 2)
        self.assertFalse((self.root / "uploads_a").exists())
        self.assertFalse((self.root / "uploads_c").exists())
        self.assertTrue((self.root / "uploads_bad").exists())
        self.assertTrue(result["failed"])
        self.assertIn("permission denied", result["failed"][0]["error"])

    def test_already_missing_is_skipped(self):
        _mk(self.root, "uploads_gone/", days=90)
        plan = retention.plan_cleanup(self.root)
        shutil.rmtree(self.root / "uploads_gone")
        result = retention.run_cleanup(plan)
        self.assertEqual(result["deleted_count"], 0)
        self.assertEqual(result["failed"], [])


class ProtectedTaskIdsTest(unittest.TestCase):
    """真实 SQLite：验证受保护判定的每个数据来源都生效。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-retention-db-")
        self.db = Path(self.tmp.name) / "test.db"
        self.db_patch = mock.patch.object(database_module, "DB_PATH", self.db)
        self.db_patch.start()
        from server.database import get_conn, init_db

        init_db()
        self.conn = get_conn()

    def tearDown(self):
        self.conn.close()
        self.db_patch.stop()
        self.tmp.cleanup()

    def _insert(self, sql: str, *args) -> None:
        self.conn.execute(sql, args)
        self.conn.commit()

    def test_empty_db_protects_nothing(self):
        self.assertEqual(retention.protected_task_ids(), set())

    def test_block_correction_protects(self):
        self._insert(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at) "
            "VALUES ('t1','ocr_parse','succeeded','2026-01-01')")
        self._insert(
            "INSERT INTO block_corrections (task_id, filename, block_id, original_text, "
            "corrected_text, operator) VALUES ('t1','a.png','l0','x','y','admin')")
        self.assertIn("t1", retention.protected_task_ids())

    def test_field_annotation_protects(self):
        self._insert(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at) "
            "VALUES ('t2','ocr_parse','succeeded','2026-01-01')")
        self._insert(
            "INSERT INTO field_annotations (task_id, filename, field_name, field_value) "
            "VALUES ('t2','a.png','department','某局')")
        self.assertIn("t2", retention.protected_task_ids())

    def test_pending_review_protects(self):
        self._insert("INSERT INTO jobs (job_id, created_at) VALUES ('j1','2026-01-01')")
        self._insert(
            "INSERT INTO job_items (job_id, filename, review_status) "
            "VALUES ('j1','a.png','待复核')")
        self.assertIn("j1", retention.protected_task_ids())

    def test_archived_review_not_protected_by_status(self):
        """已归档的不因复核状态被保护（它只可能被人工痕迹保护）。"""
        self._insert("INSERT INTO jobs (job_id, created_at) VALUES ('j2','2026-01-01')")
        self._insert(
            "INSERT INTO job_items (job_id, filename, review_status) "
            "VALUES ('j2','a.png','已归档')")
        self.assertNotIn("j2", retention.protected_task_ids())

    def test_running_task_protects(self):
        self._insert(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at) "
            "VALUES ('t3','ocr_parse','processing','2026-01-01')")
        self.assertIn("t3", retention.protected_task_ids())

    def test_queued_task_protects(self):
        self._insert(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at) "
            "VALUES ('t4','ocr_parse','queued','2026-01-01')")
        self.assertIn("t4", retention.protected_task_ids())


class CleanupDbRecordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-retention-db2-")
        self.db = Path(self.tmp.name) / "test.db"
        self.db_patch = mock.patch.object(database_module, "DB_PATH", self.db)
        self.db_patch.start()
        from server.database import get_conn, init_db

        init_db()
        self.conn = get_conn()
        old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat(timespec="seconds")
        self.conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at, result_json) "
            "VALUES ('old_ok','ocr_parse','succeeded',?,'{}')", (old,))
        self.conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at, result_json) "
            "VALUES ('old_running','ocr_parse','processing',?,'{}')", (old,))
        self.conn.execute(
            "INSERT INTO block_corrections (task_id, filename, block_id, original_text, "
            "corrected_text, operator) VALUES ('old_edit','a.png','l0','x','y','admin')")
        self.conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at, result_json) "
            "VALUES ('old_edit','ocr_parse','succeeded',?,'{}')", (old,))
        self.conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, created_at) "
            "VALUES ('recent','ocr_parse','succeeded','2099-01-01')")
        self.conn.commit()
        self.conn.close()

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_dry_run_deletes_nothing(self):
        with mock.patch.object(retention, "protected_task_ids", return_value=set()):
            result = retention.cleanup_db_records(keep_days=90, dry_run=True)
        self.assertEqual(result["deleted"], 0)
        self.assertGreaterEqual(result["candidates"], 1)
        from server.database import get_conn

        conn = get_conn()
        count = conn.execute("SELECT COUNT(*) FROM async_tasks").fetchone()[0]
        conn.close()
        self.assertEqual(count, 4)

    def test_protected_and_running_never_deleted(self):
        with mock.patch.object(retention, "protected_task_ids", return_value={"old_edit"}):
            result = retention.cleanup_db_records(keep_days=90, dry_run=False)
        from server.database import get_conn

        conn = get_conn()
        rows = {r[0] for r in conn.execute("SELECT task_id FROM async_tasks").fetchall()}
        conn.close()
        self.assertIn("old_edit", rows, "有人工痕迹的任务记录不能删")
        self.assertIn("old_running", rows, "进行中的任务记录不能删")
        self.assertIn("recent", rows, "未超保留期的不能删")
        self.assertNotIn("old_ok", rows)
        self.assertGreaterEqual(result["deleted"], 1)

    def test_recent_always_kept(self):
        with mock.patch.object(retention, "protected_task_ids", return_value=set()):
            retention.cleanup_db_records(keep_days=3650, dry_run=False)
        from server.database import get_conn

        conn = get_conn()
        count = conn.execute("SELECT COUNT(*) FROM async_tasks").fetchone()[0]
        conn.close()
        self.assertEqual(count, 4)


if __name__ == "__main__":
    unittest.main()