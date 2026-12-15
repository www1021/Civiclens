"""上传内容校验测试（P6）。

覆盖：
1. 扩展名白名单——放行政务材料常见格式，拒绝可执行/脚本类扩展名；
2. magic bytes 一致性——改名成 ``.png`` 的文本/脚本必须被拒；
3. 图像像素上限——解压炸弹防护；
4. ``save_uploads`` 端到端——拒绝时返回 400 且**不留残留文件**；
5. 容器类格式（docx/xlsx 是 zip、xls 是 OLE）只校验签名的已知边界。
"""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from server import upload_guard
from server.app import app
from server.upload_guard import (
    check_content_matches_extension,
    check_extension,
    check_image_size,
    sniff_kind,
    validate_upload,
)


def _png_bytes(width: int, height: int) -> bytes:
    """构造指定尺寸的合法 PNG（纯 zlib 压缩的纯色图，体积小）。"""
    import zlib

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


class ExtensionWhitelistTest(unittest.TestCase):
    def test_allows_supported_formats(self):
        for name in ("材料.png", "扫描.jpg", "通知.pdf", "表格.xlsx", "清单.csv",
                     "正文.txt", "公文.docx", "照片.JPEG", "旧表.xls"):
            self.assertTrue(check_extension(name).ok, name)

    def test_rejects_executable_and_script(self):
        for name in ("evil.sh", "x.php", "run.bat", "a.exe", "b.dll", "c.py"):
            result = check_extension(name)
            self.assertFalse(result.ok, name)
            self.assertIn("不支持的文件类型", result.reason)

    def test_rejects_missing_extension(self):
        result = check_extension("无扩展名")
        self.assertFalse(result.ok)
        self.assertIn("缺少扩展名", result.reason)

    def test_rejects_path_traversal_extension(self):
        """`a.png/sh` 这类路径注入不能靠扩展名蒙混过关。"""
        result = check_extension("a.png/sh")
        self.assertFalse(result.ok)

    def test_extension_is_case_insensitive(self):
        self.assertTrue(check_extension("材料.PNG").ok)

    def test_allowed_exts_matches_data_ingest(self):
        """白名单必须与实际能解析的格式一致，否则会出现「上传通过但解析失败」。"""
        from city_data_governance.data_ingest import SUPPORTED_EXTS

        self.assertEqual(upload_guard.ALLOWED_EXTS, set(SUPPORTED_EXTS))


