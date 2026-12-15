"""P4 第二步单元测试：切块 / 混合检索 / RAG 引用与拒答（不依赖真实模型）。"""

from __future__ import annotations

import unittest
from unittest import mock

from city_data_governance import llm, rag, retrieval


DOCS = [
    {
        "task_id": "t1",
        "filename": "通知.png",
        "blocks": [
            {"block_id": "l0", "text": "某省人民政府办公厅", "bbox": [0, 0, 100, 20], "reading_order": 1},
            {"block_id": "l1", "text": "关于低空经济产业发展的实施意见", "bbox": [0, 20, 100, 40], "reading_order": 2},
            {"block_id": "l2", "text": "预算安排 100 万元，用于基础设施建设。", "bbox": [0, 40, 100, 60], "reading_order": 3},
            {"block_id": "l3", "text": "各地级以上市人民政府，省政府各部门。", "bbox": [0, 60, 100, 80], "reading_order": 4},
        ],
        "tables": [],
    },
    {
        "task_id": "t2",
        "filename": "表格.png",
        "blocks": [{"block_id": "l0", "text": "项目支出明细表", "bbox": [0, 0, 100, 20], "reading_order": 1}],
        "tables": [{
            "bbox": [0, 20, 100, 80],
            "rows": 2,
            "cols": 2,
            "cells": [
                {"index": 0, "text": "项目名称", "bbox": [0, 20, 50, 40]},
                {"index": 1, "text": "金额", "bbox": [50, 20, 100, 40]},
                {"index": 2, "text": "低空基础设施", "bbox": [0, 40, 50, 60]},
                {"index": 3, "text": "80万元", "bbox": [50, 40, 100, 60]},
            ],
        }],
    },
]


class FakeCache:
    def __init__(self):
        self.store: dict[tuple[str, str], list[float]] = {}
        self.gets = 0
        self.puts = 0

    def get_many(self, model, hashes):
        self.gets += 1
        return {h: self.store[(model, h)] for h in hashes if (model, h) in self.store}

    def put_many(self, model, items):
        self.puts += 1
        for h, vec in items:
            self.store[(model, h)] = vec


def bag_embedder(texts):
    """按关键词给固定维度向量，用来验证 dense 通道与缓存（不依赖模型）。"""
    keywords = ["低空", "经济", "预算", "金额", "万元", "基础设施"]
    vectors = []
    for text in texts:
        vectors.append([1.0 if kw in text else 0.0 for kw in keywords] + [0.01])
    return vectors


class ChunkTest(unittest.TestCase):
    def test_blocks_merged_and_block_ids_kept(self):
        chunks = retrieval.build_chunks(DOCS)
        text = "".join(c.text for c in chunks if c.kind == "text")
        self.assertIn("低空经济", text)
        block_ids = {bid for c in chunks for bid in c.block_ids}
        self.assertTrue({"l0", "l1", "l2", "l3"} <= block_ids)

    def test_table_rows_chunked(self):
        chunks = retrieval.build_chunks(DOCS)
        table_chunks = [c for c in chunks if c.kind == "table_row"]
        self.assertTrue(table_chunks)
        joined = "\n".join(c.text for c in table_chunks)
        self.assertIn("低空基础设施", joined)
        self.assertIn("80万元", joined)
        self.assertTrue(table_chunks[0].block_ids[0].startswith("t0r"))


class RetrieverTest(unittest.TestCase):
    def test_sparse_only_without_embedder(self):
        chunks = retrieval.build_chunks(DOCS)
        retriever = retrieval.HybridRetriever(chunks)
        hits = retriever.search("低空经济", limit=3)
        self.assertTrue(hits)
        self.assertEqual(retriever.dense_used, False)
        self.assertIn("低空经济", hits[0]["text"])
        self.assertEqual(hits[0]["filename"], "通知.png")

    def test_hybrid_with_embedder(self):
        chunks = retrieval.build_chunks(DOCS)
        retriever = retrieval.HybridRetriever(chunks, embed=bag_embedder, embed_model="fake")
        hits = retriever.search("预算金额", limit=3)
        self.assertTrue(retriever.dense_used)
        self.assertTrue(any(h["dense_score"] is not None for h in hits))
        self.assertTrue(any("预算" in h["text"] for h in hits))

    def test_ensure_vectors_idempotent(self):
        """预建向量后 search 内部再调 _ensure_vectors 不能清空已有向量。

        回归：A/B 脚本先预建一次，随后每题 search() 再调一次；旧实现第二次会把
        _vectors 全部覆盖成 None，导致 dense/hybrid 随题目顺序在「真用向量」和
        「退化 BM25」之间交替。
        """
        chunks = retrieval.build_chunks(DOCS)
        retriever = retrieval.HybridRetriever(chunks, embed=bag_embedder, embed_model="fake")
        self.assertTrue(retriever._ensure_vectors())
        first = list(retriever._vectors)
        self.assertTrue(all(v is not None for v in first))
        self.assertTrue(retriever._ensure_vectors())
        self.assertEqual(retriever._vectors, first)

        hits = retriever.search("预算金额", limit=3)
        self.assertTrue(retriever.dense_used)
        self.assertTrue(hits)

    def test_vector_cache_reused(self):
        cache = FakeCache()
        chunks = retrieval.build_chunks(DOCS)
        r1 = retrieval.HybridRetriever(chunks, embed=bag_embedder, cache=cache, embed_model="fake")
        r1.search("低空经济", limit=3)
        first_puts = cache.puts
        self.assertGreater(cache.puts, 0)

        r2 = retrieval.HybridRetriever(chunks, embed=bag_embedder, cache=cache, embed_model="fake")
        r2.search("低空经济", limit=3)
        self.assertEqual(cache.puts, first_puts)  # 全部命中缓存，不再写入

    def test_default_mode_env_override(self):
        with mock.patch.dict("os.environ", {"CITY_RETRIEVAL_MODE": "sparse"}):
            self.assertEqual(retrieval.default_mode(), "sparse")
        with mock.patch.dict("os.environ", {"CITY_RETRIEVAL_MODE": "DENSE"}):
            self.assertEqual(retrieval.default_mode(), "dense")
        with mock.patch.dict("os.environ", {"CITY_RETRIEVAL_MODE": "bogus"}):
            self.assertEqual(retrieval.default_mode(), "hybrid")
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual(retrieval.default_mode(), "hybrid")

    def test_embed_failure_falls_back_to_sparse(self):
        def broken(texts):
            raise llm.LLMUnavailable("模型没开")


        chunks = retrieval.build_chunks(DOCS)
        retriever = retrieval.HybridRetriever(chunks, embed=broken, embed_model="fake")
        hits = retriever.search("低空经济", limit=3)
        self.assertTrue(hits)
        self.assertFalse(retriever.dense_used)
        self.assertIn("模型没开", retriever.dense_error)


