"""AI 助手意图分流：把「与材料无关的通用问题」和「材料问答」分开。

设计取舍（2026-11-14）：
- **纯规则、零模型、零 I/O**：可解释、可单测、零延迟，且误判方向可控。
  7B 模型做意图分类容易把「这份材料的金额是多少」判成闲聊，风险不可接受。
- **fail-safe**：判不准、有材料线索、处在材料追问里，一律 ``material``。
  宁可拒答，也不能让一句通用生成冒充带引用的材料结论。
- 服务端判定，不接受客户端传 channel，避免伪造跳过证据约束。

模板题库命中（问候/致谢/告别/用法）走固定回复；其余与材料无关的问题走受控 LLM；
所有 material 问题保持原有链路一行不改。
"""
from __future__ import annotations

import re
from typing import Any

# 模板题库：整句短匹配，避免「你好，帮我看这份通知」被当成问候。
_GREETING = re.compile(r"^(你好|您好|嗨|哈喽|hello|hi|早上好|下午好|晚上好|在吗|在不在|有人吗)[\s!！。,.~～?？]*$", re.I)
_THANKS = re.compile(r"^(谢谢|多谢|感谢|thanks|thank you|辛苦了|好的谢谢)[\s!！。,.~～]*$", re.I)
_BYE = re.compile(r"^(再见|拜拜|bye|下次聊|先走了)[\s!！。,.~～]*$", re.I)
_HELP = re.compile(
    r"^(你能做什么|你能干什么|你会什么|你有什么功能|你是谁|介绍一下你自己|怎么用|怎么使用|"
    r"怎么上传|怎么上传材料|如何上传|什么是\s*ocr|什么是材料包|材料包是什么|帮助|help|使用说明)[\s?？!！。]*$",
    re.I,
)

# 材料线索：命中即强制材料通道。覆盖字段、要件、跨材料清单与摘要类问法。
# 「怎么上传材料」「你能做什么」由上面的题库先精确匹配，不会被这里截走。
_MATERIAL_CLUES = re.compile(
    r"这份|那批|这批|材料|文件|文档|附件|文号|金额|预算|日期|成文|落款|缺项|要件|"
    r"项目名|发文|印章|表格|单元格|第\s*.{1,3}\s*页|页码|原文|引用|证据|"
    r"对比|比较|哪些材料|哪份|总结|摘要|概括|讲了什么|主要内容|"
    r"分类|风险|归档|复核|ocr|任务\s*id|\[\s*\d+\s*\]|金额最高|最早提到|"
    # 「有没有提到 X」「是否载明 X」是查材料里有没有该事实，属于典型拒答题。
    # 少了这组规则会被判成通用问题，让 LLM 自由补全材料里根本没有的内容。
    r"有没有提到|有没有写|有没有载明|是否提到|是否写明|是否载明|是否包含|提到了吗|载明|注明",
    re.I,
)

TEMPLATE_KINDS = frozenset({"greeting", "thanks", "bye", "help"})
KINDS = TEMPLATE_KINDS | frozenset({"simple", "material"})


def _last_route(history: list[dict[str, Any]] | None) -> str:
    if not history:
        return ""
    last = history[-1] if isinstance(history[-1], dict) else {}
    return str(last.get("route") or last.get("channel") or "")


def classify(question: str, history: list[dict[str, Any]] | None = None) -> str:
    """返回 ``greeting`` / ``thanks`` / ``bye`` / ``help`` / ``simple`` / ``material``。

    任何异常都返回 ``material``，保证主链路永远优先。
    """
    try:
        q = str(question or "").strip()
        if not q:
            return "material"
        # 1. 模板题库优先（整句短匹配，不受材料关键词影响）
        if len(q) <= 24:
            if _GREETING.match(q):
                return "greeting"
            if _THANKS.match(q):
                return "thanks"
            if _BYE.match(q):
                return "bye"
            if _HELP.match(q):
                return "help"
        # 2. 材料线索强制走材料通道
        if _MATERIAL_CLUES.search(q):
            return "material"
        # 3. 处在材料追问里，除非上一轮明确是通用回答，否则仍按材料处理
        last_route = _last_route(history)
        if history and not last_route.startswith("general:"):
            return "material"
        # 4. 其余与材料无关的问题交给受控 LLM
        return "simple"
    except Exception:
        return "material"
