"""P4 第二步：RAG 问答编排（本地 LLM + 语义检索）。

流程：问题 → 混合检索（``retrieval``）→ 证据编号 prompt → 本地 LLM → 引用校验。

三条硬约束（对应 P4 第 4 条「无证据不臆造」）：

1. **先检索后生成**：只把检索到的块放进 prompt，模型看不到全库；
2. **强制引用**：要求模型对每个事实性结论标注 ``[n]``，回答后统一映射回
   ``filename + block_id + bbox``；超出证据范围的编号直接丢弃；
3. **无证据拒答**：检索为空时不调用模型，直接返回「现有材料无依据」；
   模型回答未带任何有效引用时标 ``grounded=False`` 并提示人工核实。

提示词按版本管理（``PROMPT_VERSIONS``）：``v1`` 为初版，``v2`` 针对 32 题评测暴露的
表格串行 / 多字段漏答 / 金额改写收敛规则。默认版本见 ``DEFAULT_PROMPT_VERSION``，
运行期可用 ``CITY_RAG_PROMPT=v1|v2`` 切换；答案结果回传 ``prompt_version`` 供审计。

本模块只读：不落库、不修改任务数据。
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Iterator

from . import llm
from .retrieval import Chunk, HybridRetriever, build_chunks, default_mode

MAX_QUESTION_CHARS = 500
MAX_EVIDENCE_CHARS = 700
MAX_CITATIONS = 8

# 提示词版本化：v1 为初版；v2 针对 32 题评测暴露的薄弱点（表格串行、多字段漏答、
# 金额/日期改写）收敛规则。评测见 scripts/evaluate_assistant.py --prompt v1|v2 与
# scripts/compare_prompt_versions.py；线上用 CITY_RAG_PROMPT 切换。
PROMPT_V1 = """你是政务材料复核助手，只能依据给定的【证据】回答。

规则：
1. 只能使用【证据】中的原文，不得使用证据之外的知识、常识或推测补全。
2. 每个事实性结论后必须标注证据编号，如 [1]；同时引用多条写作 [1][3]。
3. 证据不足以回答时，直接说「现有材料中没有足够依据」，并说明缺少什么，不要猜测。
4. 回答简洁（一般不超过 200 字），可用分点；不要整段照抄原文。
5. 只做分析建议，不修改、不归档任何数据。
6. 不要输出证据编号之外的自造引用格式。"""

PROMPT_V2 = """你是政务材料复核助手，只能依据给定的【证据】回答。

规则：
1. 只能使用【证据】中的原文，不得使用证据之外的知识、常识或推测补全。
2. 直接作答，不复述问题，不写开场白；一般不超过 200 字，可用分点。
3. 每个事实性结论后必须标注直接支持它的证据编号，如 [1]；同时引用多条写作 [1][3]，
   不要用一条证据为多个不相关的结论作背书。
4. 问题并列询问多个字段时，逐项作答，每项单独成句并各自标注引用，不得只答其中一项。
5. 表格题先定位行标签（如「现场勘查」），再读同一行对应列的数值，不要把不同行的数字混用。
6. 金额、日期、文号、编号必须与原文一致：保留数字、单位、括号与标点，不换算、不四舍五入、
   不改写格式。
