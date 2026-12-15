"""数据隔离与账号停用。

任务列表/详情此前已按 owner 校验，但三个统计类接口回的是**全库聚合**：
普通用户登录后能在统计里看到别人的任务量、复核状态与识别质量，与
「每个人只能看到自己的材料」这条边界矛盾。这里固定三件事：

1. ``/api/jobs/stats`` 与 ``/api/quality/metrics`` 对普通角色只算自己上传的；
2. ``/api/review-schedule`` 对普通角色不返回材料正文（队列来自配置数据源，
   真实部署会指向真实材料），并且**不能污染 ``lru_cache`` 里的缓存对象**；
3. 账号停用优先于删除：停用后无法登录、旧 token 立即失效、可重新启用，
   且不允许停用当前登录的账号。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
import server.ratelimit as ratelimit
import server.store as store_module
from server import quality
from server.app import app


def _results(prefix: str, count: int, suggest: int = 1) -> list[dict]:
    return [
        {
            "filename": f"{prefix}{i}.txt",
            "department": "财政金融部门",
            "classification_code": f"C0{i}",
            "topic_name": "科技金融与创新扶持材料",
            "risk_level": "高",
            "suggest_manual_review": suggest,
        }
        for i in range(1, count + 1)
    ]


class DataScopeTestCase(unittest.TestCase):
    def setUp(self):
        # 限流器是进程内全局状态，多个用例反复登录会串味
        ratelimit.reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-scope-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.upload_patch.stop()
        self.db_patch.stop()
        self._tmp.cleanup()

    # ---------- 辅助 ----------

    def login(self, username: str, password: str):
        return self.client.post("/api/auth/login", json={"username": username, "password": password})

    def token(self, username: str, password: str) -> str:
        response = self.login(username, password)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def _create_user(self, username: str, role: str = "operator", password: str = "pass123456") -> None:
        response = self.client.post(
            "/api/users",
            json={"username": username, "password": password, "role": role},
            headers=self.auth(self.token("admin", "admin123")),
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _seed_jobs(self) -> None:
        """alice 2 个文件 / bob 3 个文件 / 一条历史批次（uploader 为空）。"""
        store_module.record_job("job-alice", "alice", _results("a", 2), "/tmp/a.zip")
        store_module.record_job("job-bob", "bob", _results("b", 3), "/tmp/b.zip")
        store_module.record_job("job-legacy", "", _results("c", 1), "/tmp/c.zip")


class TestJobsStatsScope(DataScopeTestCase):
    def setUp(self):
        super().setUp()
        self._create_user("alice")
        self._create_user("bob")
        self._seed_jobs()

    def test_operator_only_sees_own_jobs(self):
        stats = self.client.get("/api/jobs/stats", headers=self.auth(self.token("alice", "pass123456"))).json()
        self.assertEqual(stats["job_count"], 1)
        self.assertEqual(stats["item_count"], 2)
        self.assertEqual(stats["status_counts"]["待复核"], 2)

    def test_admin_and_reviewer_see_everything(self):
        for username, password in (("admin", "admin123"), ("reviewer", "reviewer123")):
            stats = self.client.get("/api/jobs/stats", headers=self.auth(self.token(username, password))).json()
            self.assertEqual(stats["job_count"], 3, username)
            self.assertEqual(stats["item_count"], 6, username)

    def test_legacy_jobs_without_uploader_are_not_counted_for_operator(self):
        # 历史批次 uploader 为空：既不可访问，也不应计入任何普通用户的统计
        stats = self.client.get("/api/jobs/stats", headers=self.auth(self.token("bob", "pass123456"))).json()
        self.assertEqual(stats["job_count"], 1)
        self.assertEqual(stats["item_count"], 3)


class TestQualityMetricsScope(DataScopeTestCase):
    def setUp(self):
        super().setUp()
        self._create_user("alice")
        self._create_user("bob")
        for task_id, owner, blocks in (("t-alice", "alice", 4), ("t-bob", "bob", 10)):
            with database_module.get_conn() as conn:
                conn.execute(
                    "INSERT INTO async_tasks (task_id, task_type, status, params_json, result_json, owner,"
                    " created_at, started_at, finished_at)"
                    " VALUES (?, 'ocr_parse', 'succeeded', '{}', ?, ?, 'x', 'x', 'x')",
                    (
                        task_id,
                        json.dumps(
                            {
                                "files": [
                                    {
                                        "filename": f"{owner}.png",
                                        "block_count": blocks,
                                        "low_confidence_count": 1,
                                        "low_confidence_ratio": 0.25,
                                        "mean_confidence": 0.8,
                                    }
                                ]
                            }
                        ),
                        owner,
                    ),
                )

    def test_metrics_scoped_by_owner(self):
        body = self.client.get("/api/quality/metrics", headers=self.auth(self.token("alice", "pass123456"))).json()
        self.assertEqual(body["task_count"], 1)
        self.assertEqual(body["total_blocks"], 4)
        # 内嵌的复核统计也必须是自己的
        self.assertEqual(body["review"]["job_count"], 0)

    def test_admin_gets_all_tasks(self):
        body = self.client.get("/api/quality/metrics", headers=self.auth(self.token("admin", "admin123"))).json()
        self.assertEqual(body["task_count"], 2)
        self.assertEqual(body["total_blocks"], 14)

    def test_direct_call_with_owner_filter(self):
        self.assertEqual(quality.ocr_quality_metrics("bob")["total_blocks"], 10)
        self.assertEqual(quality.ocr_quality_metrics()["total_blocks"], 14)


class TestReviewScheduleRedaction(DataScopeTestCase):
    """调度队列的材料正文字段：普通角色看不到，管理员/复核员照常。"""

    FAKE_SCHEDULE = {
        "total_materials": 2,
        "queues": {"S1": [{"doc_id": "D1", "content_preview": "这里是材料正文片段"}]},
    }

    def test_redaction_does_not_mutate_cached_object(self):
        schedule = {"total_materials": 2, "queues": {"S1": [{"doc_id": "D1", "content_preview": "正文"}]}}
        redacted = app_module._redact_schedule_preview(schedule)
        self.assertEqual(redacted["queues"]["S1"][0]["content_preview"], "")
        # 原对象（lru_cache 里的缓存值）必须保持原样，否则管理员随后会看到空片段
        self.assertEqual(schedule["queues"]["S1"][0]["content_preview"], "正文")
        self.assertEqual(redacted["queues"]["S1"][0]["doc_id"], "D1")

    def test_endpoint_hides_preview_for_operator_only(self):
        with mock.patch.object(
            app_module.scheduler, "compute_review_schedule", return_value=self.FAKE_SCHEDULE
        ):
            operator_body = self.client.get(
                "/api/review-schedule", headers=self.auth(self.token("operator", "operator123"))
            ).json()
            self.assertEqual(operator_body["queues"]["S1"][0]["content_preview"], "")
            self.assertEqual(operator_body["total_materials"], 2)

            admin_body = self.client.get(
                "/api/review-schedule", headers=self.auth(self.token("admin", "admin123"))
            ).json()
            self.assertEqual(admin_body["queues"]["S1"][0]["content_preview"], "这里是材料正文片段")

        # 两次请求之后缓存对象仍然是原文，没有被第一次请求改掉
        self.assertEqual(self.FAKE_SCHEDULE["queues"]["S1"][0]["content_preview"], "这里是材料正文片段")


class TestUserStatus(DataScopeTestCase):
    def setUp(self):
        super().setUp()
        self._create_user("temp", "operator", "temp123456")
        self.admin_headers = self.auth(self.token("admin", "admin123"))

    def _set_status(self, username: str, status: str, headers: dict | None = None):
        return self.client.put(
            f"/api/users/{username}/status", json={"status": status}, headers=headers or self.admin_headers
        )

    def test_disable_revokes_session_and_blocks_login(self):
        temp_token = self.token("temp", "temp123456")
        self.assertEqual(self.client.get("/api/tasks", headers=self.auth(temp_token)).status_code, 200)

        response = self._set_status("temp", "disabled")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "disabled")

        # 旧 token 立即失效（401 → 前端自动回登录页），且无法重新登录
        self.assertEqual(self.client.get("/api/tasks", headers=self.auth(temp_token)).status_code, 401)
        retry = self.login("temp", "temp123456")
        self.assertEqual(retry.status_code, 403)
        self.assertIn("账号已停用", retry.json()["detail"])

    def test_re_enable_restores_login(self):
        self.assertEqual(self._set_status("temp", "disabled").status_code, 200)
        self.assertEqual(self._set_status("temp", "active").status_code, 200)
        self.assertEqual(self.login("temp", "temp123456").status_code, 200)

    def test_cannot_disable_self(self):
        response = self._set_status("admin", "disabled")
        self.assertEqual(response.status_code, 400)
        self.assertIn("不能停用当前登录的账号", response.json()["detail"])
        # 自己仍然可用
        self.assertEqual(self.client.get("/api/auth/me", headers=self.admin_headers).status_code, 200)

    def test_only_admin_can_change_status(self):
        operator_token = self.token("temp", "temp123456")
        response = self._set_status("temp", "disabled", headers=self.auth(operator_token))
        self.assertEqual(response.status_code, 403)

    def test_unknown_user_and_bad_status(self):
        self.assertEqual(self._set_status("nobody", "disabled").status_code, 404)
        self.assertEqual(self._set_status("temp", "zombie").status_code, 400)

    def test_user_list_exposes_status(self):
        self._set_status("temp", "disabled")
        users = self.client.get("/api/users", headers=self.admin_headers).json()["users"]
        row = next(item for item in users if item["username"] == "temp")
        self.assertEqual(row["status"], "disabled")
        self.assertIn("last_login_at", row)

    def test_disable_is_audited(self):
        self._set_status("temp", "disabled")
        with database_module.get_conn() as conn:
            events = [
                row["event"]
                for row in conn.execute(
                    "SELECT event FROM auth_events WHERE username = 'temp' ORDER BY id"
                )
            ]
        self.assertIn("disable", events)


if __name__ == "__main__":
    unittest.main()
