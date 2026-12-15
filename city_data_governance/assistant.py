"""P4 AI 助手（第一步 · 结构化，零 LLM）。

基于已结构化的 OCR 结果（blocks/tables/字段）与分类结果（部门/主题/风险/审批要件），
提供纯函数能力：摘要、关键字段问答、缺项解释、跨材料检索。所有答案带**来源引用**
（filename/block_id/text/bbox），无证据时不臆造（返回空或明确「未找到」）。

只读：不修改任何数据（P4 第 5 条「AI 输出不自动改数据」的底线，本层天然满足）。

说明：本模块是 P4 的地基。自然语言问答 / 语义检索（本地 LLM + embedding）留待后续
增强（P4 第二步），届时复用本层的「引用 + 权限 + 索引」骨架。
"""
from __future__ import annotations

import re
from typing import Any

from .document_intelligence import AMOUNT_RE, DATE_RE, extract_amounts, extract_dates

# 文号（如「某办函〔2024〕249号」「某政征〔2024〕31号」）
DOC_NUM_RE = re.compile(r"[\u4e00-\u9fa5]{1,8}〔\d{4}〕\s*\d+\s*号|〔\d{4}〕\s*\d+\s*号")

# 标题型 block 类型（来自版面分析/表格结构的 type 枚举）
_TITLE_TYPES = {"title"}


def extract_doc_number(text: str) -> str | None:
    m = DOC_NUM_RE.search(str(text or ""))
    return m.group(0).strip() if m else None


def _guess_title(blocks: list[dict]) -> str:
    """推断标题：优先 title 类型块；否则取「页首、字号较大、居中」的块；否则空。"""
    titled = [b for b in blocks if b.get("type") in _TITLE_TYPES and (b.get("text") or "").strip()]
    if titled:
        return titled[0]["text"].strip()
    cands = [b for b in blocks if (b.get("text") or "").strip()]
    if not cands:
        return ""
    # 取页首（y 最小）的块作为候选标题
    top = min(cands, key=lambda b: (b.get("bbox") or [0, 0, 0, 0])[1])
    return top["text"].strip()[:80]


def _locate_blocks(blocks: list[dict], value: str) -> list[dict]:
    """返回文本包含 value 的块（作为该字段的来源引用）。"""
    v = str(value or "").strip()
    if not v:
        return []
    return [b for b in blocks if v in str(b.get("text", ""))]


def _cite(blocks: list[dict]) -> list[dict]:
    """把块转成来源引用结构。"""
    return [{"block_id": b.get("block_id", ""), "text": b.get("text", ""),
             "bbox": b.get("bbox")} for b in blocks]


def extract_fields(text: str) -> dict[str, Any]:
    """从文本提取关键字段（文号/日期/金额）。"""
    return {
        "doc_number": extract_doc_number(text),
        "dates": extract_dates(text)[:3],
        "amounts": extract_amounts(text)[:5],
    }


def summarize_file(file_: dict, classify: dict | None = None) -> dict[str, Any]:
    """单文件结构化摘要（含来源引用）。"""
    blocks = file_.get("blocks") or []
    tables = file_.get("tables") or []
    full_text = file_.get("full_text", "")
    cls = classify or {}

    fields = extract_fields(full_text)
    key_blocks = [b for b in blocks if (b.get("text") or "").strip()][:5]
    field_sources: dict[str, list[dict]] = {}
    if fields["doc_number"]:
        field_sources["doc_number"] = _cite(_locate_blocks(blocks, fields["doc_number"]))
    for d in fields["dates"]:
        field_sources.setdefault("date", []).extend(_cite(_locate_blocks(blocks, d)))
    for a in fields["amounts"]:
        field_sources.setdefault("amount", []).extend(_cite(_locate_blocks(blocks, a)))

    return {
        "filename": file_.get("filename", ""),
        "title": _guess_title(blocks) or cls.get("topic_name", ""),
        "department": cls.get("department", ""),
        "topic_name": cls.get("topic_name", ""),
        "risk_level": cls.get("risk_level", ""),
        "block_count": int(file_.get("block_count", len(blocks))),
        "table_count": len(tables),
        "fields": fields,
        "field_sources": field_sources,
        "key_blocks": _cite(key_blocks),
    }


def answer_fields(file_: dict, classify: dict | None = None) -> dict[str, Any]:
    """关键字段问答：部门（分类结果）+ 文号/日期/金额（文本提取），各带来源引用。"""
    blocks = file_.get("blocks") or []
    full_text = file_.get("full_text", "")
    cls = classify or {}

    fields = extract_fields(full_text)
    department = cls.get("department", "")
    dept_sources = _cite(_locate_blocks(blocks, department)) if department else []

    return {
        "filename": file_.get("filename", ""),
        "department": {"value": department, "sources": dept_sources},
        "doc_number": {"value": fields["doc_number"],
                       "sources": _cite(_locate_blocks(blocks, fields["doc_number"] or ""))},
        "dates": [{"value": d, "sources": _cite(_locate_blocks(blocks, d))} for d in fields["dates"]],
        "amounts": [{"value": a, "sources": _cite(_locate_blocks(blocks, a))} for a in fields["amounts"]],
    }


def explain_missing(completeness: dict | None) -> dict[str, Any]:
    """审批要件缺项解释（材料包维度）。"""
    if not completeness:
        return {"available": False, "missing": [], "suggestion": "暂无审批要件检查结果。"}
    return {
        "available": True,
        "profile": completeness.get("profile_name", ""),
        "matched": completeness.get("matched_count", 0),
        "required": completeness.get("required_count", 0),
        "missing": [{"name": m.get("name", ""), "keywords": m.get("keywords", [])}
                    for m in completeness.get("missing_items", [])],
        "suggestion": completeness.get("overall_suggestion", ""),
    }


def _tokenize(query: str) -> list[str]:
    try:
        import jieba  # noqa: WPS433 - 可选依赖，降级处理
        return [t for t in jieba.lcut(str(query)) if t.strip()]
    except Exception:  # pragma: no cover - jieba 不可用时降级
        return [str(query).strip()]


def search_blocks(documents: list[dict], query: str, limit: int = 20) -> list[dict]:
    """跨材料检索：query 分词后 AND 匹配 blocks 文本，返回带来源的命中块。

    ``documents`` 元素 = {task_id, filename, blocks}；``blocks`` 每个含 text/block_id/bbox。
    """
    terms = [t for t in _tokenize(query) if t]
    if not terms:
        return []
    hits: list[dict] = []
    for doc in documents:
        for b in doc.get("blocks") or []:
            text = str(b.get("text", ""))
            if not text:
                continue
            if any(t not in text for t in terms):
                continue
            hits.append({
                "task_id": doc.get("task_id", ""),
                "filename": doc.get("filename", ""),
                "block_id": b.get("block_id", ""),
                "text": text,
                "bbox": b.get("bbox"),
            })
            if len(hits) >= limit:
                return hits
    return hits
