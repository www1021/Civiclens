"""P4 AI 助手纯函数测试：摘要/字段/缺项/检索（零 LLM）。"""

from __future__ import annotations

import unittest

from city_data_governance import assistant


SAMPLE_FILE = {
    "filename": "a.png",
    "block_count": 3,
    "full_text": "某省人民政府办公厅 某办函〔2024〕249号 关于公布第十五批火灾隐患的通知 2024年12月15日 预算100万元",
    "blocks": [
        {"block_id": "l0", "type": "paragraph", "text": "某省人民政府办公厅", "bbox": [0, 0, 100, 20], "reading_order": 1},
        {"block_id": "l1", "type": "paragraph", "text": "某办函〔2024〕249号", "bbox": [0, 20, 100, 40], "reading_order": 2},
        {"block_id": "l2", "type": "paragraph", "text": "预算100万元", "bbox": [0, 40, 100, 60], "reading_order": 3},
    ],
    "tables": [],
}
SAMPLE_CLASSIFY = {
    "filename": "a.png",
    "department": "某省人民政府办公厅",
    "topic_name": "政务服务与行政通知材料",
    "risk_level": "低",
}


class AssistantTest(unittest.TestCase):
    def test_extract_doc_number(self):
        self.assertEqual(assistant.extract_doc_number("某办函〔2024〕249号"), "某办函〔2024〕249号")
        self.assertIsNone(assistant.extract_doc_number("无文号文本"))

    def test_summarize(self):
        s = assistant.summarize_file(SAMPLE_FILE, SAMPLE_CLASSIFY)
        self.assertEqual(s["filename"], "a.png")
        self.assertEqual(s["department"], "某省人民政府办公厅")
        self.assertEqual(s["fields"]["doc_number"], "某办函〔2024〕249号")
        self.assertEqual(s["fields"]["dates"], ["2024年12月15日"])
        self.assertEqual(s["fields"]["amounts"], ["100万元"])
        self.assertEqual(len(s["key_blocks"]), 3)
        # 字段来源引用非空
        self.assertTrue(s["field_sources"]["doc_number"])

    def test_answer_fields(self):
        a = assistant.answer_fields(SAMPLE_FILE, SAMPLE_CLASSIFY)
        self.assertEqual(a["department"]["value"], "某省人民政府办公厅")
        self.assertTrue(a["department"]["sources"])
        self.assertEqual(a["doc_number"]["value"], "某办函〔2024〕249号")

    def test_explain_missing(self):
        m = assistant.explain_missing({
            "profile_name": "工程建设审批材料包", "matched_count": 3, "required_count": 8,
            "missing_items": [{"name": "申请表", "keywords": ["申请表"]}],
            "overall_suggestion": "建议补充申请表。",
        })
        self.assertTrue(m["available"])
        self.assertEqual([x["name"] for x in m["missing"]], ["申请表"])

    def test_explain_missing_none(self):
        m = assistant.explain_missing(None)
        self.assertFalse(m["available"])

    def test_search_and_match(self):
        hits = assistant.search_blocks(
            [{"task_id": "t1", "filename": "a.png", "blocks": SAMPLE_FILE["blocks"]}],
            "万元",
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["task_id"], "t1")
        self.assertIn("预算", hits[0]["text"])

    def test_search_no_hit(self):
        hits = assistant.search_blocks(
            [{"task_id": "t1", "filename": "a.png", "blocks": SAMPLE_FILE["blocks"]}],
            "不存在的词xyz",
        )
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
