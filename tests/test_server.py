"""服务端测试：登录鉴权、角色权限、任务历史、复核流转、统计与上传限制。"""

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
from server.app import app


def seed_results(count: int = 2, suggest: int = 1) -> list[dict]:
    return [
        {
            "filename": f"材料{i}.txt",
            "department": "财政金融部门",
            "classification_code": f"C0{i}",
            "topic_name": "科技金融与创新扶持材料",
            "risk_level": "高" if i % 2 else "中",
            "suggest_manual_review": suggest,
        }
        for i in range(1, count + 1)
    ]


class ServerTestCase(unittest.TestCase):
    """在临时数据库与临时上传目录上启动完整应用（含鉴权初始化）。"""

    def setUp(self):
        # 限流器是进程内全局状态：不清空的话，前一个用例的登录次数会把
        # 后一个用例顶到 429（串味）。
        ratelimit.reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-test-")
        tmp = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", tmp / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", tmp / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()
        self.client = TestClient(app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def login(self, username: str, password: str) -> str:
        response = self.client.post(
            "/api/auth/login", json={"username": username, "password": password}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}


class TestAuth(ServerTestCase):
    def test_login_success_and_me(self):
        token = self.login("admin", "admin123")
        response = self.client.get("/api/auth/me", headers=self.auth(token))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["username"], "admin")
        self.assertEqual(body["role"], "admin")

    def test_login_wrong_password(self):
        response = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "wrong"}
        )
        self.assertEqual(response.status_code, 401)

    def test_protected_endpoint_requires_token(self):
        response = self.client.get("/api/categories")
        self.assertEqual(response.status_code, 401)

    def test_invalid_token_rejected(self):
        response = self.client.get("/api/categories", headers=self.auth("invalid-token"))
        self.assertEqual(response.status_code, 401)

    def test_health_is_public_and_has_software_meta(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        software = response.json()["software"]
        self.assertIn("full_name", software)
        self.assertTrue(software["version"])


class TestUserManagement(ServerTestCase):
    def test_users_admin_only(self):
        operator_token = self.login("operator", "operator123")
        response = self.client.get("/api/users", headers=self.auth(operator_token))
        self.assertEqual(response.status_code, 403)

        admin_token = self.login("admin", "admin123")
        response = self.client.get("/api/users", headers=self.auth(admin_token))
        self.assertEqual(response.status_code, 200)
        usernames = {user["username"] for user in response.json()["users"]}
        self.assertEqual(usernames, {"admin", "operator", "reviewer"})

    def test_create_reset_delete_user(self):
        admin_token = self.login("admin", "admin123")
        headers = self.auth(admin_token)

        response = self.client.post(
            "/api/users",
            headers=headers,
            json={"username": "tester01", "password": "secret123", "role": "operator"},
        )
        self.assertEqual(response.status_code, 200, response.text)

        token = self.login("tester01", "secret123")
        self.assertTrue(token)

        response = self.client.post(
            "/api/users/tester01/password", headers=headers, json={"password": "newpass123"}
        )
        self.assertEqual(response.status_code, 200)
        token = self.login("tester01", "newpass123")
        self.assertTrue(token)

        response = self.client.delete("/api/users/tester01", headers=headers)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            "/api/auth/login", json={"username": "tester01", "password": "newpass123"}
        )
        self.assertEqual(response.status_code, 401)

    def test_cannot_delete_self_or_last_admin(self):
        admin_token = self.login("admin", "admin123")
        headers = self.auth(admin_token)
        response = self.client.delete("/api/users/admin", headers=headers)
        self.assertEqual(response.status_code, 400)

    def test_duplicate_username_rejected(self):
        admin_token = self.login("admin", "admin123")
        response = self.client.post(
            "/api/users",
            headers=self.auth(admin_token),
            json={"username": "operator", "password": "secret123", "role": "operator"},
        )
        self.assertEqual(response.status_code, 400)


