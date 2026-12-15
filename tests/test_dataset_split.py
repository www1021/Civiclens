"""P5 训练闭环测试：样本版本化 + 按文档分组隔离 + 交叉验证评估。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from city_data_governance.dataset_split import (
    evaluate_classifier_cv,
    group_kfold_indices,
    snapshot_samples,
    split_train_val_test,
)


def _multi_doc_df() -> pd.DataFrame:
    """构造 4 个文档、每个文档多条样本、3 个类别的数据。"""
    rows = []
    for doc in ("A", "B", "C", "D"):
        for i in range(5):
            label = {"A": "科技", "B": "科教", "C": "文化", "D": "经济"}[doc]
            rows.append({
                "filename": f"doc{doc}",
                "text": f"{label}材料{label}内容{doc}第{i}条 {label}",
                "correct_category": label,
            })
    return pd.DataFrame(rows)


class SplitTest(unittest.TestCase):
    def test_split_keeps_groups_intact(self):
        df = _multi_doc_df()
        split = split_train_val_test(df, test_size=0.5, val_size=0.0, random_state=42)
        self.assertFalse(set(split["train"]["filename"]) & set(split["test"]["filename"]))
        self.assertEqual(len(split["val"]), 0)
        # 训练+测试覆盖全部样本
        self.assertEqual(len(split["train"]) + len(split["test"]), len(df))

    def test_kfold_group_isolation(self):
        df = _multi_doc_df()
        for fold in group_kfold_indices(df, n_splits=2):
            train_groups = set(df.iloc[list(fold["train"])]["filename"])
            test_groups = set(df.iloc[list(fold["test"])]["filename"])
            self.assertFalse(train_groups & test_groups)


class SnapshotTest(unittest.TestCase):
    def test_snapshot_writes_versioned_dir(self):
        df = _multi_doc_df()
        with tempfile.TemporaryDirectory() as tmp:
            out = snapshot_samples(df, Path(tmp) / "snapshots", version="v1", meta={"note": "x"})
            self.assertTrue((out / "samples.csv").exists())
            self.assertTrue((out / "manifest.json").exists())
            import json
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["version"], "v1")
            self.assertEqual(manifest["sample_count"], 20)
            self.assertEqual(manifest["group_count"], 4)


class EvaluateCvTest(unittest.TestCase):
    def test_returns_metrics_in_range(self):
        df = _multi_doc_df()
        result = evaluate_classifier_cv(df, n_splits=2, random_state=42)
        self.assertIn("macro_f1", result)
        self.assertIn("brier_score", result)
        self.assertIn("per_class_recall", result)
        self.assertGreaterEqual(result["macro_f1"]["mean"], 0.0)
        self.assertLessEqual(result["macro_f1"]["mean"], 1.0)
        self.assertGreaterEqual(result["brier_score"], 0.0)

    def test_perfect_separable_data(self):
        # 每个文档的文本高度可区分 → 召回应接近 1
        rows = []
        for doc, label in [("A", "科技"), ("B", "科技"), ("C", "科教"), ("D", "科教")]:
            for i in range(6):
                rows.append({
                    "filename": doc,
                    "text": f"{label}专属关键词 {label}专属关键词 {doc}{i}",
                    "correct_category": label,
                })
        df = pd.DataFrame(rows)
        result = evaluate_classifier_cv(df, n_splits=2, random_state=42)
        self.assertGreaterEqual(result["macro_f1"]["mean"], 0.9)


if __name__ == "__main__":
    unittest.main()
