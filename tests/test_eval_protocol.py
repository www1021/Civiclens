"""固定 holdout 协议与 CI 门禁的守卫测试。"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.evaluate_holdout import (
    GATE_ACCURACY_DROP,
    GATE_CLASS_RECALL_DROP,
    GATE_MACRO_F1_DROP,
    _auto_error_tag,
    _risk_coverage,
    gate_failures,
)

GOLD = Path("data/gd_demo/gold_labeled_samples.xlsx")
PROTOCOL = Path("data/gd_demo/eval_protocol.json")
BASELINE = Path("data/gd_demo/eval_baseline.json")


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


class ProtocolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not GOLD.exists() or not PROTOCOL.exists():
            raise unittest.SkipTest("本机没有金标准/协议文件（不入 git），跳过协议守卫")
        cls.gold = pd.read_excel(GOLD, sheet_name="金标准")
        cls.gold["文件名"] = cls.gold["文件名"].astype(str)
        cls.by_id = cls.gold.set_index("文件名")
        cls.protocol = json.loads(PROTOCOL.read_text(encoding="utf-8"))

    def test_split_covers_gold_exactly_once(self):
        holdout = set(self.protocol["holdout_docs"])
        self.assertEqual(self.protocol["train_count"] + self.protocol["holdout_count"], len(self.gold))
        self.assertEqual(self.protocol["holdout_count"], len(holdout))
        self.assertTrue(holdout <= set(self.gold["文件名"]))

    def test_holdout_text_is_frozen(self):
        for sample_id, meta in self.protocol["holdout_docs"].items():
            self.assertEqual(_sha256(self.by_id.loc[sample_id, "正文片段"]), meta["text_sha256"], sample_id)
            self.assertEqual(str(self.by_id.loc[sample_id, "正确类别"]), meta["label"], sample_id)

    def test_split_is_stratified_and_per_class_large_enough(self):
        holdout = set(self.protocol["holdout_docs"])
        for label, count in self.protocol["holdout_by_class"].items():
            total = int((self.gold["正确类别"].astype(str) == label).sum())
            self.assertGreaterEqual(count, 3, label)
            self.assertLessEqual(abs(count / total - self.protocol["holdout_fraction"]), 0.06, label)

    def test_protocol_declares_contamination_and_taxonomy(self):
        self.assertTrue(self.protocol["contaminated"])
        self.assertIn("6", self.protocol["taxonomy"])
        self.assertEqual(len(self.protocol["classes"]), 6)


@unittest.skipUnless(
    BASELINE.exists() and PROTOCOL.exists(),
    "本机没有冻结基线/协议（不入 git），跳过基线守卫",
)
class BaselineTest(unittest.TestCase):
    def test_baseline_matches_protocol_and_gold_classes(self):
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        protocol = json.loads(PROTOCOL.read_text(encoding="utf-8"))
        self.assertEqual(baseline["protocol_version"], protocol["version"])
        self.assertEqual(set(baseline["per_class_support"]), set(protocol["classes"]))
        self.assertEqual(sum(baseline["per_class_support"].values()), protocol["holdout_count"])


class GateTest(unittest.TestCase):
    def _baseline(self):
        return {
            "protocol_version": "v1",
            "accuracy": 0.75,
            "macro_f1": 0.73,
            "per_class_recall": {"A": 0.80, "B": 0.50, "C": 0.60},
        }

    def _metrics(self):
        return {
            "accuracy": 0.75,
            "macro_f1": 0.73,
            "per_class": {
                "A": {"n": 20, "recall": 0.80},
                "B": {"n": 5, "recall": 0.10},  # support 太小，不参与单类门禁
                "C": {"n": 12, "recall": 0.60},
            },
        }

    def test_passes_when_metrics_are_stable(self):
        self.assertEqual(gate_failures(self._baseline(), self._metrics(), "v1"), [])

    def test_protocol_change_fails(self):
        failures = gate_failures(self._baseline(), self._metrics(), "v2")
        self.assertTrue(any("协议版本变化" in item for item in failures))

    def test_macro_f1_and_accuracy_drops_fail(self):
        metrics = self._metrics()
        metrics["macro_f1"] = 0.73 - GATE_MACRO_F1_DROP - 0.001
        metrics["accuracy"] = 0.75 - GATE_ACCURACY_DROP - 0.001
        failures = gate_failures(self._baseline(), metrics, "v1")
        self.assertTrue(any("宏 F1" in item for item in failures))
        self.assertTrue(any("准确率" in item for item in failures))

    def test_class_recall_drop_fails_only_with_enough_support(self):
        metrics = self._metrics()
        metrics["per_class"]["B"]["recall"] = 0.0  # support 5，忽略
        metrics["per_class"]["C"]["recall"] = 0.60 - GATE_CLASS_RECALL_DROP - 0.001
        failures = gate_failures(self._baseline(), metrics, "v1")
        self.assertEqual([item for item in failures if item.startswith("B")], [])
        self.assertTrue(any(item.startswith("C") for item in failures))


class RiskCoverageTest(unittest.TestCase):
    def test_perfect_confidence_reaches_high_selective_accuracy(self):
        y_true = ["A"] * 20
        y_pred = ["A"] * 20
        confidence = np.linspace(0.9, 0.99, 20)
        result = _risk_coverage(y_true, y_pred, confidence)
        self.assertEqual(result["review_rate_at_95pct_accuracy"], 0.0)

    def test_low_confidence_errors_are_rejected(self):
        y_true = ["A"] * 10 + ["B"] * 10
        y_pred = ["A"] * 10 + ["A"] * 10
        confidence = np.r_[np.full(10, 0.9), np.full(10, 0.1)]
        result = _risk_coverage(y_true, y_pred, confidence)
        self.assertGreater(result["review_rate_at_95pct_accuracy"], 0.0)


class ErrorTaxonomyTest(unittest.TestCase):
    def test_short_text(self):
        self.assertEqual(_auto_error_tag("很短", "A", "B", 20), "短文本信息不足")

    def test_navigation_noise(self):
        self.assertEqual(_auto_error_tag("当前位置 首页 知识库 " + "正文" * 60, "A", "B", 200), "导航/网页噪声")

    def test_adjacent_classes(self):
        self.assertEqual(
            _auto_error_tag("正文" * 80, "经济产业与科技金融材料", "科教人才与科研创新材料", 300),
            "类别相近",
        )


if __name__ == "__main__":
    unittest.main()
