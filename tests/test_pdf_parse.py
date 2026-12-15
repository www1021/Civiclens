"""PDF 逐页解析测试（P2 主流程）：文本层提取 / 扫描页 OCR / 页面图接口。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

import server.app as app_module
import server.database as database_module
from city_data_governance.vision.pdf_parse import (
    page_filename,
    prepare_pdf_pages,
    text_page_entry,
)
from server.app import app


def _make_pdf(path: Path) -> None:
    """生成两页 PDF：第 1 页有文本层，第 2 页为空（模拟扫描页）。"""
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    c.drawString(72, 760, "This page has a real text layer with enough characters.")
    c.showPage()
    c.showPage()
    c.save()


def _make_multiline_pdf(path: Path) -> None:
    """三行正文 + 页码：用于验证文本层按行切块与 bbox。"""
    c = canvas.Canvas(str(path), pagesize=(595, 842))
    c.drawString(72, 760, "First body line with enough characters for extraction.")
    c.drawString(72, 730, "Second body line continues the document text.")
    c.drawString(72, 700, "Third body line closes the body paragraph.")
    c.drawString(260, 40, "- 1 -")
    c.save()


class PdfParseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-pdf-")
        self.root = Path(self._tmp.name)
        self.pdf = self.root / "通知.pdf"
        _make_pdf(self.pdf)
        self.out = self.root / "pdf_pages"

    def tearDown(self):
        self._tmp.cleanup()

    def test_prepare_pages_keeps_page_number_and_image(self):
        pages = prepare_pdf_pages(str(self.pdf), str(self.out), upload_root=self.root)
        self.assertEqual(len(pages), 2)
        self.assertEqual([p["page_number"] for p in pages], [1, 2])
        self.assertTrue(pages[0]["is_text_page"])
        self.assertFalse(pages[1]["is_text_page"])
        for page in pages:
            self.assertTrue(Path(page["image_path"]).exists())
            self.assertEqual(page["page_image"], f"pdf_pages/page_{page['page_number']:04d}.png")

    def test_text_page_entry(self):
        pages = prepare_pdf_pages(str(self.pdf), str(self.out), upload_root=self.root)
        entry = text_page_entry(pages[0], "通知.pdf")
        self.assertEqual(entry["filename"], "通知_第1页.png")
        self.assertEqual(entry["source_type"], "text")
        self.assertEqual(entry["block_count"], 1)
        self.assertEqual(entry["blocks"][0]["source"], "text_extraction")
        self.assertIn("text layer", entry["full_text"])
        self.assertEqual(entry["mean_confidence"], 1.0)

    def test_text_page_splits_lines_with_line_bboxes(self):
        pdf = self.root / "多行.pdf"
        _make_multiline_pdf(pdf)
        pages = prepare_pdf_pages(str(pdf), str(self.out / "multi"), upload_root=self.root)
        entry = text_page_entry(pages[0], "多行.pdf")

        self.assertEqual(entry["block_count"], 4)
        texts = [b["text"] for b in entry["blocks"]]
        self.assertEqual(texts[0], "First body line with enough characters for extraction.")
        self.assertEqual(texts[-1], "- 1 -")
        self.assertEqual(entry["blocks"][-1]["type"], "footer")
        # 每行 bbox 只覆盖本行，不能退化成整页
        width, height = entry["page_width"], entry["page_height"]
        for block in entry["blocks"]:
            x0, y0, x1, y1 = block["bbox"]
            self.assertGreater(x1, x0)
            self.assertGreater(y1 - y0, 5, "行高不应塌成 1~2px")
            self.assertLess((y1 - y0), height / 3)
            self.assertTrue(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height)
        # full_text 与 blocks 顺序一致
        self.assertEqual(entry["full_text"], "\n".join(texts))
        self.assertEqual([b["reading_order"] for b in entry["blocks"]], [1, 2, 3, 4])

    def test_page_filename_unique(self):
        self.assertEqual(page_filename("a/b/通知.pdf", 3), "通知_第3页.png")
        self.assertNotEqual(page_filename("通知.pdf", 1), page_filename("通知.pdf", 2))


class OcrPdfHandlerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-pdf-handler-")
        self.root = Path(self._tmp.name)
        self.pdf = self.root / "通知.pdf"
        _make_pdf(self.pdf)

    def tearDown(self):
        self._tmp.cleanup()

    def test_handler_processes_text_and_scan_pages(self):
        fake = {
            "available": True, "block_count": 1, "full_text": "扫描页内容",
            "blocks": [{"block_id": "l0", "type": "paragraph", "text": "扫描页内容",
                        "bbox": [0, 0, 10, 10], "confidence": 0.95,
                        "low_confidence": False, "reading_order": 1, "source": "ocr"}],
            "low_confidence_count": 0, "low_confidence_ratio": 0.0, "mean_confidence": 0.95,
            "error": "",
        }
        with mock.patch.object(app_module, "ocr_image", return_value=fake) as ocr_mock, \
                mock.patch.object(app_module, "layout_available", return_value=False):
            result = app_module._ocr_parse_handler(
                {"paths": [str(self.pdf)], "upload_root": str(self.root)}, lambda a, b, stage="": None
            )
        self.assertEqual(len(result["files"]), 2)
        text_page, scan_page = result["files"]
        self.assertEqual(text_page["source_type"], "text")
        self.assertEqual(scan_page["source_type"], "scan")
        self.assertEqual(scan_page["page_number"], 2)
        self.assertEqual(scan_page["source_filename"], "通知.pdf")
        self.assertEqual(scan_page["blocks"][0]["page_number"], 2)
        self.assertTrue(Path(self.root / scan_page["page_image"]).exists())
        # 文本页不调用 OCR，只有扫描页调用一次
        self.assertEqual(ocr_mock.call_count, 1)

    def test_handler_degrades_on_broken_pdf(self):
        broken = self.root / "broken.pdf"
        broken.write_bytes(b"%PDF-1.4 not really a pdf")
        with mock.patch.object(app_module, "layout_available", return_value=False):
            result = app_module._ocr_parse_handler(
                {"paths": [str(broken)], "upload_root": str(self.root)}, lambda a, b, stage="": None
            )
        self.assertEqual(len(result["files"]), 1)
        self.assertIn("pdf_render_failed", result["files"][0]["error"])


class PageImageApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-page-image-")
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
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        self._tmp.cleanup()

    def _insert_task(self, page_image: str, params: dict | None = None,
                     filename: str = "通知_第1页.png"):
        files = [{"filename": filename, "source_filename": filename,
                  "page_number": 1, "page_image": page_image,
                  "blocks": [], "full_text": ""}]
        with database_module.get_conn() as conn:
            conn.execute(
                "INSERT INTO async_tasks (task_id, task_type, status, params_json, result_json, owner, created_at) "
                "VALUES ('p1', 'ocr_parse', 'succeeded', ?, ?, 'alice', '2026-10-19T00:00:00')",
                (json.dumps(params or {}, ensure_ascii=False),
                 json.dumps({"files": files}, ensure_ascii=False)),
            )

    def test_serves_legacy_image_task_by_source_name(self):
        """旧任务没有 page_image 字段时，按 params.paths 的文件名回查原图。"""
        img = app_module.UPLOAD_ROOT / "uploads_old" / "scan.png"
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(b"\x89PNG\r\n\x1a\nlegacy")
        self._insert_task("", params={"paths": [str(img)]}, filename="scan.png")
        resp = self.client.get("/api/tasks/p1/page-image/0", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"\x89PNG\r\n\x1a\nlegacy")

    def test_serves_page_image_with_token_query(self):
        rel = "uploads_x/pdf_pages/page_0001.png"
        target = app_module.UPLOAD_ROOT / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self._insert_task(rel)
        resp = self.client.get(
            f"/api/tasks/p1/page-image/0?token={self.token}"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"\x89PNG\r\n\x1a\nfake")

    def test_rejects_path_traversal(self):
        self._insert_task("../../etc/passwd")
        resp = self.client.get("/api/tasks/p1/page-image/0", headers=self.headers)
        self.assertEqual(resp.status_code, 404)

    def test_rejects_other_user(self):
        from server.auth import create_user

        create_user("op9", "op123456", "operator")
        token = self.client.post(
            "/api/auth/login", json={"username": "op9", "password": "op123456"}
        ).json()["token"]
        self._insert_task("uploads_x/page.png")
        resp = self.client.get(
            f"/api/tasks/p1/page-image/0?token={token}"
        )
        self.assertEqual(resp.status_code, 403)


if __name__ == "__main__":
    unittest.main()
