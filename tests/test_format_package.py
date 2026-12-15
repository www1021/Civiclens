"""按文件格式分目录打包：格式判定、ZIP 结构、历史任务回退与两个 API。

重点验证两条设计约束：
1. 判定是确定性的——不盲信扩展名，容器要看内部结构，改名文件按内容归档；
2. 归档链路与解析链路的白名单分离——ppt/pptx 能整理，但不因此混进分类流水线。
"""
from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
import server.ratelimit as ratelimit
import server.store as store_module
from server import file_packager
from server.app import app

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def ooxml_bytes(folder: str) -> bytes:
    """构造最小的 docx/pptx/xlsx 容器：靠内部目录前缀区分子类型。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(f"{folder}/item.xml", "<x/>")
    return buf.getvalue()


def ole_bytes(marker: str) -> bytes:
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + marker.encode("utf-16-le") + b"\x00" * 32


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-format-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class FormatDetectionTest(TempDirCase):
    def test_ooxml_container_subtypes(self):
        cases = (
            ("汇报.docx", "word", file_packager.GROUP_WORD),
            ("汇报.pptx", "ppt", file_packager.GROUP_PPT),
            ("台账.xlsx", "xl", file_packager.GROUP_EXCEL),
        )
        for name, folder, expected in cases:
            with self.subTest(name=name):
                decision = file_packager.detect_format(self.write(name, ooxml_bytes(folder)))
                self.assertEqual(decision.group, expected)
                self.assertEqual(decision.evidence, "扩展名 + 文件头一致")

    def test_ole_container_subtype(self):
        decision = file_packager.detect_format(self.write("老通知.doc", ole_bytes("WordDocument")))
        self.assertEqual(decision.group, file_packager.GROUP_WORD)

    def test_plain_text_is_weak_evidence(self):
        """csv 的文件头是 text（弱判据），不能把扩展名声明的 Excel 表格推翻。"""
        decision = file_packager.detect_format(self.write("台账.csv", b"a,b\n1,2\n"))
        self.assertEqual(decision.group, file_packager.GROUP_EXCEL)
        self.assertIn("扩展名", decision.evidence)

    def test_mismatch_uses_real_content(self):
        decision = file_packager.detect_format(self.write("伪装.docx", PDF_BYTES))
        self.assertEqual(decision.group, file_packager.GROUP_PDF)
        self.assertIn("已按内容归档", decision.note)

    def test_pptx_named_as_docx(self):
        decision = file_packager.detect_format(self.write("其实是演示.docx", ooxml_bytes("ppt")))
        self.assertEqual(decision.group, file_packager.GROUP_PPT)

    def test_unknown_extension_falls_back_to_file_header(self):
        decision = file_packager.detect_format(self.write("无扩展名.bin", PDF_BYTES))
        self.assertEqual(decision.group, file_packager.GROUP_PDF)
        self.assertIn("文件头", decision.evidence)

    def test_unrecognizable_binary_never_silently_drops(self):
        decision = file_packager.detect_format(self.write("乱码.bin", b"\xff\xfe\xfd\xfc" * 8))
        self.assertEqual(decision.group, file_packager.GROUP_OTHER)
        self.assertIn("人工确认", decision.note)


class BuildFormatZipTest(TempDirCase):
    def test_zip_structure_manifest_and_duplicate_names(self):
        files = [
            self.write("汇报.pptx", ooxml_bytes("ppt")),
            self.write("说明.txt", "这是一份说明".encode("utf-8")),
            self.write("材料.pdf", PDF_BYTES),
            self.write("a/通知.txt", "甲".encode("utf-8")),
            self.write("b/通知.txt", "乙".encode("utf-8")),
        ]
        zip_path = self.root / "out.zip"
        info = file_packager.build_format_zip(files, zip_path, notes=["测试整理说明"])

        self.assertEqual(info["file_count"], 5)
        self.assertEqual(info["group_counts"][file_packager.GROUP_PPT], 1)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            self.assertIn("02_PPT 演示/汇报.pptx", names)
            self.assertIn("04_PDF 文件/材料.pdf", names)
            self.assertIn("06_文本文件/说明.txt", names)
            self.assertIn("06_文本文件/通知.txt", names)
            self.assertIn("06_文本文件/通知_2.txt", names)
            self.assertIn("整理说明.txt", names)
            self.assertEqual(zf.read("整理说明.txt").decode(), "测试整理说明\n")

            raw = zf.read("整理清单.csv")
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "清单需要 UTF-8 BOM，否则 Excel 中文乱码")
            rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            self.assertEqual(len(rows), 5)
            self.assertEqual(rows[0]["归入文件夹"], file_packager.GROUP_PPT)

    def test_allowed_root_skips_outside_files(self):
        local = self.write("内部.txt", "内部".encode("utf-8"))
        with tempfile.TemporaryDirectory(prefix="civiclens-outside-") as outside_dir:
            external = Path(outside_dir) / "外部.txt"
            external.write_text("外部", encoding="utf-8")
            zip_path = self.root / "out.zip"
            info = file_packager.build_format_zip(
                [local, external], zip_path, allowed_root=self.root
            )
        self.assertEqual(info["file_count"], 1)
        self.assertEqual(info["skipped"], ["外部.txt"])
        with zipfile.ZipFile(zip_path) as zf:
            self.assertIn("06_文本文件/内部.txt", zf.namelist())
            self.assertNotIn("06_文本文件/外部.txt", zf.namelist())

    def test_missing_source_is_recorded_not_silently_dropped(self):
        zip_path = self.root / "out.zip"
        info = file_packager.build_format_zip([self.root / "不存在.txt"], zip_path)
        self.assertEqual(info["file_count"], 0)
        self.assertEqual(info["rows"][0]["判定依据"], "源文件不存在")
        with zipfile.ZipFile(zip_path) as zf:
            self.assertIn("整理清单.csv", zf.namelist())


class FilesFromJobTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.upload_root = self.root / "upload_jobs"
        self.job_dir = self.upload_root / "job1"
        self.job_dir.mkdir(parents=True)

    def _manifest(self, results: list[dict]) -> None:
        (self.job_dir / "manifest.json").write_text(
            json.dumps({"results": results}, ensure_ascii=False), encoding="utf-8"
        )

    def test_prefers_original_file(self):
        original = self.write("upload_jobs/uploads_x/原件.txt", "内容".encode("utf-8"))
        self._manifest([{"filename": "原件.txt", "source_path": str(original)}])
        files, notes = file_packager.files_from_job(self.job_dir, self.upload_root)
        self.assertEqual([p.name for p in files], ["原件.txt"])
        self.assertEqual(notes, [])

    def test_falls_back_to_archived_copy(self):
        missing = self.upload_root / "uploads_x" / "原件.txt"
        copy_dir = self.job_dir / "classified_files" / "部门" / "C01_类别"
        copy_dir.mkdir(parents=True)
        (copy_dir / "原件.txt").write_text("内容", encoding="utf-8")
        self._manifest([{"filename": "原件.txt", "source_path": str(missing)}])
        files, notes = file_packager.files_from_job(self.job_dir, self.upload_root)
        self.assertEqual([p.name for p in files], ["原件.txt"])
        self.assertTrue(any("归档副本" in note for note in notes))

    def test_outside_manifest_path_is_ignored(self):
        self._manifest([{"filename": "敏感.txt", "source_path": "/etc/hosts"}])
        files, _ = file_packager.files_from_job(self.job_dir, self.upload_root)
        self.assertEqual(files, [])

    def test_no_manifest_still_uses_archived_copies(self):
        copy_dir = self.job_dir / "classified_files" / "部门" / "C01_类别"
        copy_dir.mkdir(parents=True)
        (copy_dir / "遗留.txt").write_text("内容", encoding="utf-8")
        files, notes = file_packager.files_from_job(self.job_dir, self.upload_root)
        self.assertEqual([p.name for p in files], ["遗留.txt"])
        self.assertTrue(any("缺少 manifest" in note for note in notes))


class FormatPackageApiTest(unittest.TestCase):
    def setUp(self):
        ratelimit.reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-format-api-")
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

    def login(self, username: str = "operator", password: str = "operator123") -> str:
        response = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["token"]

    def auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def test_upload_package_returns_zip_with_format_folders(self):
        token = self.login()
        response = self.client.post(
            "/api/package-by-format",
            headers=self.auth(token),
            files=[
                ("files", ("汇报.pptx", ooxml_bytes("ppt"), "application/octet-stream")),
                ("files", ("说明.txt", "中文说明".encode("utf-8"), "text/plain")),
                ("files", ("材料.pdf", PDF_BYTES, "application/pdf")),
            ],
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertEqual(response.headers["x-file-count"], "3")
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            names = zf.namelist()
            self.assertIn("02_PPT 演示/汇报.pptx", names)
            self.assertIn("06_文本文件/说明.txt", names)
            self.assertIn("04_PDF 文件/材料.pdf", names)
            self.assertIn("整理清单.csv", names)

    def test_upload_package_requires_auth(self):
        response = self.client.post(
            "/api/package-by-format",
            files=[("files", ("说明.txt", "内容".encode("utf-8"), "text/plain"))],
        )
        self.assertEqual(response.status_code, 401)

    def test_packaging_whitelist_is_separate_from_classify(self):
        """pptx 可以整理，但不能因此混进会产出空文本的分类/解析链路。"""
        token = self.login()
        classify = self.client.post(
            "/api/classify",
            headers=self.auth(token),
            files=[("files", ("汇报.pptx", ooxml_bytes("ppt"), "application/octet-stream"))],
        )
        self.assertEqual(classify.status_code, 400)
        self.assertIn("不支持的文件类型", classify.json()["detail"])

        package = self.client.post(
            "/api/package-by-format",
            headers=self.auth(token),
            files=[("files", ("汇报.pptx", ooxml_bytes("ppt"), "application/octet-stream"))],
        )
        self.assertEqual(package.status_code, 200, package.text)

    def test_job_package_reformats_existing_files(self):
        token = self.login()
        with mock.patch.object(app_module, "append_labeled_samples", return_value=0):
            created = self.client.post(
                "/api/classify-and-export",
                headers=self.auth(token),
                files=[("files", ("样例材料.txt", "关于科技创新的通知".encode("utf-8"), "text/plain"))],
            )
        self.assertEqual(created.status_code, 200, created.text)
        job_id = created.json()["job_id"]

        response = self.client.get(f"/api/jobs/{job_id}/package-by-format?token={token}")
        self.assertEqual(response.status_code, 200, response.text)
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            self.assertIn("06_文本文件/样例材料.txt", zf.namelist())

    def test_job_package_owner_isolation(self):
        token = self.login()
        store_module.record_job("job_other", "someone_else", [], "")
        job_dir = Path(app_module.UPLOAD_ROOT) / "job_other" / "classified_files" / "x"
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "别人.txt").write_text("内容", encoding="utf-8")

        self.assertEqual(
            self.client.get(f"/api/jobs/job_other/package-by-format?token={token}").status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/api/jobs/job_other/package-by-format").status_code,
            401,
        )

    def test_job_package_without_any_file_returns_404(self):
        token = self.login()
        store_module.record_job("job_empty", "operator", [], "")
        (Path(app_module.UPLOAD_ROOT) / "job_empty").mkdir(parents=True, exist_ok=True)
        response = self.client.get(f"/api/jobs/job_empty/package-by-format?token={token}")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
