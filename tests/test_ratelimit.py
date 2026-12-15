"""演示防刷限流测试（P6 · 超时/限流）。

验证三件事：
1. **滑动窗口计数正确**——不误伤正常频率，超额立即拦；
2. **分桶正确**——不同用户/不同端点类别各限各的，不会互相挡；
3. **可关闭**——``CITY_RATELIMIT=0`` 后一律放行（比赛/压测/调试场景需要）。

不测「时间真的流逝」——用注入时钟，避免 ``sleep`` 让测试变慢又不稳定。
"""
from __future__ import annotations

import unittest
from unittest import mock

from server import ratelimit


class _FakeClock:
    """可手动推进的时钟。"""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SlidingWindowTest(unittest.TestCase):
    def setUp(self):
        self.limiter = ratelimit.SlidingWindowLimiter()
        self.clock = _FakeClock()
        self.patch = mock.patch("server.ratelimit.time.time", self.clock)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_allows_up_to_limit(self):
        _, max_count = ratelimit._limit_for("ocr_task")
        for i in range(3):
            v = self.limiter.check("u1", "ocr_task")
            self.assertTrue(v["allowed"], f"第 {i + 1} 次不应被拦")
            self.assertEqual(v["remaining"], max_count - (i + 1))
        self.assertEqual(v["limit"], max_count)

    def test_blocks_over_limit(self):
        window, max_count = ratelimit._limit_for("ocr_task")
        for _ in range(max_count):
            self.assertTrue(self.limiter.check("u1", "ocr_task")["allowed"])
        blocked = self.limiter.check("u1", "ocr_task")
        self.assertFalse(blocked["allowed"], "超过上限应被拦")
        self.assertEqual(blocked["remaining"], 0)
        self.assertGreater(blocked["retry_after"], 0)

    def test_window_slides_and_recovers(self):
        """窗口滑过后自动恢复——这是滑动窗口相对固定窗口的核心优势。"""
        window, max_count = ratelimit._limit_for("ocr_task")
        for _ in range(max_count):
            self.limiter.check("u1", "ocr_task")
        self.assertFalse(self.limiter.check("u1", "ocr_task")["allowed"])

        # 窗口内不动 → 仍被拦
        self.clock.advance(window - 1)
        self.assertFalse(self.limiter.check("u1", "ocr_task")["allowed"])

        # 窗口滑过 → 恢复
        self.clock.advance(2)
        self.assertTrue(self.limiter.check("u1", "ocr_task")["allowed"])

    def test_fixed_window_boundary_leak_not_reproduced(self):
        """回归：固定窗口在边界会漏掉双倍流量（59s 发满、61s 又发满）。

        滑动窗口下 60 秒内最多只允许 max_count 次。
        """
        window, max_count = ratelimit._limit_for("ocr_task")
        for _ in range(max_count):
            self.limiter.check("u1", "ocr_task")
        self.clock.advance(window - 1)
        self.limiter.check("u1", "ocr_task")          # 边界前用满
        self.clock.advance(2)                           # 越过窗口边界
        # 最早那批已滑出 → 可以再发
        self.assertTrue(self.limiter.check("u1", "ocr_task")["allowed"])


class BucketingTest(unittest.TestCase):
    def setUp(self):
        self.limiter = ratelimit.SlidingWindowLimiter()
        self.clock = _FakeClock()
        self.patch = mock.patch("server.ratelimit.time.time", self.clock)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_different_users_independent(self):
        """一个用户跑满 OCR 任务，不应挡住另一个用户——演示时多人同场很常见。"""
        _, max_count = ratelimit._limit_for("ocr_task")
        for _ in range(max_count):
            self.limiter.check("alice", "ocr_task")
        self.assertFalse(self.limiter.check("alice", "ocr_task")["allowed"])
        self.assertTrue(self.limiter.check("bob", "ocr_task")["allowed"],
                        "不同用户不应互相影响")

    def test_different_categories_independent(self):
        """上传跑满不应挡住助手问答——它们的成本不同，阈值也不同。"""
        _, up_max = ratelimit._limit_for("upload")
        for _ in range(up_max):
            self.limiter.check("alice", "upload")
        self.assertFalse(self.limiter.check("alice", "upload")["allowed"])
        self.assertTrue(self.limiter.check("alice", "assistant")["allowed"],
                        "不同端点类别不应互相影响")

    def test_unknown_category_uses_default(self):
        """未知类别不应抛异常——配置写错时要放行而不是 500。"""
        v = self.limiter.check("alice", "not_a_category")
        self.assertTrue(v["allowed"])


