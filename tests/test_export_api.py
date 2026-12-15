"""HTTP 层集成测试：OCR 结果导出端点 + 识别质量指标端点（P3 第 5/6 条）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

import server.app as app_module
import server.database as database_module
from server.app import app


class ExportQualityApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-export-api-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()

        # 生成一张真实图片，作为 OCR 任务的原图
        self.img_path = tmp / "scan.png"
        Image.new("RGB", (80, 60), "white").save(self.img_path)

        self.client = TestClient(app)
        self.client.__enter__()
        token = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def _insert_ocr_task(self, task_id="t1"):
        files = [{
            "filename": self.img_path.name,
            "ocr_available": True,
            "block_count": 2,
            "full_text": "你好 世界",
            "blocks": [
                {"block_id": "l0", "type": "paragraph", "text": "你好", "bbox": [0, 0, 20, 10],
                 "confidence": 0.9, "low_confidence": False, "reading_order": 1, "source": "ocr"},
                {"block_id": "l1", "type": "paragraph", "text": "世界", "bbox": [0, 10, 20, 20],
                 "confidence": 0.3, "low_confidence": True, "reading_order": 2, "source": "ocr"},
            ],
            "low_confidence_count": 1,
            "low_confidence_ratio": 0.5,
            "mean_confidence": 0.6,
        }]
        with database_module.get_conn() as conn:
            conn.execute(
                """
                INSERT INTO async_tasks
                    (task_id, task_type, status, params_json, result_json, owner,
                     created_at, started_at, finished_at)
                VALUES (?, 'ocr_parse', 'succeeded', ?, ?, 'alice',
                        '2026-10-17T00:00:00', '2026-10-17T00:00:01', '2026-10-17T00:00:11')
                """,
                (task_id, json.dumps({"paths": [str(self.img_path)]}),
                 json.dumps({"files": files}, ensure_ascii=False)),
            )

    def test_quality_metrics_endpoint(self):
        self._insert_ocr_task()
        response = self.client.get("/api/quality/metrics", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["file_count"], 1)
        self.assertEqual(body["total_blocks"], 2)
        self.assertEqual(body["low_confidence_blocks"], 1)
        self.assertEqual(body["mean_confidence"], 0.6)

    def test_export_markdown(self):
        self._insert_ocr_task()
        response = self.client.get("/api/tasks/t1/export?format=markdown", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("你好", response.text)

    def test_export_pdf_searchable(self):
        self._insert_ocr_task()
        response = self.client.get("/api/tasks/t1/export?format=pdf", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertGreater(len(response.content), 0)

    def test_export_all_zip(self):
        self._insert_ocr_task()
        response = self.client.get("/api/tasks/t1/export", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")

    def test_export_unsupported_format(self):
        self._insert_ocr_task()
        response = self.client.get("/api/tasks/t1/export?format=docx", headers=self.headers)
        self.assertEqual(response.status_code, 400)

    def test_export_missing_task(self):
        response = self.client.get("/api/tasks/nope/export", headers=self.headers)
        self.assertEqual(response.status_code, 404)

    def test_annotations_and_ground_truth_export(self):
        self._insert_ocr_task()
        type_resp = self.client.post(
            "/api/tasks/t1/annotations/types", headers=self.headers,
            json={"annotations": [{"filename": self.img_path.name, "block_id": "l0", "corrected_type": "title"}]},
        )
        self.assertEqual(type_resp.status_code, 200)
        field_resp = self.client.post(
            "/api/tasks/t1/annotations/fields", headers=self.headers,
            json={"annotations": [{"filename": self.img_path.name, "field_name": "department", "field_value": "某部门"}]},
        )
        self.assertEqual(field_resp.status_code, 200)

        response = self.client.get("/api/tasks/t1/annotations/export", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        gt = response.json()
        self.assertEqual(gt["dataset_id"], "t1")
        page = gt["pages"][0]
        self.assertEqual(page["blocks"][0]["type"], "title")
        self.assertEqual(page["business_fields"]["department"], "某部门")

    def test_classification_corrections_endpoint(self):
        self._insert_ocr_task()
        from server import store
        store.record_job("ocr_t1", "alice", [{
            "filename": self.img_path.name, "department": "旧部门", "topic_name": "旧主题",
            "classification_code": "C01", "risk_level": "低", "suggest_manual_review": 0,
        }], "")
        resp = self.client.post(
            "/api/tasks/t1/classify-corrections", headers=self.headers,
            json={"corrections": [{
                "filename": self.img_path.name,
                "original_department": "旧部门", "corrected_department": "新部门",
                "original_topic_name": "旧主题", "corrected_topic_name": "新主题",
            }]},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["saved_count"], 1)

        from server import corrections
        rows = corrections.list_classification_corrections("t1")
        self.assertEqual(rows[0]["original_department"], "旧部门")
        self.assertEqual(rows[0]["corrected_department"], "新部门")

        with database_module.get_conn() as conn:
            item = conn.execute(
                "SELECT department, topic_name, classification_code, risk_level "
                "FROM job_items WHERE job_id='ocr_t1' AND filename=?",
                (self.img_path.name,),
            ).fetchone()
        self.assertEqual(item["department"], "新部门")
        self.assertEqual(item["topic_name"], "新主题")
        # 未知类别不改分类号，也不能把分类号/风险等级清空
        self.assertEqual(item["classification_code"], "C01")
        self.assertEqual(item["risk_level"], "低")

    def test_classification_correction_remaps_code(self):
        self._insert_ocr_task()
        from server import store
        from server.app import get_service

        topic, code = next(iter(get_service().topic_code_by_name.items()))
        store.record_job("ocr_t1", "alice", [{
            "filename": self.img_path.name, "department": "旧部门", "topic_name": "旧主题",
            "classification_code": "C01", "risk_level": "中", "suggest_manual_review": 1,
        }], "")
        resp = self.client.post(
            "/api/tasks/t1/classify-corrections", headers=self.headers,
            json={"corrections": [{
                "filename": self.img_path.name,
                "original_department": "旧部门", "corrected_department": "新部门",
                "original_topic_name": "旧主题", "corrected_topic_name": topic,
            }]},
        )
        self.assertEqual(resp.status_code, 200)
        with database_module.get_conn() as conn:
            item = conn.execute(
                "SELECT classification_code, risk_level FROM job_items "
                "WHERE job_id='ocr_t1' AND filename=?",
                (self.img_path.name,),
            ).fetchone()
        self.assertEqual(item["classification_code"], code)
        self.assertEqual(item["risk_level"], "中")


if __name__ == "__main__":
    unittest.main()
