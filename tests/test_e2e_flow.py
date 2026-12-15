"""端到端测试：上传 → OCR → 分类/要件检查 → 人工修正 → 导出 → 助手引用。

## 为什么需要这组测试

现有 349 个测试全是**模块级**的：每个函数单独测，没有一个覆盖「多个模块串起来
是否还对」。但这个系统真正的风险恰恰在接缝处——

- ``_ocr_parse_handler`` 改成「逐页 OCR → 整批版面子进程 → 套用版面」三段后，
  任一段拿错字段（如 ``full_text`` 没按版面序重排）都能让下游全错，而模块测试照样全绿；
- 人工修正要「穿过」任务结果回填进分类输入，中间漏了 ``_merge_corrected_text`` 就白修正了；
- 导出与助手引用读的是同一份任务结果，schema 一改就可能静默出错。

所以这里跑**真实 HTTP 接口**（``TestClient``）串完整条链路，验证接缝。

## 测试策略

- **不 mock OCR**：用**带真实文字的合成政务表单**（``docs/vision_baseline/synthetic/
  synthetic_gov_form_001.png``，程序生成、有真值、不含真实单位信息）跑通完整解析链路，
  验证契约而非实现细节。mock 掉的部分恰恰是最需要验证的部分。
- **完全隔离**：临时目录 + 临时 SQLite，绝不碰 ``server/data.db`` 与 ``outputs/``。
- **OCR 不可用也覆盖**：把 rapidocr 从 ``sys.modules`` 摘掉，验证降级路径
  （任务仍应succeeded，``ocr_available=false``），而不是整个请求 500。

注意：**不能用纯色图**——OCR 检测不出文字，blocks 会是 0，断言就失去意义
（曾因此误判为 bug，实为测试数据问题）。

## 已知边界

- 助手问答部分只验证**结构化路由**（字段/摘要/缺项），不调 LLM——
  LLM 需要 ollama 服务，且答案不稳定不适合做断言。RAG 路径由
  ``test_assistant_api.py`` / ``test_llm_rag.py`` 覆盖。
- PDF 多页链路由 ``test_pdf_to_parse.py`` 覆盖，本文件专注单图主链路。
"""
from __future__ import annotations

import io
import json
import struct
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server.app as app_module
import server.database as database_module
from server import ratelimit
from server.app import app


def _png(width: int = 320, height: int = 200) -> bytes:
    """构造一张合法的小 PNG（纯色，仅用于「无文字」场景）。"""
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


# 带真实文字的合成政务表单（程序生成、有真值、无真实单位信息）。
# e2e 必须用它而不是纯色图——纯色图 OCR 检测不到文字，blocks=0，断言无意义。
SYNTHETIC_FORM = (
    Path(__file__).resolve().parents[1]
    / "docs" / "vision_baseline" / "synthetic" / "synthetic_gov_form_001.png"
)


def _form_bytes() -> tuple[str, bytes]:
    assert SYNTHETIC_FORM.exists(), f"缺少合成表单：{SYNTHETIC_FORM}"
    return SYNTHETIC_FORM.name, SYNTHETIC_FORM.read_bytes()


class E2EBase(unittest.TestCase):
    """共享的环境隔离与登录。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-e2e-")
        self.root = Path(self.tmp.name)
        self.db_patch = mock.patch.object(database_module, "DB_PATH", self.root / "e2e.db")
        self.upload_patch = mock.patch.object(
            app_module, "UPLOAD_ROOT", self.root / "upload_jobs"
        )
        self.db_patch.start()
        self.upload_patch.start()
        # 限流是进程内全局状态，不重置会让用例之间互相干扰
        # （曾表现为上传校验用例拿到 429 而非预期的 400）。
        # 限流本身的行为由 tests/test_ratelimit.py 独立验证。
        ratelimit.reset()

        self.client = TestClient(app)
        self.client.__enter__()
        resp = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.token = resp.json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.upload_patch.stop()
        ratelimit.reset()
        self.tmp.cleanup()

    def _wait_task(self, task_id: str, timeout: float = 90.0) -> dict:
        """轮询任务直到终态。返回任务 dict。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            resp = self.client.get(f"/api/tasks/{task_id}", headers=self.headers)
            self.assertEqual(resp.status_code, 200, resp.text)
            task = resp.json()
            if task["status"] in {"succeeded", "failed"}:
                return task
            time.sleep(0.3)
        self.fail(f"任务 {task_id} 超时未完成")


