"""P4 第二步 API 测试：状态 / 语义检索 / 问答 / 流式 / 权限（模型全部替身）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from server.app import app
from server.auth import create_user


def _insert_task(task_id: str, owner: str):
    files = [{
        "filename": "通知.png",
        "full_text": "某省人民政府办公厅 关于低空经济产业发展的实施意见 预算安排100万元",
        "blocks": [
            {"block_id": "l0", "type": "paragraph", "text": "某省人民政府办公厅",
             "bbox": [0, 0, 20, 10], "confidence": 0.9, "reading_order": 1},
            {"block_id": "l1", "type": "paragraph", "text": "关于低空经济产业发展的实施意见",
             "bbox": [0, 10, 20, 20], "confidence": 0.9, "reading_order": 2},
            {"block_id": "l2", "type": "paragraph", "text": "预算安排100万元",
             "bbox": [0, 20, 20, 30], "confidence": 0.9, "reading_order": 3},
        ],
        "tables": [],
    }]
    with database_module.get_conn() as conn:
        conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, params_json, result_json, owner, created_at) "
            "VALUES (?, 'ocr_parse', 'succeeded', '{}', ?, ?, '2026-10-19T00:00:00')",
            (task_id, json.dumps({"files": files}, ensure_ascii=False), owner),
        )


class AssistantLLMApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-assistant-llm-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()
        # 默认禁用向量通道，避免测试触网
        self.embed_patch = mock.patch.object(
            app_module.assistant_index, "embedding_callable", return_value=None
        )
        self.embed_patch.start()

        self.client = TestClient(app)
        self.client.__enter__()
        token = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}
        _insert_task("t1", "alice")

    def tearDown(self):
        self.embed_patch.stop()
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def test_status_endpoint(self):
        fake_health = {
            "enabled": True, "available": True, "chat_ready": True, "embed_ready": True,
            "chat_model": "qwen2.5:7b", "embed_model": "bge-m3",
            "models": [], "error": "", "base_url": "http://127.0.0.1:11434",
        }
        with mock.patch.object(app_module.llm, "health", return_value=fake_health):
            resp = self.client.get("/api/assistant/status", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["chat_ready"])
        self.assertIn("embedding_cache", body)

    def test_semantic_search_sparse_fallback(self):
        resp = self.client.post(
            "/api/assistant/semantic-search",
            headers=self.headers,
            json={"task_id": "t1", "query": "低空经济"},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertGreaterEqual(body["hit_count"], 1)
        self.assertEqual(body["retrieval_mode"], "sparse")
        self.assertEqual(body["hits"][0]["filename"], "通知.png")
        self.assertEqual(body["hits"][0]["task_id"], "t1")

    def test_ask_routes_field_without_llm(self):
        """字段类问题走结构化路由，不调用对话模型。"""
        with mock.patch.object(
            app_module.rag.llm, "chat", side_effect=AssertionError("字段问题不应调用 LLM")
        ):
            resp = self.client.post(
                "/api/assistant/ask",
                headers=self.headers,
                json={"task_id": "t1", "question": "预算多少？"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["retrieval_mode"], "structured")
        self.assertTrue(body["grounded"])
        self.assertIn("100万元", body["answer"])
        self.assertIn("l2", body["citations"][0]["block_ids"])
        self.assertEqual(body["citations"][0]["block_id"], "l2")
        self.assertEqual(body["citations"][0]["bbox"], [0, 20, 20, 30])

    def test_ask_rag_fallback_with_fake_llm(self):
        with mock.patch.object(
            app_module.rag.llm, "chat", return_value="材料背景见[1]。"
        ):
            resp = self.client.post(
                "/api/assistant/ask",
                headers=self.headers,
                json={"task_id": "t1", "question": "这份材料的政府背景是什么？"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertNotEqual(body["retrieval_mode"], "structured")
        self.assertTrue(body["citations"])

    def test_ask_stream_sse(self):
        def fake_stream(messages):
            yield "预算为"
            yield "100万元[1]。"

        with mock.patch.object(app_module.rag.llm, "chat_stream", fake_stream):
            resp = self.client.post(
                "/api/assistant/ask",
                headers=self.headers,
                json={"task_id": "t1", "question": "预算多少？", "stream": True},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers["content-type"])
        text = resp.text
        self.assertIn("event: retrieval", text)
        self.assertIn("event: delta", text)
        self.assertIn("event: done", text)
        self.assertIn("100万元", text)

    def test_ask_cross_materials_scope_all(self):
        with mock.patch.object(app_module.rag.llm, "chat", side_effect=AssertionError("不应调用")):
            resp = self.client.post(
                "/api/assistant/ask", headers=self.headers,
                json={"question": "哪些材料提到了低空经济？", "scope": "all"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["retrieval_mode"], "structured")
        self.assertEqual(body["route"], "materials")
        self.assertIn("通知.png", body["data"]["files"])

    def test_ask_multi_turn_followup(self):
        # 第一轮：项目名称（结构化抽取）
        first = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"task_id": "t1", "question": "项目名称是什么？", "scope": "task"},
        ).json()
        history = [{
            "question": "项目名称是什么？",
            "answer": first["answer"],
            "route": first.get("route", ""),
            "citations": first.get("citations") or [],
        }]
        # 第二轮：「那日期呢」应被改写成针对同一份材料的日期问题
        second = self.client.post(
            "/api/assistant/ask", headers=self.headers,
            json={"task_id": "t1", "question": "那日期呢？", "scope": "task", "history": history},
        ).json()
        self.assertTrue(second["followup"])
        self.assertEqual(second["followup_reason"], "field_followup")
        self.assertIn("成文日期", second["resolved_question"])
        self.assertEqual(second["original_question"], "那日期呢？")

    def test_ask_requires_question(self):
        resp = self.client.post("/api/assistant/ask", headers=self.headers, json={"task_id": "t1"})
        self.assertEqual(resp.status_code, 400)

    def test_operator_cannot_ask_others_task(self):
        create_user("op2", "op123456", "operator")
        token = self.client.post(
            "/api/auth/login", json={"username": "op2", "password": "op123456"}
        ).json()["token"]
        resp = self.client.post(
            "/api/assistant/ask",
            headers={"Authorization": f"Bearer {token}"},
            json={"task_id": "t1", "question": "预算多少？"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_history_records_qa_and_isolates_users(self):
        with mock.patch.object(app_module.rag.llm, "chat", side_effect=AssertionError("不应调用")):
            self.client.post(
                "/api/assistant/ask", headers=self.headers,
                json={"task_id": "t1", "question": "预算多少？"},
            )
        admin_logs = self.client.get("/api/assistant/history", headers=self.headers).json()["logs"]
        self.assertEqual(admin_logs[0]["question"], "预算多少？")
        self.assertEqual(admin_logs[0]["route"], "field:amount")
        self.assertTrue(admin_logs[0]["grounded"])

        create_user("op3", "op123456", "operator")
        token = self.client.post(
            "/api/auth/login", json={"username": "op3", "password": "op123456"}
        ).json()["token"]
        op_logs = self.client.get(
            "/api/assistant/history", headers={"Authorization": f"Bearer {token}"}
        ).json()["logs"]
        self.assertEqual(op_logs, [])

    def test_scope_task_requires_task_id(self):
        resp = self.client.post(
            "/api/assistant/semantic-search",
            headers=self.headers,
            json={"query": "低空经济", "scope": "task"},
        )
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