class RagTest(unittest.TestCase):
    def test_ask_maps_citations(self):
        def fake_chat(messages):
            self.assertIn("[1]", messages[-1]["content"])
            self.assertIn("【证据】", messages[-1]["content"])
            return "低空经济项目预算为100万元[1]，基础设施明细见[2]。另见[9]。"

        result = rag.ask("低空经济预算多少？", DOCS, chat_fn=fake_chat, top_k=4)
        self.assertTrue(result["grounded"])
        self.assertTrue(result["citations"])
        self.assertTrue(all(1 <= c["index"] <= 4 for c in result["citations"]))
        self.assertIn("100", result["answer"])
        self.assertEqual(result["retrieval_mode"], "sparse")
        # 越界引用 [9] 被丢弃
        self.assertNotIn(9, [c["index"] for c in result["citations"]])

    def test_no_hit_refuses_without_calling_model(self):
        with mock.patch.object(rag.llm, "chat") as chat_mock:
            result = rag.ask("完全不相关的问题xyz", DOCS)
        chat_mock.assert_not_called()
        self.assertFalse(result["grounded"])
        self.assertIn("没有检索到", result["answer"])

    def test_llm_unavailable_degrades(self):
        def broken(messages):
            raise llm.LLMUnavailable("请先运行 ollama serve")

        result = rag.ask("低空经济", DOCS, chat_fn=broken)
        self.assertTrue(result["degraded"])
        self.assertFalse(result["grounded"])
        self.assertIn("ollama serve", result["error"])
        self.assertTrue(result["evidence"])

    def test_answer_without_citation_marked_ungrounded(self):
        result = rag.ask("低空经济", DOCS, chat_fn=lambda messages: "这是一个没有引用的回答。")
        self.assertFalse(result["grounded"])
        self.assertIn("未标注可核验的引用", result["answer"])

    def test_stream_events(self):
        def fake_stream(messages):
            yield "低空经济"
            yield "预算100万元[1]"

        events = list(rag.ask_stream("低空经济预算", DOCS, chat_stream_fn=fake_stream, top_k=3))
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "retrieval")
        self.assertIn("delta", types)
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(done["grounded"])
        self.assertEqual(done["answer"], "低空经济预算100万元[1]")

    def test_stream_llm_error_reports_degraded(self):
        def broken(messages):
            raise llm.LLMUnavailable("未启动")
            yield  # pragma: no cover

        events = list(rag.ask_stream("低空经济", DOCS, chat_stream_fn=broken))
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(done["degraded"])


class FocusBlockTest(unittest.TestCase):
    """字段类问题的引用定位：没有词面重合也要落到正确行。"""

    DOC = {
        "task_id": "t1",
        "filename": "通知.png",
        "blocks": [
            {"block_id": "l0", "text": "某省人民政府公报2024年第10期", "reading_order": 1},
            {"block_id": "l1", "text": "某省人民政府办公厅关于印发低空经济行动方案的通知", "reading_order": 2},
            {"block_id": "l2", "text": "某府办〔2024〕6号", "reading_order": 3},
            {"block_id": "l3", "text": "各地级以上市人民政府，省政府各部门、各直属机构：", "reading_order": 4},
            {"block_id": "l4", "text": "某省人民政府办公厅", "reading_order": 5},
            {"block_id": "l5", "text": "2024年5月21日", "reading_order": 6},
            {"block_id": "l6", "text": "本材料自印发之日起施行。", "reading_order": 7},
        ],
        "tables": [],
    }

    def _focus(self, question: str) -> str:
        hits = retrieval.retrieve([self.DOC], question, limit=1)["hits"]
        self.assertTrue(hits)
        return hits[0]["block_id"]

    def test_doc_number_focus(self):
        self.assertEqual(self._focus("这份材料的文号是什么？"), "l2")

    def test_date_focus(self):
        self.assertEqual(self._focus("这份材料的成文日期是哪一天？"), "l5")

    def test_department_focus(self):
        self.assertIn(self._focus("这份材料的发文单位是什么？"), {"l1", "l4"})


class TokenizeTest(unittest.TestCase):
    def test_chinese_bigrams_present(self):
        tokens = retrieval.tokenize("低空经济")
        self.assertIn("低空", tokens)
        self.assertIn("经济", tokens)


if __name__ == "__main__":
    unittest.main()
