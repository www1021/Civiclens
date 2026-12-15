"""金标准训练集回归测试（2026-10-24 全量复核后）。

守住三件事：① 训练路径指向的是复核后的金标准，不是系统初标候选；
② 金标准覆盖 6 个主题类且每类样本足够训练（其他/综合材料为保留桶）；③ 分类器在干净标签上可用。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import pandas as pd

from city_data_governance.config import load_config
from city_data_governance.dataset_split import evaluate_classifier_cv
from city_data_governance.model_registry import active_manifest
from city_data_governance.supervised_classifier import SupervisedTextClassifier, load_labeled_samples

GOLD_PATH = Path("data/gd_demo/gold_labeled_samples.xlsx")
REGISTRY_DIR = Path("artifacts/model_registry")

# 注册表里有混训快照（包含公开件正文片段），按「公开件不再分发」的约定不入 git；
# 因此全新 checkout / CI 上没有它，只能跳过这两条守卫，不能拿它当必过项。
HAS_REGISTRY = active_manifest(REGISTRY_DIR) is not None


class GoldLabelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 金标准与注册表都是本地数据（不入 git），全新 checkout 上跳过而不是报红。
        if not GOLD_PATH.exists():
            raise unittest.SkipTest("本机没有金标准文件（不入 git），跳过分类器守卫")

    def test_config_trains_on_gold_not_draft(self):
        cfg = load_config("configs/gd_city_governance_demo.json")
        self.assertEqual(Path(cfg.labeled_samples_path).resolve(), GOLD_PATH.resolve())
        self.assertTrue(GOLD_PATH.exists(), "金标准文件缺失，需运行 label_review.export_gold()")

    def test_gold_covers_six_topic_classes_with_min_samples(self):
        df = load_labeled_samples(GOLD_PATH)
        self.assertGreaterEqual(len(df), 300)
        self.assertEqual(df["correct_category"].nunique(), 6)
        self.assertTrue(df["correct_category"].str.strip().ne("").all())
        self.assertTrue(df["filename"].str.strip().ne("").all())
        per_class = df["correct_category"].value_counts()
        self.assertGreaterEqual(int(per_class.min()), 30, f"最少类别样本不足：{per_class.to_dict()}")

    def test_supervised_classifier_ready_on_gold(self):
        clf = SupervisedTextClassifier(GOLD_PATH)
        self.assertTrue(clf.ready, clf.reason)
        self.assertEqual(clf.label_count, 6)
        self.assertGreaterEqual(clf.sample_count, 300)

    def test_grouped_cv_baseline(self):
        """诚实基线守卫：6 类干净标签上 5 折宏 F1 不应明显低于已记录基线 0.70。"""
        df = load_labeled_samples(GOLD_PATH)
        result = evaluate_classifier_cv(df, n_splits=5)
        self.assertGreater(result["macro_f1"]["mean"], 0.6)
        self.assertGreater(result["accuracy"]["mean"], 0.65)

    @unittest.skipUnless(HAS_REGISTRY, "本机没有模型注册表（不入 git），跳过注册表一致性守卫")
    def test_registry_active_contains_current_gold(self):
        """active 版本的训练集必须包含当前金标准全部行，多出来的只能是公开件语料。

        混训之后 frame_sha256 不再等于金标准哈希，但仍要能证明两件事：
        金标准一行都没漏（否则「指标属于旧数据」的漂移又回来了），
        以及追加的数据都带有明确来源前缀，不会是不知从哪来的样本。
        """
        cfg = load_config("configs/gd_city_governance_demo.json")
        self.assertTrue(cfg.supervised_registry_dir)
        manifest = active_manifest(cfg.supervised_registry_dir)
        self.assertIsNotNone(manifest, "注册表没有 active 版本，先运行 manage_model_registry.py register/promote")
        df = load_labeled_samples(GOLD_PATH)
        golden = df[df["correct_category"].str.strip().ne("")]
        snapshot = (Path(cfg.supervised_registry_dir) / "versions" / manifest["version"]
                    / manifest["dataset"]["snapshot"])
        trained = pd.read_csv(snapshot)
        gold_keys = set(zip(golden["filename"], golden["correct_category"]))
        trained_keys = set(zip(trained["filename"], trained["correct_category"]))
        missing = gold_keys - trained_keys
        self.assertFalse(missing, f"active 训练集缺少 {len(missing)} 条金标准，需重新 register")
        extras = {key for key in trained_keys - gold_keys if not str(key[0]).startswith("public:")}
        self.assertFalse(extras, f"存在来源不明的追加训练行：{sorted(extras)[:3]}")
        self.assertGreater(manifest["evaluation"]["macro_f1"]["mean"], 0.6)

    @unittest.skipUnless(HAS_REGISTRY, "本机没有模型注册表（不入 git），跳过注册表加载守卫")
    def test_classifier_uses_configured_registry(self):
        cfg = load_config("configs/gd_city_governance_demo.json")
        clf = SupervisedTextClassifier(
            cfg.labeled_samples_path,
            tokenizer_backend=cfg.tokenizer_backend,
            registry_dir=cfg.supervised_registry_dir,
            model_version=cfg.supervised_model_version,
            canary_version=cfg.supervised_canary_version,
            canary_fraction=cfg.supervised_canary_fraction,
        )
        manifest = active_manifest(cfg.supervised_registry_dir)
        self.assertTrue(clf.ready, clf.reason)
        self.assertEqual(clf.version, manifest["version"])


if __name__ == "__main__":
    unittest.main()
