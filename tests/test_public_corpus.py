"""公开件语料加载器回归测试（scripts/public_corpus.py）。

真实语料正文不入 git，所以主用例用临时目录造一份最小协议 + 两份正文，
只测「视图展开 / 哈希校验 / 侧别隔离 / 其他类处理」这四条硬约束；
另有一条在用例上机存在真实协议时才跑，防止加载器与已冻结协议脱节。
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.public_corpus import (
    DEFAULT_PROTOCOL,
    DEFAULT_TEXT_DIR,
    SNIPPET_CHARS,
    WINDOWS_PER_DOC,
    load_public_rows,
    windows,
)


def _fixture(temp: Path) -> tuple[Path, Path]:
    long_text = ("国务院关于加强基层应急能力建设的意见。" * 40).strip()
    short_text = "国务院办公厅关于调整工作专班组成人员的通知。"
    text_dir = temp / "text"
    text_dir.mkdir()
    hashes = {}
    for doc_id, text in (("1001", long_text), ("2002", short_text), ("3003", long_text)):
        (text_dir / f"{doc_id}.txt").write_text(text + "\n", encoding="utf-8")
        hashes[doc_id] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    protocol = {
        "version": "test-protocol-v1",
        "train_docs": {
            "1001": {"text_sha256": hashes["1001"], "label": "公共管理与政务服务材料",
                     "doc_type": "意见", "chars": len(long_text)},
            "2002": {"text_sha256": hashes["2002"], "label": "其他/综合材料",
                     "doc_type": "通知", "chars": len(short_text)},
        },
        "test_docs": {
            "3003": {"text_sha256": hashes["3003"], "label": "绿色低碳与能源材料",
                     "doc_type": "批复", "chars": len(long_text)},
        },
    }
    protocol_path = temp / "external_protocol.json"
    protocol_path.write_text(json.dumps(protocol, ensure_ascii=False), encoding="utf-8")
    return protocol_path, text_dir


class PublicCorpusTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.protocol, self.text_dir = _fixture(Path(self._temp.name))

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _load(self, view: str, **kwargs):
        return load_public_rows(self.protocol, self.text_dir, view=view, **kwargs)

    def test_windowed_expands_each_document_to_equal_windows(self):
        rows = self._load("windowed")
        self.assertEqual(len(rows), WINDOWS_PER_DOC, "短文档只出 1 段，长文档出 3 段")
        for row in rows:
            self.assertLessEqual(len(row["正文片段"]), SNIPPET_CHARS)
            self.assertTrue(row["文件名"].startswith("public:test-protocol-v1:train_docs:1001:"))
        self.assertEqual(rows[0]["正文片段"], ("国务院关于加强基层应急能力建设的意见。" * 40)[:SNIPPET_CHARS])

    def test_other_class_is_excluded_unless_requested(self):
        labels = {row["正确类别"] for row in self._load("full")}
        self.assertNotIn("其他/综合材料", labels)
        labels = {row["正确类别"] for row in self._load("full", include_other=True)}
        self.assertIn("其他/综合材料", labels)

    def test_test_side_never_enters_training_rows(self):
        rows = self._load("full")
        self.assertTrue(all("test_docs" not in row["文件名"] for row in rows))
        self.assertTrue(all("3003" not in row["文件名"] for row in rows))

    def test_snippet_view_truncates(self):
        rows = self._load("snippet")
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["正文片段"]), SNIPPET_CHARS)

    def test_hash_mismatch_raises(self):
        tampered = self.text_dir / "1001.txt"
        tampered.write_text("被人偷偷改过的一句话。" + "填充" * 100, encoding="utf-8")
        with self.assertRaises(ValueError):
            self._load("full")

    def test_missing_text_raises_with_rebuild_hint(self):
        (self.text_dir / "1001.txt").unlink()
        with self.assertRaises(FileNotFoundError) as ctx:
            self._load("full")
        self.assertIn("fetch_public_materials", str(ctx.exception))

    def test_unknown_view_raises(self):
        with self.assertRaises(ValueError):
            self._load("head_tail")

    def test_windows_helper_handles_short_and_long(self):
        self.assertEqual(windows("短", 3), ["短"])
        chunks = windows("甲" * 1000, 3, chars=200)
        self.assertEqual(len(chunks), 3)
        self.assertEqual([len(chunk) for chunk in chunks], [200, 200, 200])
        self.assertEqual(chunks[-1], "甲" * 200)


@unittest.skipUnless(
    DEFAULT_PROTOCOL.exists() and DEFAULT_TEXT_DIR.exists() and any(DEFAULT_TEXT_DIR.glob("*.txt")),
    "本机没有公开件正文（不入 git），跳过真实语料一致性检查",
)
class RealProtocolConsistencyTest(unittest.TestCase):
    def test_train_side_loads_and_is_labelled_with_six_classes(self):
        rows = load_public_rows(view="windowed")
        labels = {row["正确类别"] for row in rows}
        self.assertGreaterEqual(len(labels), 5)
        self.assertTrue(all(not label.startswith("其他") for label in labels))
        self.assertGreater(len({row["文件名"].split(":")[3] for row in rows}), 100)


if __name__ == "__main__":
    unittest.main()