class TestJobsAndReview(ServerTestCase):
    def seed_job(self, job_id: str = "job001", suggest: int = 1, uploader: str = "operator") -> None:
        store_module.record_job(job_id, uploader, seed_results(2, suggest), "")

    def test_jobs_list_and_detail(self):
        self.seed_job()
        token = self.login("operator", "operator123")
        response = self.client.get("/api/jobs", headers=self.auth(token))
        self.assertEqual(response.status_code, 200)
        jobs = response.json()["jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["job_id"], "job001")
        self.assertEqual(jobs[0]["pending_count"], 2)

        response = self.client.get("/api/jobs/job001", headers=self.auth(token))
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual(len(detail["items"]), 2)
        self.assertTrue(all(item["review_status"] == "待复核" for item in detail["items"]))

    def test_job_owner_isolation(self):
        """普通用户不可列出/读取/下载/修改他人的批量任务；管理员与复核员可跨用户访问。"""
        other = "someone_else"
        self.seed_job("job_other", uploader=other)
        upload_root = Path(app_module.UPLOAD_ROOT)
        job_dir = upload_root / "job_other"
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "manifest.json").write_text(
            json.dumps({"results": seed_results(2, 1)}), encoding="utf-8"
        )
        zip_path = upload_root / "job_other_classified.zip"
        zip_path.write_bytes(b"zip-bytes")

        operator_token = self.login("operator", "operator123")
        headers = self.auth(operator_token)

        jobs = self.client.get("/api/jobs", headers=headers).json()["jobs"]
        self.assertNotIn("job_other", {job["job_id"] for job in jobs})
        self.assertEqual(self.client.get("/api/jobs/job_other", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/download/job_other", headers=headers).status_code, 403)
        correction = self.client.post(
            "/api/jobs/job_other/corrections",
            headers=headers,
            json={"results": [{"filename": "材料1.txt", "department": "财政金融部门"}]},
        )
        self.assertEqual(correction.status_code, 403)

        reviewer_token = self.login("reviewer", "reviewer123")
        reviewer_headers = self.auth(reviewer_token)
        jobs = self.client.get("/api/jobs", headers=reviewer_headers).json()["jobs"]
        self.assertIn("job_other", {job["job_id"] for job in jobs})
        self.assertEqual(
            self.client.get("/api/jobs/job_other", headers=reviewer_headers).status_code, 200
        )
        self.assertEqual(
            self.client.get("/api/download/job_other", headers=reviewer_headers).status_code, 200
        )

    def test_review_transitions_and_permission(self):
        self.seed_job()
        operator_token = self.login("operator", "operator123")
        response = self.client.post(
            "/api/jobs/job001/review",
            headers=self.auth(operator_token),
            json={"filenames": ["材料1.txt"], "target_status": "已复核"},
        )
        self.assertEqual(response.status_code, 403)

        reviewer_token = self.login("reviewer", "reviewer123")
        headers = self.auth(reviewer_token)

        response = self.client.post(
            "/api/jobs/job001/review",
            headers=headers,
            json={"filenames": ["材料1.txt"], "target_status": "已复核"},
        )
        self.assertEqual(response.json()["updated_count"], 1)

        response = self.client.post(
            "/api/jobs/job001/review",
            headers=headers,
            json={"filenames": ["材料1.txt"], "target_status": "已归档"},
        )
        self.assertEqual(response.json()["updated_count"], 1)

        # 已归档不能再流转
        response = self.client.post(
            "/api/jobs/job001/review",
            headers=headers,
            json={"filenames": ["材料1.txt"], "target_status": "待复核"},
        )
        self.assertEqual(response.json()["updated_count"], 0)

        # 状态明细已留痕
        detail = self.client.get("/api/jobs/job001", headers=headers).json()
        item = next(i for i in detail["items"] if i["filename"] == "材料1.txt")
        self.assertEqual(item["review_status"], "已归档")
        self.assertEqual(item["reviewer"], "reviewer")

    def test_overall_stats(self):
        self.seed_job("jobA", suggest=1)
        self.seed_job("jobB", suggest=0)
        token = self.login("operator", "operator123")
        response = self.client.get("/api/jobs/stats", headers=self.auth(token))
        self.assertEqual(response.status_code, 200)
        stats = response.json()
        self.assertEqual(stats["job_count"], 2)
        self.assertEqual(stats["item_count"], 4)
        self.assertEqual(stats["status_counts"]["待复核"], 2)
        self.assertEqual(stats["status_counts"]["无需复核"], 2)
        self.assertEqual(stats["completion_rate"], 0.0)
        self.assertEqual(stats["risk_counts"]["高"] + stats["risk_counts"]["中"], 4)

    def test_backfill_from_upload_root(self):
        upload_root = Path(app_module.UPLOAD_ROOT)
        job_dir = upload_root / "legacy01"
        job_dir.mkdir(parents=True)
        manifest = {
            "job_id": "legacy01",
            "file_count": 1,
            "results": [
                {
                    "filename": "旧文件.txt",
                    "department": "未识别部门",
                    "classification_code": "C01",
                    "topic_name": "文化文物与公共文化服务材料",
                    "risk_level": "低",
                    "suggest_manual_review": 0,
                }
            ],
        }
        (job_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        added = store_module.backfill_from_upload_root(upload_root)
        self.assertEqual(added, 1)

        # 历史任务没有 uploader，普通用户不可见；管理员/复核员可见
        token = self.login("reviewer", "reviewer123")
        jobs = self.client.get("/api/jobs", headers=self.auth(token)).json()["jobs"]
        legacy = next(job for job in jobs if job["job_id"] == "legacy01")
        self.assertEqual(legacy["uploader"], "历史任务")
        self.assertEqual(legacy["file_count"], 1)


class TestUploadRules(ServerTestCase):
    def test_upload_size_limit(self):
        token = self.login("operator", "operator123")
        with mock.patch.object(app_module, "MAX_UPLOAD_BYTES", 10):
            response = self.client.post(
                "/api/classify",
                headers=self.auth(token),
                files={"files": ("big.txt", b"x" * 64, "text/plain")},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("上传限制", response.json()["detail"])

    def test_upload_count_limit(self):
        token = self.login("operator", "operator123")
        with mock.patch.object(app_module, "MAX_UPLOAD_COUNT", 1):
            response = self.client.post(
                "/api/classify",
                headers=self.auth(token),
                files=[
                    ("files", ("a.txt", b"hello", "text/plain")),
                    ("files", ("b.txt", b"hello", "text/plain")),
                ],
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("最多上传", response.json()["detail"])


class TestCorrectionReuse(ServerTestCase):
    """保存修正应复用原任务目录，而不是新建任务目录。"""

    def test_corrections_reuse_job_directory(self):
        # 避免测试污染真实标注样本表
        with mock.patch.object(app_module, "append_labeled_samples", return_value=0):
            token = self.login("operator", "operator123")
            headers = self.auth(token)

            response = self.client.post(
                "/api/classify-and-export",
                headers=headers,
                files={"files": ("样例材料.txt", "关于科技创新扶持资金的申请报告".encode("utf-8"), "text/plain")},
            )
            self.assertEqual(response.status_code, 200, response.text)
            job_id = response.json()["job_id"]

            response = self.client.post(
                f"/api/jobs/{job_id}/corrections",
                headers=headers,
                json={"results": [{"filename": "样例材料.txt", "suggest_manual_review": 0}]},
            )
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["job_id"], job_id)
            self.assertEqual(body["download_url"], f"/api/download/{job_id}")

            upload_root = Path(app_module.UPLOAD_ROOT)
            job_dirs = [p for p in upload_root.iterdir() if p.is_dir() and not p.name.startswith("uploads_")]
            self.assertEqual(job_dirs, [upload_root / job_id])
            self.assertTrue((upload_root / job_id / "人工修正记录.xlsx").exists())
            self.assertTrue((upload_root / f"{job_id}_classified.zip").exists())

    def test_download_with_token_query(self):
        with mock.patch.object(app_module, "append_labeled_samples", return_value=0):
            token = self.login("operator", "operator123")
            response = self.client.post(
                "/api/classify-and-export",
                headers=self.auth(token),
                files={"files": ("样例材料.txt", "关于科技创新扶持资金的申请报告".encode("utf-8"), "text/plain")},
            )
            job_id = response.json()["job_id"]

            response = self.client.get(f"/api/download/{job_id}?token={token}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "application/zip")

            response = self.client.get(f"/api/download/{job_id}")
            self.assertEqual(response.status_code, 401)


class TestPreprocessFileImage(ServerTestCase):
    """预处理图片端点：曾因手工调用 get_current_user 漏传 request 全部返回 500。

    浏览器 <img> 不能带 Authorization 头，只能走 ?token=；而本端点是手工调用
    鉴权函数（不是 FastAPI Depends），函数签名变更时最容易漏参数。用真实 PNG
    钉住「能取到图」和「未登录 401」，避免缩略图悄悄退化成破图占位。
    """

    def setUp(self):
        super().setUp()
        from PIL import Image
        self.png = Path(self._tmp.name) / "page.png"
        Image.new("RGB", (2, 2), "white").save(self.png)
        self.file_id = "probe_page_png"
        app_module._preprocess_registry[self.file_id] = {
            "original": str(self.png),
            "processed": None,
            "owner": "admin",
        }
        self.addCleanup(app_module._preprocess_registry.pop, self.file_id, None)

    def test_query_token_returns_png(self):
        token = self.login("admin", "admin123")
        response = self.client.get(
            f"/api/preprocess/file/{self.file_id}?kind=original&token={token}"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))

    def test_missing_token_is_401(self):
        response = self.client.get(f"/api/preprocess/file/{self.file_id}?kind=original")
        self.assertEqual(response.status_code, 401, response.text)

    def test_unknown_file_id_is_404(self):
        token = self.login("admin", "admin123")
        response = self.client.get(
            f"/api/preprocess/file/not-exist?kind=original&token={token}"
        )
        self.assertEqual(response.status_code, 404, response.text)


if __name__ == "__main__":
    unittest.main()
