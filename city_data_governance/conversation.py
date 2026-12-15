"""P4 第五步：同一任务内的多轮追问（确定性改写，不引入会话数据库）。

设计取舍：

- **不把整段历史塞给 7B**：上下文越长越容易跑偏，而且引用编号会串。
  这里只在本地把「那日期呢 / 第二份呢 / 它的金额是多少」改写成自包含问题，
  再交给原有的结构化路由或 RAG —— 下游完全无感知。
- **不落库**：历史由客户端携带（最近若干轮），服务端无状态，重启不丢会话语义。
- **可解释**：返回 ``rewritten/reason/focus_filename``，审计能看出这轮是追问改写。

改写覆盖四类指代：

1. 省略字段：「那日期呢？」→「《材料》的成文日期是多少？」
2. 序数指代：「第二份呢？」→ 上一轮材料清单里的第 2 份
3. 代词指代：「它的金额是多少？」→ 把「它」换成上一轮聚焦的材料
4. 泛追问：「还有呢 / 具体一点」→ 追问上一轮问题并补充细节
"""
from __future__ import annotations

import re
from typing import Any

MAX_HISTORY = 6
MAX_ANSWER_IN_HISTORY = 600

# 字段口语 → 结构化路由字段名 + 追问措辞
FIELD_ALIASES: list[tuple[str, str, str]] = [
    ("项目名称", "project_name", "项目名称"),
    ("项目名", "project_name", "项目名称"),
    ("成文日期", "date", "成文日期"),
    ("发文日期", "date", "成文日期"),
    ("日期", "date", "成文日期"),
    ("时间", "date", "成文日期"),
    ("文号", "doc_number", "文号"),
    ("发文字号", "doc_number", "文号"),
    ("金额", "amount", "申请金额"),
    ("预算", "amount", "申请金额"),
    ("部门", "department", "发文部门"),
    ("发文单位", "department", "发文部门"),
    ("主题", "topic", "主题"),
]

_FIELD_ONLY_RE = re.compile(
    r"^(?:那|那么|还有|再|另外)?\s*"
    r"(?P<field>项目名称|项目名|成文日期|发文日期|日期|时间|文号|发文字号|金额|预算|部门|发文单位|主题)"
    r"\s*(?:呢|是多少|是什么|是啥|怎么样)?\s*[？?。]*$"
)
_ORDINAL_RE = re.compile(r"第(?P<num>[一二三四五六七八九十两\d]+)(?:份|个|页|条|家)")
_PRONOUN_RE = re.compile(r"它|该材料|该文件|这份材料|那份材料|上述材料|上面那份|前一份|这个材料")
_VAGUE_RE = re.compile(r"^(?:那|那么|还有|然后)?\s*(?:呢|还有呢|具体一点|详细一点|展开说说|再详细点|为什么|依据呢)[？?。]*$")
_FILE_REF_RE = re.compile(r"[《“\"]([^》”\"]{2,80})[》”\"]")

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _field_alias(text: str) -> tuple[str, str] | None:
    """返回 (字段键, 追问措辞)。"""
    for alias, key, label in FIELD_ALIASES:
        if text == alias:
            return key, label
    return None


def _ordinal(text: str) -> int | None:
    m = _ORDINAL_RE.search(text or "")
    if not m:
        return None
    raw = m.group("num")
    if raw.isdigit():
        return int(raw)
    if raw in _CN_NUM:
        return _CN_NUM[raw]
    if raw.startswith("十") and len(raw) == 2 and raw[1] in _CN_NUM:
        return 10 + _CN_NUM[raw[1]]
    if len(raw) == 2 and raw[0] in _CN_NUM and raw[1] == "十":
        return _CN_NUM[raw[0]] * 10
    return None


def normalize_history(raw: Any) -> list[dict]:
    """清洗客户端历史：最多 6 轮、字段截断、忽略空问题。"""
    turns: list[dict] = []
    for item in raw or []:
        if isinstance(item, str):
            question, answer = item, ""
        elif isinstance(item, dict):
            question = str(item.get("question") or "")
            answer = str(item.get("answer") or "")
        else:
            continue
        question = question.strip()
        if not question:
            continue
        files = [str(x) for x in (item.get("files") or []) if str(x).strip()] if isinstance(item, dict) else []
        turns.append({
            "question": question[:500],
            "answer": answer[:MAX_ANSWER_IN_HISTORY],
            "route": str(item.get("route") or "") if isinstance(item, dict) else "",
            "field": str(item.get("field") or "") if isinstance(item, dict) else "",
            "focus_filename": str(item.get("focus_filename") or "") if isinstance(item, dict) else "",
            "files": files[:30],
            "citations": [
                {"filename": str(c.get("filename") or ""), "block_id": str(c.get("block_id") or "")}
                for c in (item.get("citations") or [])[:8]
            ] if isinstance(item, dict) else [],
        })
    return turns[-MAX_HISTORY:]


