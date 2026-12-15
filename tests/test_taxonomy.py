"""分类体系收敛（9 细类 -> 6 主题类 + 其他）的守卫测试。"""

from __future__ import annotations

import unittest
from pathlib import Path

import pandas as pd

from city_data_governance.config import DEFAULT_TOPIC_PROFILES
from city_data_governance.taxonomy import (
    COARSE_CLASSES,
    COARSE_TOPIC_PROFILES,
    FINE_TOPIC_PROFILES,
    OTHER_TOPIC,
    TOPIC_MAPPING,
    coarsen_topic,
    is_known_topic,
)

GOLD = Path("data/gd_demo/gold_labeled_samples.xlsx")


class TaxonomyMappingTest(unittest.TestCase):
    def test_every_fine_class_maps_to_a_coarse_class(self):
        self.assertEqual(len(FINE_TOPIC_PROFILES), 9)
        self.assertEqual(set(TOPIC_MAPPING), set(FINE_TOPIC_PROFILES))
        self.assertTrue(set(TOPIC_MAPPING.values()) <= set(COARSE_TOPIC_PROFILES))

    def test_six_trained_classes_plus_other(self):
        self.assertEqual(len(COARSE_TOPIC_PROFILES), 6)
        self.assertEqual(len(COARSE_CLASSES), 7)
        self.assertNotIn(OTHER_TOPIC, COARSE_TOPIC_PROFILES)
        self.assertEqual(DEFAULT_TOPIC_PROFILES, COARSE_TOPIC_PROFILES)

    def test_coarsen_is_idempotent_and_handles_edges(self):
        for coarse in COARSE_CLASSES:
            self.assertEqual(coarsen_topic(coarse), coarse)
        self.assertEqual(coarsen_topic("数据治理与基础设施材料"), "公共管理与政务服务材料")
        self.assertEqual(coarsen_topic("经济统计与产业运行材料"), "经济产业与科技金融材料")
        self.assertEqual(coarsen_topic(""), "")
        self.assertEqual(coarsen_topic(None), "")
        self.assertEqual(coarsen_topic("完全不存在的类别"), OTHER_TOPIC)

    def test_is_known_topic_accepts_legacy_and_rejects_typos(self):
        self.assertTrue(is_known_topic("政务服务与行政通知材料"))
        self.assertTrue(is_known_topic("公共管理与政务服务材料"))
        self.assertTrue(is_known_topic(OTHER_TOPIC))
        self.assertFalse(is_known_topic("不存在的类别"))
        self.assertFalse(is_known_topic(""))


@unittest.skipUnless(GOLD.exists(), "本机没有金标准（不入 git），跳过金标准一致性检查")
class GoldTaxonomyTest(unittest.TestCase):
    def test_gold_only_contains_coarse_classes(self):
        gold = pd.read_excel(GOLD, sheet_name="金标准")
        labels = set(gold["正确类别"].astype(str))
        self.assertTrue(labels <= set(COARSE_CLASSES), labels)
        self.assertNotIn(OTHER_TOPIC, labels)
        self.assertEqual(len(labels), 6)
        self.assertGreaterEqual(len(gold), 370)

    def test_fine_label_is_preserved_for_traceability(self):
        gold = pd.read_excel(GOLD, sheet_name="金标准")
        self.assertIn("原始细类", gold.columns)
        self.assertTrue(set(gold["原始细类"].astype(str)) <= set(FINE_TOPIC_PROFILES))
        self.assertTrue((gold["正确类别"].astype(str) == gold["原始细类"].map(coarsen_topic)).all())

    def test_no_class_is_too_small_to_report(self):
        gold = pd.read_excel(GOLD, sheet_name="金标准")
        per_class = gold["正确类别"].value_counts()
        self.assertGreaterEqual(int(per_class.min()), 30, per_class.to_dict())


if __name__ == "__main__":
    unittest.main()
