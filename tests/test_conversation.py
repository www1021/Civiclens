"""P4 第五步：多轮追问改写的单元测试（不触网、不依赖模型）。"""

from __future__ import annotations

import unittest

from city_data_governance import conversation

DOCS = [
    {"filename": "通知.png", "blocks": [{"block_id": "l0", "text": "某省人民政府办公厅"}]},
    {"filename": "批复.png", "blocks": [{"block_id": "m0", "text": "同意立项"}]},
]


class ResolveTest(unittest.TestCase):
    def test_no_history_keeps_question(self):
        result = conversation.resolve("这份材料的金额是多少？", [], DOCS)
        self.assertEqual(result["question"], "这份材料的金额是多少？")
        self.assertFalse(result["rewritten"])

    def test_field_followup_with_focus(self):
        history = [{"question": "项目名称是什么？", "answer": "云桥项目", "focus_filename": "通知.png"}]
        result = conversation.resolve("那日期呢？", history, DOCS)
        self.assertTrue(result["rewritten"])
        self.assertEqual(result["reason"], "field_followup")
        self.assertEqual(result["field"], "date")
        self.assertEqual(result["focus_filename"], "通知.png")
        self.assertIn("成文日期", result["question"])
        self.assertIn("通知.png", result["question"])

    def test_field_followup_uses_last_citation(self):
        history = [{
            "question": "申请金额是多少？",
            "answer": "100万元",
            "citations": [{"filename": "批复.png", "block_id": "m0"}],
        }]
        result = conversation.resolve("那文号呢？", history, DOCS)
        self.assertEqual(result["focus_filename"], "批复.png")
        self.assertIn("文号", result["question"])

    def test_ordinal_followup_uses_previous_file_list(self):
        history = [{
            "question": "哪些材料提到了低空经济？",
            "answer": "…",
            "route": "materials",
            "files": ["通知.png", "批复.png"],
        }]
        result = conversation.resolve("第二份呢？", history, DOCS)
        self.assertTrue(result["rewritten"])
        self.assertEqual(result["reason"], "ordinal_followup")
        self.assertEqual(result["focus_filename"], "批复.png")
        self.assertIn("批复.png", result["question"])

    def test_ordinal_with_field_carries_field(self):
        history = [{
            "question": "哪些材料的金额？",
            "answer": "…",
            "field": "amount",
            "files": ["通知.png", "批复.png"],
        }]
        result = conversation.resolve("第二份呢？", history, DOCS)
        self.assertIn("申请金额", result["question"])

    def test_pronoun_followup(self):
        history = [{"question": "这份材料讲什么？", "focus_filename": "通知.png"}]
        result = conversation.resolve("它的金额是多少？", history, DOCS)
        self.assertTrue(result["rewritten"])
        self.assertEqual(result["reason"], "pronoun_followup")
        self.assertNotIn("它", result["question"])
        self.assertIn("通知.png", result["question"])

    def test_vague_followup_reuses_previous_question(self):
        history = [{"question": "这份材料的风险点是什么？", "answer": "…"}]
        result = conversation.resolve("还有呢？", history, DOCS)
        self.assertTrue(result["rewritten"])
        self.assertEqual(result["reason"], "vague_followup")
        self.assertIn("风险点", result["question"])

    def test_implicit_subject(self):
        history = [{"question": "这份材料讲什么？", "focus_filename": "通知.png"}]
        result = conversation.resolve("金额是多少？", history, DOCS)
        self.assertTrue(result["rewritten"])
        self.assertIn(result["reason"], {"field_followup", "implicit_subject"})
        self.assertIn("通知.png", result["question"])

    def test_normal_history_is_capped(self):
        history = [{"question": f"问题{i}"} for i in range(20)]
        turns = conversation.normalize_history(history)
        self.assertEqual(len(turns), conversation.MAX_HISTORY)
        self.assertEqual(turns[-1]["question"], "问题19")

    def test_plain_question_untouched(self):
        history = [{"question": "这份材料讲什么？", "focus_filename": "通知.png"}]
        result = conversation.resolve("实施单位要提交哪些材料？", history, DOCS)
        self.assertFalse(result["rewritten"])
        self.assertEqual(result["question"], "实施单位要提交哪些材料？")


if __name__ == "__main__":
    unittest.main()