def _focus_of_turn(turn: dict | None, filenames: list[str]) -> str:
    if not turn:
        return ""
    explicit = str(turn.get("focus_filename") or "")
    if explicit and (not filenames or explicit in filenames):
        return explicit
    # 上一轮只有一个引用 → 就是它
    cites = [c.get("filename") for c in turn.get("citations") or [] if c.get("filename")]
    unique = list(dict.fromkeys(cites))
    if len(unique) == 1 and (not filenames or unique[0] in filenames):
        return unique[0]
    # 上一轮问题里点名的文件
    for name in _FILE_REF_RE.findall(turn.get("question") or ""):
        if not filenames or name in filenames:
            return name
    return ""


def _field_of_turn(turn: dict | None) -> str:
    if not turn:
        return ""
    if turn.get("field"):
        return str(turn["field"])
    m = _FIELD_ONLY_RE.match(str(turn.get("question") or ""))
    if m:
        alias = _field_alias(m.group("field"))
        return alias[0] if alias else ""
    return ""


def _label(filename: str) -> str:
    return f"《{filename}》" if filename else "这份材料"


def resolve(question: str, history: Any, documents: list[dict]) -> dict:
    """把追问改写成自包含问题。

    返回 ``{question, original, rewritten, reason, focus_filename, field}``。
    ``question`` 可直接交给下游路由/RAG；未能识别时原样返回。
    """
    original = str(question or "").strip()
    turns = normalize_history(history)
    filenames = [str(d.get("filename") or "") for d in documents if d.get("filename")]
    last = turns[-1] if turns else None

    result = {
        "question": original,
        "original": original,
        "rewritten": False,
        "reason": "",
        "focus_filename": "",
        "field": "",
    }
    if not original or not last:
        return result

    focus = _focus_of_turn(last, filenames)
    prev_field = _field_of_turn(last)

    # 1) 省略字段：「那日期呢？」
    m = _FIELD_ONLY_RE.match(original)
    if m:
        alias = _field_alias(m.group("field"))
        if alias:
            field, label = alias
            target = focus or (last.get("focus_filename") or "")
            result.update({
                "question": f"{_label(target)}的{label}是多少？",
                "rewritten": True,
                "reason": "field_followup",
                "focus_filename": target,
                "field": field,
            })
            return result

    # 2) 序数指代：「第二份呢？」
    ordinal = _ordinal(original)
    if ordinal is not None and len(original) <= 16:
        pool = [name for name in (last.get("files") or []) if name] or filenames
        if 1 <= ordinal <= len(pool):
            target = pool[ordinal - 1]
            label = next((lab for _, key, lab in FIELD_ALIASES if key == prev_field), "关键信息")
            if prev_field:
                resolved = f"{_label(target)}的{label}是多少？"
            else:
                resolved = f"{_label(target)}的主要内容是什么？"
            result.update({
                "question": resolved,
                "rewritten": True,
                "reason": "ordinal_followup",
                "focus_filename": target,
                "field": prev_field,
            })
            return result

    # 3) 代词指代：「它的金额是多少？」
    if focus and _PRONOUN_RE.search(original):
        resolved = _PRONOUN_RE.sub(_label(focus), original, count=1)
        if not resolved.endswith(("？", "?")):
            resolved += "？"
        result.update({
            "question": resolved,
            "rewritten": True,
            "reason": "pronoun_followup",
            "focus_filename": focus,
            "field": prev_field,
        })
        return result

    # 4) 泛追问：「还有呢 / 具体一点」
    if _VAGUE_RE.match(original):
        base = str(last.get("question") or "").strip()
        if base:
            result.update({
                "question": f"{base}\n请补充更多细节，并注明依据。",
                "rewritten": True,
                "reason": "vague_followup",
                "focus_filename": focus,
                "field": prev_field,
            })
            return result

    # 5) 短问句且带字段词、无主语：「金额是多少？」在追问语境下继承材料
    if len(original) <= 20 and focus and re.search(r"金额|日期|文号|部门|项目名|主题", original) \
            and re.search(r"是多少|是什么|哪一天|什么时候", original):
        resolved = f"{_label(focus)}的{original.lstrip('那那么还有')}"
        result.update({
            "question": resolved,
            "rewritten": True,
            "reason": "implicit_subject",
            "focus_filename": focus,
            "field": prev_field,
        })
        return result

    return result
