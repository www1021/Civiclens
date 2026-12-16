"""云端模型调用重试：瞬时错误重试、4xx 不重试、次数可配。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

import httpx

from city_data_governance import llm


def _client_factory(handler):
    def _make(base_url: str, timeout: float) -> httpx.Client:
        return httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))

    return _make


class LlmRetryTest(unittest.TestCase):
    def test_retries_on_503_then_succeeds(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503, text="busy")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        with mock.patch.dict(os.environ, {"CITY_LLM_MAX_RETRIES": "2", "CITY_LLM_RETRY_BACKOFF": "0"}), \
                mock.patch.object(llm, "_client", _client_factory(handler)):
            data = llm._post_json("https://example.test", "/chat/completions", {}, 5.0, "k")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(data["choices"][0]["message"]["content"], "ok")

    def test_does_not_retry_401(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(401, text="bad key")

        with mock.patch.dict(os.environ, {"CITY_LLM_MAX_RETRIES": "3", "CITY_LLM_RETRY_BACKOFF": "0"}), \
                mock.patch.object(llm, "_client", _client_factory(handler)):
            with self.assertRaises(llm.LLMError):
                llm._post_json("https://example.test", "/chat/completions", {}, 5.0, "k")
        self.assertEqual(calls["n"], 1)

    def test_retries_timeout_until_exhausted(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            raise httpx.ReadTimeout("slow", request=request)

        with mock.patch.dict(os.environ, {"CITY_LLM_MAX_RETRIES": "2", "CITY_LLM_RETRY_BACKOFF": "0"}), \
                mock.patch.object(llm, "_client", _client_factory(handler)):
            with self.assertRaises(llm.LLMUnavailable):
                llm._post_json("https://example.test", "/chat/completions", {}, 5.0, "k")
        self.assertEqual(calls["n"], 3)


if __name__ == "__main__":
    unittest.main()
