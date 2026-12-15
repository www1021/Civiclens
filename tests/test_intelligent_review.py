from __future__ import annotations

import unittest
from pathlib import Path

from city_data_governance.approval_checker import check_completeness
from city_data_governance.document_intelligence import analyze_document, build_classification_evidence
from city_data_governance.risk_model import enrich_risk


class IntelligentReviewTests(unittest.TestCase):
    def test_completeness_flags_missing_items_and_anomalies(self):
        results = [
            {
                "filename": "工程审批申请表.docx",
                "title": "项目名称：滨江路改造工程",
                "topic_name": "工程建设与城市更新材料",
                "content_preview": "建设单位提交申请表，包含项目名称、项目地址、开工日期和资金预算。",
                "extracted_amount": "120万元",
            }
        ]

        checked = check_completeness(results)

        self.assertLess(checked["completeness_score"], 1)
        self.assertGreater(checked["missing_count"], 0)
        self.assertIn("补充", checked["overall_suggestion"])

    def test_risk_model_combines_low_confidence_and_sensitive_factors(self):
        row = {
            "confidence": 0.31,
            "quality_score": 0.28,
            "priority_score": 0.72,
            "funding_sensitivity_score": 1,
            "urgency_score": 1,
            "department": "未识别部门",
        }

        risk = enrich_risk(row, {"completeness_score": 0.5, "anomalies": [{"type": "版本冲突"}]})

        self.assertEqual(risk["risk_level"], "高")
        self.assertIn("分类低置信", risk["risk_factors"])
        self.assertIn("优先进入人工复核", risk["action_suggestion"])

    def test_document_intelligence_extracts_layout_amount_date_and_evidence(self):
        text = "工程建设项目申请表，合同金额 88.5 万元，计划 2026年7月6日 开工，加盖公章。"

        meta = analyze_document(Path("demo.docx"), text)
        evidence = build_classification_evidence(
            text,
            "工程建设与城市更新材料",
            {"工程建设与城市更新材料": ["工程", "建设", "项目", "合同"]},
        )

        self.assertEqual(meta["layout_type"], "申请表单")
        self.assertEqual(meta["has_stamp"], 1)
        self.assertIn("88.5万元", meta["extracted_amount"])
        self.assertIn("2026年7月6日", meta["extracted_date"])
        self.assertIn("工程", evidence["hit_keywords"])
        self.assertTrue(evidence["evidence_text"])


if __name__ == "__main__":
    unittest.main()
