"""意图分流纯函数测试：误判方向必须永远偏向材料通道。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from city_data_governance import assistant_intent


class ClassifyTest(unittest.TestCase):
    def test_greeting_templates(self):
        for q in ["你好", "您好！", "嗨", "早上好", "在吗", "Hello", "谢谢", "再见", "拜拜"]:
            self.assertIn(assistant_intent.classify(q), assistant_intent.TEMPLATE_KINDS, q)

    def test_help_templates(self):
        for q in ["你能做什么", "怎么用", "怎么上传材料", "什么是 OCR", "材料包是什么", "帮助"]:
            self.assertEqual(assistant_intent.classify(q), "help", q)

    def test_material_clues_force_material(self):
        cases = [
            "这份材料的预算金额是多少？",
            "哪些材料涉及专项资金？",
            "文号是什么",
            "还缺哪些审批要件",
            "对比这两份材料",
            "帮我总结一下",
            "第3页写了什么",
            "你好，帮我看这份通知",  # 问候不能截走含材料线索的长句
            "金额最高的那份呢",
            "有没有提到施工许可证编号？",  # 32 题评测里的拒答题，绝不能交给通用 LLM
            "有没有提到招标代理机构名称？",
            "是否载明联系人？",
        ]
        for q in cases:
            self.assertEqual(assistant_intent.classify(q), "material", q)

    def test_simple_questions_go_to_llm(self):
        for q in ["今天天气怎么样", "1+1等于几", "公文和通知有什么区别", "地球到月球有多远"]:
            self.assertEqual(assistant_intent.classify(q), "simple", q)

    def test_followup_context_protection(self):
        material_history = [{"question": "预算多少", "answer": "100万", "route": "field:amount"}]
        self.assertEqual(assistant_intent.classify("那它呢", material_history), "material")
        self.assertEqual(assistant_intent.classify("第二份呢", material_history), "material")
        self.assertEqual(assistant_intent.classify("谢谢", material_history), "thanks")
        general_history = [{"question": "你好", "answer": "你好", "route": "general:greeting"}]
        self.assertEqual(assistant_intent.classify("今天天气怎么样", general_history), "simple")

    def test_fail_safe(self):
        self.assertEqual(assistant_intent.classify(""), "material")
        self.assertEqual(assistant_intent.classify(None), "material")  # type: ignore[arg-type]
        self.assertIn(assistant_intent.classify("   "), ("material",))


class EvalRegressionTest(unittest.TestCase):
    def test_all_eval_questions_stay_in_material_channel(self):
        """32 题评测集是材料问答的回归基线：任何一题被判进通用通道都会破坏拒答口径。"""
        path = Path(__file__).resolve().parents[1] / "data" / "assistant_eval" / "qa.jsonl"
        if not path.is_file():
            self.skipTest("内部评测题库未随公开版发布")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(rows), 30)
        misrouted = [
            (row.get("question", ""), assistant_intent.classify(row.get("question", "")))
            for row in rows
            if assistant_intent.classify(row.get("question", "")) != "material"
        ]
        self.assertEqual(misrouted, [], f"材料评测题被判进通用通道: {misrouted}")


if __name__ == "__main__":
    unittest.main()
