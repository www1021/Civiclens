from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from city_data_governance.model_registry import (
    canonical_frame_hash,
    list_versions,
    load_index,
    load_manifest,
    promote,
    promotion_verdict,
    register_supervised_model,
    rollback,
)
from city_data_governance.supervised_classifier import SupervisedTextClassifier


def _dataset(seed: int = 0) -> pd.DataFrame:
    rows = []
    words = {
        "科技金融": ["科技", "贷款", "融资", "高新", "成果转化"],
        "文化文物": ["文物", "博物馆", "展览", "非遗", "考古"],
        "工程建设": ["施工", "验收", "造价", "监理", "竣工"],
    }
    for label, terms in words.items():
        for i in range(10):
            rows.append({
                "filename": f"{label}-{seed}-{i}.txt",
                "text": f"{terms[i % len(terms)]}项目材料第{i}号，{terms[(i + 1) % len(terms)]}相关说明。",
                "correct_category": label,
                "correct_department": "",
                "needs_review": "",
            })
    return pd.DataFrame(rows)


class ModelRegistryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-registry-")
        self.root = Path(self._tmp.name)
        self.registry = self.root / "registry"
        self.dataset = self.root / "gold.xlsx"
        df = _dataset()
        df.rename(columns={"text": "正文片段", "correct_category": "正确类别", "filename": "文件名"}).to_excel(
            self.dataset, index=False
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _register(self, df: pd.DataFrame | None = None, note: str = "") -> dict:
        return register_supervised_model(
            _dataset() if df is None else df,
            self.dataset,
            self.registry,
            n_splits=3,
            note=note,
        )

    def test_register_writes_manifest_snapshot_and_metrics(self):
        manifest = self._register()
        version_dir = self.registry / "versions" / manifest["version"]
        self.assertTrue((version_dir / "dataset.csv").exists())
        self.assertTrue((version_dir / "model.pkl").exists())
        self.assertIn(manifest["version"], (version_dir / "report.md").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "candidate")
        self.assertEqual(manifest["dataset"]["sample_count"], 30)
        self.assertEqual(manifest["training"]["params"]["classifier"]["random_state"], 42)
        self.assertIsNotNone(manifest["evaluation"]["macro_f1"]["mean"])
        index = load_index(self.registry)
        self.assertIsNone(index["active"])
        self.assertEqual(index["versions"][0]["status"], "candidate")

    def test_fingerprint_is_order_insensitive_but_content_sensitive(self):
        df = _dataset()
        shuffled = df.sample(frac=1.0, random_state=7).reset_index(drop=True)
        self.assertEqual(canonical_frame_hash(df), canonical_frame_hash(shuffled))
        changed = df.copy()
        changed.loc[0, "correct_category"] = "工程建设"
        self.assertNotEqual(canonical_frame_hash(df), canonical_frame_hash(changed))

    def test_promotion_verdict_gate(self):
        def manifest(f1):
            return {"evaluation": None if f1 is None else {"macro_f1": {"mean": f1}}}

        self.assertFalse(promotion_verdict(manifest(0.50), manifest(0.60))["ok"])
        self.assertTrue(promotion_verdict(manifest(0.60), manifest(0.60))["ok"])
        self.assertFalse(promotion_verdict(manifest(0.55), manifest(0.60))["ok"])
        self.assertTrue(promotion_verdict(manifest(0.55), manifest(0.60), min_delta=0.1)["ok"])
        self.assertTrue(promotion_verdict(manifest(0.50), manifest(0.60), force=True)["ok"])
        self.assertFalse(promotion_verdict(manifest(None), manifest(0.60))["ok"])
        self.assertTrue(promotion_verdict(manifest(0.10), None)["ok"])

    def test_promote_activates_and_rollback_restores(self):
        first = self._register(note="v1")
        promote(first["version"], self.registry)
        self.assertEqual(load_index(self.registry)["active"], first["version"])

        second = self._register(note="v2")
        self.assertNotEqual(first["version"], second["version"])
        result = promote(second["version"], self.registry)
        self.assertEqual(result["previous_active"], first["version"])
        self.assertEqual(load_manifest(first["version"], self.registry)["status"], "archived")

        rolled = rollback(self.registry)
        self.assertEqual(rolled["active"], first["version"])
        self.assertEqual(rolled["rolled_back_from"], second["version"])
        self.assertEqual(load_index(self.registry)["active"], first["version"])
        self.assertEqual(list_versions(self.registry)[0]["version"], second["version"])

    def test_promote_rejects_worse_candidate(self):
        first = self._register()
        promote(first["version"], self.registry)
        noisy = _dataset()
        labels = noisy["correct_category"].tolist()
        noisy["correct_category"] = labels[1:] + labels[:1]
        second = register_supervised_model(noisy, self.dataset, self.registry, n_splits=3)
        self.assertLess(second["evaluation"]["macro_f1"]["mean"], first["evaluation"]["macro_f1"]["mean"])
        with self.assertRaises(ValueError):
            promote(second["version"], self.registry)
        self.assertEqual(load_index(self.registry)["active"], first["version"])


class VersionedClassifierTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-registry-clf-")
        self.root = Path(self._tmp.name)
        self.registry = self.root / "registry"
        df = _dataset()
        self.dataset = self.root / "gold.xlsx"
        df.rename(columns={"text": "正文片段", "correct_category": "正确类别", "filename": "文件名"}).to_excel(
            self.dataset, index=False
        )
        self.v1 = register_supervised_model(df, self.dataset, self.registry, n_splits=3)["version"]
        self.v2 = register_supervised_model(
            _dataset(seed=1), self.dataset, self.registry, n_splits=3, note="candidate"
        )["version"]

    def tearDown(self):
        self._tmp.cleanup()

    def test_pinned_version_is_used(self):
        clf = SupervisedTextClassifier(None, registry_dir=self.registry, model_version=self.v1)
        self.assertTrue(clf.ready)
        self.assertEqual(clf.version, self.v1)
        pred = clf.predict(pd.Series(["博物馆文物展览说明"]))[0]
        self.assertIsNotNone(pred)
        self.assertEqual(pred.model_source, f"supervised_logistic_regression@{self.v1}")

    def test_active_version_is_used_when_not_pinned(self):
        promote(self.v2, self.registry)
        clf = SupervisedTextClassifier(None, registry_dir=self.registry)
        self.assertEqual(clf.version, self.v2)

    def test_canary_routes_by_fraction_and_is_deterministic(self):
        texts = pd.Series([f"材料 {i} 的内容" for i in range(40)])
        full = SupervisedTextClassifier(
            None, registry_dir=self.registry, model_version=self.v1,
            canary_version=self.v2, canary_fraction=1.0,
        )
        sources = {p.model_source for p in full.predict(texts)}
        self.assertEqual(sources, {f"supervised_logistic_regression@{self.v2}"})

        none = SupervisedTextClassifier(
            None, registry_dir=self.registry, model_version=self.v1,
            canary_version=self.v2, canary_fraction=0.0,
        )
        self.assertEqual(
            {p.model_source for p in none.predict(texts)},
            {f"supervised_logistic_regression@{self.v1}"},
        )
        self.assertEqual(none.canary_version, "")

        mixed = SupervisedTextClassifier(
            None, registry_dir=self.registry, model_version=self.v1,
            canary_version=self.v2, canary_fraction=0.5,
        )
        first = [p.model_source for p in mixed.predict(texts)]
        second = [p.model_source for p in mixed.predict(texts)]
        self.assertEqual(first, second)
        canary_hits = sum(1 for s in first if s.endswith(self.v2))
        self.assertGreater(canary_hits, 0)
        self.assertLess(canary_hits, len(texts))

    def test_missing_version_falls_back_to_gold_training(self):
        clf = SupervisedTextClassifier(
            self.dataset, registry_dir=self.registry, model_version="sup-does-not-exist"
        )
        self.assertTrue(clf.ready)
        self.assertEqual(clf.version, "")
        self.assertIn("加载失败", clf.load_note)
        self.assertIsNotNone(clf.predict(pd.Series(["施工验收造价监理"]))[0])


if __name__ == "__main__":
    unittest.main()
