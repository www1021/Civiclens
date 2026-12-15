"""模型适配层（provider 切换 / JSON 输出 / 自动回退）单元测试。

全部 mock 掉 HTTP 层，不连 Ollama、不联网、不需要云端密钥。
"""
from __future__ import annotations

import contextlib
import os
import unittest
from unittest import mock

from city_data_governance import llm

_ENV_KEYS = (
    "CITY_LLM_ENABLED", "CITY_LLM_PROVIDER", "CITY_LLM_BASE_URL", "CITY_LLM_MODEL",
    "CITY_LLM_API_KEY", "CITY_LLM_FALLBACK", "CITY_LLM_FALLBACK_BASE_URL",
    "CITY_LLM_FALLBACK_MODEL", "CITY_LLM_TIMEOUT", "CITY_EMBED_MODEL",
    "CITY_EMBED_TIMEOUT", "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY",
)


@contextlib.contextmanager
def env(**values):
    """隔离相关环境变量：只保留本用例显式给的，避免真实开发机变量串味。"""
    with mock.patch.dict("os.environ", values, clear=False):
        saved = {key: os.environ.get(key) for key in _ENV_KEYS if key not in values}
        for key in saved:
            os.environ.pop(key, None)
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value


class ConfigTests(unittest.TestCase):
    def test_default_is_local_ollama(self):
        with env():
            cfg = llm.config()
        self.assertEqual(cfg["provider"], "ollama")
        self.assertEqual(cfg["kind"], "ollama")
        self.assertEqual(cfg["chat_model"], "qwen2.5:7b")
        self.assertTrue(cfg["local_only"])
        self.assertFalse(cfg["fallback_enabled"])

    def test_deepseek_preset_and_vendor_key(self):
        with env(CITY_LLM_PROVIDER="deepseek", DEEPSEEK_API_KEY="sk-test"):
            cfg = llm.config()
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["kind"], "openai")
        self.assertEqual(cfg["base_url"], "https://api.deepseek.com")
        self.assertEqual(cfg["chat_model"], "deepseek-chat")
        self.assertEqual(cfg["api_key"], "sk-test")
        self.assertEqual(cfg["key_source"], "DEEPSEEK_API_KEY")
        self.assertFalse(cfg["local_only"])
        self.assertTrue(cfg["fallback_enabled"])
        self.assertEqual(cfg["fallback_model"], "qwen2.5:7b")
        self.assertEqual(cfg["local_base_url"], llm.DEFAULT_BASE_URL)

    def test_generic_key_takes_precedence(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk-generic",
                 DEEPSEEK_API_KEY="sk-vendor"):
            cfg = llm.config()
        self.assertEqual(cfg["api_key"], "sk-generic")
        self.assertEqual(cfg["key_source"], "CITY_LLM_API_KEY")

    def test_tongyi_alias_maps_to_dashscope(self):
        with env(CITY_LLM_PROVIDER="tongyi", DASHSCOPE_API_KEY="dash-key"):
            cfg = llm.config()
        self.assertEqual(cfg["provider"], "dashscope")
        self.assertEqual(cfg["chat_model"], "qwen-plus")
        self.assertIn("compatible-mode", cfg["base_url"])
        self.assertEqual(cfg["api_key"], "dash-key")

    def test_explicit_overrides_win(self):
        with env(CITY_LLM_PROVIDER="deepseek",
                 CITY_LLM_BASE_URL="https://example.test/v1",
                 CITY_LLM_MODEL="custom-model",
                 CITY_LLM_FALLBACK_BASE_URL="http://localhost:11434",
                 CITY_LLM_FALLBACK_MODEL="qwen2.5:3b"):
            cfg = llm.config()
        self.assertEqual(cfg["base_url"], "https://example.test/v1")
        self.assertEqual(cfg["chat_model"], "custom-model")
        self.assertEqual(cfg["fallback_model"], "qwen2.5:3b")

    def test_unknown_provider_falls_back_to_local(self):
        with env(CITY_LLM_PROVIDER="openai"):
            cfg = llm.config()
        self.assertEqual(cfg["provider"], "ollama")

    def test_fallback_switch(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="k", CITY_LLM_FALLBACK="0"):
            cfg = llm.config()
        self.assertFalse(cfg["fallback_enabled"])
        self.assertFalse(cfg["fallback_setting"])

    def test_openai_base_url_helper(self):
        self.assertEqual(llm.openai_base_url("http://127.0.0.1:11434"),
                         "http://127.0.0.1:11434/v1")
        self.assertEqual(llm.openai_base_url("https://api.deepseek.com"),
                         "https://api.deepseek.com")
        self.assertTrue(llm.is_local_url("http://localhost:11434"))
        self.assertFalse(llm.is_local_url("https://api.deepseek.com"))


