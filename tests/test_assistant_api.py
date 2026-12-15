"""P4 AI 助手端点集成测试：摘要/检索/权限（零 LLM）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from server.auth import create_user
from server.app import app


class AssistantApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-assistant-api-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()

        self.client = TestClient(app)
        self.client.__enter__()
        token = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}
        self._insert_ocr_task("t1", "alice")

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def _insert_ocr_task(self, task_id: str, owner: str):
        files = [{
            "filename": "scan.png", "ocr_available": True, "block_count": 2,
            "full_text": "某省人民政府办公厅 某办函〔2024〕249号 预算100万元",
            "blocks": [
                {"block_id": "l0", "type": "paragraph", "text": "某省人民政府办公厅", "bbox": [0, 0, 20, 10], "confidence": 0.9, "low_confidence": False, "reading_order": 1, "source": "ocr"},
                {"block_id": "l1", "type": "paragraph", "text": "预算100万元", "bbox": [0, 10, 20, 20], "confidence": 0.9, "low_confidence": False, "reading_order": 2, "source": "ocr"},
            ],
        }]
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, params_json, result_json, owner, created_at) "
                "VALUES (?, 'ocr_parse', 'succeeded', '{}', ?, ?, '2026-10-18T00:00:00')",
                (task_id, json.dumps({"files": files}, ensure_ascii=False), owner),
            )

    def test_summary_endpoint(self):
        resp = self.client.post("/api/assistant/summary", headers=self.headers, json={"task_id": "t1"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["summaries"]), 1)
        s = body["summaries"][0]
        self.assertEqual(s["filename"], "scan.png")
        self.assertEqual(s["fields"]["doc_number"], "某办函〔2024〕249号")

    def test_search_endpoint(self):
        resp = self.client.post("/api/assistant/search", headers=self.headers, json={"query": "万元"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertGreaterEqual(body["hit_count"], 1)
        self.assertEqual(body["hits"][0]["task_id"], "t1")

    def test_missing_task(self):
        resp = self.client.post("/api/assistant/summary", headers=self.headers, json={"task_id": "nope"})
        self.assertEqual(resp.status_code, 404)

    def test_operator_cannot_access_others_task(self):
        create_user("op1", "op123456", "operator")
        op_token = self.client.post(
            "/api/auth/login", json={"username": "op1", "password": "op123456"}
        ).json()["token"]
        resp = self.client.post(
            "/api/assistant/summary",
            headers={"Authorization": f"Bearer {op_token}"},
            json={"task_id": "t1"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_task_endpoints_enforce_owner(self):
        """既有 task 端点也须 owner 隔离（P4 收口：普通用户访问他人任务 403）。"""
        create_user("op2", "op223456", "operator")
        op_token = self.client.post(
            "/api/auth/login", json={"username": "op2", "password": "op223456"}
        ).json()["token"]
        headers = {"Authorization": f"Bearer {op_token}"}
        self.assertEqual(self.client.get("/api/tasks/t1", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/tasks/t1/export", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/tasks/t1/corrections", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/tasks/nope", headers=headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
