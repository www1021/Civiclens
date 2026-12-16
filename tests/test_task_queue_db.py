"""多人在线队列测试：DB 抢占模式、幂等键、并发认领唯一性、租约回收、配额。"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import server.database as database_module
import server.tasks as tasks
from server import worker


class DbQueueTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-queue-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()
        # 默认切到 db 模式；清掉可能影响断言的上限类环境变量。
        self._env = mock.patch.dict(
            os.environ,
            {
                "CITY_TASK_QUEUE": "db",
                "CITY_MAX_ACTIVE_TASKS_PER_USER": "0",
                "CITY_MAX_DAILY_TASKS_PER_USER": "0",
                "CITY_MAX_QUEUE_DEPTH": "0",
                "CITY_TASK_MAX_ATTEMPTS": "3",
                "CITY_TASK_LEASE_SECONDS": "300",
            },
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self.db_patch.stop()
        self._tmp.cleanup()

    def _insert_processing(self, task_id: str, *, attempts: int, lease: str, max_attempts: int = 3):
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, owner, created_at, "
                "attempts, max_attempts, worker_id, lease_expires_at) "
                "VALUES (?, 'demo', ?, 'alice', '2026-12-16T10:00:00+08:00', ?, ?, 'w-dead', ?)",
                (task_id, tasks.STATUS_PROCESSING, attempts, max_attempts, lease),
            )


class DbQueueTest(DbQueueTestBase):
    def test_submit_does_not_execute_in_process(self):
        ran = {"n": 0}

        def handler(params, progress):
            ran["n"] += 1
            return {"ok": True}

        tasks.register_handler("demo", handler)
        task_id = tasks.submit_task("demo", "alice", {"x": 1})
        time.sleep(0.15)
        self.assertEqual(ran["n"], 0, "db 模式下 API 进程不应在本进程执行任务")
        self.assertEqual(tasks.get_task(task_id)["status"], tasks.STATUS_QUEUED)

        claimed = tasks.claim_next("w-1")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["task_id"], task_id)
        self.assertEqual(claimed["attempts"], 1)
        tasks.execute_claimed(claimed, "w-1")

        task = tasks.get_task(task_id)
        self.assertEqual(task["status"], tasks.STATUS_SUCCEEDED)
        self.assertEqual(task["result"], {"ok": True})
        self.assertEqual(task["worker_id"], "w-1")
        self.assertIsNone(tasks.claim_next("w-1"))

    def test_idempotency_key_returns_same_task(self):
        tasks.register_handler("demo", lambda params, progress: {})
        first = tasks.submit_task("demo", "alice", {}, idempotency_key="req-123")
        second = tasks.submit_task("demo", "alice", {}, idempotency_key="req-123")
        self.assertEqual(first, second)
        # 不同用户/不同键互不影响
        other_user = tasks.submit_task("demo", "bob", {}, idempotency_key="req-123")
        self.assertNotEqual(first, other_user)
        other_key = tasks.submit_task("demo", "alice", {}, idempotency_key="req-456")
        self.assertNotEqual(first, other_key)
        self.assertEqual(len(tasks.list_tasks(owner="alice", limit=10)), 2)

    def test_concurrent_claim_is_exclusive(self):
        tasks.register_handler("demo", lambda params, progress: {})
        total = 30
        for i in range(total):
            tasks.submit_task("demo", f"u{i % 5}", {"i": i})

        claimed_ids: list[str] = []
        lock = threading.Lock()

        def worker_loop(name: str):
            while True:
                task = tasks.claim_next(name)
                if not task:
                    return
                with lock:
                    claimed_ids.append(task["task_id"])

        threads = [threading.Thread(target=worker_loop, args=(f"w{i}",)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(claimed_ids), total)
        self.assertEqual(len(set(claimed_ids)), total, "同一任务不能被两个 worker 同时认领")

    def test_expired_lease_requeued_then_failed_when_exhausted(self):
        # 1) 租约过期且还有重试预算 → 回到 queued，attempts 保留
        self._insert_processing("t-retry", attempts=1, lease="2000-01-01T00:00:00+08:00")
        affected = tasks.reclaim_expired()
        self.assertEqual(affected, 1)
        task = tasks.get_task("t-retry")
        self.assertEqual(task["status"], tasks.STATUS_QUEUED)
        self.assertEqual(task["attempts"], 1)
        self.assertEqual(task["worker_id"], "")

        # 2) 租约过期且次数用尽 → failed
        self._insert_processing("t-dead", attempts=3, lease="2000-01-01T00:00:00+08:00")
        self.assertGreaterEqual(tasks.reclaim_expired(), 1)
        dead = tasks.get_task("t-dead")
        self.assertEqual(dead["status"], tasks.STATUS_FAILED)
        self.assertIn("重试次数", dead["error"])

        # 3) 租约未过期 → 不动
        self._insert_processing("t-alive", attempts=1, lease="2999-01-01T00:00:00+08:00")
        tasks.reclaim_expired()
        self.assertEqual(tasks.get_task("t-alive")["status"], tasks.STATUS_PROCESSING)

    def test_claim_reclaims_before_taking_next(self):
        """worker 崩溃留下的过期任务，在下一次 claim 时自动回到队列并被重新执行。"""
        tasks.register_handler("demo", lambda params, progress: {"ok": True})
        self._insert_processing("t-stale", attempts=1, lease="2000-01-01T00:00:00+08:00")
        claimed = tasks.claim_next("w-new")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["task_id"], "t-stale")
        self.assertEqual(claimed["attempts"], 2)
        self.assertEqual(claimed["worker_id"], "w-new")

    def test_retry_resets_attempts_and_requeues(self):
        tasks.register_handler("demo", lambda params, progress: {"ok": True})
        task_id = tasks.submit_task("demo", "alice", {})
        claimed = tasks.claim_next("w-1")
        tasks.execute_claimed(claimed, "w-1")
        self.assertEqual(tasks.get_task(task_id)["status"], tasks.STATUS_SUCCEEDED)

        tasks.retry_task(task_id)
        task = tasks.get_task(task_id)
        self.assertEqual(task["status"], tasks.STATUS_QUEUED)
        self.assertEqual(task["attempts"], 0)
        self.assertEqual(task["worker_id"], "")
        # db 模式下 retry 只入队，不在 API 进程内执行
        self.assertIsNotNone(tasks.claim_next("w-2"))


class QuotaTest(DbQueueTestBase):
    def setUp(self):
        super().setUp()
        tasks.register_handler("demo", lambda params, progress: {})

    def test_per_user_active_limit(self):
        with mock.patch.dict(os.environ, {"CITY_MAX_ACTIVE_TASKS_PER_USER": "2"}):
            tasks.submit_task("demo", "alice", {})
            tasks.submit_task("demo", "alice", {})
            with self.assertRaises(tasks.QuotaExceeded) as ctx:
                tasks.submit_task("demo", "alice", {})
            self.assertIn("正在排队或处理中", str(ctx.exception))
            # 别的用户不受影响
            tasks.submit_task("demo", "bob", {})
            # 预检同样拦截
            with self.assertRaises(tasks.QuotaExceeded):
                tasks.ensure_user_quota("alice")
            tasks.ensure_user_quota("bob")

    def test_daily_limit(self):
        with mock.patch.dict(os.environ, {"CITY_MAX_DAILY_TASKS_PER_USER": "2"}):
            tasks.submit_task("demo", "alice", {})
            tasks.submit_task("demo", "alice", {})
            with self.assertRaises(tasks.QuotaExceeded) as ctx:
                tasks.submit_task("demo", "alice", {})
            self.assertIn("每日上限", str(ctx.exception))

    def test_global_queue_depth(self):
        with mock.patch.dict(os.environ, {"CITY_MAX_QUEUE_DEPTH": "2"}):
            tasks.submit_task("demo", "alice", {})
            tasks.submit_task("demo", "bob", {})
            with self.assertRaises(tasks.QuotaExceeded) as ctx:
                tasks.submit_task("demo", "carol", {})
            self.assertIn("排队任务较多", str(ctx.exception))

    def test_idempotent_replay_not_blocked_by_quota(self):
        with mock.patch.dict(os.environ, {"CITY_MAX_ACTIVE_TASKS_PER_USER": "1"}):
            first = tasks.submit_task("demo", "alice", {}, idempotency_key="same")
            again = tasks.submit_task("demo", "alice", {}, idempotency_key="same")
            self.assertEqual(first, again)


class WorkerModeTest(DbQueueTestBase):
    def test_worker_refuses_without_db_mode(self):
        with mock.patch.dict(os.environ, {"CITY_TASK_QUEUE": "local"}):
            self.assertEqual(worker.main(["--once"]), 2)

    def test_worker_run_once_processes_queue(self):
        tasks.register_handler("demo", lambda params, progress: {"ok": True})
        ids = [tasks.submit_task("demo", "alice", {"i": i}) for i in range(3)]
        # 不通过 worker.main（会重新导入 app），直接消费
        done = worker._run_once("w-test")
        self.assertEqual(done, 3)
        for tid in ids:
            self.assertEqual(tasks.get_task(tid)["status"], tasks.STATUS_SUCCEEDED)


class TaskApiQuotaTest(unittest.TestCase):
    """接口层：配额超限 → 429；Idempotency-Key 重放不被配额挡住且返回同一 task_id。"""

    def setUp(self):
        from fastapi.testclient import TestClient

        import server.app as app_module
        from server.app import app

        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-task-api-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "CITY_TASK_QUEUE": "db",
                "CITY_MAX_ACTIVE_TASKS_PER_USER": "0",
                "CITY_MAX_DAILY_TASKS_PER_USER": "0",
                "CITY_MAX_QUEUE_DEPTH": "0",
            },
        )
        self.env_patch.start()
        self.client = TestClient(app)
        self.client.__enter__()
        token = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.env_patch.stop()
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def _submit(self, headers=None, name="a.png"):
        return self.client.post(
            "/api/tasks/ocr_parse",
            headers=headers or self.headers,
            files={"files": (name, b"\x89PNG\r\n\x1a\n" + b"0" * 16, "image/png")},
        )

    def test_quota_429_and_idempotent_replay(self):
        with mock.patch.dict(os.environ, {"CITY_MAX_ACTIVE_TASKS_PER_USER": "1"}):
            first = self._submit({**self.headers, "Idempotency-Key": "same-key"})
            self.assertEqual(first.status_code, 200, first.text)
            tid = first.json()["task_id"]
            # 同键重放：配额已满也放行，返回同一个任务
            replay = self._submit({**self.headers, "Idempotency-Key": "same-key"})
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertEqual(replay.json()["task_id"], tid)
            # 无幂等键的新任务：配额拦截 429 + Retry-After
            blocked = self._submit()
            self.assertEqual(blocked.status_code, 429, blocked.text)
            self.assertIn("Retry-After", blocked.headers)
            self.assertIn("排队或处理中", blocked.json()["detail"])
        # db 模式下任务只入队，不在 API 进程内执行
        self.assertEqual(tasks.get_task(tid)["status"], tasks.STATUS_QUEUED)


if __name__ == "__main__":
    unittest.main()