class ChatFallbackTests(unittest.TestCase):
    MESSAGES = [{"role": "user", "content": "你好"}]

    def test_local_provider_uses_ollama(self):
        meta: dict = {}
        with env(), \
                mock.patch.object(llm, "_ollama_chat", return_value="本地答案") as local, \
                mock.patch.object(llm, "_cloud_chat") as cloud:
            text = llm.chat(self.MESSAGES, meta_out=meta)
        self.assertEqual(text, "本地答案")
        cloud.assert_not_called()
        self.assertEqual(local.call_args.kwargs["model"], "qwen2.5:7b")
        self.assertEqual(meta["provider"], "ollama")
        self.assertFalse(meta["fallback"])

    def test_cloud_primary_uses_provider_endpoint_and_key(self):
        meta: dict = {}
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat", return_value="云端答案") as cloud, \
                    mock.patch.object(llm, "_ollama_chat") as local:
                text = llm.chat(self.MESSAGES, meta_out=meta)
        self.assertEqual(text, "云端答案")
        local.assert_not_called()
        kwargs = cloud.call_args.kwargs
        self.assertEqual(kwargs["base_url"], "https://api.deepseek.com")
        self.assertEqual(kwargs["api_key"], "sk")
        self.assertEqual(kwargs["model"], "deepseek-chat")
        self.assertEqual(meta["provider"], "deepseek")
        self.assertEqual(meta["model"], "deepseek-chat")
        self.assertFalse(meta["fallback"])

    def test_cloud_failure_falls_back_to_local_qwen(self):
        meta: dict = {}
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat",
                                   side_effect=llm.LLMUnavailable("timeout")), \
                    mock.patch.object(llm, "_ollama_chat", return_value="本地兜底") as local:
                text = llm.chat(self.MESSAGES, meta_out=meta)
        self.assertEqual(text, "本地兜底")
        self.assertEqual(local.call_args.kwargs["model"], "qwen2.5:7b")
        self.assertEqual(local.call_args.kwargs["base_url"], llm.DEFAULT_BASE_URL)
        self.assertTrue(meta["fallback"])
        self.assertIn("timeout", meta["fallback_reason"])
        self.assertEqual(meta["model"], "qwen2.5:7b")
        self.assertEqual(meta["primary_model"], "deepseek-chat")

    def test_fallback_can_be_disabled(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk", CITY_LLM_FALLBACK="0"):
            with mock.patch.object(llm, "_cloud_chat",
                                   side_effect=llm.LLMUnavailable("down")), \
                    mock.patch.object(llm, "_ollama_chat") as local:
                with self.assertRaises(llm.LLMUnavailable):
                    llm.chat(self.MESSAGES)
        local.assert_not_called()

    def test_both_primary_and_fallback_fail(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat",
                                   side_effect=llm.LLMUnavailable("cloud down")), \
                    mock.patch.object(llm, "_ollama_chat",
                                      side_effect=llm.LLMUnavailable("local down")):
                with self.assertRaises(llm.LLMUnavailable) as ctx:
                    llm.chat(self.MESSAGES)
        self.assertIn("cloud down", str(ctx.exception))
        self.assertIn("local down", str(ctx.exception))

    def test_disabled_switch(self):
        with env(CITY_LLM_ENABLED="0"):
            with self.assertRaises(llm.LLMUnavailable):
                llm.chat(self.MESSAGES)


class StreamFallbackTests(unittest.TestCase):
    MESSAGES = [{"role": "user", "content": "你好"}]

    def test_cloud_stream_falls_back_before_first_token(self):
        def broken(*args, **kwargs):
            raise llm.LLMUnavailable("cloud down")
            yield ""  # pragma: no cover

        def local(*args, **kwargs):
            yield "本"
            yield "地"

        meta: dict = {}
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat_stream", side_effect=broken), \
                    mock.patch.object(llm, "_ollama_chat_stream", side_effect=local):
                out = list(llm.chat_stream(self.MESSAGES, meta_out=meta))
        self.assertEqual(out, ["本", "地"])
        self.assertTrue(meta["fallback"])
        self.assertEqual(meta["model"], "qwen2.5:7b")

    def test_midstream_failure_does_not_switch_model(self):
        def partial(*args, **kwargs):
            yield "部分"
            raise llm.LLMError("断线")

        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat_stream", side_effect=partial), \
                    mock.patch.object(llm, "_ollama_chat_stream") as local:
                out: list[str] = []
                with self.assertRaises(llm.LLMError):
                    for delta in llm.chat_stream(self.MESSAGES):
                        out.append(delta)
        self.assertEqual(out, ["部分"])
        local.assert_not_called()

    def test_local_stream_never_touches_cloud(self):
        def local(*args, **kwargs):
            yield "答"

        with env(), \
                mock.patch.object(llm, "_ollama_chat_stream", side_effect=local), \
                mock.patch.object(llm, "_cloud_chat_stream") as cloud:
            out = list(llm.chat_stream(self.MESSAGES))
        self.assertEqual(out, ["答"])
        cloud.assert_not_called()


class JsonTests(unittest.TestCase):
    def test_extract_json_tolerates_fences_and_preamble(self):
        self.assertEqual(llm._extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(llm._extract_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(llm._extract_json('结果如下：{"a": [1, 2]} 以上。'), {"a": [1, 2]})
        self.assertEqual(llm._extract_json("[1, 2]"), [1, 2])

    def test_extract_json_rejects_garbage(self):
        with self.assertRaises(ValueError):
            llm._extract_json("这不是 JSON")
        with self.assertRaises(ValueError):
            llm._extract_json("")

    def test_local_json_uses_ollama_format_mode(self):
        with env():
            with mock.patch.object(llm, "_ollama_chat",
                                   return_value='```json\n{"ok": true}\n```') as local:
                data = llm.chat_json([{"role": "user", "content": "输出 JSON"}])
        self.assertEqual(data, {"ok": True})
        self.assertTrue(local.call_args.kwargs["json_mode"])

    def test_json_mode_adds_prompt_hint_when_missing(self):
        seen: dict = {}

        def fake_cloud(messages, *args, **kwargs):
            seen["messages"] = messages
            return '{"ok": true}'

        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat", side_effect=fake_cloud):
                llm.chat_json([{"role": "user", "content": "返回一个对象"}])
        self.assertIn("json", seen["messages"][0]["content"].lower())

    def test_invalid_cloud_json_falls_back_to_local(self):
        meta: dict = {}
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat", return_value="这不是 JSON"), \
                    mock.patch.object(llm, "_ollama_chat",
                                      return_value='{"ok": true, "via": "local"}') as local:
                data = llm.chat_json([{"role": "user", "content": "输出 JSON"}],
                                     meta_out=meta)
        self.assertEqual(data, {"ok": True, "via": "local"})
        self.assertTrue(local.call_args.kwargs["json_mode"])
        self.assertTrue(meta["fallback"])
        self.assertIn("JSON", meta["fallback_reason"])

    def test_invalid_json_everywhere_raises(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_cloud_chat", return_value="nope"), \
                    mock.patch.object(llm, "_ollama_chat", return_value="also nope"):
                with self.assertRaises(llm.LLMUnavailable):
                    llm.chat_json([{"role": "user", "content": "输出 JSON"}])


class HealthTests(unittest.TestCase):
    MODELS = [
        {"name": "qwen2.5:7b", "capabilities": ["completion"]},
        {"name": "bge-m3", "capabilities": ["embedding"]},
    ]

    def test_local_health(self):
        with env(), mock.patch.object(llm, "list_models", return_value=self.MODELS):
            health = llm.health()
        self.assertTrue(health["available"])
        self.assertTrue(health["chat_ready"])
        self.assertTrue(health["embed_ready"])
        self.assertEqual(health["provider"], "ollama")
        self.assertTrue(health["local_only"])
        self.assertEqual(health["error"], "")

    def test_cloud_healthy_without_calling_cloud(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"), \
                mock.patch.object(llm, "list_models", return_value=self.MODELS):
            health = llm.health()
        self.assertTrue(health["available"])
        self.assertTrue(health["chat_ready"])
        self.assertTrue(health["fallback_ready"])
        self.assertFalse(health["local_only"])
        self.assertEqual(health["provider"], "deepseek")

    def test_cloud_without_key_reports_fallback(self):
        with env(CITY_LLM_PROVIDER="deepseek"), \
                mock.patch.object(llm, "list_models", return_value=self.MODELS):
            health = llm.health()
        self.assertFalse(health["chat_ready"])
        self.assertTrue(health["fallback_ready"])
        self.assertTrue(health["available"])
        self.assertIn("API Key", health["error"])

    def test_cloud_without_key_or_fallback_is_unavailable(self):
        with env(CITY_LLM_PROVIDER="deepseek"), \
                mock.patch.object(llm, "list_models", side_effect=llm.LLMUnavailable("down")):
            health = llm.health()
        self.assertFalse(health["available"])
        self.assertFalse(health["fallback_ready"])
        self.assertIn("API Key", health["error"])

    def test_disabled(self):
        with env(CITY_LLM_ENABLED="0"):
            health = llm.health()
        self.assertFalse(health["available"])
        self.assertIn("关闭", health["error"])


class EmbedTests(unittest.TestCase):
    def test_embed_stays_local_when_provider_is_cloud(self):
        with env(CITY_LLM_PROVIDER="deepseek", CITY_LLM_API_KEY="sk"):
            with mock.patch.object(llm, "_post_json",
                                   return_value={"embeddings": [[0.1, 0.2]]}) as post:
                vectors = llm.embed(["材料正文"])
        self.assertEqual(vectors, [[0.1, 0.2]])
        args, kwargs = post.call_args
        self.assertEqual(args[0], llm.DEFAULT_BASE_URL)
        self.assertEqual(args[1], "/api/embed")
        self.assertNotIn("api_key", kwargs)


if __name__ == "__main__":
    unittest.main()
