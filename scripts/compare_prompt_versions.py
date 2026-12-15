#!/usr/bin/env python3
"""Prompt v1 → v2 版本对比：同一套 32 题，只变提示词。

回答一个具体问题：**改提示词到底有没有用？** 两次评测的题目、语料、检索参数、
结构化路由、采样温度完全相同，唯一变量是 ``rag.PROMPT_VERSIONS`` 里的 system prompt。

用法::

    # 1) 各自评测（不同 --out-dir，避免 latest.json 互相覆盖）
    .venv/bin/python scripts/evaluate_assistant.py --prompt v1 \
        --out-dir artifacts/assistant_eval/prompt_v1
    .venv/bin/python scripts/evaluate_assistant.py --prompt v2 \
        --out-dir artifacts/assistant_eval/prompt_v2

    # 2) 对比（线上口径：字段题走结构化路由）
    .venv/bin/python scripts/compare_prompt_versions.py \
        --baseline artifacts/assistant_eval/prompt_v1/latest.json \
        --candidate artifacts/assistant_eval/prompt_v2/latest.json \
        --report-out artifacts/assistant_eval/prompt_compare_latest.md

    # 3) 可选：关闭结构化路由再跑一遍，让 32 题全部经过 prompt，差异更充分
    .venv/bin/python scripts/evaluate_assistant.py --prompt v1 --no-route \
        --out-dir artifacts/assistant_eval/prompt_v1_rag
    .venv/bin/python scripts/evaluate_assistant.py --prompt v2 --no-route \
        --out-dir artifacts/assistant_eval/prompt_v2_rag
    .venv/bin/python scripts/compare_prompt_versions.py \
        --baseline artifacts/assistant_eval/prompt_v1_rag/latest.json \
        --candidate artifacts/assistant_eval/prompt_v2_rag/latest.json \
        --report-out artifacts/assistant_eval/prompt_compare_rag_latest.md

    # 自检
    .venv/bin/python scripts/compare_prompt_versions.py --self-test
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
for path in (PROJECT_ROOT, PROJECT_ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import compare_assistant_baselines as compare_mod  # noqa: E402
import evaluate_assistant as eval_mod  # noqa: E402
from city_data_governance import rag  # noqa: E402


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _mark(value) -> str:
    return "—" if value is None else ("✓" if value else "✗")


def _delta(before, after, direction: str) -> str:
    if before is None or after is None:
        return "—"
    diff = after - before
    if abs(diff) < 1e-9:
        return "持平"
    improved = (diff > 0) if direction == "up" else (diff < 0)
    return f"{'+' if diff > 0 else ''}{diff:.4g} {'↑好' if improved else '↓差'}"


def _cite_pairs(record: dict) -> tuple:
    pairs = []
    for cite in record.get("citations") or []:
        pairs.append((str(cite.get("filename") or ""), str(cite.get("block_id") or "")))
    return tuple(sorted(pairs))


def _snippet(text, limit: int = 120) -> str:
    return " ".join(str(text or "").split())[:limit]


def _rag_subset(records: list[dict]) -> list[dict]:
    return [r for r in records if not r.get("route") and not r.get("error")]


def compare(baseline: dict, candidate: dict) -> dict:
    """对比两版提示词的评测结果：总体指标、分类型、RAG 子集、逐题变化。"""
    b_metrics = baseline.get("metrics") or {}
    c_metrics = candidate.get("metrics") or {}
    rows = compare_mod.compare(baseline, candidate)["rows"]

    by_type = []
    for name in sorted(set(b_metrics.get("by_type") or {}) | set(c_metrics.get("by_type") or {})):
        b = (b_metrics.get("by_type") or {}).get(name) or {}
        c = (c_metrics.get("by_type") or {}).get(name) or {}
        by_type.append({
            "type": name,
            "n": c.get("n", b.get("n", 0)),
            "baseline": b.get("accuracy"),
            "candidate": c.get("accuracy"),
            "delta": _delta(b.get("accuracy"), c.get("accuracy"), "up"),
        })

    b_rec = {r["id"]: r for r in baseline.get("records") or []}
    c_rec = {r["id"]: r for r in candidate.get("records") or []}
    shared = sorted(set(b_rec) & set(c_rec))
    changed = []
    fixed = 0
    regressed = 0
    for qid in shared:
        b, c = b_rec[qid], c_rec[qid]
        if b.get("correct") is False and c.get("correct") is True:
            fixed += 1
        elif b.get("correct") is True and c.get("correct") is False:
            regressed += 1
        same_answer = str(b.get("answer") or "") == str(c.get("answer") or "")
        if same_answer and b.get("correct") == c.get("correct") and _cite_pairs(b) == _cite_pairs(c):
            continue
        changed.append({
            "id": qid,
            "question": c.get("question", ""),
            "answer_type": c.get("answer_type", ""),
            "route": c.get("route", ""),
            "baseline_correct": b.get("correct"),
            "candidate_correct": c.get("correct"),
            "baseline_answer": b.get("answer", ""),
            "candidate_answer": c.get("answer", ""),
            "expected": c.get("expected") or [],
            "baseline_citations": [p[1] for p in _cite_pairs(b)],
            "candidate_citations": [p[1] for p in _cite_pairs(c)],
        })

    failures = [
        {
            "id": r.get("id", ""),
            "question": r.get("question", ""),
            "answer_type": r.get("answer_type", ""),
            "expected": r.get("expected") or [],
            "answer": r.get("answer", ""),
        }
        for r in candidate.get("records") or []
        if r.get("correct") is False
    ]

    b_rag = _snippet_metrics(baseline, _rag_subset(baseline.get("records") or []))
    c_rag = _snippet_metrics(candidate, _rag_subset(candidate.get("records") or []))
    return {
        "rows": rows,
        "by_type": by_type,
        "changed": changed,
        "failures": failures,
        "fixed": fixed,
        "regressed": regressed,
        "shared_items": len(shared),
        "rag_subset": {"baseline": b_rag, "candidate": c_rag,
                       "baseline_n": len(_rag_subset(baseline.get("records") or [])),
                       "candidate_n": len(_rag_subset(candidate.get("records") or []))},
    }


def _snippet_metrics(payload: dict, records: list[dict]) -> dict:
    metrics = eval_mod._aggregate(records) if records else {}
    metrics["no_llm"] = (payload.get("meta") or {}).get("no_llm", False)
    return metrics


def _conclusion(result: dict) -> str:
    rows = {row["key"]: row for row in result["rows"]}
    acc = rows.get("answer_accuracy") or {}
    if acc.get("baseline") is None or acc.get("candidate") is None:
        head = "当前报告不是端到端模式（或没有可判分题目），无法比较答案正确率。"
    elif abs(acc["candidate"] - acc["baseline"]) < 1e-9:
        head = f"答案正确率持平（{_fmt(acc['baseline'])}）。"
    else:
        head = (f"答案正确率 {_fmt(acc['baseline'])} → {_fmt(acc['candidate'])}"
                f"（{acc['delta']}）。")
    parts = [head]
    if result["fixed"] or result["regressed"]:
        parts.append(f"逐题看：修复 {result['fixed']} 题，退步 {result['regressed']} 题。")
    elif result["changed"]:
        parts.append(f"{len(result['changed'])} 题回答发生变化，但判分结果未变。")
    else:
        parts.append("两版在当前口径下没有任何逐题差异。")
    return "".join(parts)


def _decision(result: dict) -> str:
    rows = {row["key"]: row for row in result["rows"]}
    acc = rows.get("answer_accuracy") or {}
    before, after = acc.get("baseline"), acc.get("candidate")
    if before is None or after is None:
        return "当前口径无法给出采纳建议；先用端到端模式评测。"
    if after > before + 1e-9:
        return "v2 正确率更高：建议用 `CITY_RAG_PROMPT=v2` 灰度，并在独立 holdout 上复核后再转默认。"
    if after < before - 1e-9:
        return "v2 正确率更低：不采纳，默认保持 v1。"
    return "v2 没有可测提升：默认保持 v1，v2 仅作可选实验版本。"


def _render(result: dict, meta: dict) -> str:
    b_meta = meta["baseline_meta"]
    c_meta = meta["candidate_meta"]
    use_route = b_meta.get("use_route", True) and c_meta.get("use_route", True)
    lines = [
        "# Prompt v1 → v2 对比（同一套 32 题）",
        "",
        f"- 生成时间：{meta['generated_at']}",
        f"- 基线报告：`{meta['baseline_path']}`",
        f"- 候选报告：`{meta['candidate_path']}`",
        f"- 题目集：{b_meta.get('qa_count', '?')} 题（字段/金额/表格/多事实/拒答）",
        f"- 模型：`{b_meta.get('chat_model', '?')}`；向量：`{b_meta.get('embed_model', '?')}`；"
        f"top_k={b_meta.get('top_k', '?')}；温度={b_meta.get('temperature', '—')}",
        f"- 路由：{'结构化路由优先（线上口径）' if use_route else '关闭结构化路由（全部走 RAG）'}",
        f"- 提示词：v1 `{b_meta.get('prompt_version', '?')}` "
        f"sha256:{b_meta.get('prompt_sha256', '')}（{b_meta.get('prompt_chars', 0)} 字）→ "
        f"v2 `{c_meta.get('prompt_version', '?')}` "
        f"sha256:{c_meta.get('prompt_sha256', '')}（{c_meta.get('prompt_chars', 0)} 字）",
        f"- 共同题目：**{result['shared_items']}** 题；回答/引用有变化：**{len(result['changed'])}** 题",
        "",
        "题目、语料、检索参数、结构化路由与采样温度完全相同，唯一变量是 RAG system prompt。",
        "",
        "## 一句话结论",
        "",
        _conclusion(result),
        "",
        "## 决策",
        "",
        _decision(result),
        "",
        "## 指标对比",
        "",
        "| 指标 | v1 | v2 | 变化 |",
        "| --- | --- | --- | --- |",
    ]
    for row in result["rows"]:
        lines.append(f"| {row['label']} | {_fmt(row['baseline'])} | "
                     f"{_fmt(row['candidate'])} | {row['delta']} |")

    lines += [
        "",
        "## 分类型正确率",
        "",
        "| 类型 | 题数 | v1 | v2 | 变化 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in result["by_type"]:
        lines.append(f"| {row['type']} | {row['n']} | {_fmt(row['baseline'])} | "
                     f"{_fmt(row['candidate'])} | {row['delta']} |")

    rag_sub = result["rag_subset"]
    b_rag, c_rag = rag_sub["baseline"], rag_sub["candidate"]
    lines += [
        "",
        "## Prompt 敏感子集（只算走 RAG 的题）",
        "",
    ]
    if use_route:
        lines.append(
            f"结构化路由会直接回答字段/金额题（不调 LLM），这些题的分数与 prompt 无关。"
            f"本口径下走 RAG 的题：v1 {rag_sub['baseline_n']} 题、v2 {rag_sub['candidate_n']} 题。"
        )
    else:
        lines.append("本次关闭结构化路由，全部题目都经过 prompt，上表即为 prompt 的完整影响。")
    lines += [
        "",
        "| 指标 | v1 | v2 | 变化 |",
        "| --- | --- | --- | --- |",
        f"| 答案正确率 | {_fmt(b_rag.get('answer_accuracy'))} "
        f"({b_rag.get('answer_correct', 0)}/{b_rag.get('answer_total', 0)}) | "
        f"{_fmt(c_rag.get('answer_accuracy'))} "
        f"({c_rag.get('answer_correct', 0)}/{c_rag.get('answer_total', 0)}) | "
        f"{_delta(b_rag.get('answer_accuracy'), c_rag.get('answer_accuracy'), 'up')} |",
        f"| 引用命中率 | {_fmt(b_rag.get('citation_hit_rate'))} | "
        f"{_fmt(c_rag.get('citation_hit_rate'))} | "
        f"{_delta(b_rag.get('citation_hit_rate'), c_rag.get('citation_hit_rate'), 'up')} |",
        f"| 拒答正确率 | {_fmt(b_rag.get('refusal_accuracy'))} | "
        f"{_fmt(c_rag.get('refusal_accuracy'))} | "
        f"{_delta(b_rag.get('refusal_accuracy'), c_rag.get('refusal_accuracy'), 'up')} |",
        f"| 误拒率 | {_fmt(b_rag.get('false_refusal_rate'))} | "
        f"{_fmt(c_rag.get('false_refusal_rate'))} | "
        f"{_delta(b_rag.get('false_refusal_rate'), c_rag.get('false_refusal_rate'), 'down')} |",
        "",
        "## 逐题变化",
        "",
    ]
    if not result["changed"]:
        lines.append("无逐题变化。")
    else:
        lines += [
            "| 题目 | 类型 | 路由 | v1 正确 | v2 正确 | 回答摘要（v1 → v2） |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for item in result["changed"]:
            lines.append(
                f"| {item['id']} | {item['answer_type']} | {item['route'] or 'RAG'} | "
                f"{_mark(item['baseline_correct'])} | {_mark(item['candidate_correct'])} | "
                f"{_snippet(item['baseline_answer'], 60)} → {_snippet(item['candidate_answer'], 60)} |"
            )
        lines += ["", "### 变化题明细", ""]
        for item in result["changed"][:12]:
            lines += [
                f"- **{item['id']}**（{item['question']}）",
                f"  - 期望：{item['expected']}",
                f"  - v1（{_mark(item['baseline_correct'])}）：{_snippet(item['baseline_answer'], 200)}",
                f"  - v2（{_mark(item['candidate_correct'])}）：{_snippet(item['candidate_answer'], 200)}",
                f"  - 引用：{item['baseline_citations']} → {item['candidate_citations']}",
            ]

    lines += ["", "## 未解决失败（v2 仍答错）", ""]
    if not result["failures"]:
        lines.append("v2 没有答错的题目。")
    else:
        lines += ["| 题目 | 类型 | 期望 | v2 回答 |", "| --- | --- | --- | --- |"]
        for item in result["failures"]:
            lines.append(f"| {item['id']} | {item['answer_type']} | "
                         f"{item['expected']} | {_snippet(item['answer'], 100)} |")

    diff = "\n".join(difflib.unified_diff(
        rag.PROMPT_V1.splitlines(), rag.PROMPT_V2.splitlines(),
        fromfile="prompt v1", tofile="prompt v2", lineterm=""))
    lines += ["", "## 提示词差异", "", "```diff", diff or "（两版完全相同）", "```", ""]

    lines += [
        "## 读法与边界",
        "",
        "- **样本小**：32 题里只有 24 题需要作答，单次运行的 1 题波动就是 4 个百分点，"
        "`↑好/↓差` 只作方向参考，不宜当成统计显著。",
        "- **结构化路由会掩盖 prompt 差异**：字段/金额题由确定性逻辑作答，改 prompt 不会影响它们；"
        "要看 prompt 的真实效果，用 `--no-route` 让全部题目走 RAG。",
        "- **线上口径的 P50 不可比**：结构化路由把 P50 拉到亚毫秒，改 prompt 影响不到它；"
        "要看时延差异请用 `--no-route` 报告。",
        "- **这是 in-sample 对比**：v2 的规则是针对这套 32 题暴露的问题写的，不能当作泛化提升的"
        "证据；要证明泛化需要独立 holdout（本项目另有 text/batch2 外部评测，口径不同）。",
        "- **温度 0** 降低随机性但不保证完全复现（模型/运行库版本变化仍可能带来差异）。",
        "- 分数相同不代表回答相同：逐题变化表会列出措辞/引用变化；反过来，分数下降也可能是"
        "期望值写法差异（如金额格式）而非真的答错，需看明细。",
        "",
    ]
    return "\n".join(lines)


def _describe(payload: dict) -> dict:
    meta = payload.get("meta") or {}
    return {
        "timestamp": meta.get("timestamp", "?"),
        "qa_count": meta.get("qa_count", "?"),
        "chat_model": meta.get("chat_model", "?"),
        "embed_model": meta.get("embed_model", "?"),
        "top_k": meta.get("top_k", "?"),
        "temperature": meta.get("temperature"),
        "use_route": meta.get("use_route", True),
        "prompt_version": meta.get("prompt_version", ""),
        "prompt_chars": meta.get("prompt_chars", 0),
        "prompt_sha256": meta.get("prompt_sha256", ""),
    }


def run_self_test() -> int:
    base = {
        "meta": {"timestamp": "t1", "no_llm": False, "qa_count": 2, "use_route": True,
                 "prompt_version": "v1", "prompt_chars": 10, "prompt_sha256": "aaa"},
        "metrics": {
            "answer_accuracy": 0.5, "citation_hit_rate": 0.5, "refusal_accuracy": 1.0,
            "false_refusal_rate": 0.0, "by_type": {"table": {"n": 1, "accuracy": 0.0},
                                                   "multi": {"n": 1, "accuracy": 1.0}},
        },
        "records": [
            {"id": "q1", "question": "表格金额？", "answer_type": "table", "route": "",
             "correct": False, "answer": "52,000[1]", "citations": [{"filename": "a", "block_id": "l1"}],
             "expected": ["73,000"]},
            {"id": "q2", "question": "项目名称？", "answer_type": "multi", "route": "field:project_name",
             "correct": True, "answer": "云桥社区[1]", "citations": [{"filename": "a", "block_id": "l2"}],
             "expected": ["云桥社区"]},
        ],
    }
    cand = json.loads(json.dumps(base))
    cand["meta"]["prompt_version"] = "v2"
    cand["metrics"].update({"answer_accuracy": 1.0, "citation_hit_rate": 1.0,
                            "by_type": {"table": {"n": 1, "accuracy": 1.0},
                                        "multi": {"n": 1, "accuracy": 1.0}}})
    cand["records"][0].update({"correct": True, "answer": "73,000[1]"})

    result = compare(base, cand)
    assert result["shared_items"] == 2
    assert result["fixed"] == 1 and result["regressed"] == 0
    assert result["changed"][0]["id"] == "q1"
    assert result["rag_subset"]["baseline_n"] == 1
    acc_row = next(r for r in result["rows"] if r["key"] == "answer_accuracy")
    assert acc_row["delta"].endswith("↑好"), acc_row
    assert "持平" not in _conclusion(result)

    # 缺失指标 / 空记录不崩
    empty = compare({"metrics": {}, "records": []}, {"metrics": {}, "records": []})
    assert empty["shared_items"] == 0 and empty["changed"] == []
    assert "无法比较" in _conclusion(empty)

    text = _render(result, {
        "generated_at": "self-test", "baseline_path": "a", "candidate_path": "b",
        "baseline_meta": _describe(base), "candidate_meta": _describe(cand),
    })
    assert "Prompt v1 → v2" in text and "q1" in text and "73,000" in text
    assert "## 决策" in text and "灰度" in text  # v2 提升 → 建议灰度
    assert "## 未解决失败" in text
    print("SELF-TEST PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline",
                        default=str(PROJECT_ROOT / "artifacts/assistant_eval/prompt_v1/latest.json"))
    parser.add_argument("--candidate",
                        default=str(PROJECT_ROOT / "artifacts/assistant_eval/prompt_v2/latest.json"))
    parser.add_argument("--report-out",
                        default=str(PROJECT_ROOT / "artifacts/assistant_eval/prompt_compare_latest.md"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    b_path, c_path = Path(args.baseline), Path(args.candidate)
    for path in (b_path, c_path):
        if not path.exists():
            print(f"缺少评测结果：{path}\n请先按脚本 docstring 的用法分别跑两次 evaluate_assistant.py",
                  file=sys.stderr)
            return 2

    baseline = json.loads(b_path.read_text(encoding="utf-8"))
    candidate = json.loads(c_path.read_text(encoding="utf-8"))
    result = compare(baseline, candidate)
    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "baseline_path": str(b_path),
        "candidate_path": str(c_path),
        "baseline_meta": _describe(baseline),
        "candidate_meta": _describe(candidate),
    }
    report = _render(result, meta)
    out = Path(args.report_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    out.with_suffix(".json").write_text(
        json.dumps({"meta": meta, **result}, ensure_ascii=False, indent=2), encoding="utf-8")

    print(report)
    print(f"\n报告：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
