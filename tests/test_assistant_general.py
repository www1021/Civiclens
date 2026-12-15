"""通用回答通道：模板零幻觉、LLM 可注入、降级与开关。"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from city_data_governance import assistant_general as general
from city_data_governance import assistant_intent


class GeneralAnswerTest(unittest.TestCase):
    def test_templates_never_call_llm(self):
        for kind in assistant_intent.TEMPLATE_KINDS:
            with mock.patch.object(general.llm, "chat", side_effect=AssertionError("模板不该调模型")):
                result = general.answer("你好", kind)
            self.assertEqual(result["answer_channel"], "general")
            self.assertEqual(result["general_kind"], kind)
            self.assertEqual(result["citations"], [])
            self.assertEqual(result["evidence"], [])
            self.assertFalse(result["grounded"])
            self.assertEqual(result["model"], "")
            self.assertIn(result["answer"], general.TEMPLATES.values())

    def test_simple_uses_llm_and_marks_channel(self):
        seen = {}

        def fake_chat(messages):
            seen["messages"] = messages
            return "这是模型给的一般性回答。"

        result = general.answer("今天天气怎么样", "simple", chat_fn=fake_chat)
        self.assertEqual(result["answer"], "这是模型给的一般性回答。")
        self.assertEqual(result["answer_channel"], "general")
        self.assertEqual(result["route"], "general:simple")
        self.assertFalse(result["grounded"])
        self.assertFalse(result["degraded"])
        self.assertEqual(len(seen["messages"]), 2)
        self.assertNotIn("[1]", result["answer"])

    def test_llm_failure_degrades_without_inventing_citations(self):
        def boom(_messages):
            raise RuntimeError("model down")

        result = general.answer("1+1", "simple", chat_fn=boom)
        self.assertTrue(result["degraded"])
        self.assertEqual(result["answer"], general.LLM_FAILED)
        self.assertEqual(result["citations"], [])
        self.assertIn("RuntimeError", result["error"])

    def test_llm_can_be_disabled(self):
        with mock.patch.dict(os.environ, {"CITY_ASSISTANT_GENERAL_LLM": "0"}, clear=False):
            self.assertFalse(general.general_llm_enabled())
            with mock.patch.object(general.llm, "chat", side_effect=AssertionError("不该调模型")):
                result = general.answer("今天天气怎么样", "simple")
            self.assertTrue(result["degraded"])
            self.assertEqual(result["answer"], general.LLM_DISABLED)

    def test_master_switch_defaults_on_and_can_be_turned_off(self):
        self.assertTrue(general.general_enabled())
        with mock.patch.dict(os.environ, {"CITY_ASSISTANT_GENERAL": "0"}, clear=False):
            self.assertFalse(general.general_enabled())


if __name__ == "__main__":
    unittest.main()
