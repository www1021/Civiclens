"""材料包接口 + 通用/材料双通道端点集成测试（隔离 DB，零真实 LLM 调用）。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from city_data_governance import assistant_general
from server.app import app
from server.assistant_logs import list_logs
from server.auth import create_user

FILES = [{
    "filename": "%E9%A2%84%E7%AE%97_第1页.png",
    "source_filename": "预算表.png",
    "ocr_available": True,
    "block_count": 1,
    "full_text": "预算100万元 某办函〔2024〕249号",
    "blocks": [{
        "block_id": "l0", "type": "paragraph", "text": "预算100万元",
        "bbox": [0, 0, 20, 10], "confidence": 0.9,
        "low_confidence": False, "reading_order": 1, "source": "ocr",
    }],
}]


class AssistantMaterialApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-assistant-general-")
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
        self._insert_task("t_ok", "alice", "succeeded", {"files": FILES})
        self._insert_task("t_empty", "alice", "succeeded", {})
        self._insert_task("t_failed", "alice", "failed", {"files": FILES})

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def _insert_task(self, task_id: str, owner: str, status: str, result: dict):
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, params_json, result_json, owner, created_at) "
                "VALUES (?, 'ocr_parse', ?, '{}', ?, ?, '2026-11-14T10:00:00')",
                (task_id, status, json.dumps(result, ensure_ascii=False), owner),
            )

    def test_materials_only_lists_askable_tasks(self):
        resp = self.client.get("/api/assistant/materials", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["count"], 1)
        pack = body["materials"][0]
        self.assertEqual(pack["task_id"], "t_ok")
        self.assertTrue(pack["askable"])
        self.assertEqual(pack["display_name"], "预算表.png")
        self.assertEqual(pack["file_count"], 1)
        self.assertNotIn("%E9", json.dumps(body, ensure_ascii=False))

    def test_materials_owner_isolation(self):
        create_user("op1", "op123456", "operator")
        op_token = self.client.post(
            "/api/auth/login", json={"username": "op1", "password": "op123456"}
        ).json()["token"]
        headers = {"Authorization": f"Bearer {op_token}"}
        self.assertEqual(self.client.get("/api/assistant/materials", headers=headers).json()["count"], 0)
        self._insert_task("t_op", "op1", "succeeded", {"files": FILES})
        body = self.client.get("/api/assistant/materials", headers=headers).json()
        self.assertEqual([p["task_id"] for p in body["materials"]], ["t_op"])

    def test_greeting_answers_without_any_material_selected(self):
        resp = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"question": "你好", "scope": "none", "stream": False},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["answer_channel"], "general")
        self.assertEqual(body["route"], "general:greeting")
        self.assertEqual(body["citations"], [])
        self.assertFalse(body["grounded"])
        self.assertIn("你好", body["answer"])

    def test_simple_question_uses_llm_and_is_marked_general(self):
        with mock.patch.object(assistant_general.llm, "chat", return_value="这是一般性回答。"):
            resp = self.client.post(
                "/api/assistant/ask", headers=self.headers,
                json={"question": "今天天气怎么样", "scope": "none", "stream": False},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["answer"], "这是一般性回答。")
        self.assertEqual(body["answer_channel"], "general")
        self.assertEqual(body["general_kind"], "simple")
        self.assertEqual(body["citations"], [])

    def test_material_question_requires_explicit_selection(self):
        resp = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"question": "这份材料的预算金额是多少？", "scope": "none", "stream": False},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["detail"], "请先选一份要查的材料，再问材料里的内容")

    def test_material_question_still_uses_original_pipeline(self):
        resp = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"question": "这份材料的预算金额是多少？", "task_id": "t_ok",
                  "scope": "task", "stream": False},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertNotEqual(body.get("answer_channel"), "general")
        self.assertTrue(body.get("answer"))
        self.assertIn("route", body)

    def test_sse_general_stream(self):
        resp = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"question": "你好", "scope": "none", "stream": True},
        )
        self.assertEqual(resp.status_code, 200)
        text = resp.text
        self.assertIn('"type": "retrieval"', text)
        self.assertIn('"type": "done"', text)
        self.assertIn('"answer_channel": "general"', text)

    def test_audit_records_channel(self):
        self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"question": "你好", "scope": "none", "stream": False},
        )
        logs = list_logs()
        self.assertTrue(any(log["route"] == "general:greeting" for log in logs))
        self.assertEqual(logs[0]["answer_channel"], "general")

    def test_master_switch_rolls_back_to_material_only(self):
        with mock.patch.dict(os.environ, {"CITY_ASSISTANT_GENERAL": "0"}, clear=False):
            self.assertFalse(assistant_general.general_enabled())
            resp = self.client.post(
                "/api/assistant/ask", headers=self.headers,
                json={"question": "你好", "scope": "none", "stream": False},
            )
            self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