7. 证据不足以回答时，直接说「现有材料中没有足够依据」，并说明缺的是哪一项，不要猜测。
8. 只做分析建议，不修改、不归档任何数据。
9. 不要输出证据编号之外的自造引用格式。"""

PROMPT_VERSIONS: dict[str, str] = {"v1": PROMPT_V1, "v2": PROMPT_V2}
PROMPT_VERSION_ENV = "CITY_RAG_PROMPT"
# 2026-10-26 32 题 A/B：v2 与 v1 全部指标持平（线上 24/24，纯 RAG 23/24，
# 失败题相同），只改变措辞；没有证据支持转正，默认仍用 v1。v2 保留为可切换的
# 实验版本，等更大/独立评测集验证后再考虑。
DEFAULT_PROMPT_VERSION = "v1"

_CITE_RE = re.compile(r"[\[【]\s*(\d{1,2})\s*[\]】]")


def resolve_prompt_version(value: str | None = None) -> str:
    """显式参数 > ``CITY_RAG_PROMPT`` > 默认版本；未知取值回落到默认。

    环境变量写错不该让问答失败，只回落到默认版本；评测脚本要严格时可显式校验。
    """
    raw = str(value or os.environ.get(PROMPT_VERSION_ENV, "")).strip().lower()
    return raw if raw in PROMPT_VERSIONS else DEFAULT_PROMPT_VERSION


def system_prompt(version: str | None = None) -> str:
    return PROMPT_VERSIONS[resolve_prompt_version(version)]


def _messages(question: str, hits: list[dict], version: str | None = None) -> list[dict]:
    lines = []
    for i, hit in enumerate(hits, start=1):
        text = str(hit.get("text") or "").strip()
        if len(text) > MAX_EVIDENCE_CHARS:
            text = text[:MAX_EVIDENCE_CHARS] + "…"
        page = hit.get("page")
        page_part = f" 第{page}页" if page else ""
        lines.append(f"[{i}] 文件：{hit.get('filename', '')}{page_part}\n{text}")
    evidence = "\n\n".join(lines)
    user = f"【证据】\n{evidence}\n\n【问题】\n{question}\n\n请依据上述证据回答，并标注引用编号。"
    return [{"role": "system", "content": system_prompt(version)}, {"role": "user", "content": user}]


def _parse_citations(answer: str, hits: list[dict]) -> tuple[list[dict], list[int]]:
    """把回答中的 ``[n]`` 映射成引用；越界编号丢弃。"""
    citations: list[dict] = []
    used: list[int] = []
    seen: set[tuple] = set()
    for raw in _CITE_RE.findall(answer or ""):
        idx = int(raw)
        if idx < 1 or idx > len(hits):
            continue
        hit = hits[idx - 1]
        key = (hit.get("task_id"), hit.get("filename"), hit.get("block_id"), hit.get("kind"))
        if key in seen:
            continue
        seen.add(key)
        used.append(idx)
        citations.append({
            "index": idx,
            "task_id": hit.get("task_id", ""),
            "filename": hit.get("filename", ""),
            "block_id": hit.get("block_id", ""),
            "block_ids": hit.get("block_ids") or [],
            "bbox": hit.get("bbox"),
            "page": hit.get("page"),
            "kind": hit.get("kind", "text"),
            "text": str(hit.get("focus_text") or hit.get("text") or "")[:300],
            "chunk_text": str(hit.get("text") or "")[:300],
        })
    return citations, used


def _evidence(hits: list[dict]) -> list[dict]:
    return [
        {
            "index": i,
            "task_id": h.get("task_id", ""),
            "filename": h.get("filename", ""),
            "block_id": h.get("block_id", ""),
            "bbox": h.get("bbox"),
            "page": h.get("page"),
            "kind": h.get("kind", "text"),
            "text": str(h.get("focus_text") or h.get("text") or "")[:300],
            "chunk_text": str(h.get("text") or "")[:300],
            "score": h.get("score"),
        }
        for i, h in enumerate(hits, start=1)
    ]


def _base_result(question: str, hits: list[dict], mode: str, dense_error: str = "",
                 version: str | None = None) -> dict:
    cfg = llm.config()
    return {
        "question": question,
        "prompt_version": resolve_prompt_version(version),
        "answer": "",
        "grounded": False,
        "citations": [],
        "evidence": _evidence(hits),
        "retrieval_mode": mode,
        "dense_error": dense_error,
        "degraded": False,
        "error": "",
        "model": cfg["chat_model"],
        "provider": cfg["provider"],
        "primary_model": cfg["chat_model"],
        "fallback": False,
        "fallback_reason": "",
    }


def _apply_meta(result: dict, meta: dict) -> dict:
    """把适配层回传的实际模型/回退信息写入结果（审计要能看出是否降级换了模型）。"""
    if not meta:
        return result
    result["model"] = meta.get("model") or result.get("model", "")
    result["provider"] = meta.get("provider") or result.get("provider", "")
    result["primary_model"] = meta.get("primary_model") or result.get("primary_model", "")
    result["fallback"] = bool(meta.get("fallback"))
    result["fallback_reason"] = str(meta.get("fallback_reason") or "")
    return result


def _retrieve(question: str, documents: list[dict], embed: Callable | None,
              cache: Any, embed_model: str, top_k: int) -> tuple[list[dict], str, str]:
    chunks: list[Chunk] = build_chunks(documents)
    retriever = HybridRetriever(chunks, embed=embed, cache=cache,
                               embed_model=embed_model, mode=default_mode())
    hits = retriever.search(question, limit=top_k)
    mode = "hybrid" if retriever.dense_used else "sparse"
    return hits, mode, retriever.dense_error


def ask(
    question: str,
    documents: list[dict],
    embed: Callable | None = None,
    cache: Any = None,
    embed_model: str = "",
    chat_fn: Callable | None = None,
    top_k: int = 6,
    prompt_version: str | None = None,
    temperature: float = 0.2,
) -> dict:
    """非流式问答。LLM 不可用时返回 ``degraded=True`` 的检索证据，不臆造答案。"""
    question = str(question or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    if len(question) > MAX_QUESTION_CHARS:
        question = question[:MAX_QUESTION_CHARS]

    version = resolve_prompt_version(prompt_version)
    hits, mode, dense_error = _retrieve(question, documents, embed, cache, embed_model, top_k)
    result = _base_result(question, hits, mode, dense_error, version)

    if not hits:
        result["answer"] = "现有材料中没有检索到与该问题相关的内容，无法回答。请补充材料或换一种问法。"
        return result

    meta: dict = {}
    try:
        messages = _messages(question, hits, version)
        answer = chat_fn(messages) if chat_fn else llm.chat(
            messages, temperature=temperature, meta_out=meta)
    except llm.LLMError as exc:
        result["degraded"] = True
        result["error"] = str(exc)
        result["answer"] = "模型暂不可用，未能生成回答。以下为检索到的原文证据，请人工核对。"
        return result
    _apply_meta(result, meta)

    citations, used = _parse_citations(answer, hits)
    result["answer"] = answer
    result["citations"] = citations
    result["grounded"] = bool(citations)
    if not citations:
        result["answer"] = answer + "\n\n（提示：该回答未标注可核验的引用，请人工核实。）"
    result["used_evidence"] = used
    return result


def ask_stream(
    question: str,
    documents: list[dict],
    embed: Callable | None = None,
    cache: Any = None,
    embed_model: str = "",
    chat_stream_fn: Callable | None = None,
    top_k: int = 6,
    prompt_version: str | None = None,
    temperature: float = 0.2,
) -> Iterator[dict]:
    """流式问答，逐个 yield 事件：

    - ``{"type": "retrieval", "mode", "count", "dense_error"}``
    - ``{"type": "delta", "text"}``
    - ``{"type": "done", "answer", "citations", "grounded", ...}``
    - ``{"type": "error", "error"}``
    """
    question = str(question or "").strip()[:MAX_QUESTION_CHARS]
    if not question:
        yield {"type": "error", "error": "问题不能为空"}
        return

    version = resolve_prompt_version(prompt_version)
    try:
        hits, mode, dense_error = _retrieve(question, documents, embed, cache, embed_model, top_k)
    except Exception as exc:  # pragma: no cover - 检索异常兜底
        yield {"type": "error", "error": f"检索失败：{exc}"}
        return

    yield {"type": "retrieval", "mode": mode, "count": len(hits), "dense_error": dense_error,
           "prompt_version": version}

    if not hits:
        result = _base_result(question, hits, mode, dense_error, version)
        result["answer"] = "现有材料中没有检索到与该问题相关的内容，无法回答。请补充材料或换一种问法。"
        yield {"type": "delta", "text": result["answer"]}
        yield {"type": "done", **result}
        return

    messages = _messages(question, hits, version)
    parts: list[str] = []
    meta: dict = {}
    try:
        stream = chat_stream_fn(messages) if chat_stream_fn else llm.chat_stream(
            messages, temperature=temperature, meta_out=meta)
        for delta in stream:
            parts.append(delta)
            yield {"type": "delta", "text": delta}
    except llm.LLMError as exc:
        answer = "".join(parts)
        done = {
            "type": "done",
            "question": question,
            "prompt_version": version,
            "answer": answer or "模型暂不可用，未能生成回答。以下为检索到的原文证据，请人工核对。",
            "grounded": False,
            "citations": _parse_citations(answer, hits)[0] if answer else [],
            "evidence": _evidence(hits),
            "retrieval_mode": mode,
            "dense_error": dense_error,
            "degraded": True,
            "error": str(exc),
            "model": llm.config()["chat_model"],
            "provider": llm.config()["provider"],
            "fallback": False,
            "fallback_reason": "",
        }
        yield _apply_meta(done, meta)
        return

    answer = "".join(parts).strip()
    citations, used = _parse_citations(answer, hits)
    if not citations:
        answer = (answer + "\n\n（提示：该回答未标注可核验的引用，请人工核实。）").strip()
    done = {
        "type": "done",
        "question": question,
        "prompt_version": version,
        "answer": answer,
        "citations": citations,
        "grounded": bool(citations),
        "used_evidence": used,
        "evidence": _evidence(hits),
        "retrieval_mode": mode,
        "dense_error": dense_error,
        "degraded": False,
        "error": "",
        "model": llm.config()["chat_model"],
        "provider": llm.config()["provider"],
        "fallback": False,
        "fallback_reason": "",
    }
    yield _apply_meta(done, meta)
