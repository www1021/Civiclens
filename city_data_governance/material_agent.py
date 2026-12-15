"""材料审查 Agent（LangGraph + tool calling）。

定位与取舍
----------

产品主路径仍是 **确定性路由 + RAG**（``assistant_router`` / ``rag``）：字段与算术由代码算，
引用编号在固定证据集里映射，可审计、不会串。本模块解决的是它覆盖不了的那一类问题——
**开放式、需要多步组合的探索型提问**，例如「这份材料里金额最高的是哪份，它的发文单位和
缺项分别是什么」，需要先检索、再抽字段、再查要件完整性，最后汇总。

三条硬约束沿用 RAG 层的口径：

1. **只依据工具结果作答**：系统提示要求每个结论标注 ``[cN]``，编号由本模块的引用注册表
   发放（工具返回的每条证据一个稳定 id），回答后统一映射回
   ``filename + block_id + bbox``；模型自造的编号直接丢弃。
2. **数字与字段不交给模型改写**：``extract_fields`` 返回的就是规则抽取结果，Agent 只能
   转述，不能重算；金额/日期一律原文引用。光靠提示拦不住——回答里出现本轮工具原文中查无
   实据的文号/金额/日期时，先顶回去重答，仍不改就随结果返回 ``unsupported_claims``，
   由界面标红、评测计数。
3. **步数上限 + 全轨迹留痕**：每一步工具调用（名称、入参、耗时、返回规模、发放的引用）
   都进 ``trace``，接口原样返回，评测与审计都看得到「它到底调了哪几个工具」。

依赖 ``langgraph`` / ``langchain-openai`` 是可选的：缺失时 :func:`available` 返回 False，
调用方（API 层）据此把 Agent 入口置灰，不影响主链路。模型走 **OpenAI 兼容端点**，
默认本机 Ollama（``http://127.0.0.1:11434/v1``）；设置 ``CITY_LLM_PROVIDER=deepseek``
或 ``dashscope``（通义）后与 RAG 同步切到云端，云端调用失败自动回退本机 Qwen
（``FallbackChatModel``）。材料会出本机，启用云端前需另行脱敏与审批。

环境变量：

- ``CITY_AGENT_ENABLED``：``0`` 关闭 Agent（默认开启，前提是 langgraph 可导入）；
- ``CITY_AGENT_BASE_URL``：默认跟随 ``CITY_LLM_PROVIDER`` 的端点（本机自动补 ``/v1``）；
- ``CITY_AGENT_MODEL``：默认跟随 provider 的对话模型（本机 qwen2.5:7b）；
- ``CITY_AGENT_API_KEY``：默认取通用/厂商密钥；本地端点不需要（占位 ``ollama``）；
- 云端回退沿用 ``CITY_LLM_FALLBACK`` / ``CITY_LLM_FALLBACK_BASE_URL`` /
  ``CITY_LLM_FALLBACK_MODEL``（见 :mod:`city_data_governance.llm`）；
- ``CITY_AGENT_MAX_STEPS``：工具轮次上限，默认 6；
- ``CITY_AGENT_KEEP_TOOL_RESULTS``：模型上下文里保留最近几条工具结果全文，默认 2；
- ``CITY_AGENT_MAX_NUDGES``：顶回去重答最多几次（覆盖「只说不做」与「取值查无实据」），默认 2；
- ``CITY_AGENT_TIMEOUT``：单次模型调用超时秒数，默认 120。

上下文预算：本机 Ollama 的 OpenAI 兼容端点**不认**请求体里的 ``num_ctx``（实测超长
prompt 会被截断、加不加 ``num_ctx`` 的 ``prompt_tokens`` 一模一样），被截掉的又恰是最早
的系统提示——那正是规定「必须先调工具、必须带 [cN] 引用」的那段。所以由本模块自己控量：
单条工具结果限 ``MAX_TOOL_RESULT_CHARS``，且只把最近 ``keep_tool_results`` 条工具结果
全文给模型，更早的压成一行提示；完整历史仍留在图状态里供审计与 trace。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Iterable, TypedDict

import httpx

from . import assistant, assistant_router, llm, retrieval

MAX_TOOL_RESULT_CHARS = 1800
MAX_FILES_PER_CALL = 8
DEFAULT_MAX_STEPS = 6
DEFAULT_KEEP_TOOL_RESULTS = 2
# 模型没写 [cN] 时，最多自动附上几条本轮取证到的证据（界面标注「本轮取证」而非模型逐句引用）
MAX_AUTO_CITATIONS = 4

_EXT_RE = re.compile(r"\.(?:pdf|png|jpe?g|webp|gif|bmp|docx?|xlsx?|pptx?|csv|txt|md)$", re.IGNORECASE)

_CITE_RE = re.compile(r"\[\s*(c\d{1,3})\s*\]", re.IGNORECASE)

# 模型最容易「无中生有」的三类具体取值：文号、金额、日期。实测出现过只调 list_materials
# （结果里根本没有文号）就答出「粤政数〔2023〕123 号」的情况——比自造引用编号更危险，
# 因为它读起来完全可信。这三类串一旦出现在回答里，就必须能在本轮工具返回的原文里找到。
_CLAIM_RE = re.compile(
    r"(?:"
    r"(?:(?!为|是|由)[\u4e00-\u9fa5]){1,10}〔\d{4}〕\d{1,6}\s*号"
    r"|[\d]+(?:[,，]\d{3})*(?:\.\d+)?\s*(?:万元|亿元|元)"
    r"|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
    r")"
)


def _flat(text: str) -> str:
    """去掉空白差异后再比对，避免「15 号」/「15号」这类假不一致。"""
    return re.sub(r"[\s\u3000]+", "", str(text or ""))


def _unsupported_claims(answer: str, evidence: str) -> list[str]:
    """回答里写了、但本轮工具结果原文里查无实据的文号/金额/日期。

    文号按「〔年份〕序号号」这段核心比对：正则从「文号为粤政数〔2026〕15号」这类句子里
    会连着前面的中文一起吃进来，拿整串去查原文必然查不到，那是假阳性。
    """
    hay = _flat(evidence)
    found: list[str] = []
    for match in _CLAIM_RE.finditer(str(answer or "")):
        raw = match.group(0)
        core = raw[raw.index("〔"):] if "〔" in raw else raw
        if _flat(core) in hay:
            continue
        claim = _flat(raw)
        if claim and claim not in found:
            found.append(claim)
    return found


class AgentUnavailable(RuntimeError):
    """Agent 能力不可用（依赖缺失、被关闭或模型端点异常）。"""


def _content_text(message: Any) -> str:
    """取消息文本；部分端点会把内容切成块数组。"""
    content = getattr(message, "content", "") or ""
    if isinstance(content, list):
        return "".join(
            str(part.get("text") if isinstance(part, dict) else part) for part in content)
    return str(content)


def _model_view(messages: list, keep: int, tool_message_cls: Any) -> list:
    """限制进模型上下文的工具结果条数。

    Ollama 的 OpenAI 兼容端点不认请求体里的 ``num_ctx``，超长 prompt 会被截断，
    且被截掉的是最早的系统提示（规定「必须先调工具、必须带 [cN] 引用」的那段）。
    状态里保留全量历史供审计，给模型的视图只保留最近 ``keep``
    条工具结果全文，更早的压成一行提示（tool_call_id 保持不变，配对不破）。
    """
    tool_idx = [i for i, m in enumerate(messages) if getattr(m, "type", "") == "tool"]
    stale = set(tool_idx[:-keep])
    if not stale:
        return messages
    view = []
    for i, message in enumerate(messages):
        if i in stale:
            view.append(tool_message_cls(
                content=f"（{getattr(message, 'name', '') or '工具'} 的较早结果已省略，避免上下文超限）",
                tool_call_id=message.tool_call_id,
                name=getattr(message, "name", "") or None,
            ))
        else:
            view.append(message)
    return view


def _optional_imports():
    """延迟导入重依赖；缺失时返回 None，让主链路照常工作。"""
    try:
        from langchain_core.messages import (  # noqa: WPS433
            HumanMessage,
            SystemMessage,
            ToolMessage,
        )
        from langchain_core.tools import tool  # noqa: WPS433
        from langgraph.graph import END, START, StateGraph  # noqa: WPS433
        from langgraph.graph.message import add_messages  # noqa: WPS433
        from langchain_openai import ChatOpenAI  # noqa: WPS433
    except Exception:  # pragma: no cover - 取决于本机安装情况
        return None
    return {
        "HumanMessage": HumanMessage,
        "SystemMessage": SystemMessage,
        "ToolMessage": ToolMessage,
        "tool": tool,
        "END": END,
        "START": START,
        "StateGraph": StateGraph,
        "add_messages": add_messages,
        "ChatOpenAI": ChatOpenAI,
    }


def config() -> dict[str, Any]:
    """读取 Agent 运行配置（只读环境变量，便于测试覆盖）。"""
    base = llm.config()
    explicit_base = os.environ.get("CITY_AGENT_BASE_URL", "").strip()
    base_url = explicit_base or llm.openai_base_url(base["base_url"])
    # 显式指向外部端点时按云端处理，即使 CITY_LLM_PROVIDER 仍是默认 ollama
    cloud = base["kind"] != "ollama" or (
        bool(explicit_base) and not llm.is_local_url(explicit_base))
    api_key = os.environ.get("CITY_AGENT_API_KEY", "").strip() or base["api_key"]
    if not api_key and not cloud:
        api_key = "ollama"
    enabled_raw = os.environ.get("CITY_AGENT_ENABLED", "1").strip().lower()
    try:
        max_steps = int(os.environ.get("CITY_AGENT_MAX_STEPS", DEFAULT_MAX_STEPS))
    except ValueError:
        max_steps = DEFAULT_MAX_STEPS
    try:
        timeout = float(os.environ.get("CITY_AGENT_TIMEOUT", "120"))
    except ValueError:
        timeout = 120.0
    try:
        keep = int(os.environ.get("CITY_AGENT_KEEP_TOOL_RESULTS", DEFAULT_KEEP_TOOL_RESULTS))
    except ValueError:
        keep = DEFAULT_KEEP_TOOL_RESULTS
    try:
        nudges = int(os.environ.get("CITY_AGENT_MAX_NUDGES", "2"))
    except ValueError:
        nudges = 2
    return {
        "enabled": enabled_raw not in {"0", "false", "no", "off"} and base["enabled"],
        "provider": base["provider"],
        "kind": "openai" if cloud else "ollama",
        "base_url": base_url.rstrip("/"),
        "model": os.environ.get("CITY_AGENT_MODEL", "").strip() or base["chat_model"],
        "api_key": api_key,
        "primary_ready": bool(api_key),
        "local_only": llm.is_local_url(base_url),
        "fallback_enabled": cloud and base["fallback_setting"],
        "fallback_base_url": llm.openai_base_url(base["fallback_base_url"]),
        "fallback_model": base["fallback_model"],
        "max_steps": max(1, min(max_steps, 12)),
        "keep_tool_results": max(1, min(keep, 6)),
        "max_nudges": max(0, min(nudges, 3)),
        "timeout": timeout,
    }


def available() -> tuple[bool, str]:
    """Agent 是否可用；返回 ``(可用, 原因)``。"""
    cfg = config()
    if not cfg["enabled"]:
        return False, "Agent 能力已关闭（CITY_AGENT_ENABLED=0 或 LLM 被关闭）"
    primary_ready = cfg.get("primary_ready", bool(cfg.get("api_key")))
    if not primary_ready and not cfg.get("fallback_enabled", False):
        return False, ("未配置云端 API Key（CITY_LLM_API_KEY / 厂商密钥），"
                       "且未开启本地回退（CITY_LLM_FALLBACK=1）")
    if _optional_imports() is None:
        return False, "未安装 langgraph / langchain-openai，请执行 pip install -r requirements.txt"
    return True, ""


# --------------------------------------------------------------------------- #
# 上下文与引用注册表
# --------------------------------------------------------------------------- #
@dataclass
class AgentContext:
    """Agent 的一次会话上下文：可见文档 + 分类结果 + 外部能力注入。

    ``documents`` 元素结构与 ``assistant_index.documents_from_task`` 一致
    （``task_id / filename / source_filename / page_number / blocks / tables / full_text / classify``）。

    外部能力用回调注入，避免本模块依赖 FastAPI/SQLite：
    - ``completeness_fn(documents, classify_map) -> dict``：审批要件完整性；
    - ``embed`` / ``vector_cache``：语义检索通道，缺省时退化为 BM25。
    """

    documents: list[dict]
    classify_map: dict[str, dict] = field(default_factory=dict)
    task_id: str = ""
    scope: str = "task"
    completeness_fn: Callable[[list[dict], dict[str, dict]], dict] | None = None
    embed: Callable[[list[str]], list[list[float]]] | None = None
    vector_cache: Any | None = None
    embed_model: str = ""
    retrieval_mode: str = ""


class CitationRegistry:
    """发放 ``c1/c2/...`` 引用编号，并把工具证据映射回可点击的坐标。"""

    def __init__(self) -> None:
        self._items: list[dict] = []
        self._index: dict[tuple, str] = {}

    def register(self, raw: dict) -> str:
        key = (
            raw.get("task_id", ""),
            raw.get("filename", ""),
            raw.get("block_id", ""),
            raw.get("page"),
            str(raw.get("text") or "")[:120],
        )
        existing = self._index.get(key)
        if existing:
            return existing
        cite_id = f"c{len(self._items) + 1}"
        self._index[key] = cite_id
        self._items.append({
            "id": cite_id,
            "task_id": raw.get("task_id", "") or "",
            "filename": raw.get("filename", "") or "",
            "block_id": raw.get("block_id", "") or "",
            "block_ids": raw.get("block_ids") or ([raw.get("block_id", "")] if raw.get("block_id") else []),
            "bbox": raw.get("bbox"),
            "page": raw.get("page"),
            "kind": raw.get("kind", "text"),
            "text": str(raw.get("text") or "")[:300],
        })
        return cite_id

    def register_many(self, raws: Iterable[dict]) -> list[str]:
        return [self.register(raw) for raw in raws]

    @property
    def items(self) -> list[dict]:
        return list(self._items)

    def select(self, answer: str) -> list[dict]:
        """按回答里出现过的编号取引用，越界/自造编号丢弃，保持出现顺序。"""
        used: list[str] = []
        for match in _CITE_RE.finditer(answer or ""):
            cite_id = match.group(1).lower()
            if cite_id not in used:
                used.append(cite_id)
        by_id = {item["id"]: item for item in self._items}
        return [by_id[cite_id] for cite_id in used if cite_id in by_id]

    def sanitize(self, answer: str) -> tuple[str, list[dict], list[str]]:
        """返回 ``(去掉自造编号的回答, 有效引用, 自造编号)``。

        引用只能指向本轮工具真实发放过的证据；模型编出来的 ``[c99]`` 若留在文本里，
        界面上就是一个点开什么都没有的死引用，所以直接从文本删除，并把个数交给评测。
        """
        by_id = {item["id"] for item in self._items}
        invented: list[str] = []

        def _drop(match: re.Match) -> str:
            cite_id = match.group(1).lower()
            if cite_id in by_id:
                return match.group(0)
            if cite_id not in invented:
                invented.append(cite_id)
            return ""

        cleaned = _CITE_RE.sub(_drop, answer or "")
        return cleaned.rstrip(), self.select(cleaned), invented


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def _split_names(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,，、;；|]+", str(value or "")) if item.strip()]


def _match_docs(documents: list[dict], filename: str) -> list[dict]:
    """按文件名筛选；空串=全部。

    支持逗号/顿号分隔多个文件名——「对比 A 和 B 有什么不同」这类问题必须能一次点名两份，
    否则 compare_materials 永远凑不齐 2 份材料。PDF 逐页文件用源文件名命中。

    模型经常猜错扩展名（把 ``…通知.pdf`` 写成 ``通知.png``），所以整名匹配不到时
    退回按「去掉扩展名的词干」做子串命中——猜错扩展名不该变成「查不到这份文件」。
    """
    names = _split_names(filename)
    if not names:
        return documents
    matched: list[dict] = []
    seen: set[int] = set()
    for needle in names[:MAX_FILES_PER_CALL]:
        exact = [
            doc for doc in documents
            if needle in {str(doc.get("filename") or ""), str(doc.get("source_filename") or "")}
        ]
        picked = exact or [
            doc for doc in documents
            if needle in str(doc.get("filename") or "") or needle in str(doc.get("source_filename") or "")
        ]
        if not picked:
            stem = _EXT_RE.sub("", needle).strip()
            if stem and stem != needle:
                picked = [
                    doc for doc in documents
                    if stem in str(doc.get("filename") or "") or stem in str(doc.get("source_filename") or "")
                ]
        for doc in picked:
            if id(doc) not in seen:
                seen.add(id(doc))
                matched.append(doc)
    return matched


def _clip(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def _payload_for_model(payload: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    """工具结果进模型前限长；超限包成合法 JSON，避免把截断的半个 JSON 丢给模型。"""
    if len(payload) <= limit:
        return payload
    return json.dumps({
        "note": "工具结果过长已截断，请缩小查询范围或按文件名逐个查",
        "partial": payload[:limit],
    }, ensure_ascii=False)


def _tool_error_message(payload: str) -> str:
    """从工具返回值里取 error 文案（工具内部错误不抛异常，写进 trace 供评测统计）。"""
    if not payload.startswith("{"):
        return ""
    try:
        parsed = json.loads(payload)
    except ValueError:
        return ""
    return str(parsed.get("error") or "") if isinstance(parsed, dict) else ""


def _tool_error(message: str) -> str:
    return json.dumps({"error": message, "hits": [], "citations": []}, ensure_ascii=False)


def _fit_rows(rows: list[dict], budget: int) -> tuple[list[dict], int]:
    """按字符预算尽量多装，返回 ``(留下的行, 被省略的行数)``。

    工具结果直接进模型上下文，而端点的上下文窗口有限且不由我们指定——宁可少给几行
    并如实标注省略，也不能整段被 :func:`_payload_for_model` 截成半个 JSON。
    """
    kept: list[dict] = []
    size = 0
    for row in rows:
        delta = len(json.dumps(row, ensure_ascii=False)) + 1
        if kept and size + delta > budget:
            return kept, len(rows) - len(kept)
        kept.append(row)
        size += delta
    return kept, 0


def _as_citation(raw: dict) -> dict:
    """把检索命中 / 字段来源 / 摘要关键块统一成引用注册表需要的结构。"""
    block_id = str(raw.get("block_id") or "")
    return {
        "task_id": raw.get("task_id", "") or "",
        "filename": raw.get("filename", "") or "",
        "block_id": block_id,
        "block_ids": [str(b) for b in (raw.get("block_ids") or ([block_id] if block_id else []))],
        "bbox": raw.get("bbox"),
        "page": raw.get("page") or raw.get("page_number"),
        "kind": raw.get("kind", "text"),
        "text": str(raw.get("focus_text") or raw.get("text") or ""),
    }


def build_tools(ctx: AgentContext, registry: CitationRegistry) -> list:
    """把现有能力包成 Agent 工具。工具返回值统一为 JSON 字符串，证据带 ``id`` 供模型引用。"""
    deps = _optional_imports()
    if deps is None:  # pragma: no cover - available() 已拦截
        raise AgentUnavailable("langgraph / langchain 不可用")
    tool = deps["tool"]
    documents = ctx.documents

    def _enrich(raws: Iterable[dict]) -> list[dict]:
        """注册证据并回给模型 ``id`` + 精简定位；同一证据重复注册返回同一编号。"""
        normalized = [_as_citation(raw) for raw in raws]
        ids = registry.register_many(normalized)
        return [
            {
                "id": cite_id,
                "filename": item["filename"],
                "page": item["page"],
                "kind": item["kind"],
                "text": _clip(item["text"], 160),
            }
            for cite_id, item in zip(ids, normalized)
        ]

    @tool
    def list_materials() -> str:
        """列出当前材料范围内所有文件（文件名、页数，外加分类标签 classify_label/classify_department/classify_risk）。回答「有哪些材料 / 第 N 份是什么」之前先调用它；分类标签只是类别名，不是正文内容。"""
        grouped: dict[str, dict] = {}
        for doc in documents:
            key = str(doc.get("source_filename") or doc.get("filename") or "")
            entry = grouped.setdefault(key, {
                "filename": key,
                "pages": 0,
                "classify_department": "",
                "classify_label": "",
                "classify_risk": "",
            })
            entry["pages"] += 1
            classify = assistant_router._classify_of(doc, ctx.classify_map)
            entry["classify_department"] = entry["classify_department"] or str(classify.get("department") or "")
            entry["classify_label"] = entry["classify_label"] or str(classify.get("topic_name") or "")
            entry["classify_risk"] = entry["classify_risk"] or str(classify.get("risk_level") or "")
        rows = [{k: v for k, v in row.items() if v} for row in grouped.values()]
        kept, omitted = _fit_rows(rows, MAX_TOOL_RESULT_CHARS - 260)
        return json.dumps({
            "count": len(rows),
            "shown": len(kept),
            "omitted": omitted,
            "materials": kept,
            "note": "classify_ 开头的是分类标签（类别名），不是正文的主题/单位/金额，也没有原文引用编号；"
                    "问正文信息（主题、赛道、名单、日期、金额）必须再用 search_materials 或 extract_fields 取证",
            "hint": "未列出的文件请用 search_materials 按关键词定位" if omitted else "",
        }, ensure_ascii=False)

    @tool
    def search_materials(query: str, limit: int = 5) -> str:
        """在材料正文与表格中检索关键词/语义相关内容，返回命中片段和引用编号（id）。"""
        query = str(query or "").strip()
        if not query:
            return _tool_error("query 不能为空")
        result = retrieval.retrieve(
            documents,
            query,
            # 下限 3：实测 7B 会传 limit=1「只确认一下」，一次只拿一个块，
            # 多事实问题（哪份材料 + 申请单位）就答不全
            limit=max(3, min(int(limit or 5), 10)),
            embed=ctx.embed,
            cache=ctx.vector_cache,
            embed_model=ctx.embed_model,
            mode=ctx.retrieval_mode or None,
        )
        hits = []
        for hit in result.get("hits") or []:
            cited = _enrich([hit])
            hits.append({
                "id": (cited[0]["id"] if cited else ""),
                "filename": hit.get("filename", ""),
                "page": hit.get("page"),
                "kind": hit.get("kind", "text"),
                "text": _clip(_as_citation(hit)["text"], 220),
            })
        kept, omitted = _fit_rows(hits, MAX_TOOL_RESULT_CHARS - 160)
        return json.dumps({
            "query": query,
            "retrieval_mode": result.get("mode", ""),
            "dense_error": result.get("dense_error", ""),
            "shown": len(kept),
            "omitted": omitted,
            "hits": kept,
        }, ensure_ascii=False)

    @tool
    def extract_fields(filename: str = "") -> str:
        """抽取部门、文号、成文日期、金额、项目名称。指定 filename 时返回原文引用（id）；留空只返回全范围取值概览。"""
        needle = str(filename or "").strip()
        docs = _match_docs(documents, needle)
        if not docs:
            return _tool_error(f"未找到文件「{needle}」，可先用 list_materials 确认文件名")
        fields = ("department", "doc_number", "date", "amount", "project_name")
        if not needle:
            # 全范围只给概览：一次给出 40 份文件的逐值引用会挤爆模型上下文，
            # 且没有引用的值不能用来下结论——让 Agent 先定位文件再取引用。
            overview = []
            for field_name in fields:
                groups = assistant_router.extract_field_values(docs, field_name, ctx.classify_map)
                overview.append({
                    "field": field_name,
                    "distinct_values": len(groups),
                    "values": [
                        {"value": group.get("value", ""), "file_count": len(group.get("files") or [])}
                        for group in groups[:4]
                    ],
                })
            return json.dumps({
                "matched_files": len(docs),
                "overview": overview,
                "hint": "概览无引用；要下结论请带 filename 再调用一次以取得引用编号",
            }, ensure_ascii=False)

        payload = []
        for field_name in fields:
            groups = assistant_router.extract_field_values(docs, field_name, ctx.classify_map)
            for group in groups[:8]:
                cited = _enrich((group.get("sources") or [])[:2])
                payload.append({
                    "field": field_name,
                    "value": group.get("value", ""),
                    "files": group.get("files", [])[:6],
                    "citations": cited,
                })
        kept, omitted = _fit_rows(payload, MAX_TOOL_RESULT_CHARS - 160)
        return json.dumps({
            "matched_files": len(docs),
            "fields": kept,
            "omitted": omitted,
            "note": "字段值由规则抽取，请勿改写或重新计算",
        }, ensure_ascii=False)

    def _cited_result(result: dict, answer_limit: int = 900) -> str:
        """摘要/对比类工具的统一出口：结构化答案 + 装得下的引用。"""
        cited = _enrich(result.get("citations") or [])
        kept, omitted = _fit_rows(cited, MAX_TOOL_RESULT_CHARS - answer_limit - 220)
        return json.dumps({
            "answer": _clip(result.get("answer") or "", answer_limit),
            "citations": kept,
            "omitted_citations": omitted,
        }, ensure_ascii=False)

    @tool
    def summarize_materials(filename: str = "") -> str:
        """生成文件级结构化摘要（标题/部门/主题/风险/关键段落引用）。filename 可用逗号分隔多份。"""
        docs = _match_docs(documents, filename)[:MAX_FILES_PER_CALL]
        if not docs:
            return _tool_error(f"未找到文件「{filename}」，可先用 list_materials 确认文件名")
        return _cited_result(assistant_router.summarize_files("", docs, ctx.classify_map))

    @tool
    def compare_materials(filename: str = "") -> str:
        """对比多份材料的部门/主题/文号/日期/金额差异。filename 用逗号点名要对比的两三份；留空则对比范围内全部。"""
        docs = _match_docs(documents, filename)[:MAX_FILES_PER_CALL]
        if len(docs) < 2:
            return _tool_error("至少需要 2 份材料才能对比；用逗号分隔文件名，如 filename=\"A.pdf,B.pdf\"")
        return _cited_result(assistant_router.compare_files("", docs, ctx.classify_map))

    @tool
    def check_completeness() -> str:
        """检查当前材料包的审批要件完整性，返回已匹配/缺失要件与建议。"""
        if ctx.completeness_fn is None:
            return _tool_error("当前上下文未提供要件完整性检查能力")
        completeness = ctx.completeness_fn(documents, ctx.classify_map)
        explained = assistant.explain_missing(completeness)
        return json.dumps({
            "available": bool(explained.get("available")),
            "profile": explained.get("profile", ""),
            "matched": explained.get("matched", 0),
            "required": explained.get("required", 0),
            "missing": [item.get("name", "") for item in explained.get("missing") or []],
            "suggestion": _clip(explained.get("suggestion") or "", 600),
            "note": "要件清单由规则比对得出，没有原文出处，这部分结论不需要标引用编号",
        }, ensure_ascii=False)

    return [list_materials, search_materials, extract_fields, summarize_materials,
            compare_materials, check_completeness]


TOOL_NAMES = ("list_materials", "search_materials", "extract_fields",
              "summarize_materials", "compare_materials", "check_completeness")


SYSTEM_PROMPT = """你是政务材料审查助手，只能通过调用工具了解材料内容，不能凭记忆或常识编造。