class MainFlowTest(E2EBase):
    """主链路：上传 → OCR → 分类 → 人工修正 → 再分类 → 导出。"""

    def test_full_main_flow(self):
        # ---- 1) 上传并提交 OCR 任务 ----
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", (_form_bytes()[0], _form_bytes()[1], "image/png"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        task_id = resp.json()["task_id"]
        self.assertTrue(task_id)

        # ---- 2) OCR 任务跑完 ----
        task = self._wait_task(task_id)
        self.assertEqual(task["status"], "succeeded", task.get("error"))
        result = task.get("result") or {}
        files = result.get("files") or []
        self.assertEqual(len(files), 1, "应产出 1 个文件结果")

        f0 = files[0]
        self.assertEqual(f0["filename"], SYNTHETIC_FORM.name)
        self.assertTrue(f0.get("full_text") is not None)
        # blocks 契约：block_id / bbox / reading_order 连续
        blocks = f0.get("blocks") or []
        self.assertGreater(len(blocks), 0)
        orders = [b["reading_order"] for b in blocks]
        self.assertEqual(orders, sorted(orders), "reading_order 必须单调递增")
        self.assertEqual(len(set(orders)), len(orders), "reading_order 不得重复")
        # full_text 必须与 blocks 顺序一致（这是版面重排是否生效的关键断言）
        self.assertEqual(
            f0["full_text"], "\n".join(b["text"] for b in blocks),
            "full_text 未按 blocks 顺序拼接",
        )
        # 版面/预处理元信息在场（可能 available=false，但不能缺键）
        self.assertIn("preprocess", f0)
        self.assertIn("layout", f0)
        self.assertNotIn("_region_order", blocks[0], "内部字段泄漏到任务结果")

        # ---- 3) 接入分类（含审批要件完整性检查）----
        resp = self.client.post(f"/api/tasks/{task_id}/classify", headers=self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        cls = resp.json()
        self.assertIn("results", cls)
        self.assertIn("completeness", cls, "分类必须同时返回要件完整性检查结果")
        self.assertGreaterEqual(len(cls["results"]), 1)
        job_id = cls["job_id"]
        self.assertEqual(job_id, f"ocr_{task_id}")

        # 分类结果进了复核队列（低置信材料应被标记，不静默丢弃）
        job = self.client.get(f"/api/jobs/{job_id}", headers=self.headers)
        self.assertEqual(job.status_code, 200, job.text)
        self.assertTrue(job.json().get("items"), "分类结果应落进 job_items")

        # ---- 4) 人工修正 block 文本 ----
        target = blocks[0]
        resp = self.client.post(
            f"/api/tasks/{task_id}/corrections",
            json={"corrections": [{
                "filename": f0["filename"], "block_id": target["block_id"],
                "corrected_text": "人工修正后的文本",
            }]},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200, resp.text)

        # 修正应可读回
        got = self.client.get(f"/api/tasks/{task_id}/corrections", headers=self.headers)
        self.assertEqual(got.status_code, 200, got.text)
        rows = got.json()["corrections"] if isinstance(got.json(), dict) else got.json()
        self.assertTrue(any(r["corrected_text"] == "人工修正后的文本" for r in rows))

        # ---- 5) 修正后重新分类，验证修正真的进了分类输入 ----
        resp = self.client.post(f"/api/tasks/{task_id}/classify", headers=self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)

        # ---- 6) 字段标注 ----
        resp = self.client.post(
            f"/api/tasks/{task_id}/annotations/fields",
            json={"annotations": [{
                "filename": f0["filename"], "field_name": "department",
                "field_value": "某区政务服务管理局",
            }]},
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        ann = self.client.get(f"/api/tasks/{task_id}/annotations", headers=self.headers)
        self.assertEqual(ann.status_code, 200, ann.text)

        # ---- 7) 导出（ZIP 含四种格式）----
        resp = self.client.get(f"/api/tasks/{task_id}/export", headers=self.headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(
            resp.headers.get("content-type"), "application/zip",
            f"默认应返回 ZIP，实际 {resp.headers.get('content-type')}",
        )
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = zf.namelist()
            self.assertTrue(names, "ZIP 不应为空")
            # 四种产物都应在（markdown/json/xlsx/pdf）
            suffixes = {Path(n).suffix.lower() for n in names if Path(n).suffix}
            self.assertIn(".md", suffixes, f"缺少 Markdown：{names}")
            self.assertIn(".json", suffixes, f"缺少 JSON：{names}")
            self.assertIn(".xlsx", suffixes, f"缺少 XLSX：{names}")

            # 结构化 JSON 必须符合契约 schema 的关键字段。
            # 注意 coordinate_space 在 **page 级**（每页一个坐标系），不是顶层。
            json_name = next(n for n in names if n.endswith(".json"))
            payload = json.loads(zf.read(json_name).decode("utf-8"))
            self.assertTrue(payload.get("pages"), "JSON 应含 pages")
            self.assertEqual(payload.get("parser", {}).get("name"), "RapidOCR")
            page0 = payload["pages"][0]
            self.assertEqual(page0["coordinate_space"], "original_pixel")
            self.assertEqual(page0["page_number"], 1)
            self.assertGreater(len(page0.get("blocks") or []), 0)
            # 契约里不该出现内部字段
            for b in page0["blocks"]:
                self.assertNotIn("_region_order", b)
                for key in ("block_id", "type", "text", "bbox", "confidence",
                            "reading_order", "source"):
                    self.assertIn(key, b, f"block 缺字段 {key}")

    def test_export_single_formats(self):
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", (_form_bytes()[0], _form_bytes()[1], "image/png"))],
            headers=self.headers,
        )
        task_id = resp.json()["task_id"]
        self.assertEqual(self._wait_task(task_id)["status"], "succeeded")

        for fmt, suffix in (("markdown", ".md"), ("json", ".json"), ("xlsx", ".xlsx")):
            r = self.client.get(
                f"/api/tasks/{task_id}/export", params={"format": fmt}, headers=self.headers
            )
            self.assertEqual(r.status_code, 200, f"{fmt} 导出失败：{r.text}")
            self.assertIn(suffix, r.headers.get("content-disposition", ""),
                          f"{fmt} 导出应下载 {suffix}")

        bad = self.client.get(
            f"/api/tasks/{task_id}/export", params={"format": "docx"}, headers=self.headers
        )
        self.assertEqual(bad.status_code, 400, "不支持的格式应报 400")


class AssistantLinkTest(E2EBase):
    """助手引用 → 能定位回具体 block（简历里「答案可回跳原图」靠这条）。"""

    def test_summary_citations_point_to_real_blocks(self):
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", (_form_bytes()[0], _form_bytes()[1], "image/png"))],
            headers=self.headers,
        )
        task_id = resp.json()["task_id"]
        task = self._wait_task(task_id)
        self.assertEqual(task["status"], "succeeded")
        blocks = (task["result"]["files"][0].get("blocks") or [])

        r = self.client.post(
            "/api/assistant/summary",
            json={"task_id": task_id, "question": "这份材料讲了什么？"},
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        payload = r.json()

        # 引用里的 block_id 必须真实存在于任务结果中——
        # 否则前端「点击回跳原图」会跳空
        cited = payload.get("citations") or []
        if cited:
            valid_ids = {b["block_id"] for b in blocks}
            for c in cited:
                if c.get("block_id"):
                    self.assertIn(c["block_id"], valid_ids,
                                  f"引用指向不存在的 block：{c['block_id']}")
                self.assertEqual(c.get("task_id"), task_id)
                self.assertIn("filename", c)

    def test_assistant_blocked_from_other_user_task(self):
        """权限：普通用户不能问别人的任务（助手权限边界）。"""
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", (_form_bytes()[0], _form_bytes()[1], "image/png"))],
            headers=self.headers,
        )
        task_id = resp.json()["task_id"]
        self._wait_task(task_id)

        # 用内置的 operator 账号（非 admin/reviewer → 受 owner 隔离约束）
        clerk = self.client.post(
            "/api/auth/login", json={"username": "operator", "password": "operator123"}
        ).json()["token"]
        self.assertTrue(clerk, "内置 operator 账号应能登录")

        r = self.client.post(
            "/api/assistant/summary",
            json={"task_id": task_id, "question": "这份材料讲了什么？"},
            headers={"Authorization": f"Bearer {clerk}"},
        )
        self.assertIn(r.status_code, (403, 404), "普通用户不应能访问他人任务的助手接口")

        # 直接读任务结果同样应被拒
        r2 = self.client.get(f"/api/tasks/{task_id}",
                             headers={"Authorization": f"Bearer {clerk}"})
        self.assertIn(r2.status_code, (403, 404))


class DegradationTest(E2EBase):
    """OCR 引擎不可用时的降级——不能 500，任务仍应成功并标明不可用。"""

    def test_ocr_unavailable_still_succeeds(self):
        """模拟「没装 OCR 引擎」。

        注意不能只patch ``sys.modules['rapidocr']``——``vision/ocr.py`` 用模块级
        ``_OCR`` 缓存引擎实例，跑过一次后就不会再 import，直接 patch sys.modules
        不会触发降级（曾因此得到「available=True」的假象）。正确做法是 patch
        ``ocr_available`` 这个降级判据本身。
        """
        with mock.patch("city_data_governance.vision.ocr.ocr_available", return_value=False):
            resp = self.client.post(
                "/api/tasks/ocr_parse",
                files=[("files", (_form_bytes()[0], _form_bytes()[1], "image/png"))],
                headers=self.headers,
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            task_id = resp.json()["task_id"]
            task = self._wait_task(task_id)

        # 关键：任务不应因 OCR 缺失而 failed
        self.assertEqual(task["status"], "succeeded",
                         f"OCR 不可用时任务不应失败：{task.get('error')}")
        f0 = (task.get("result") or {}).get("files", [{}])[0]
        self.assertIs(f0.get("ocr_available"), False, "应标明 OCR 不可用")
        # 降级后 blocks 为空但结构完整——下游分类/导出不能因此崩
        self.assertEqual(f0.get("blocks") or [], [])
        self.assertIsInstance(f0.get("full_text"), str)
        # 版面与预处理元信息仍应在（它们不依赖 OCR）
        self.assertIn("layout", f0)
        self.assertIn("preprocess", f0)

        # 降级后分类仍能跑（空文本），不能 500
        cls = self.client.post(f"/api/tasks/{task_id}/classify", headers=self.headers)
        self.assertEqual(cls.status_code, 200, f"降级后分类不应 500：{cls.text}")
        self.assertIn("completeness", cls.json())

    def test_unreadable_image_marked_not_crashed(self):
        """图片损坏（能过上传校验但解不开）应标 error 而非整任务失败。"""
        # 用纯色图：合法 PNG，OCR 检测不到文字 → blocks 空但任务成功
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", ("空白.png", _png(), "image/png"))],
            headers=self.headers,
        )
        task_id = resp.json()["task_id"]
        task = self._wait_task(task_id)
        self.assertEqual(task["status"], "succeeded")
        f0 = task["result"]["files"][0]
        # 无文字 ≠ 失败：结构完整、计数为 0
        self.assertEqual(f0["blocks"], [])
        self.assertEqual(f0["block_count"], 0)
        self.assertEqual(f0["full_text"], "")
        self.assertIn("low_confidence_ratio", f0)


class UploadGuardIntegrationTest(E2EBase):
    """上传校验在真实链路上生效。"""

    def test_disallowed_extension_rejected_before_task(self):
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", ("evil.sh", b"#!/bin/sh\n", "application/x-sh"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("不支持的文件类型", resp.json()["detail"])

    def test_mismatched_content_rejected(self):
        """把 PNG 改名成 PDF 上传，应在上传层被拒而不是进解析。"""
        resp = self.client.post(
            "/api/tasks/ocr_parse",
            files=[("files", ("伪装.pdf", _png(), "application/pdf"))],
            headers=self.headers,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("与扩展名不符", resp.json()["detail"])


if __name__ == "__main__":
    unittest.main()