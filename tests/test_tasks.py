"""任务队列测试：状态机流转、进度上报、失败与重试、启动恢复。"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import server.database as database_module
import server.tasks as tasks


class TaskQueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-task-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    def _wait_terminal(self, task_id: str, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            task = tasks.get_task(task_id)
            if task["status"] in (tasks.STATUS_SUCCEEDED, tasks.STATUS_FAILED):
                return task
            time.sleep(0.05)
        raise AssertionError("任务未在超时内完成")

    def test_lifecycle_and_progress(self):
        def handler(params, progress):
            for i in range(1, 4):
                progress(i, 3)
            return {"ok": True, "n": len(params.get("paths", []))}

        tasks.register_handler("test_slow", handler)
        task_id = tasks.submit_task("test_slow", "alice", {"paths": ["/tmp/a.pdf"]})

        task = self._wait_terminal(task_id)
        self.assertEqual(task["status"], tasks.STATUS_SUCCEEDED)
        self.assertEqual(task["progress_current"], 3)
        self.assertEqual(task["progress_total"], 3)
        self.assertEqual(task["result"], {"ok": True, "n": 1})
        self.assertEqual(task["owner"], "alice")

    def test_success_forces_progress_full(self):
        """handler 提前返回也必须 100%：旧实现会留下「成功 + 98%」的矛盾状态。"""
        def handler(params, progress):
            progress(4, 5, "逐页识别 4/4")
            return {"ok": True}

        tasks.register_handler("test_short", handler)
        task_id = tasks.submit_task("test_short", "alice", {})
        task = self._wait_terminal(task_id)

        self.assertEqual(task["status"], tasks.STATUS_SUCCEEDED)
        self.assertEqual(task["progress_current"], task["progress_total"])
        self.assertEqual(task["progress_total"], 5)
        self.assertEqual(task["stage"], "完成")

    def test_stage_is_reported_with_progress(self):
        """阶段文案与进度同条 UPDATE：前端据此把收尾阶段切成不确定态。"""
        reached = threading.Event()
        release = threading.Event()

        def handler(params, progress):
            progress(1, 2, "逐页识别 1/1")
            progress(1, 2, "正在分析版面与表格结构")
            reached.set()
            release.wait(2)
            progress(2, 2, "整理解析结果")
            return {}

        tasks.register_handler("test_stage", handler)
        task_id = tasks.submit_task("test_stage", "alice", {})
        self.assertTrue(reached.wait(2))
        mid = tasks.get_task(task_id)
        self.assertEqual(mid["stage"], "正在分析版面与表格结构")
        self.assertEqual(mid["progress_current"], 1)
        release.set()
        self.assertEqual(self._wait_terminal(task_id)["stage"], "完成")

    def test_failure_records_error(self):
        def handler(params, progress):
            raise RuntimeError("boom")

        tasks.register_handler("test_fail", handler)
        task_id = tasks.submit_task("test_fail", "alice", {"paths": []})

        task = self._wait_terminal(task_id)
        self.assertEqual(task["status"], tasks.STATUS_FAILED)
        self.assertIn("boom", task["error"])

    def test_retry_recovers_after_failure(self):
        calls = {"n": 0}

        def handler(params, progress):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("first fail")
            return {"ok": True}

        tasks.register_handler("test_retry", handler)
        task_id = tasks.submit_task("test_retry", "alice", {"paths": []})

        self.assertEqual(self._wait_terminal(task_id)["status"], tasks.STATUS_FAILED)
        tasks.retry_task(task_id)
        task = self._wait_terminal(task_id)
        self.assertEqual(task["status"], tasks.STATUS_SUCCEEDED)
        self.assertEqual(task["result"], {"ok": True})

    def test_unknown_task_type_rejected(self):
        with self.assertRaises(ValueError):
            tasks.submit_task("nonexistent_type", "alice", {})

    def test_recover_marks_interrupted(self):
        tid = uuid.uuid4().hex
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, owner, created_at) "
                "VALUES (?, 'test', ?, 'alice', 'x')",
                (tid, tasks.STATUS_PROCESSING),
            )
        affected = tasks.recover_on_startup()
        self.assertGreaterEqual(affected, 1)
        self.assertEqual(tasks.get_task(tid)["status"], tasks.STATUS_FAILED)

    def test_list_tasks_filter_by_owner(self):
        def handler(params, progress):
            return {}

        tasks.register_handler("test_list", handler)
        tasks.submit_task("test_list", "alice", {})
        tasks.submit_task("test_list", "bob", {})
        # 等两个任务都完成
        deadline = time.time() + 5.0
        while time.time() < deadline:
            all_done = all(
                t["status"] in (tasks.STATUS_SUCCEEDED, tasks.STATUS_FAILED)
                for t in tasks.list_tasks(limit=100)
            )
            if all_done and len(tasks.list_tasks(limit=100)) == 2:
                break
            time.sleep(0.05)

        alice_tasks = tasks.list_tasks(owner="alice", limit=100)
        self.assertEqual(len(alice_tasks), 1)
        self.assertEqual(alice_tasks[0]["owner"], "alice")


if __name__ == "__main__":
    unittest.main()