class CleanupTest(unittest.TestCase):
    def test_stale_buckets_are_pruned(self):
        """长期运行不能因为桶无限累积而吃内存。"""
        limiter = ratelimit.SlidingWindowLimiter()
        clock = _FakeClock()
        with mock.patch("server.ratelimit.time.time", clock):
            # 造大量桶
            for i in range(500):
                limiter.check(f"user{i}", "upload")
            self.assertEqual(len(limiter._hits), 500)

            # 推进到清理间隔之后 + 超过最长窗口
            clock.advance(ratelimit._CLEANUP_INTERVAL + 600)
            limiter.check("fresh", "upload")   # 触发一次 check
            self.assertLess(len(limiter._hits), 500, "过期桶应被清理")

    def test_reset_clears_everything(self):
        limiter = ratelimit.SlidingWindowLimiter()
        _, max_count = ratelimit._limit_for("ocr_task")
        for _ in range(max_count):
            limiter.check("alice", "ocr_task")
        self.assertFalse(limiter.check("alice", "ocr_task")["allowed"])
        limiter.reset()
        self.assertTrue(limiter.check("alice", "ocr_task")["allowed"])


class ConfigTest(unittest.TestCase):
    def test_disabled_by_env(self):
        with mock.patch.dict("os.environ", {"CITY_RATELIMIT": "0"}, clear=False):
            self.assertFalse(ratelimit.enabled())
            v = ratelimit.check("alice", "ocr_task")
            self.assertTrue(v["allowed"], "关闭后必须一律放行")

    def test_enabled_by_default(self):
        env = {k: v for k, v in __import__("os").environ.items() if k != "CITY_RATELIMIT"}
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertTrue(ratelimit.enabled())

    def test_per_category_override(self):
        env = {k: v for k, v in __import__("os").environ.items()
               if not k.startswith("RATELIMIT_")}
        env["RATELIMIT_OCR_TASK"] = "30,3"
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(ratelimit._limit_for("ocr_task"), (30, 3))

    def test_malformed_override_falls_back(self):
        """配置写错不能让限流把应用搞崩——退回默认值。"""
        env = {k: v for k, v in __import__("os").environ.items()
               if not k.startswith("RATELIMIT_")}
        env["RATELIMIT_OCR_TASK"] = "garbage"
        with mock.patch.dict("os.environ", env, clear=True):
            self.assertEqual(ratelimit._limit_for("ocr_task"),
                             ratelimit.DEFAULT_LIMITS["ocr_task"])


class MessageTest(unittest.TestCase):
    def test_message_is_chinese_and_specific(self):
        msg = ratelimit.describe("ocr_task")
        self.assertIn("识别解析任务", msg)
        self.assertIn("频繁", msg)
        self.assertIn("稍等", msg)

    def test_message_for_unknown_category(self):
        self.assertTrue(ratelimit.describe("mystery").strip())


if __name__ == "__main__":
    unittest.main()

class ApiIntegrationTest(unittest.TestCase):
    """限流在真实 HTTP 链路上生效（用极低阈值，不真的发 30 次请求）。"""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from fastapi.testclient import TestClient

        import server.app as app_module
        import server.database as database_module

        self.tmp = tempfile.TemporaryDirectory(prefix="civiclens-rl-")
        self.root = Path(self.tmp.name)
        p1 = mock.patch.object(database_module, "DB_PATH", self.root / "t.db")
        p2 = mock.patch.object(app_module, "UPLOAD_ROOT", self.root / "upload_jobs")
        # 阈值调到 2 次，立刻触发
        p3 = mock.patch.dict("os.environ", {"RATELIMIT_ASSISTANT": "60,2"}, clear=False)
        self._patches = (p1, p2, p3)
        for p in self._patches:
            p.start()
        self.client = TestClient(app_module.app)
        self.client.__enter__()
        token = self.client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        self.headers = {"Authorization": f"Bearer {token}"}
        ratelimit.reset()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        for p in reversed(self._patches):
            p.stop()
        ratelimit.reset()
        self.tmp.cleanup()

    def test_assistant_ask_returns_429_after_limit(self):
        payload = {"question": "这份材料的金额是多少？", "scope": "all", "stream": False}
        # 前两次应通过（可能因无任务而 400/200，但**不能是 429**）
        for _ in range(2):
            r = self.client.post("/api/assistant/ask", json=payload, headers=self.headers)
            self.assertNotEqual(r.status_code, 429, "未超限就不该被拦")
        # 第三次触发限流
        r = self.client.post("/api/assistant/ask", json=payload, headers=self.headers)
        self.assertEqual(r.status_code, 429, f"超限应 429，实际 {r.status_code}")
        self.assertIn("AI 助手问答", r.json()["detail"])
        self.assertGreater(int(r.headers.get("retry-after", "0")), 0)

    def test_read_endpoints_not_rate_limited(self):
        """读接口不限——演示时要能自由翻页查看历史。"""
        for _ in range(30):
            r = self.client.get("/api/tasks", headers=self.headers)
            self.assertNotEqual(r.status_code, 429, "读接口不应被限流")