规则：
1. 需要事实时先调工具：不确定有哪些文件就调 list_materials；查内容用 search_materials；
   文件名和 list_materials 的 classify_ 标签都不是内容——问主题、时间、金额、名单、要求
   这类正文信息，只看文件名答不了，必须再调 search_materials 或 extract_fields 取证；
   要部门/文号/日期/金额/项目名用 extract_fields（带 filename 才返回可引用的原文，
   不带 filename 只有无引用的概览）；要整体概览用 summarize_materials；
   多份材料找差异用 compare_materials（用逗号点名文件名，如 "A.png,B.png"）；
   问要件是否齐全用 check_completeness。
2. 问题里问了几件事就取几次证据：不能只查第一件事就作答；也不要把下一步留给用户——
   不能回答「建议调用某工具」「您可以进一步查询」「请提供关键词」，你自己就是调用工具的人；
   更不能说「我将使用某工具，请稍等」然后停住——说了就当场调；
   信息不够就继续调工具，直到能回答或确认材料里没有依据。
3. 引用编号只能用工具返回值里真实出现过的 id（形如 [c3]），不能自己编、也不能借用别的
   文件的编号；list_materials 与 check_completeness 的结果没有编号，这两类结论不标引用。
   来自正文的每句结论都要紧跟一个 [cN]，不标就等于没依据；没带引用的内容不要写。
