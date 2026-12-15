"""P3 第 4 条：低置信 / 模型冲突 / 关键字段不确定自动进人工复核的单元测试。

覆盖三层：
1. ``vision.ocr.compute_ocr_quality`` 页面级低置信汇总（纯函数，无引擎依赖）。
2. ``ClassificationService._needs_review_reason`` 复核信号判定（OCR 低置信占比 / 关键字段不确定）。
3. ``server.store.record_job`` 落库：``suggest_manual_review=1`` → 复核队列「待复核」。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import server.database as database_module
import server.store as store
from city_data_governance.classification_service import ClassificationService
from city_data_governance.vision.ocr import LOW_CONF_THRESHOLD, compute_ocr_quality


class ComputeOcrQualityTest(unittest.TestCase):
    def test_threshold_calibrated_on_real_materials(self):
        # 阈值 0.9 由 36 页真实政务材料标定（2026-10-17）：拦 98.8% 错误字符
        self.assertEqual(LOW_CONF_THRESHOLD, 0.9)
        self.assertEqual(compute_ocr_quality([{"confidence": 0.9}])["low_confidence_count"], 0)

    def test_page_numbers_excluded_from_low_confidence(self):
        # 页码天然低置信但不代表识别质量，不计入低置信统计
        blocks = [
            {"confidence": 0.7, "text": "— 2 —"},
            {"confidence": 0.7, "text": "4/5"},
            {"confidence": 0.7, "text": "-13"},
            {"confidence": 0.99, "text": "正文内容正常"},
        ]
        quality = compute_ocr_quality(blocks)
        self.assertEqual(quality["low_confidence_count"], 0)

    def test_low_confidence_ratio_and_mean(self):
        blocks = [
            {"confidence": 0.9},
            {"confidence": 0.4},
            {"confidence": 0.3},
            {"confidence": 0.8},
        ]
        quality = compute_ocr_quality(blocks)
        self.assertEqual(quality["low_confidence_count"], 3)  # 0.4 / 0.3 / 0.8 < 0.9
        self.assertEqual(quality["low_confidence_ratio"], 0.75)
        self.assertEqual(quality["mean_confidence"], 0.6)

    def test_empty_blocks(self):
        quality = compute_ocr_quality([])
        self.assertEqual(quality["low_confidence_count"], 0)
        self.assertEqual(quality["low_confidence_ratio"], 0.0)
        self.assertEqual(quality["mean_confidence"], 0.0)


class NeedsReviewReasonTest(unittest.TestCase):
    @staticmethod
    def _row(**overrides):
        base = {
            "department": "某部门",
            "confidence": 0.9,
            "top2_label": "",
            "topic_name": "某主题",
            "quality_score": 0.9,
            "low_confidence_ratio": 0.0,
            "low_confidence_count": 0,
            "content": "",
            "extracted_amount": "",
            "extracted_date": "",
        }
        base.update(overrides)
        return pd.Series(base)

    def test_ocr_low_confidence_triggers(self):
        row = self._row(low_confidence_count=1, low_confidence_ratio=0.03)
        self.assertIn("存在 OCR 低置信块", ClassificationService._needs_review_reason(row))

    def test_ocr_no_low_confidence_no_trigger(self):
        row = self._row(low_confidence_count=0, low_confidence_ratio=0.0)
        self.assertNotIn("OCR 低置信", ClassificationService._needs_review_reason(row))

    def test_key_amount_uncertain(self):
        row = self._row(content="本项目涉及资金预算与万元投入")
        self.assertIn("关键金额字段不确定", ClassificationService._needs_review_reason(row))

    def test_key_date_uncertain(self):
        row = self._row(content="请于截止日期前完成开工")
        self.assertIn("关键日期字段不确定", ClassificationService._needs_review_reason(row))

    def test_no_trigger_when_clean(self):
        row = self._row()
        self.assertEqual(ClassificationService._needs_review_reason(row), "")


class RecordJobReviewGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-gate-")
        self.db_patch = mock.patch.object(database_module, "DB_PATH", Path(self._tmp.name) / "test.db")
        self.db_patch.start()
        database_module.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self._tmp.cleanup()

    @staticmethod
    def _result(filename, suggest):
        return {
            "filename": filename,
            "department": "某部门",
            "classification_code": "C01",
            "topic_name": "某主题",
            "risk_level": "低",
            "suggest_manual_review": suggest,
        }

    def test_low_confidence_marks_pending_review(self):
        store.record_job("ocr_task1", "alice", [
            self._result("a.png", 1),
            self._result("b.png", 0),
        ], "")
        detail = store.get_job("ocr_task1")
        by_name = {item["filename"]: item for item in detail["items"]}
        self.assertEqual(by_name["a.png"]["review_status"], "待复核")
        self.assertEqual(by_name["b.png"]["review_status"], "无需复核")

    def test_record_job_is_idempotent(self):
        store.record_job("ocr_task1", "alice", [self._result("a.png", 1)], "")
        store.record_job("ocr_task1", "alice", [self._result("a.png", 1)], "")
        detail = store.get_job("ocr_task1")
        self.assertEqual(len(detail["items"]), 1)

    def test_record_job_keeps_original_owner(self):
        store.record_job("ocr_task1", "alice", [self._result("a.png", 1)], "")
        before = store.get_job("ocr_task1")["job"]
        store.record_job("ocr_task1", "bob", [self._result("a.png", 1)], "")
        after = store.get_job("ocr_task1")["job"]
        self.assertEqual(after["uploader"], "alice")
        self.assertEqual(after["created_at"], before["created_at"])


class ReviewPriorityOrderTest(unittest.TestCase):
    """``score_review_priority`` 按优先级降序重排，是 ``classify_texts`` 返回乱序的原因。

    消费方（测评脚本、抽样脚本）必须按 ``filename`` 回填，不能按下标 zip——
    2026-10-25 就因此把线上的 batch2 准确率误算成 0.2072（实际 0.7568）。
    """

    def test_rows_sorted_by_priority_desc(self):
        from city_data_governance.review_optimizer import score_review_priority

        frame = pd.DataFrame([
            {"filename": "safe.txt", "content": "常规材料", "membership_strength": 0.9,
             "membership_margin": 0.5, "quality_score": 0.9},
            {"filename": "risky.txt", "content": "紧急 报送 资金 万元", "membership_strength": 0.2,
             "membership_margin": 0.01, "quality_score": 0.3},
        ])
        scored = score_review_priority(frame, {
            "misclassification_risk": 0.34, "urgency": 0.22,
            "review_need": 0.29, "funding_sensitivity": 0.15,
        })
        self.assertEqual(len(scored), 2)
        self.assertEqual(scored.iloc[0]["filename"], "risky.txt")
        self.assertGreaterEqual(scored.iloc[0]["priority_score"], scored.iloc[1]["priority_score"])


if __name__ == "__main__":
    unittest.main()