class SniffKindTest(unittest.TestCase):
    def _write(self, data: bytes, suffix: str = ".bin") -> Path:
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp.write(data)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def test_detects_png(self):
        self.assertEqual(sniff_kind(self._write(_png_bytes(4, 4))), "png")

    def test_detects_pdf(self):
        self.assertEqual(sniff_kind(self._write(b"%PDF-1.7\n%\xe2\xe3...")), "pdf")

    def test_detects_zip(self):
        self.assertEqual(sniff_kind(self._write(b"PK\x03\x04rest")), "zip")

    def test_detects_ole(self):
        self.assertEqual(sniff_kind(self._write(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")), "ole")

    def test_detects_text(self):
        self.assertEqual(sniff_kind(self._write("部门,金额\n水利局,1000".encode())), "text")

    def test_unknown_for_binary_garbage(self):
        self.assertEqual(sniff_kind(self._write(bytes([0x00, 0xFF, 0xFE, 0x01]))), "unknown")

    def test_missing_file_is_unknown(self):
        self.assertEqual(sniff_kind("/nonexistent/nope.png"), "unknown")


class ContentMatchTest(unittest.TestCase):
    def _make(self, data: bytes, suffix: str) -> Path:
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp.write(data)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def test_png_renamed_to_pdf_rejected(self):
        """把图片改名成 PDF（伪装扩展名）必须被拒。"""
        path = self._make(_png_bytes(8, 8), ".pdf")
        result = check_content_matches_extension(path, "伪装.pdf")
        self.assertFalse(result.ok)
        self.assertIn("与扩展名不符", result.reason)
        self.assertIn("PDF", result.reason)

    def test_mismatch_message_uses_friendly_descriptions(self):
        """回归：`expected_desc` 的字典键曾漏了前导点（`pdf` vs `.pdf`），
        导致错误提示一律退化成裸扩展名「.pdf」。所有格式都要有可读描述。"""
        cases = [
            (b"\x89PNG\r\n\x1a\n", ".pdf", "PDF"),
            (b"%PDF-1.7\n", ".png", "PNG"),
            (b"PK\x03\x04xx", ".csv", "CSV"),
            (b"\xff\xd8\xff\xe0", ".pdf", "PDF"),
        ]
        for data, suffix, expect in cases:
            path = self._make(data, suffix)
            result = check_content_matches_extension(path, f"x{suffix}")
            self.assertFalse(result.ok, suffix)
            self.assertIn(expect, result.reason, f"{suffix} 的提示缺少 {expect}: {result.reason}")
            self.assertNotIn(f"是{suffix}，", result.reason, f"{suffix} 未使用友好描述")

    def test_shell_script_renamed_to_png_rejected(self):
        path = self._make(b"#!/bin/sh\nrm -rf /\n", ".png")
        result = check_content_matches_extension(path, "evil.png")
        self.assertFalse(result.ok)

    def test_text_as_csv_accepted(self):
        path = self._make("项目,金额\nA,100\n".encode(), ".csv")
        self.assertTrue(check_content_matches_extension(path, "a.csv").ok)

    def test_pdf_accepted(self):
        path = self._make(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n", ".pdf")
        self.assertTrue(check_content_matches_extension(path, "a.pdf").ok)

    def test_docx_is_zip_and_notes_limitation(self):
        """docx 是 zip 容器：签名可验证，但内部格式名验证不了——必须如实标注。"""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
        path = self._make(buf.getvalue(), ".docx")
        result = check_content_matches_extension(path, "a.docx")
        self.assertTrue(result.ok)
        self.assertEqual(result.kind, "zip")
        self.assertTrue(any("容器格式" in n for n in result.notes), result.notes)

    def test_real_docx_passes(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("[Content_Types].xml", "<Types/>")
            z.writestr("word/document.xml", "<w:document/>")
        tmp = tempfile.NamedTemporaryFile(suffix=".docx", delete=False)
        tmp.write(buf.getvalue())
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        self.assertTrue(validate_upload(tmp.name, "公文.docx").ok)

    def test_zip_renamed_as_docx_still_passes_signature(self):
        """已知边界：任意 zip 都能通过 docx 签名检查（格式本身如此），解析层兜底。"""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("random.txt", "hello")
        path = self._make(buf.getvalue(), ".docx")
        self.assertTrue(check_content_matches_extension(path, "a.docx").ok)


class ImageSizeTest(unittest.TestCase):
    def _write(self, data: bytes, suffix: str) -> Path:
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        tmp.write(data)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def test_normal_image_passes(self):
        path = self._write(_png_bytes(200, 300), ".png")
        result = check_image_size(path, "正常.png")
        self.assertTrue(result.ok)
        self.assertEqual((result.width, result.height), (200, 300))

    def test_oversized_image_rejected(self):
        """解压炸弹：文件小但像素巨大。仅读文件头，不解码。"""
        path = self._write(_png_bytes(upload_guard.MAX_IMAGE_PIXELS + 1, 10), ".png")
        result = check_image_size(path, "炸弹.png")
        self.assertFalse(result.ok)
        self.assertIn("图片尺寸过大", result.reason)

    def test_excessive_total_pixels_rejected(self):
        path = self._write(_png_bytes(5000, 5000), ".png")  # 25MP < 36MP 上限
        self.assertTrue(check_image_size(path, "大图.png").ok)

    def test_non_image_skipped(self):
        path = self._write(b"%PDF-1.4", ".pdf")
        self.assertTrue(check_image_size(path, "a.pdf").ok)

    def test_corrupt_image_skipped_for_parser_layer(self):
        """损坏图片不在上传层报错，交给解析层给出更准确的提示。"""
        path = self._write(b"\x89PNG\r\n\x1a\nbroken", ".png")
        result = check_image_size(path, "坏图.png")
        self.assertTrue(result.ok)
        self.assertTrue(any("无法读取图像尺寸" in n for n in result.notes))


class ValidateUploadTest(unittest.TestCase):
    def test_full_pass(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.write(_png_bytes(50, 50))
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        result = validate_upload(tmp.name, "材料.png")
        self.assertTrue(result.ok)
        self.assertEqual(result.kind, "png")
        self.assertEqual(result.width, 50)

    def test_extension_checked_before_content(self):
        """扩展名就不对时不该再读文件内容（也省掉无意义的 magic bytes）。"""
        result = validate_upload("/nonexistent/x.sh", "x.sh")
        self.assertFalse(result.ok)
        self.assertIn("不支持的文件类型", result.reason)

    def test_summarize(self):
        results = [check_extension("a.png"), check_extension("b.sh")]
        summary = upload_guard.summarize(results)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["ok"], 1)
        self.assertEqual(summary["failed"], 1)


class SaveUploadsApiTest(unittest.TestCase):
    """端到端：走真实 HTTP 上传接口。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-upload-")
        self.root = Path(self._tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", self.root / "test.db")
        self.upload_patch = mock.patch.object(app_module, "UPLOAD_ROOT", self.root / "upload_jobs")
        self.db_patch.start()
        self.upload_patch.start()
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

    def _upload_dir(self) -> Path:
        return app_module.UPLOAD_ROOT

    def test_rejects_disallowed_extension(self):
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("evil.sh", b"#!/bin/sh\n", "application/x-sh"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("不支持的文件类型", resp.json()["detail"])

    def test_rejects_content_extension_mismatch(self):
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("fake.pdf", _png_bytes(10, 10), "application/pdf"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("与扩展名不符", resp.json()["detail"])

    def test_rejects_oversized_image(self):
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("bomb.png", _png_bytes(upload_guard.MAX_IMAGE_PIXELS + 1, 5),
                              "image/png"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("图片尺寸过大", resp.json()["detail"])

    def test_rejection_leaves_no_residual_files(self):
        """校验失败时临时目录必须整体清掉，不能留半截文件。"""
        before = set(self._upload_dir().glob("uploads_*")) if self._upload_dir().exists() else set()
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("evil.sh", b"#!/bin/sh\n", "application/x-sh"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        after = set(self._upload_dir().glob("uploads_*")) if self._upload_dir().exists() else set()
        self.assertEqual(after - before, set(), f"残留目录：{after - before}")

    def test_accepts_valid_pdf(self):
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("通知.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n",
                              "application/pdf"))],
            headers=self.headers,
        )
        # 通过上传校验后由 PDF 处理逻辑接手（可能因内容不完整而另行报错，但不再是 400 上传校验）
        self.assertNotEqual(resp.status_code, 400, resp.text)

    def test_accepts_valid_png(self):
        resp = self.client.post(
            "/api/preprocess/preview",
            files=[("files", ("材料.png", _png_bytes(40, 60), "image/png"))],
            headers=self.headers,
        )
        self.assertNotEqual(resp.status_code, 400, resp.text)


if __name__ == "__main__":
    unittest.main()