"""限流 Redis 后端与推理配置测试。"""

from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from city_data_governance import llm
from server import ratelimit


class RedisLimiterTest(unittest.TestCase):
    def test_use_redis_selection(self):
        with mock.patch.dict(os.environ, {"CITY_RATELIMIT_BACKEND": "", "CITY_REDIS_URL": ""}):
            self.assertFalse(ratelimit._use_redis())
        with mock.patch.dict(os.environ, {"CITY_RATELIMIT_BACKEND": "", "CITY_REDIS_URL": "redis://x:6379/0"}):
            self.assertTrue(ratelimit._use_redis())
        with mock.patch.dict(os.environ, {"CITY_RATELIMIT_BACKEND": "memory", "CITY_REDIS_URL": "redis://x:6379/0"}):
            self.assertFalse(ratelimit._use_redis())
        with mock.patch.dict(os.environ, {"CITY_RATELIMIT_BACKEND": "redis", "CITY_REDIS_URL": ""}):
            self.assertTrue(ratelimit._use_redis())

    def test_redis_limiter_script_result(self):
        limiter = ratelimit.RedisSlidingWindowLimiter("redis://unused:6379/0")
        calls = []

        def fake_script(*, keys, args):
            calls.append((keys, args))
            if len(calls) == 1:
                return [1, 0, 3]
            return [0, 7, 20]

        with mock.patch.object(limiter, "_get_script", return_value=fake_script):
            allowed = limiter.check("alice", "upload")
            self.assertTrue(allowed["allowed"])
            self.assertEqual(allowed["limit"], 20)
            self.assertEqual(allowed["remaining"], 17)
            blocked = limiter.check("alice", "upload")
            self.assertFalse(blocked["allowed"])
            self.assertEqual(blocked["retry_after"], 7)
            self.assertEqual(blocked["remaining"], 0)
        self.assertEqual(calls[0][0], ["civiclens:rl:upload:alice"])

    def test_redis_failure_falls_back_to_memory(self):
        limiter = ratelimit.RedisSlidingWindowLimiter("redis://unused:6379/0")

        def boom():
            raise ConnectionError("redis down")

        with mock.patch.object(limiter, "_get_script", side_effect=boom):
            verdict = limiter.check("bob", "upload")
        self.assertTrue(verdict["allowed"])
        self.assertGreater(limiter._down_until, time.time())
        # 熔断期内不再尝试连接 Redis
        with mock.patch.object(limiter, "_get_script", side_effect=AssertionError("should not call")):
            for _ in range(3):
                self.assertTrue(limiter.check("bob", "upload")["allowed"])


class InferenceConfigTest(unittest.TestCase):
    def test_vllm_provider_without_key(self):
        env = {
            "CITY_LLM_PROVIDER": "vllm",
            "CITY_LLM_BASE_URL": "http://inference:8000/v1",
            "CITY_LLM_MODEL": "Qwen/Qwen2.5-7B-Instruct",
            "CITY_LLM_API_KEY": "",
            "VLLM_API_KEY": "",
        }
        with mock.patch.dict(os.environ, env):
            cfg = llm.config()
        self.assertEqual(cfg["provider"], "vllm")
        self.assertEqual(cfg["kind"], "openai")
        self.assertEqual(cfg["base_url"], "http://inference:8000/v1")
        self.assertEqual(cfg["chat_model"], "Qwen/Qwen2.5-7B-Instruct")
        self.assertEqual(cfg["api_key"], "vllm-no-key")

    def test_concurrency_slot(self):
        with mock.patch.dict(os.environ, {"CITY_LLM_MAX_CONCURRENCY": "0"}):
            self.assertIsNone(llm._slot("CITY_LLM_MAX_CONCURRENCY"))
        with mock.patch.dict(os.environ, {"CITY_LLM_MAX_CONCURRENCY": "1"}):
            sem = llm._slot("CITY_LLM_MAX_CONCURRENCY")
            self.assertIsNotNone(sem)
            self.assertTrue(sem.acquire(blocking=False))
            try:
                self.assertFalse(sem.acquire(blocking=False))
            finally:
                sem.release()
            self.assertIs(llm._slot("CITY_LLM_MAX_CONCURRENCY"), sem)


if __name__ == "__main__":
    unittest.main()