4. 数字、日期、金额、文号一律照抄工具返回值原文，不得改写、换算或推断；本轮工具没返回过的
   文号/金额/日期一个都不能写，凭印象补的号比不答更糟。
5. 工具没有给出依据时，直接回答「现有材料中没有足够依据」，并说明还缺什么，不要猜。
6. 回答控制在 200 字以内，可用分点；不要整段照抄原文。
7. 只做分析与建议，不修改、不归档任何数据。"""

# 7B 模型常犯的「只说不做」：把下一步动作写成给用户的建议然后停住。
# 与下面的「取值无依据」一起构成顶回去重答的两种情形，共用 CITY_AGENT_MAX_NUDGES 预算。
# 只认「让用户去查」的措辞。「建议补充X」「还缺X材料」是要件核对的正常产出，不能算偷懒。
_DEFER_RE = re.compile(
    r"(建议(您|你)?(可以|直接|分别|进一步)?(使用|调用|查看|检查|核对|查询|检索|搜索)"
    r"|请(先|进一步|您进一步)?(使用|调用|查看|检查|核对|查询|检索|搜索)"
    r"|需要(进一步|再)?(确认|核实|查询)"
    r"|可(以)?(进一步|再)(使用|调用|查看|查询)"
    r"|您可以"
    # 「请提供关键词以便定位」＝把取证推回用户；不匹配「请补充申请表」这类要件建议
    r"|请(您|你)?(先|进一步)?(提供|告知|确认|明确)[^。！？]{0,20}(关键词|信息|页码|范围|文件名)"
    # 「我将使用某工具，请稍等」然后停住：7B 常见的空转
    r"|我(将|会)[^。！？]{0,20}(工具|search_materials|extract_fields|summarize_materials)"
    r"|需要?(进一步|再)(查询|检索|搜索)"
    r"|请稍等)")
NUDGE_PROMPT = ("不要把动作留给用户：你自己就是调用工具的人，用户看不到工具。"
                "现在直接调用合适的工具补齐依据再回答；材料里确实没有依据时，明确说明缺什么。"
                "已经有依据的那部分结论保留原样，不要因为一句没依据就把整段删空。")
CLAIM_NUDGE_PROMPT = ("你写的这些具体取值在本轮工具返回的原文里找不到依据：{claims}。"
                      "本轮继续由你自己调用 search_materials 或 extract_fields（带 filename）"
                      "拿到原文出处后照抄，或者删掉它们回答「现有材料中没有足够依据」；"
                      "不要让用户去查，也不要凭记忆补。")


def _nudge_prompt(answer: str, evidence: str) -> str:
    """两类必须顶回去的答复：把动作留给用户 / 写出工具里没有的取值。"""
    if _DEFER_RE.search(answer or ""):
        return NUDGE_PROMPT
    claims = _unsupported_claims(answer, evidence)
    if claims:
        return CLAIM_NUDGE_PROMPT.format(claims="、".join(claims[:6]))
    return ""


# Ollama 的 OpenAI 兼容层偶发把工具调用解析失败：控制令牌漏进正文，`tool_calls` 是空的，
# 于是整轮在「iton\n{"name": "list_materials"...}」这种乱码上停住（实测 10 题里 1 题）。
_CONTROL_TOKEN_RE = re.compile(r"</?\s*(?:tool_call|tool_response|function_call)\s*>", re.IGNORECASE)


def _leaked_tool_call(text: str) -> bool:
    s = str(text or "")
    return bool(_CONTROL_TOKEN_RE.search(s)) or (
        '"name"' in s and any(name in s for name in TOOL_NAMES)
    )


def drop_leaked_call(answer: str) -> tuple[str, str]:
    """剥掉漏进正文的工具调用乱码，返回 ``(可展示的答案, 错误说明)``。

    整段都是乱码时宁可返回空——把 ``"}`` 之类的碎片显示在助手气泡里，比承认这次没答上更糟。
    """
    if not _leaked_tool_call(answer):
        return answer, ""
    note = "模型返回的工具调用格式损坏（本机 Ollama 偶发），乱码部分已丢弃"
    head = _CONTROL_TOKEN_RE.split(str(answer), maxsplit=1)[0]
    head = re.split(r'\{\s*"{1,2}name', head, maxsplit=1)[0].strip()
    # 按汉字计数：拉丁碎片（如 "iton"）留下也没用，六个汉字才算一句可展示的结论
    if len(re.findall(r"[\u4e00-\u9fa5]", head)) >= 6 and not any(n in head for n in TOOL_NAMES):
        return head, note
    return "", note


# --------------------------------------------------------------------------- #
# 图
# --------------------------------------------------------------------------- #
class FallbackChatModel:
    """主模型（云端）失败时自动切本机 Qwen，回退状态共享给 :func:`run_agent`。

    首次失败后本轮不再重试主模型：云端不可达时每一步都等一次超时，
    6 步会把一次问答拖到十几分钟；回退状态记在共享 dict 里，结果与审计都能看到。
    """

    def __init__(self, primary: Any, fallback: Any, state: dict | None = None):
        self.primary = primary
        self.fallback = fallback
        self.state = state if state is not None else {"used": False, "reason": ""}

    def bind_tools(self, tools):
        primary = self.primary.bind_tools(tools) if self.primary is not None else None
        return FallbackChatModel(primary, self.fallback.bind_tools(tools), self.state)

    def invoke(self, messages, **kwargs):
        if self.primary is not None and not self.state.get("used"):
            try:
                return self.primary.invoke(messages, **kwargs)
            except Exception as exc:
                self.state.update(
                    used=True, reason=f"{type(exc).__name__}: {exc}"[:300])
        return self.fallback.invoke(messages, **kwargs)


def _openai_model(deps: dict, cfg: dict, model: str, base_url: str, api_key: str):
    return deps["ChatOpenAI"](
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=0,
        timeout=cfg["timeout"],
        max_retries=1,
        http_client=httpx.Client(
            trust_env=not llm.is_local_url(base_url), timeout=cfg["timeout"]),
    )


def build_model():
    """构造 OpenAI 兼容模型客户端（默认本机 Ollama；云端失败回退本机）。"""
    deps = _optional_imports()
    if deps is None:  # pragma: no cover
        raise AgentUnavailable("langchain-openai 不可用")
    cfg = config()
    primary = (_openai_model(deps, cfg, cfg["model"], cfg["base_url"], cfg["api_key"])
               if cfg["primary_ready"] else None)
    if cfg["fallback_enabled"]:
        fallback = _openai_model(deps, cfg, cfg["fallback_model"],
                                 cfg["fallback_base_url"], "ollama")
        return FallbackChatModel(primary, fallback) if primary is not None else fallback
    if primary is None:
        raise AgentUnavailable("未配置可用的模型端点（缺少 API Key 且未开启本地回退）")
    return primary


def run_agent(
    question: str,
    ctx: AgentContext,
    model: Any | None = None,
) -> dict[str, Any]:
    """跑一轮 Agent 问答，返回 ``answer / citations / trace / steps / grounded``。

    多轮追问由调用方先用 ``conversation.resolve`` 改写成自包含问题——与主链路同一套做法，
    好处是模型这边永远只有一条用户消息，省下的是本机 7B 最稀缺的上下文预算。

    ``model`` 可注入（评测与单测用假模型）；缺省时按环境变量构造。
    """
    started = time.perf_counter()
    question = str(question or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    deps = _optional_imports()
    if deps is None:  # pragma: no cover
        raise AgentUnavailable("langgraph / langchain 不可用")

    registry = CitationRegistry()
    tools = build_tools(ctx, registry)
    chat = model or build_model()
    bound = chat.bind_tools(tools)
    by_name = {tool.name: tool for tool in tools}
    evidence: list[str] = []  # 本轮工具返回的原文（未截断），用于核对回答里的具体取值
    cfg = config()
    max_steps = cfg["max_steps"]
    keep = cfg["keep_tool_results"]
    max_nudges = cfg["max_nudges"]

    # 函数式 TypedDict：注解必须是真对象。类体内写 Annotated[list, add_messages] 会被
    # `from __future__ import annotations` 变成字符串，langgraph 的 get_type_hints
    # 在局部作用域里解析不到 add_messages。
    state_schema = TypedDict("MaterialAgentState", {
        "messages": Annotated[list, deps["add_messages"]],
        "steps": int,
        "nudges": int,
        "trace": list[dict],
    })

    def call_model(state: dict) -> dict:
        view = _model_view(state["messages"], keep, deps["ToolMessage"])
        out: list = []
        invokes = 0
        # 顶回去重答：只说不做、或写出工具里没有的文号/金额/日期。预算有限，避免来回拉锯。
        while True:
            out.append(bound.invoke(view + out))
            invokes += 1
            last = out[-1]
            if (getattr(last, "tool_calls", None)
                    or state["nudges"] + invokes - 1 >= max_nudges
                    or state["steps"] + invokes >= max_steps):
                break
            text = _content_text(last)
            if _leaked_tool_call(text):
                out.append(deps["HumanMessage"](content=(
                    "上一条回复里的工具调用格式损坏了，系统没有执行它。"
                    "现在重新发起这次工具调用，不要在正文里输出工具调用的文字或 XML 标记；"
                    "确实不需要工具时，直接给出结论。")))
                continue
            prompt = _nudge_prompt(text, "".join(evidence))
            if not prompt:
                break
            out.append(deps["HumanMessage"](content=prompt))
        return {
            "messages": out,
            "steps": state["steps"] + invokes,
            "nudges": state["nudges"] + invokes - 1,
        }

    def run_tools(state: dict) -> dict:
        last = state["messages"][-1]
        updates: list = []
        trace = list(state["trace"])
        for call in getattr(last, "tool_calls", []) or []:
            name = str(call.get("name") or "")
            args = dict(call.get("args") or {})
            tool_obj = by_name.get(name)
            began = time.perf_counter()
            before = len(registry.items)
            if tool_obj is None:
                payload = json.dumps({"error": f"未知工具 {name}"}, ensure_ascii=False)
            else:
                try:
                    payload = str(tool_obj.invoke(args) or "")
                except Exception as exc:  # 工具异常不拖垮整轮问答
                    payload = json.dumps(
                        {"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
            elapsed = round((time.perf_counter() - began) * 1000, 1)
            evidence.append(payload)
            trace.append({
                "step": len(trace) + 1,
                "tool": name,
                "args": args,
                "elapsed_ms": elapsed,
                "result_chars": len(payload),
                "citation_ids": [item["id"] for item in registry.items[before:]],
                "error": _tool_error_message(payload),
            })
            updates.append(deps["ToolMessage"](
                content=_payload_for_model(payload),
                tool_call_id=str(call.get("id") or name),
                name=name))
        return {"messages": updates, "trace": trace}

    def route(state: dict) -> str:
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None) and state["steps"] < max_steps:
            return "tools"
        return deps["END"]

    graph = deps["StateGraph"](state_schema)
    graph.add_node("agent", call_model)
    graph.add_node("tools", run_tools)
    graph.add_edge(deps["START"], "agent")
    graph.add_conditional_edges("agent", route, {"tools": "tools", deps["END"]: deps["END"]})
    graph.add_edge("tools", "agent")
    app = graph.compile()

    messages = [
        deps["SystemMessage"](content=SYSTEM_PROMPT),
        deps["HumanMessage"](content=question[:1000]),
    ]

    state_trace: list[dict] = []
    steps_used = 0
    nudges = 0
    answer = ""
    error = ""
    try:
        final = app.invoke({"messages": messages, "steps": 0, "nudges": 0, "trace": []})
        state_trace = final.get("trace") or []
        steps_used = int(final.get("steps") or 0)
        nudges = int(final.get("nudges") or 0)
        last_message = final["messages"][-1] if final.get("messages") else None
        # 只有模型消息才是答案：纠正预算用完时末尾可能是我们插进去的提示语，别展示给用户
        answer = (_clip(_content_text(last_message), 4000)
                  if getattr(last_message, "type", "") == "ai" else "")
        truncated = bool(
            getattr(last_message, "tool_calls", None)) and steps_used >= max_steps
        if truncated and not answer.strip():
            # 步数用尽时模型可能还挂在工具调用上：收口一次「无工具」作答，避免返回空答案
            reply = chat.invoke(_model_view(final["messages"], keep, deps["ToolMessage"]) + [
                deps["HumanMessage"](
                    content="已达最大工具轮次，不要再调用工具，只依据已有工具结果直接回答。")])
            answer = _clip(_content_text(reply), 4000)
        if truncated:
            error = "已达最大工具轮次，答案可能不完整"
    except Exception as exc:  # pragma: no cover - 取决于模型端点可用性
        # 与 RAG 主链路同一口径：给可展示的降级结果并留审计，不把 500 丢给前端
        error = f"模型调用失败：{type(exc).__name__}: {exc}"

    answer, leak_error = drop_leaked_call(answer)
    if leak_error:
        error = error or leak_error
    if not answer.strip() and not error:
        error = "本轮模型没有给出可展示的结论"
    answer, used, invented = registry.sanitize(answer)
    auto_attached = False
    if not used and registry.items:
        # 实测 7B 经常不写 [cN]（哪怕证据齐全）。答案只可能来自本轮工具结果，所以把本轮
        # 取证到的证据附上：引用照样可点回原图，但界面标成「本轮取证」，不谎称模型逐句引用。
        used = registry.items[:MAX_AUTO_CITATIONS]
        auto_attached = True
    # 纠正预算用完后仍查无实据的取值：不静默删除（删了句子就断了），交给界面标红 + 评测计数
    unsupported = _unsupported_claims(answer, "".join(evidence))
    fallback_state = getattr(chat, "state", None) or {}
    fell_back = bool(fallback_state.get("used"))
    return {
        "question": question,
        "answer": answer,
        "grounded": bool(used),
        "citations": used,
        "auto_attached_citations": auto_attached,
        "invented_citations": invented,
        "unsupported_claims": unsupported,
        "trace": state_trace,
        "steps": steps_used,
        "tool_calls": len(state_trace),
        "nudges": nudges,
        "route": "agent",
        "retrieval_mode": "agent_tools",
        "degraded": bool(error),
        "error": error,
        # 回退后如实报告真正作答的模型：审计不能把本地 Qwen 的回答记成云端
        "model": cfg["fallback_model"] if fell_back else cfg["model"],
        "primary_model": cfg["model"],
        "provider": cfg.get("provider", ""),
        "fallback_used": fell_back,
        "fallback_reason": str(fallback_state.get("reason") or ""),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "scope": ctx.scope,
        "task_id": ctx.task_id,
    }


def status() -> dict[str, Any]:
    """Agent 状态（供 UI 展示；不含密钥与完整地址）。"""
    cfg = config()
    ok, reason = available()
    return {
        "enabled": cfg["enabled"],
        "ready": ok,
        "reason": reason,
        "provider": cfg.get("provider", ""),
        "model": cfg["model"],
        "endpoint": cfg["base_url"],
        "local_only": llm.is_local_url(cfg["base_url"]),
        "fallback_enabled": cfg.get("fallback_enabled", False),
        "fallback_model": (cfg.get("fallback_model", "")
                           if cfg.get("fallback_enabled") else ""),
        "max_steps": cfg["max_steps"],
        "keep_tool_results": cfg["keep_tool_results"],
        "tools": list(TOOL_NAMES),
    }
