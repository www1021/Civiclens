#!/usr/bin/env python3
"""AI 助手 RAG 评测（P4 可信度基线）。

用法：

    .venv/bin/python scripts/build_assistant_eval.py
    .venv/bin/python scripts/evaluate_assistant.py                 # 全量（需 ollama serve）
    .venv/bin/python scripts/evaluate_assistant.py --no-llm        # 仅检索召回
    .venv/bin/python scripts/evaluate_assistant.py --prompt v2     # 指定提示词版本
    .venv/bin/python scripts/evaluate_assistant.py --no-route      # 全部走 RAG（隔离 prompt 影响）
    .venv/bin/python scripts/evaluate_assistant.py --self-test     # 无模型自验

提示词 A/B：分别用 ``--prompt v1`` / ``--prompt v2`` 跑两次（不同 ``--out-dir``），
再用 ``scripts/compare_prompt_versions.py`` 生成前后对比。默认 ``--temperature 0``
保证两版可比。

指标：

- 答案正确率：字段/金额/表格/多事实题，标准答案是否出现在回答中；
- 引用命中率：回答引用的 block 是否覆盖金标准证据（block_ids 交集或 bbox 重叠）；
- 引用聚焦命中率：引用定位到的单个 block 是否就是金标准 block（衡量 `_focus_block` 精度）；
- 拒答正确率：材料确实没有的信息，回答是否明确说明无依据；
- 误拒率：材料有答案却回答「没有」；
- grounded 比例、P50/P95 时延。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from city_data_governance import assistant_router, llm, rag, retrieval  # noqa: E402

DEFAULT_DIR = PROJECT_ROOT / "data" / "assistant_eval"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "artifacts" / "assistant_eval"

REFUSAL_MARKERS = [
    "没有检索到", "未检索到", "没有提到", "未提及", "未提到", "没有相关",
    "未找到", "无法回答", "没有足够依据", "现有材料中", "材料中没有",
    "不包含", "未包含", "没有关于", "无相关", "未说明", "没有说明",
]


# --------------------------------------------------------------------------- #
# 判分纯函数
# --------------------------------------------------------------------------- #
def normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[，。、；：！？,.;:!?（）()\[\]【】《》〈〉“”\"'‘’·—\-–_/\\]+", "", s)
    return s.lower()


def digits(text: str) -> str:
    return "".join(re.findall(r"\d", str(text or "")))


def answer_matches(answer: str, expected: list[str], answer_type: str) -> bool:
    """所有期望值都要出现；金额按数字比较，其余按归一化包含。"""
    if not expected:
        return False
    for exp in expected:
        is_amount = answer_type == "amount" or bool(re.search(r"(?:人民币|万元|元)", str(exp)))
        if is_amount and digits(exp):
            if digits(exp) not in digits(answer):
                return False
        else:
            if normalize(exp) not in normalize(answer):
                return False
    return True


def is_refusal(answer: str) -> bool:
    text = normalize(answer)
    return any(normalize(marker) in text for marker in REFUSAL_MARKERS)


def _bbox_ratio(inner: list, outer: list) -> float:
    if not inner or not outer or len(inner) != 4 or len(outer) != 4:
        return 0.0
    x1, y1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    x2, y2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    area_inner = max(1.0, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    area_outer = max(1.0, (outer[2] - outer[0]) * (outer[3] - outer[1]))
    return inter / min(area_inner, area_outer)


def cited_pairs(citations: list[dict]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for cite in citations or []:
        filename = str(cite.get("filename") or "")
        if cite.get("block_id"):
            pairs.add((filename, str(cite["block_id"])))
        for block_id in cite.get("block_ids") or []:
            pairs.add((filename, str(block_id)))
    return pairs


def citation_hit(citations: list[dict], gold_ids: list[str], gold_bbox: list | None,
                 gold_filename: str = "") -> bool:
    gold = {(gold_filename, str(x)) for x in gold_ids} if gold_filename else None
    pairs = cited_pairs(citations)
    if gold and pairs & gold:
        return True
    if not gold and gold_ids:
        cited_ids_only = {block_id for _, block_id in pairs}
        if cited_ids_only & set(map(str, gold_ids)):
            return True
    if gold_bbox:
        for cite in citations or []:
            if gold_filename and str(cite.get("filename") or "") != gold_filename:
                continue
            if cite.get("bbox") and _bbox_ratio(gold_bbox, cite["bbox"]) >= 0.2:
                return True
    return False


def focus_hit(citations: list[dict], gold_ids: list[str], gold_filename: str = "") -> bool:
    gold = set(map(str, gold_ids or []))
    for cite in citations or []:
        if gold_filename and str(cite.get("filename") or "") != gold_filename:
            continue
        if str(cite.get("block_id") or "") in gold:
            return True
    return False


# --------------------------------------------------------------------------- #
# 向量缓存（JSON，评测专用；避免每次重复编码与污染业务库）
# --------------------------------------------------------------------------- #
class JsonVectorCache:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, dict[str, list[float]]] = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                self.data = {}
        self.dirty = False

    def get_many(self, model: str, hashes) -> dict[str, list[float]]:
        bucket = self.data.get(model, {})
        return {h: bucket[h] for h in hashes if h in bucket}

    def put_many(self, model: str, items) -> None:
        bucket = self.data.setdefault(model, {})
        for text_hash, vector in items:
            bucket[text_hash] = vector
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# 自验
# --------------------------------------------------------------------------- #
def run_self_test() -> int:
    assert normalize("人民币 52,000 元。") == "人民币52000元"
    assert answer_matches("申请金额为人民币52,000元。", ["人民币52,000元"], "amount")
    assert answer_matches("金额是 52,000 元", ["人民币52,000元"], "amount")
    assert not answer_matches("金额是 53,000 元", ["人民币52,000元"], "amount")
    assert answer_matches("项目为云桥社区便民服务提升项目，金额52,000元",
                          ["云桥社区便民服务提升项目", "人民币52,000元"], "multi")
    assert is_refusal("现有材料中没有关于消防验收的内容。")
    assert is_refusal("材料未提及联系人电话。")
    assert not is_refusal("发文单位是某省人民政府办公厅。")

    cites = [{"filename": "a.png", "block_id": "l8", "block_ids": ["l7", "l8"], "bbox": [10, 10, 20, 20]}]
    assert citation_hit(cites, ["l8"], None)
    assert citation_hit(cites, ["l7"], None)
    assert citation_hit(cites, [], [12, 12, 18, 18])
    assert not citation_hit(cites, ["l9"], [80, 80, 90, 90])
    assert citation_hit(cites, ["l8"], None, "a.png")
    assert not citation_hit(cites, ["l8"], None, "b.png")
    assert focus_hit(cites, ["l8"])
    assert not focus_hit(cites, ["l7"])
    print("SELF-TEST PASS")
    return 0


# --------------------------------------------------------------------------- #
# 评测主流程
# --------------------------------------------------------------------------- #
def _load_qa(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
    return ordered[idx]


def evaluate(items: list[dict], docs: dict[str, dict], *, top_k: int, no_llm: bool,
             cache_path: Path, scope: str = "corpus", prompt_version: str = "",
             use_route: bool = True,
             temperature: float = 0.0) -> tuple[dict, list[dict]]:
    cache = JsonVectorCache(cache_path)
    cfg = llm.config()
    embed = llm.embed  # 检索仍用向量；no_llm 只跳过对话模型
    all_docs = list(docs.values())
    records = []

    for i, item in enumerate(items, start=1):
        doc = docs.get(item["doc_id"])
        documents = all_docs if scope == "corpus" else ([doc] if doc else [])
        if not documents:
            records.append({**item, "error": "missing_doc"})
            continue
        t0 = time.perf_counter()
        if no_llm:
            result = retrieval.retrieve(
                documents, item["question"], limit=top_k, embed=embed,
                cache=cache, embed_model=cfg["embed_model"],
            )
            hits = result["hits"]
            gold_filename = str(item.get("gold_filename") or "")
            gold = {(gold_filename, str(x)) for x in item.get("gold_block_ids") or []}
            retrieved = set()
            for hit in hits:
                filename = str(hit.get("filename") or "")
                if hit.get("block_id"):
                    retrieved.add((filename, str(hit["block_id"])))
                for block_id in hit.get("block_ids") or []:
                    retrieved.add((filename, str(block_id)))
            # 聚焦命中：top-1 引用（`_focus_block` 定位出的那个 block）是否就是金标。
            # 这一项**不依赖对话模型**——`_focus_block` + `_focus_window` 是纯检索逻辑，
            # 而它恰恰是对块序最敏感的部分（字段名与字段值常被 OCR 切成相邻两块）。
            # 早期只在 RAG 分支统计，导致 `--no-llm` 模式看不到聚焦漂移，补上。
            top_hit = hits[0] if hits else {}
            focus_ok = None
            if gold:
                focus_ok = any(
                    str(top_hit.get("filename") or "") == fn
                    and str(top_hit.get("block_id") or "") == bid
                    for fn, bid in gold
                )
            records.append({
                **item,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                "retrieval_mode": result["mode"],
                "hit_pairs": sorted(f"{f}::{b}" for f, b in retrieved),
                "retrieval_recall": bool(gold & retrieved) if gold else None,
                "focus_hit": focus_ok,
            })
            if i % 5 == 0 or i == len(items):
                print(f"  [{i}/{len(items)}] {item['id']}", flush=True)
            continue

        # 默认与线上 API 一致：字段类问题先走结构化路由（不调 LLM）。
        # --no-route 关闭路由，让全部题目走 RAG，用于隔离 prompt 版本的影响。
        route = assistant_router.detect_route(item["question"], len(documents)) if use_route else ""
        result = None
        if route.startswith("field:"):
            result = assistant_router.answer_field(
                item["question"], route.split(":", 1)[1], documents, {}
            )
        if result is None:
            result = rag.ask(
                item["question"], documents, embed=embed, cache=cache,
                embed_model=cfg["embed_model"], top_k=top_k,
                prompt_version=prompt_version or None, temperature=temperature,
            )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        answer = result.get("answer", "")
        refused = is_refusal(answer)
        should_refuse = bool(item.get("should_refuse"))
        gold_ids = item.get("gold_block_ids") or []
        gold_filename = str(item.get("gold_filename") or "")
        citations = result.get("citations") or []

        correct = refused if should_refuse else (
            (not refused) and answer_matches(answer, item.get("expected") or [], item["answer_type"])
        )
        records.append({
            **item,
            "route": route,
            "prompt_version": result.get("prompt_version", ""),
            "answer": answer,
            "citations": citations,
            "grounded": bool(result.get("grounded")),
            "degraded": bool(result.get("degraded")),
            "error": result.get("error", ""),
            "retrieval_mode": result.get("retrieval_mode", ""),
            "refused": refused,
            "correct": bool(correct),
            "citation_hit": (
                None if should_refuse or not gold_ids
                else citation_hit(citations, gold_ids, item.get("gold_bbox"), gold_filename)
            ),
            "focus_hit": (
                None if should_refuse or not gold_ids
                else focus_hit(citations, gold_ids, gold_filename)
            ),
            "elapsed_ms": elapsed_ms,
        })
        if i % 5 == 0 or i == len(items):
            print(f"  [{i}/{len(items)}] {item['id']} {'OK' if correct else 'FAIL'} {elapsed_ms}ms", flush=True)

    cache.save()
    return _aggregate(records), records


def _aggregate(records: list[dict]) -> dict:
    total = len(records)
    has_answers = any("correct" in r for r in records)
    answered = [r for r in records if not r.get("should_refuse") and not r.get("error")]
    refused_items = [r for r in records if r.get("should_refuse") and not r.get("error")]
    cited = [r for r in answered if r.get("citation_hit") is not None]
    latencies = [r["elapsed_ms"] for r in records if "elapsed_ms" in r]
    recalls = [r["retrieval_recall"] for r in records if r.get("retrieval_recall") is not None]
    # 纯检索模式（--no-llm）也会产出 focus_hit，用它算聚焦率
    focuses = [r["focus_hit"] for r in records if r.get("focus_hit") is not None]

    by_type: dict[str, dict] = {}
    for r in records:
        if r.get("error"):
            continue
        row = by_type.setdefault(r["answer_type"], {"n": 0, "correct": 0, "citation": 0, "cited": 0})
        row["n"] += 1
        row["correct"] += 1 if r.get("correct") else 0
        if r.get("citation_hit") is not None:
            row["cited"] += 1
            row["citation"] += 1 if r["citation_hit"] else 0

    return {
        "total": total,
        "answer_total": len(answered) if has_answers else 0,
        "answer_correct": sum(1 for r in answered if r.get("correct")),
        "answer_accuracy": (
            round(sum(1 for r in answered if r.get("correct")) / len(answered), 4)
            if answered and has_answers else None
        ),
        "citation_total": len(cited) if has_answers else 0,
        "citation_hit": sum(1 for r in cited if r.get("citation_hit")),
        "citation_hit_rate": (
            round(sum(1 for r in cited if r.get("citation_hit")) / len(cited), 4)
            if cited and has_answers else None
        ),
        "focus_hit_rate": (
            round(sum(1 for x in focuses if x) / len(focuses), 4) if focuses else None
        ),
        "focus_hit_total": len(focuses),
        "refusal_total": len(refused_items) if has_answers else 0,
        "refusal_correct": sum(1 for r in refused_items if r.get("correct")),
        "refusal_accuracy": (
            round(sum(1 for r in refused_items if r.get("correct")) / len(refused_items), 4)
            if refused_items and has_answers else None
        ),
        "false_refusal": sum(1 for r in answered if r.get("refused")),
        "false_refusal_rate": (
            round(sum(1 for r in answered if r.get("refused")) / len(answered), 4)
            if answered and has_answers else None
        ),
        "grounded_rate": (
            round(sum(1 for r in records if r.get("grounded")) / len(records), 4)
            if records and has_answers else None
        ),
        "structured_count": sum(1 for r in records if r.get("retrieval_mode") == "structured"),
        "degraded_count": sum(1 for r in records if r.get("degraded")),
        "retrieval_recall_rate": (
            round(sum(1 for x in recalls if x) / len(recalls), 4) if recalls else None
        ),
        "latency_p50_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "latency_p95_ms": round(_percentile(latencies, 95), 1) if latencies else 0.0,
        "by_type": {k: {**v,
                        "accuracy": round(v["correct"] / v["n"], 4) if v["n"] and has_answers else None,
                        "citation_hit_rate": round(v["citation"] / v["cited"], 4) if v["cited"] and has_answers else None}
                    for k, v in by_type.items()},
    }


def _fmt_focus(value) -> str:
    """聚焦率格式化：附上分子/分母，便于判断样本量是否够（32 题里可能只有十几题有金标）。"""
    if value is None:
        return "—"
    return f"{value}"


def _render_markdown(metrics: dict, records: list[dict], meta: dict) -> str:
    lines = [
        "# AI 助手 RAG 基线报告",
        "",
        f"- 时间：{meta['timestamp']}",
        f"- 对话模型：`{meta['chat_model']}`；向量模型：`{meta['embed_model']}`",
        f"- 题目数：{metrics['total']}（字段/金额/表格/多事实/拒答）",
        f"- 检索范围：{'全库（跨文档）' if meta.get('scope') == 'corpus' else '仅来源页（题目为「这份材料…」）'}",
        f"- 模式：{'仅检索（--no-llm）' if meta['no_llm'] else '端到端问答'}",
        f"- 提示词：`{meta.get('prompt_version') or '—'}`"
        f"（{meta.get('prompt_chars', 0)} 字，sha256:{meta.get('prompt_sha256', '')}）",
        f"- 路由：{'结构化路由优先（与线上一致）' if meta.get('use_route', True) else '关闭结构化路由（全部走 RAG）'}",
        f"- 采样温度：{meta.get('temperature', '—')}",
        "",
        "## 总体指标",
        "",
        "| 指标 | 值 |",
        "| --- | --- |",
    ]
    if meta["no_llm"]:
        lines.append(
            f"| 证据召回率（top-{meta['top_k']}） | {metrics.get('retrieval_recall_rate')} |"
        )
        lines.append(
            f"| 引用聚焦命中率（top-1，不调模型） | {_fmt_focus(metrics.get('focus_hit_rate'))} |"
        )
    else:
        lines += [
            f"| 答案正确率 | {metrics['answer_accuracy']}（{metrics['answer_correct']}/{metrics['answer_total']}） |",
            f"| 引用命中率 | {metrics['citation_hit_rate']}（{metrics['citation_hit']}/{metrics['citation_total']}） |",
            f"| 引用聚焦命中率 | {metrics['focus_hit_rate']} |",
            f"| 拒答正确率 | {metrics['refusal_accuracy']}（{metrics['refusal_correct']}/{metrics['refusal_total']}） |",
            f"| 误拒率 | {metrics['false_refusal_rate']}（{metrics['false_refusal']}/{metrics['answer_total']}） |",
            f"| grounded 比例 | {metrics['grounded_rate']} |",
            f"| 结构化路由命中 | {metrics.get('structured_count', 0)}/{metrics['total']} |",
            f"| 降级次数 | {metrics['degraded_count']} |",
        ]
    lines += [
        f"| 时延 P50 / P95 | {metrics['latency_p50_ms']}ms / {metrics['latency_p95_ms']}ms |",
        "",
        "## 分类型",
        "",
        "| 类型 | 题数 | 正确率 | 引用命中率 |",
        "| --- | --- | --- | --- |",
    ]
    for name, row in sorted(metrics["by_type"].items()):
        lines.append(f"| {name} | {row['n']} | {row['accuracy']} | {row['citation_hit_rate']} |")

    failures = [r for r in records if r.get("correct") is False]
    if failures:
        lines += ["", "## 失败样例（最多 10 条）", ""]
        for r in failures[:10]:
            lines.append(f"### {r['id']} · {r['question']}")
            lines.append(f"- 期望：{r.get('expected')}")
            lines.append(f"- 回答：{(r.get('answer') or '')[:300]}")
            lines.append(f"- 引用：{[c.get('block_id') for c in r.get('citations') or []]}")
            lines.append(f"- 金标 block：{r.get('gold_block_ids')}")
            lines.append(f"- 拒答：{r.get('refused')} · grounded：{r.get('grounded')}")
            lines.append("")
    else:
        lines += ["", "无失败样例。", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qa", default=str(DEFAULT_DIR / "qa.jsonl"))
    parser.add_argument("--corpus", default=str(DEFAULT_DIR / "corpus.json"))
    parser.add_argument("--out-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--top-k", type=int, default=6)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--scope", choices=["page", "corpus"], default="page",
                        help="page=只在来源页内检索（默认，题目为「这份材料…」）；"
                             "corpus=全库检索（适合「哪些材料…」类跨文档题）")
    parser.add_argument("--no-llm", action="store_true", help="只评检索召回，不调用对话模型")
    parser.add_argument("--prompt", choices=sorted(rag.PROMPT_VERSIONS), default=None,
                        help="RAG 提示词版本；默认取 CITY_RAG_PROMPT 或内置默认版本")
    parser.add_argument("--no-route", action="store_true",
                        help="关闭结构化路由，全部题目走 RAG（隔离 prompt 影响时用）")
    parser.add_argument("--temperature", type=float, default=0.0,
                        help="对话采样温度（默认 0，保证 A/B 可比）")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    qa_path, corpus_path = Path(args.qa), Path(args.corpus)
    if not qa_path.exists() or not corpus_path.exists():
        print("评测集不存在，请先运行：.venv/bin/python scripts/build_assistant_eval.py", file=sys.stderr)
        return 2

    items = _load_qa(qa_path)
    if args.limit:
        items = items[: args.limit]
    docs = {d["doc_id"]: d for d in json.loads(corpus_path.read_text(encoding="utf-8"))["docs"]}

    cfg = llm.config()
    version = rag.resolve_prompt_version(args.prompt)
    prompt_text = rag.system_prompt(version)
    print(f"评测 {len(items)} 题 · chat={cfg['chat_model']} embed={cfg['embed_model']} "
          f"prompt={version} route={'off' if args.no_route else 'on'} "
          f"t={args.temperature} mode={'retrieval-only' if args.no_llm else 'rag'}")
    metrics, records = evaluate(items, docs, top_k=args.top_k, no_llm=args.no_llm,
                                cache_path=DEFAULT_DIR / "embed_cache.json", scope=args.scope,
                                prompt_version=version, use_route=not args.no_route,
                                temperature=args.temperature)

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta = {
        "timestamp": timestamp,
        "chat_model": cfg["chat_model"],
        "embed_model": cfg["embed_model"],
        "top_k": args.top_k,
        "scope": args.scope,
        "no_llm": args.no_llm,
        "qa_count": len(items),
        "prompt_version": version,
        "prompt_chars": len(prompt_text),
        "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:12],
        "use_route": not args.no_route,
        "temperature": args.temperature,
    }
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    payload = {"meta": meta, "metrics": metrics, "records": records}
    report_json = out / f"report_{stamp}.json"
    report_md = out / f"report_{stamp}.md"
    report_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = _render_markdown(metrics, records, meta)
    report_md.write_text(markdown, encoding="utf-8")
    (out / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "latest.md").write_text(markdown, encoding="utf-8")

    print("\n" + markdown)
    print(f"\n报告：{report_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
