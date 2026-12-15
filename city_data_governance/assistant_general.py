"""AI 助手「通用回答」通道：模板题库 + 受控 LLM，与带引用的材料回答严格分开。

用户决策（2026-11-14）：题库里有的（打招呼等）只用固定模板；其余与材料无关的问题
交给 LLM 自己思考后回答。因此通用 LLM **默认开启**，但：

- 不检索任何材料、不注入证据、不产生引用；
- 返回 ``answer_channel="general"`` / ``grounded=false``，前端用独立标签和中性卡片渲染；
- 云端 provider 下用户输入会出本机，但材料原文不会（因为压根没检索）——边界写在
  ``docs/AI助手通用问答与易用性-使用说明.md``；
- 关掉 ``CITY_ASSISTANT_GENERAL`` 可一键回到「纯材料问答」旧行为；
- 关掉 ``CITY_ASSISTANT_GENERAL_LLM`` 则 simple 只给固定兜底，不调用模型。

模板回复刻意不吹没实现的能力，也不假装读过材料。
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable

from . import assistant_intent, llm

TEMPLATES: dict[str, str] = {
    "greeting": (
        "你好！我是这个平台的 AI 助手。\n"
        "想查材料里的内容，先点选一份材料，再问金额、日期、文号、缺了哪些审批要件；"
        "也可以直接问我这个平台怎么用。"
    ),
    "thanks": (
        "不客气。材料类回答会附上原文出处，点「查看原图」就能回到材料里核对；"
        "有追问直接接着问就行。"
    ),
    "bye": "好的，随时回来。最近问答会留在左栏，点一下可以把原问题填回输入框。",
    "help": (
        "我能做两类事：\n"
        "1. 材料问答（重点）：选中一份材料后，可以问金额、日期、文号、审批要件缺项、"
        "摘要、跨材料对比；答案带原文引用，可点回原图核对。\n"
        "2. 通用问答：打招呼、平台用法、简单常识，界面会明确标「通用回答」，"
        "没有材料依据，不能当作复核结论。\n"
        "我只读材料，不会修改或归档任何文件。"
    ),
}

LLM_DISABLED = (
    "这个问题目前只能回答打招呼和平台用法。通用问答的模型能力已关闭；"
    "材料相关的问题请先选一份材料，我可以带原文出处回答。"
)
LLM_FAILED = (
    "通用问题暂时答不上来（模型不可用）。材料相关的问题仍可正常使用，"
    "选一份材料后我会给出带原文出处的回答。"
)

GENERAL_PROMPT = """你是「城市治理材料智能审查平台」里的 AI 助手。
现在用户在问一个与平台材料无关的通用问题。请遵守：

1. 用简体中文，简洁、友好、直接；必要时可以先简要说明思路，再给结论。
2. 只回答这个通用问题。不要假装查阅了任何文件、页码或编号，不要编造数据、引用或出处。
3. 不确定的地方明确说明不确定，不要猜测或补全。
4. 不要声称自己能修改、归档、审批材料；这个助手是只读的。
5. 不要输出引用编号（如 [1]），不要使用 Markdown 代码块。
"""


def _truthy(raw: str | None, default: bool = True) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def general_enabled() -> bool:
    """总开关：关掉后意图分流整体停用，行为与改版前完全一致（可回滚）。"""
    return _truthy(os.environ.get("CITY_ASSISTANT_GENERAL"), True)


def general_llm_enabled() -> bool:
    """非题库的通用问题是否交给 LLM（用户决定默认开启）。"""
    return _truthy(os.environ.get("CITY_ASSISTANT_GENERAL_LLM"), True)


def _base(kind: str, question: str, started: float) -> dict[str, Any]:
    return {
        "question": question,
        "answer": "",
        "citations": [],
        "evidence": [],
        "grounded": False,
        "degraded": False,
        "error": "",
        "retrieval_mode": "none",
        "model": "",
        "provider": "",
        "primary_model": "",
        "fallback": False,
        "fallback_reason": "",
        "route": f"general:{kind}",
        "answer_channel": "general",
        "general_kind": kind,
        "prompt_version": "",
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def answer(
    question: str,
    kind: str,
    chat_fn: Callable[[list[dict]], str] | None = None,
) -> dict[str, Any]:
    """生成一条通用回答，返回与 ``AskResult`` 兼容的结构（但不含任何引用）。"""
    started = time.perf_counter()
    q = str(question or "").strip()
    result = _base(kind if kind in assistant_intent.KINDS else "simple", q, started)

    if kind in assistant_intent.TEMPLATE_KINDS:
        result["answer"] = TEMPLATES[kind]
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result

    if not general_llm_enabled():
        result["answer"] = LLM_DISABLED
        result["degraded"] = True
        result["error"] = "通用 LLM 已关闭（CITY_ASSISTANT_GENERAL_LLM=0）"
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result

    meta: dict[str, Any] = {}
    try:
        messages = [
            {"role": "system", "content": GENERAL_PROMPT},
            {"role": "user", "content": q[:500]},
        ]
        if chat_fn is not None:
            text = chat_fn(messages)
        else:
            text = llm.chat(messages, temperature=0.3, meta_out=meta)
        result["answer"] = str(text or "").strip() or LLM_FAILED
        if result["answer"] == LLM_FAILED:
            result["degraded"] = True
        result["model"] = str(meta.get("model") or llm.config().get("chat_model") or "")
        result["provider"] = str(meta.get("provider") or llm.config().get("provider") or "")
        result["primary_model"] = str(meta.get("primary_model") or result["model"])
        result["fallback"] = bool(meta.get("fallback"))
        result["fallback_reason"] = str(meta.get("fallback_reason") or "")
    except Exception as exc:  # 通用通道任何失败都不能影响材料问答主流程
        result["answer"] = LLM_FAILED
        result["degraded"] = True
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result
