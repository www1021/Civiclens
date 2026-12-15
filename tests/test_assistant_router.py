"""P4 第三步：结构化路由测试（字段/缺项/摘要/对比）。"""

from __future__ import annotations

import unittest

from city_data_governance import assistant_router


def _doc(filename: str, blocks: list[dict], task_id: str = "t1", tables=None) -> dict:
    return {
        "task_id": task_id,
        "filename": filename,
        "blocks": blocks,
        "tables": tables or [],
        "full_text": "\n".join(b.get("text", "") for b in blocks),
    }


DOC_A = _doc("通知.png", [
    {"block_id": "l0", "text": "某省人民政府办公厅", "bbox": [0, 700, 200, 730]},
    {"block_id": "l1", "text": "某办函〔2024〕249号", "bbox": [0, 100, 200, 130]},
    {"block_id": "l2", "text": "项目名称: 云桥社区便民服务提升项目", "bbox": [0, 200, 300, 230]},
    {"block_id": "l3", "text": "申请金额: 人民币52,000元", "bbox": [0, 300, 300, 330]},
    {"block_id": "l4", "text": "2024年1月1日", "bbox": [0, 400, 200, 430]},
    {"block_id": "l5", "text": "2024年12月15日", "bbox": [0, 800, 200, 830]},
])

DOC_B = _doc("批复.png", [
    {"block_id": "l0", "text": "某省卫生健康委", "bbox": [0, 700, 200, 730]},
    {"block_id": "l1", "text": "某卫规〔2024〕8号", "bbox": [0, 100, 200, 130]},
    {"block_id": "l2", "text": "申请金额: 人民币80,000元", "bbox": [0, 300, 300, 330]},
    {"block_id": "l3", "text": "2024年9月1日", "bbox": [0, 800, 200, 830]},
])


class RouteDetectTest(unittest.TestCase):
    def test_field_routes(self):
        self.assertEqual(assistant_router.detect_route("这份材料的文号是什么？", 1), "field:doc_number")
        self.assertEqual(assistant_router.detect_route("成文日期是哪一天？", 1), "field:date")
        self.assertEqual(assistant_router.detect_route("申请金额是多少？", 1), "field:amount")
        self.assertEqual(assistant_router.detect_route("发文单位是哪个？", 1), "field:department")
        self.assertEqual(assistant_router.detect_route("项目名称是什么？", 1), "field:project_name")

    def test_non_field_routes(self):
        self.assertEqual(assistant_router.detect_route("缺什么材料？", 1), "missing")
        self.assertEqual(assistant_router.detect_route("这几份材料有什么差异？", 2), "compare")
        self.assertEqual(assistant_router.detect_route("对比一下", 1), "")
        self.assertEqual(assistant_router.detect_route("总结一下这份材料", 1), "summary")
        self.assertEqual(assistant_router.detect_route("预算执行情况如何？", 1), "")
        self.assertEqual(assistant_router.detect_route("有没有提到消防验收？", 1), "")
        # 表格单元格 / 多字段问题不能被单字段路由劫持
        self.assertEqual(assistant_router.detect_route("表格中「现场勘查」对应的金额是多少？", 1), "")
        self.assertEqual(assistant_router.detect_route("项目名称和申请金额分别是什么？", 1), "")


class FieldAnswerTest(unittest.TestCase):
    def test_amount_with_label(self):
        result = assistant_router.answer_field("申请金额是多少？", "amount", [DOC_A], {})
        self.assertIn("52,000", result["answer"])
        self.assertEqual(result["retrieval_mode"], "structured")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["citations"][0]["block_id"], "l3")

    def test_date_uses_bottom_block(self):
        result = assistant_router.answer_field("成文日期是哪一天？", "date", [DOC_A], {})
        self.assertIn("2024年12月15日", result["answer"])
        self.assertNotIn("2024年1月1日", result["answer"])
        self.assertEqual(result["citations"][0]["block_id"], "l5")

    def test_doc_number(self):
        result = assistant_router.answer_field("文号是什么？", "doc_number", [DOC_A], {})
        self.assertIn("某办函〔2024〕249号", result["answer"])
        self.assertEqual(result["citations"][0]["block_id"], "l1")

    def test_project_name_explicit_field(self):
        result = assistant_router.answer_field("项目名称是什么？", "project_name", [DOC_A], {})
        self.assertIn("云桥社区便民服务提升项目", result["answer"])
        self.assertEqual(result["citations"][0]["block_id"], "l2")

    def test_department_from_classify(self):
        classify = {"通知.png": {"department": "某省人民政府办公厅"}}
        result = assistant_router.answer_field("发文单位是什么？", "department", [DOC_A], classify)
        self.assertIn("某省人民政府办公厅", result["answer"])
        self.assertEqual(result["citations"][0]["block_id"], "l0")

    def test_missing_value_returns_refusal(self):
        doc = _doc("无金额.png", [{"block_id": "l0", "text": "本材料不含金额信息", "bbox": [0, 0, 1, 1]}])
        result = assistant_router.answer_field("金额是多少？", "amount", [doc], {})
        self.assertFalse(result["grounded"])
        self.assertIn("未在材料中识别到", result["answer"])

    def test_project_name_from_title_join(self):
        doc = _doc("公布.png", [
            {"block_id": "l0", "type": "title", "text": "某省人民政府办公厅关于公布第十五批火灾", "bbox": [0, 100, 300, 130]},
            {"block_id": "l1", "type": "paragraph", "text": "隐患重点地区及重大火灾隐患单位", "bbox": [0, 140, 300, 170]},
            {"block_id": "l2", "type": "paragraph", "text": "整治工作验收结果的通知", "bbox": [0, 180, 300, 210]},
            {"block_id": "l3", "type": "title", "text": "某办函〔2024〕249号", "bbox": [0, 240, 300, 270]},
        ])
        result = assistant_router.answer_field("项目名称是什么？", "project_name", [doc], {})
        self.assertIn("第十五批火灾隐患重点地区及重大火灾隐患单位整治工作验收", result["answer"])
        self.assertNotIn("结果", result["answer"])

    def test_department_ignores_body_sentence_ending_with_ju(self):
        doc = _doc("正文.png", [
            {"block_id": "l0", "type": "paragraph", "text": "业互促的发展格局。", "bbox": [0, 100, 300, 130]},
            {"block_id": "l1", "type": "paragraph", "text": "某省人民政府办公厅", "bbox": [0, 800, 300, 830]},
        ])
        result = assistant_router.answer_field("发文单位是什么？", "department", [doc], {})
        self.assertIn("某省人民政府办公厅", result["answer"])
        self.assertNotIn("格局", result["answer"])

    def test_no_citation_falls_back(self):
        # 部门来自分类但材料里没有对应文本 → 返回 None，交回 RAG
        classify = {"通知.png": {"department": "不存在的部门"}}
        self.assertIsNone(
            assistant_router.answer_field("发文单位是什么？", "department", [DOC_A], classify)
        )


