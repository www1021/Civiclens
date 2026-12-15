"""Prompt 版本化测试：注册表、环境变量、消息注入、结果回传与评测分支。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from city_data_governance import rag  # noqa: E402
import evaluate_assistant as eval_mod  # noqa: E402

HIT = {
    "task_id": "t1",
    "filename": "通知.png",
    "block_id": "l1",
    "block_ids": ["l1"],
    "bbox": [10, 10, 100, 30],
    "page": 1,
    "kind": "text",
    "text": "低空经济项目申请金额为人民币52,000元。",
    "focus_text": "人民币52,000元",
    "score": 0.9,
}
DOC = {"task_id": "t1", "filename": "通知.png", "blocks": []}


class ResolvePromptVersionTest(unittest.TestCase):
    def test_registry_has_two_distinct_versions(self):
        self.assertEqual(set(rag.PROMPT_VERSIONS), {"v1", "v2"})
        self.assertNotEqual(rag.PROMPT_V1, rag.PROMPT_V2)
        self.assertIn("证据", rag.PROMPT_V1)
        self.assertIn("证据", rag.PROMPT_V2)

    def test_default_is_v1_until_larger_eval(self):
        """32 题 A/B 未证明 v2 更好，默认必须仍是 v1。"""
        self.assertEqual(rag.DEFAULT_PROMPT_VERSION, "v1")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(rag.resolve_prompt_version(), "v1")

    def test_env_override_and_case_insensitive(self):
        with mock.patch.dict(os.environ, {rag.PROMPT_VERSION_ENV: "V2"}):
            self.assertEqual(rag.resolve_prompt_version(), "v2")
            self.assertEqual(rag.system_prompt(), rag.PROMPT_V2)

    def test_unknown_value_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {rag.PROMPT_VERSION_ENV: "v9"}):
            self.assertEqual(rag.resolve_prompt_version(), "v1")
        self.assertEqual(rag.resolve_prompt_version("bogus"), "v1")

    def test_explicit_wins_over_env(self):
        with mock.patch.dict(os.environ, {rag.PROMPT_VERSION_ENV: "v1"}):
            self.assertEqual(rag.resolve_prompt_version("v2"), "v2")


class AskPromptVersionTest(unittest.TestCase):
    def test_messages_use_requested_version(self):
        v1 = rag._messages("问题", [HIT], "v1")
        v2 = rag._messages("问题", [HIT], "v2")
        self.assertEqual(v1[0]["content"], rag.PROMPT_V1)
        self.assertEqual(v2[0]["content"], rag.PROMPT_V2)
        self.assertEqual(v1[1], v2[1])  # 证据与问题部分不随版本变化

    def test_ask_reports_prompt_version(self):
        seen = {}

        def fake_chat(messages):
            seen["system"] = messages[0]["content"]
            return "金额为人民币52,000元[1]"

        with mock.patch.object(rag, "_retrieve", return_value=([HIT], "sparse", "")):
            result = rag.ask("申请金额是多少？", [DOC], chat_fn=fake_chat,
                             prompt_version="v2")
        self.assertEqual(seen["system"], rag.PROMPT_V2)
        self.assertEqual(result["prompt_version"], "v2")
        self.assertTrue(result["grounded"])

    def test_ask_follows_env_when_not_explicit(self):
        with mock.patch.dict(os.environ, {rag.PROMPT_VERSION_ENV: "v2"}), \
                mock.patch.object(rag, "_retrieve", return_value=([HIT], "sparse", "")):
            result = rag.ask("申请金额是多少？", [DOC], chat_fn=lambda m: "52,000元[1]")
        self.assertEqual(result["prompt_version"], "v2")

    def test_ask_passes_temperature_to_llm(self):
        with mock.patch.object(rag, "_retrieve", return_value=([HIT], "sparse", "")), \
                mock.patch.object(rag.llm, "chat", return_value="52,000元[1]") as chat_mock:
            rag.ask("申请金额是多少？", [DOC], temperature=0.0)
        self.assertEqual(chat_mock.call_args.kwargs["temperature"], 0.0)

    def test_no_hit_result_also_reports_version(self):
        with mock.patch.object(rag, "_retrieve", return_value=([], "sparse", "")):
            result = rag.ask("无关问题", [DOC], prompt_version="v2")
        self.assertEqual(result["prompt_version"], "v2")


class AskStreamPromptVersionTest(unittest.TestCase):
    def test_stream_events_include_prompt_version(self):
        with mock.patch.object(rag, "_retrieve", return_value=([HIT], "sparse", "")):
            events = list(rag.ask_stream(
                "申请金额是多少？", [DOC], chat_stream_fn=lambda m: iter(["52,000元[1]"]),
                prompt_version="v2"))
        self.assertEqual(events[0]["prompt_version"], "v2")
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(events[-1]["prompt_version"], "v2")

    def test_stream_passes_temperature_to_llm(self):
        with mock.patch.object(rag, "_retrieve", return_value=([HIT], "sparse", "")), \
                mock.patch.object(rag.llm, "chat_stream",
                                  return_value=iter(["52,000元[1]"])) as stream_mock:
            list(rag.ask_stream("申请金额是多少？", [DOC], temperature=0.0))
        self.assertEqual(stream_mock.call_args.kwargs["temperature"], 0.0)


class EvaluateBranchTest(unittest.TestCase):
    """回归：--no-llm 分支的局部变量不能遮蔽同名焦点函数。"""

    def test_end_to_end_branch_computes_focus_hit(self):
        item = {
            "id": "q1", "doc_id": "t1", "question": "申请金额是多少？",
            "answer_type": "amount", "expected": ["人民币52,000元"],
            "gold_block_ids": ["l1"], "gold_filename": "通知.png", "should_refuse": False,
        }
        docs = {"t1": {"doc_id": "t1", "filename": "通知.png", "blocks": []}}
        asked = {}

        def fake_ask(question, documents, **kwargs):
            asked.update(kwargs)
            return {
                "answer": "人民币52,000元[1]",
                "citations": [{"filename": "通知.png", "block_id": "l1"}],
                "grounded": True, "degraded": False, "error": "",
                "retrieval_mode": "sparse", "prompt_version": kwargs.get("prompt_version"),
            }

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(eval_mod.assistant_router, "detect_route", return_value=""), \
                mock.patch.object(eval_mod.rag, "ask", side_effect=fake_ask):
            metrics, records = eval_mod.evaluate(
                [item], docs, top_k=6, no_llm=False,
                cache_path=Path(tmp) / "cache.json", use_route=True,
                prompt_version="v2", temperature=0.0)

        self.assertEqual(records[0]["prompt_version"], "v2")
        self.assertTrue(records[0]["focus_hit"])
        self.assertEqual(asked["prompt_version"], "v2")
        self.assertEqual(asked["temperature"], 0.0)
        self.assertEqual(metrics["answer_accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
