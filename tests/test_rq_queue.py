"""Redis/RQ 队列模式测试：提交入队、认领唯一性、失败重试、恢复与不可用降级。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import server.database as database_module
import server.tasks as tasks


class RqQueueTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-rq-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()
        self._env = mock.patch.dict(
            os.environ,
            {
                "CITY_TASK_QUEUE": "rq",
                "CITY_MAX_ACTIVE_TASKS_PER_USER": "0",
                "CITY_MAX_DAILY_TASKS_PER_USER": "0",
                "CITY_MAX_QUEUE_DEPTH": "0",
                "CITY_TASK_MAX_ATTEMPTS": "3",
                "CITY_TASK_LEASE_SECONDS": "300",
            },
        )
        self._env.start()
        self.enqueued: list[tuple[str, int]] = []

        def fake_enqueue(task_id: str, max_attempts: int = 3):
            self.enqueued.append((task_id, max_attempts))
            return task_id

        self.enqueue_patch = mock.patch("server.queue_rq.enqueue_task", side_effect=fake_enqueue)
        self.enqueue_mock = self.enqueue_patch.start()

    def tearDown(self):
        self.enqueue_patch.stop()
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


class RqQueueTest(RqQueueTestBase):
    def test_submit_enqueues_and_does_not_execute_locally(self):
        ran = {"n": 0}

        def handler(params, progress):
            ran["n"] += 1
            return {"ok": True}

        tasks.register_handler("rq_demo", handler)
        task_id = tasks.submit_task("rq_demo", "alice", {"x": 1})
        time.sleep(0.1)
        self.assertEqual(ran["n"], 0)
        self.assertEqual(self.enqueued, [(task_id, 3)])
        self.assertEqual(tasks.get_task(task_id)["status"], tasks.STATUS_QUEUED)

    def test_idempotent_submit_does_not_reenqueue(self):
        tasks.register_handler("rq_demo", lambda params, progress: {})
        first = tasks.submit_task("rq_demo", "alice", {}, idempotency_key="req-1")
        second = tasks.submit_task("rq_demo", "alice", {}, idempotency_key="req-1")
        self.assertEqual(first, second)
        self.assertEqual(len(self.enqueued), 1)

    def test_claim_is_exclusive_and_success_updates_state(self):
        def handler(params, progress):
            progress(1, 1, "done")
            return {"v": params["v"]}

        tasks.register_handler("rq_ok", handler)
        task_id = tasks.submit_task("rq_ok", "alice", {"v": 42})
        claimed = tasks.claim_task_rq(task_id, "rq-worker-1")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["attempts"], 1)
        # 同一个 task_id 再次认领（重复投递）直接跳过
        self.assertIsNone(tasks.claim_task_rq(task_id, "rq-worker-2"))
        ok = tasks.execute_claimed(claimed, "rq-worker-1", retry_on_failure=True)
        self.assertTrue(ok)
        task = tasks.get_task(task_id)
        self.assertEqual(task["status"], tasks.STATUS_SUCCEEDED)
        self.assertEqual(task["result"], {"v": 42})
        self.assertEqual(task["worker_id"], "rq-worker-1")

    def test_failure_requeues_then_exhausts_retries(self):
        def failing(params, progress):
            raise RuntimeError("boom")

        tasks.register_handler("rq_fail", failing)
        task_id = tasks.submit_task("rq_fail", "alice", {})

        for attempt in (1, 2, 3):
            claimed = tasks.claim_task_rq(task_id, f"w-{attempt}")
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed["attempts"], attempt)
            with self.assertRaises(RuntimeError):
                tasks.execute_claimed(claimed, f"w-{attempt}", retry_on_failure=True)
            task = tasks.get_task(task_id)
            if attempt < 3:
                self.assertEqual(task["status"], tasks.STATUS_QUEUED)
                self.assertIn("boom", task["error"])
            else:
                self.assertEqual(task["status"], tasks.STATUS_FAILED)
                self.assertIn("boom", task["error"])
        self.assertIsNone(tasks.claim_task_rq(task_id, "w-late"))

    def test_enqueue_unavailable_marks_failed_and_raises(self):
        tasks.register_handler("rq_demo", lambda params, progress: {})
        self.enqueue_mock.side_effect = ConnectionError("redis down")
        with self.assertRaises(tasks.QueueUnavailable):
            tasks.submit_task("rq_demo", "alice", {})
        task = tasks.list_tasks(owner="alice", limit=1)[0]
        self.assertEqual(task["status"], tasks.STATUS_FAILED)
        self.assertIn("任务队列不可用", task["error"])

    def test_retry_task_reenqueues(self):
        tasks.register_handler("rq_demo", lambda params, progress: {})
        task_id = tasks.submit_task("rq_demo", "alice", {})
        claimed = tasks.claim_task_rq(task_id, "w-1")
        tasks.execute_claimed(claimed, "w-1", retry_on_failure=True)
        self.assertEqual(tasks.get_task(task_id)["status"], tasks.STATUS_SUCCEEDED)
        self.enqueued.clear()
        tasks.retry_task(task_id)
        self.assertEqual(self.enqueued, [(task_id, 3)])
        self.assertEqual(tasks.get_task(task_id)["status"], tasks.STATUS_QUEUED)

    def test_recover_on_startup_requeues_queued_and_expired_processing(self):
        tasks.register_handler("rq_demo", lambda params, progress: {})
        queued = tasks.submit_task("rq_demo", "alice", {})
        expired = "task-expired"
        exhausted = "task-exhausted"
        self._insert_processing(expired, attempts=1, lease="2020-01-01T00:00:00+08:00", max_attempts=3)
        self._insert_processing(exhausted, attempts=3, lease="2020-01-01T00:00:00+08:00", max_attempts=3)
        self.enqueued.clear()
        requeued = tasks.recover_on_startup()
        self.assertEqual(requeued, 2)
        ids = {task_id for task_id, _ in self.enqueued}
        self.assertEqual(ids, {queued, expired})
        self.assertEqual(tasks.get_task(expired)["status"], tasks.STATUS_QUEUED)
        self.assertEqual(tasks.get_task(exhausted)["status"], tasks.STATUS_FAILED)


class RqWorkerForkPoolTest(unittest.TestCase):
    """fork 前必须释放 PG 连接池，否则子进程共享 socket 会协议错乱（实测过）。"""

    def test_prepare_database_releases_pool_after_init(self):
        import server.rq_worker as rq_worker

        calls: list[str] = []
        with mock.patch.object(database_module, "init_db", side_effect=lambda: calls.append("init")), \
                mock.patch.object(database_module, "reset_pg_pool", side_effect=lambda: calls.append("reset")):
            rq_worker._prepare_database()
        self.assertEqual(calls, ["init", "reset"])

    def test_reset_pg_pool_closes_and_clears_global(self):
        fake_pool = mock.Mock()
        with mock.patch.object(database_module, "_PG_POOL", fake_pool), \
                mock.patch.object(database_module, "_PG_POOL_DSN", "postgresql://x"):
            database_module.reset_pg_pool()
            self.assertIsNone(database_module._PG_POOL)
            self.assertEqual(database_module._PG_POOL_DSN, "")
            fake_pool.close.assert_called_once()
            # 再次调用幂等（没有池时不报错）
            database_module.reset_pg_pool()
            fake_pool.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