class CompareTest(unittest.TestCase):
    def test_compare_highlights_differences(self):
        classify = {
            "通知.png": {"department": "某省人民政府办公厅", "topic_name": "政务服务"},
            "批复.png": {"department": "某省卫生健康委", "topic_name": "医疗卫生"},
        }
        result = assistant_router.compare_files("这两份材料有什么差异？", [DOC_A, DOC_B], classify)
        self.assertIn("部门不一致", result["answer"])
        self.assertIn("某省人民政府办公厅", result["answer"])
        self.assertIn("某省卫生健康委", result["answer"])
        self.assertIn("金额不一致", result["answer"])

    def test_compare_same_values(self):
        classify = {"a.png": {"department": "同一部门"}, "b.png": {"department": "同一部门"}}
        a = _doc("a.png", [{"block_id": "l0", "text": "同一部门", "bbox": [0, 0, 1, 1]}])
        b = _doc("b.png", [{"block_id": "l0", "text": "同一部门", "bbox": [0, 0, 1, 1]}])
        result = assistant_router.compare_files("对比一下", [a, b], classify)
        self.assertIn("未发现差异", result["answer"])


class MissingTest(unittest.TestCase):
    def test_format_missing(self):
        result = assistant_router.format_missing("缺什么材料？", {
            "profile_name": "工程建设审批材料包",
            "matched_count": 3, "required_count": 8,
            "missing_items": [{"name": "申请表", "keywords": []}, {"name": "土地证明", "keywords": []}],
            "overall_suggestion": "建议补齐申请表和土地证明。",
        })
        self.assertIn("3/8", result["answer"])
        self.assertIn("申请表", result["answer"])
        self.assertIn("缺项", result["answer"])
        self.assertTrue(result["grounded"])

    def test_missing_unavailable(self):
        result = assistant_router.format_missing("缺什么？", None)
        self.assertFalse(result["grounded"])


if __name__ == "__main__":
    unittest.main()


class MaterialsTest(unittest.TestCase):
    def test_keyword(self):
        result = assistant_router.list_materials("哪些材料提到了云桥？", [DOC_A, DOC_B], {})
        self.assertEqual(result["data"]["files"], ["通知.png"])
        self.assertIn("云桥", result["answer"])

    def test_table_list(self):
        table_doc = _doc("表.png", [{"block_id": "l0", "text": "表格", "bbox": [0, 0, 1, 1]}],
                         tables=[{"rows": 2, "cols": 2, "cells": []}])
        result = assistant_router.list_materials("哪些材料含有表格？", [DOC_A, table_doc], {})
        self.assertEqual(result["data"]["files"], ["表.png"])

    def test_max_amount(self):
        result = assistant_router.list_materials("哪份材料的申请金额最高？", [DOC_A, DOC_B], {})
        self.assertEqual(result["data"]["files"], ["批复.png"])
        self.assertIn("80,000", result["answer"])

    def test_department_filter(self):
        classify = {"通知.png": {"department": "某省人民政府办公厅"}}
        result = assistant_router.list_materials(
            "哪些材料是某省人民政府办公厅发文的？", [DOC_A, DOC_B], classify
        )
        self.assertEqual(result["data"]["files"], ["通知.png"])

    def test_doc_number_filter(self):
        result = assistant_router.list_materials(
            "哪些材料的文号是某办函〔2024〕249号？", [DOC_A, DOC_B], {}
        )
        self.assertEqual(result["data"]["files"], ["通知.png"])

    def test_route_detects_materials(self):
        self.assertEqual(assistant_router.detect_route("哪些材料提到了低空经济？", 2), "materials")
        self.assertEqual(assistant_router.detect_route("哪份材料的金额最高？", 2), "materials")
