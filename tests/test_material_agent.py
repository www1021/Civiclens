"""材料审查 Agent（LangGraph 工具链）单元测试。

全部用注入的假模型跑，不连 Ollama、不联网：考的是本模块自己的契约——
工具轨迹、引用注册表、幻觉护栏（自造编号 / 查无实据取值）、上下文预算、步数上限。
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage  # type: ignore

from city_data_governance import material_agent as ma


DOCS = [
    {
        "task_id": "t1",
        "filename": "通知.png",
        "source_filename": "通知.png",
        "page_number": 1,
        "blocks": [
            {"block_id": "l0", "text": "云川省政务服务和数据管理局", "bbox": [0, 0, 100, 20], "reading_order": 1},
            {"block_id": "l1", "text": "关于举办数据要素大赛的通知", "bbox": [0, 20, 100, 40], "reading_order": 2},
            {"block_id": "l2", "text": "预算安排 100 万元，用于基础设施建设。", "bbox": [0, 40, 100, 60], "reading_order": 3},
        ],
        "tables": [],
        "full_text": "云川省政务服务和数据管理局 关于举办数据要素大赛的通知 预算安排 100 万元",
    },
    {
        "task_id": "t2",
        "filename": "申报表.png",
        "source_filename": "申报表.png",
        "page_number": 1,
        "blocks": [
            {"block_id": "l0", "text": "申请单位：白鹭市综合服务中心", "bbox": [0, 0, 100, 20], "reading_order": 1},
            {"block_id": "l1", "text": "项目名称：云桥社区便民服务提升项目", "bbox": [0, 20, 100, 40], "reading_order": 2},
            {"block_id": "l2", "text": "申请金额：人民币52,000元", "bbox": [0, 40, 100, 60], "reading_order": 3},
        ],
        "tables": [],
        "full_text": "申请单位：白鹭市综合服务中心 项目名称：云桥社区便民服务提升项目 申请金额：人民币52,000元",
    },
]

CFG = {
    "enabled": True, "base_url": "http://127.0.0.1:11434/v1", "model": "fake-model",
    "api_key": "ollama", "max_steps": 6, "keep_tool_results": 2, "max_nudges": 2, "timeout": 30.0,
}


# 拼接出来，避免测试文件里出现完整的控制令牌文本
CALL_END = "</" + "tool_call>"


def ai_text(text: str) -> AIMessage:
    return AIMessage(content=text)


def ai_tool(name: str, args: dict, call_id: str = "call-1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}])


class ScriptedChat:
    """按脚本回放回复，并记录每次进模型的上下文（用于断言纠正提示确实发出去了）。"""

    def __init__(self, replies: list[BaseMessage]):
        self.replies = list(replies)
        self.contexts: list[list] = []
        self.bound_tools: list = []

    def bind_tools(self, tools):
        self.bound_tools = list(tools)
        return self

    def invoke(self, messages):
        self.contexts.append(list(messages))
        if not self.replies:
            return ai_text("脚本已用尽")
        return self.replies.pop(0)


def make_ctx(**kwargs) -> ma.AgentContext:
    return ma.AgentContext(
        documents=[dict(d) for d in DOCS],
        classify_map={"通知.png": {"department": "政务和数据", "topic_name": "赛事通知"}},
        task_id="t1",
        scope="task",
        completeness_fn=lambda docs, cmap: {"profile_name": "项目类", "matched_count": 1,
                                            "required_count": 3,
                                            "missing_items": [{"name": "申请表", "keywords": ["申请表"]},
                                                              {"name": "验收说明", "keywords": ["验收"]}],
                                            "overall_suggestion": "建议补充申请表、验收说明"},
        **kwargs,
    )


def run(question: str, replies: list[BaseMessage], cfg: dict | None = None, **ctx_kwargs) -> dict:
    chat = ScriptedChat(replies)
    with mock.patch.object(ma, "config", return_value={**(cfg or CFG)}):
        return ma.run_agent(question, make_ctx(**ctx_kwargs), model=chat), chat


# --------------------------------------------------------------------------- #
class ToolContractTests(unittest.TestCase):
    """工具层：引用编号、无引用工具、载荷预算。"""

    def setUp(self):
        self.registry = ma.CitationRegistry()
        self.tools = {t.name: t for t in ma.build_tools(make_ctx(), self.registry)}

    def _json(self, name: str, **args) -> dict:
        return json.loads(self.tools[name].invoke(args))

    def test_search_returns_citation_ids(self):
        payload = self._json("search_materials", query="预算")
        self.assertTrue(payload["hits"])
        self.assertTrue(all(h["id"].startswith("c") for h in payload["hits"]))
        self.assertEqual(len(self.registry.items), len(payload["hits"]))

    def test_search_limit_has_a_floor(self):
        """模型传 limit=1「只确认一下」时，多事实问题会缺证据：下限抬到 3。"""
        seen: list = []
        real = ma.retrieval.retrieve

        def spy(docs, query, **kwargs):
            seen.append(kwargs.get("limit"))
            return real(docs, query, **kwargs)

        with mock.patch.object(ma.retrieval, "retrieve", side_effect=spy):
            self._json("search_materials", query="预算", limit=1)
        self.assertEqual(seen, [3])

    def test_list_materials_carries_no_citations(self):
        payload = self._json("list_materials")
        self.assertGreaterEqual(payload["count"], 2)
        self.assertEqual(self.registry.items, [])
        # 分类标签必须带 classify_ 前缀：叫 topic_name/department 时，7B 会把类别名当成
        # 「大赛主题」「发文单位」直接作答（评测里 4/10 题栽在这上面）
        rows = payload["materials"]
        self.assertTrue(rows)
        for row in rows:
            self.assertFalse({"department", "topic_name", "risk_level"} & set(row))
        self.assertIn("不是正文", payload["note"])

    def test_extract_fields_overview_has_no_citations_but_named_does(self):
        self._json("extract_fields", filename="")
        self.assertEqual(self.registry.items, [])
        payload = self._json("extract_fields", filename="申报表.png")
        self.assertTrue(payload["fields"])
        self.assertTrue(any(i["id"].startswith("c") for i in self.registry.items))

    def test_compare_accepts_multiple_filenames(self):
        payload = self._json("compare_materials", filename="通知.png,申报表.png")
        self.assertNotIn("error", payload)
        self.assertIn("answer", payload)

    def test_completeness_uses_injected_fn(self):
        payload = self._json("check_completeness")
        self.assertEqual(payload["missing"], ["申请表", "验收说明"])
        self.assertIn("note", payload)

    def test_payload_within_context_budget(self):
        """每个工具的返回都必须受控：端点不认 num_ctx，超长会被从系统提示那头截掉。"""
        variants = {
            "list_materials": [{}],
            "search_materials": [{"query": "通知"}, {"query": "预算"}, {"query": "社区便民服务"}],
            "extract_fields": [{}, {"filename": "通知.png"}, {"filename": "通知.png,申报表.png"}],
            "summarize_materials": [{}],
            "compare_materials": [{}, {"filename": "通知.png,申报表.png"}],
            "check_completeness": [{}],
        }
        for name, calls in variants.items():
            for args in calls:
                payload = self.tools[name].invoke(args)
                self.assertLessEqual(
                    len(payload), ma.MAX_TOOL_RESULT_CHARS + 200,
                    msg=f"{name}({args}) 载荷 {len(payload)} 字，超出预算")

    def test_unknown_filename_reports_error_not_crash(self):
        payload = self._json("extract_fields", filename="不存在.png")
        self.assertIn("error", payload)

    def test_guessed_extension_still_matches(self):
        """模型常把 ``…通知.pdf`` 写成 ``通知.png``：扩展名猜错也要能命中，不能报「找不到文件」。"""
        payload = self._json("summarize_materials", filename="申报表.jpeg")
        self.assertNotIn("error", payload)
        self.assertIn("answer", payload)


class AutoCitationTests(unittest.TestCase):
    """模型不标 [cN] 时的兜底：附上本轮取证，但明确标成自动附带。"""

    def test_evidence_attached_when_model_writes_no_cites(self):
        result, _ = run("预算是多少？", [
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("预算安排 100 万元。"),
        ])
        self.assertTrue(result["auto_attached_citations"])
        self.assertTrue(result["grounded"])
        self.assertEqual([c["id"] for c in result["citations"]], ["c1"])

    def test_model_cited_answer_is_not_marked_auto(self):
        result, _ = run("预算是多少？", [
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("预算安排 100 万元。[c1]"),
        ])
        self.assertFalse(result["auto_attached_citations"])

    def test_list_only_answer_stays_ungrounded(self):
        """只调了没有原文引用的工具时不能凭空长出引用。"""
        result, _ = run("有几份材料？", [
            ai_tool("list_materials", {}),
            ai_text("一共两份材料。"),
        ])
        self.assertEqual(result["citations"], [])
        self.assertFalse(result["grounded"])
        self.assertFalse(result["auto_attached_citations"])


class RegistryTests(unittest.TestCase):
    def test_dedup_and_select_order(self):
        registry = ma.CitationRegistry()
        raw = {"task_id": "t1", "filename": "a.png", "block_id": "l1", "page": 1, "text": "甲"}
        first = registry.register(raw)
        again = registry.register(dict(raw))
        self.assertEqual(first, again)
        second = registry.register({"task_id": "t1", "filename": "a.png",
                                    "block_id": "l2", "page": 1, "text": "乙"})
        self.assertEqual(second, "c2")
        self.assertEqual([c["id"] for c in registry.select(f"结论一[{second}] 结论二[{first}]")],
                         ["c2", "c1"])

    def test_sanitize_drops_invented_ids(self):
        registry = ma.CitationRegistry()
        registry.register({"task_id": "t1", "filename": "a.png", "block_id": "l1",
                           "page": 1, "text": "甲"})
        cleaned, used, invented = registry.sanitize("真实[c1]，编造[c9] 与 [l3]")
        self.assertEqual(cleaned, "真实[c1]，编造 与 [l3]")
        self.assertEqual([c["id"] for c in used], ["c1"])
        self.assertEqual(invented, ["c9"])


class ClaimGuardTests(unittest.TestCase):
    """幻觉护栏：回答里的文号/金额/日期必须能在本轮工具原文里找到。"""

    EVIDENCE = "粤政数〔2026〕15 号 申请金额：人民币52,000元 申报日期：2026年1月1日 不少于 100 项"

    def test_flags_invented_doc_number(self):
        self.assertEqual(
            ma._unsupported_claims("文号为粤政数〔2023〕123号。", self.EVIDENCE),
            ["粤政数〔2023〕123号"])

    def test_flags_unit_conversion(self):
        self.assertEqual(ma._unsupported_claims("金额为5.2万元。", self.EVIDENCE), ["5.2万元"])

    def test_accepts_quoted_values(self):
        self.assertEqual(ma._unsupported_claims("粤政数〔2026〕15 号，金额人民币52,000元。",
                                                self.EVIDENCE), [])

    def test_ignores_plain_numbers(self):
        self.assertEqual(ma._unsupported_claims("共 54 页，涉及 100 项方案，覆盖 2024—2026 年。",
                                                self.EVIDENCE), [])

    def test_no_evidence_means_every_claim_unsupported(self):
        self.assertTrue(ma._unsupported_claims("申报日期 2026年1月1日", ""))

    def test_defer_regex_rejects_handoff_but_not_findings(self):
        self.assertTrue(ma._DEFER_RE.search("请进一步使用 search_materials 查询。"))
        self.assertTrue(ma._DEFER_RE.search("具体日期需要进一步确认。"))
        self.assertTrue(ma._DEFER_RE.search("要了解具体赛道名称，建议进一步查询相关文件。"))
        self.assertTrue(ma._DEFER_RE.search("请进一步提供关键词或具体信息以便定位。"))
        self.assertTrue(ma._DEFER_RE.search("我将使用 `search_materials` 工具来查找。请稍等。"))
        self.assertFalse(ma._DEFER_RE.search("还缺申请表。建议补充申请表、验收说明。"))
        self.assertFalse(ma._DEFER_RE.search("建议补充盖章版扫描件。"))
        self.assertFalse(ma._DEFER_RE.search("发文单位是云川省政务服务和数据管理局。"))


class AgentLoopTests(unittest.TestCase):
    """图执行层：轨迹、纠正、步数上限、降级。"""

    def test_single_hop_records_trace_and_citation(self):
        result, chat = run("预算是多少？", [
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("预算安排 100 万元。[c1]"),
        ])
        self.assertEqual(result["route"], "agent")
        self.assertEqual(result["retrieval_mode"], "agent_tools")
        self.assertEqual(result["tool_calls"], 1)
        step = result["trace"][0]
        self.assertEqual(step["tool"], "search_materials")
        self.assertEqual(step["args"], {"query": "预算"})
        self.assertEqual(step["citation_ids"], ["c1"])
        self.assertGreaterEqual(step["result_chars"], 50)
        self.assertEqual([c["id"] for c in result["citations"]], ["c1"])
        self.assertTrue(result["grounded"])
        self.assertFalse(result["degraded"])
        self.assertEqual(result["model"], "fake-model")

    def test_multi_step_collects_two_tools(self):
        result, _ = run("两份材料的金额和发文单位分别是什么？", [
            ai_tool("list_materials", {}, "c-1"),
            ai_tool("extract_fields", {"filename": "通知.png"}, "c-2"),
            ai_tool("extract_fields", {"filename": "申报表.png"}, "c-3"),
            ai_text("通知里是预算 100 万元[c1]，申报表是人民币52,000元[c2]。"),
        ])
        self.assertEqual([s["tool"] for s in result["trace"]],
                         ["list_materials", "extract_fields", "extract_fields"])
        self.assertEqual(result["tool_calls"], 3)
        self.assertEqual(len(result["citations"]), 2)

    def test_defer_answer_is_nudged_once_then_grounded(self):
        result, chat = run("预算是多少？", [
            ai_text("建议您调用 search_materials 进一步查询。"),
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("预算安排 100 万元。[c1]"),
        ])
        self.assertEqual(result["nudges"], 1)
        self.assertTrue(result["grounded"])
        sent = "".join(str(getattr(m, "content", "")) for m in chat.contexts[-1])
        self.assertIn("不要把动作留给用户", sent)

    def test_leaked_tool_call_is_retried_not_shown(self):
        """Ollama 把工具调用解析坏时，正文只剩控制令牌碎片，必须重新发起调用而不是显示给用户。"""
        leaked = 'iton\n{"name": "list_materials", "arguments": {}}\n' + CALL_END
        result, chat = run("有几份材料？", [
            ai_text(leaked),
            ai_tool("list_materials", {}),
            ai_text("一共两份材料。"),
        ])
        self.assertEqual([s["tool"] for s in result["trace"]], ["list_materials"])
        self.assertEqual(result["answer"], "一共两份材料。")
        self.assertFalse(result["degraded"])
        sent = "".join(str(getattr(m, "content", "")) for m in chat.contexts[-1])
        self.assertIn("格式损坏", sent)

    def test_unrecovered_leak_degrades_without_garbage(self):
        leaked = 'iton\n{"name": "list_materials", "arguments": {}}\n' + CALL_END
        # 每条回复都要新建对象：langgraph 的 add_messages 按 id 合并，复用同一对象会被覆盖
        result, _ = run("有几份材料？", [ai_text(leaked) for _ in range(4)])
        self.assertTrue(result["degraded"])
        self.assertIn("格式损坏", result["error"])
        self.assertEqual(result["answer"], "")

    def test_drop_leaked_call_keeps_real_text(self):
        cleaned, note = ma.drop_leaked_call("一共两份材料。\n" + CALL_END)
        self.assertEqual(cleaned, "一共两份材料。")
        self.assertIn("格式损坏", note)
        self.assertEqual(ma.drop_leaked_call("一共两份材料。"), ("一共两份材料。", ""))

    def test_invented_citation_is_stripped(self):
        result, _ = run("预算是多少？", [
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("预算安排 100 万元[c1]，通知标题也写了这一项[c9]。"),
        ])
        self.assertEqual(result["invented_citations"], ["c9"])
        self.assertNotIn("[c9]", result["answer"])
        self.assertEqual([c["id"] for c in result["citations"]], ["c1"])

    def test_unsupported_value_triggers_claim_nudge(self):
        result, chat = run("这份文件的文号是什么？", [
            ai_tool("list_materials", {}),
            ai_text("文号为粤政数〔2023〕123号。"),
            ai_tool("extract_fields", {"filename": "通知.png"}, "c-2"),
            ai_text("这份材料没有登记文号，正文里只有抬头与标题。"),
        ])
        self.assertGreaterEqual(result["nudges"], 1)
        self.assertEqual(result["unsupported_claims"], [])
        sent = "".join(str(getattr(m, "content", "")) for m in chat.contexts[2])
        self.assertIn("找不到依据", sent)

    def test_unsupported_value_survives_when_budget_spent(self):
        cfg = dict(CFG, max_nudges=0)
        result, _ = run("这份文件的文号是什么？", [
            ai_tool("list_materials", {}),
            ai_text("文号为粤政数〔2023〕123号。"),
        ], cfg=cfg)
        self.assertEqual(result["unsupported_claims"], ["粤政数〔2023〕123号"])
        self.assertEqual(result["nudges"], 0)

    def test_step_budget_forces_final_answer(self):
        cfg = dict(CFG, max_steps=2, max_nudges=0)
        result, _ = run("再查一下", [
            ai_tool("search_materials", {"query": "通知"}, "c-1"),
            ai_tool("search_materials", {"query": "预算"}, "c-2"),
        ], cfg=cfg)
        self.assertLessEqual(result["steps"], 2)
        self.assertTrue(result["degraded"])
        self.assertIn("最大工具轮次", result["error"])

    def test_model_failure_degrades_instead_of_raising(self):
        class BrokenChat(ScriptedChat):
            def invoke(self, messages):
                raise RuntimeError("connection refused")

        chat = BrokenChat([])
        with mock.patch.object(ma, "config", return_value=dict(CFG)):
            result = ma.run_agent("预算是多少？", make_ctx(), model=chat)
        self.assertTrue(result["degraded"])
        self.assertIn("模型调用失败", result["error"])
        self.assertEqual(result["answer"], "")
        self.assertEqual(result["citations"], [])

    def test_tool_exception_is_recorded_not_raised(self):
        ctx = make_ctx()
        chat = ScriptedChat([
            ai_tool("search_materials", {"query": "预算"}),
            ai_text("回答[c1]。"),
        ])
        with mock.patch.object(ma, "config", return_value=dict(CFG)):
            with mock.patch.object(ma.retrieval, "retrieve", side_effect=RuntimeError("boom")):
                result = ma.run_agent("预算是多少？", ctx, model=chat)
        step = result["trace"][0]
        self.assertIn("boom", step["error"])
        self.assertEqual(result["citations"], [])

    def test_context_view_elides_old_tool_results(self):
        cfg = dict(CFG, keep_tool_results=1)
        _, chat = run("两份材料都查一下", [
            ai_tool("extract_fields", {"filename": "通知.png"}, "c-1"),
            ai_tool("extract_fields", {"filename": "申报表.png"}, "c-2"),
            ai_text("通知[c1]，申报表[c2]。"),
        ], cfg=cfg)
        last = chat.contexts[-1]
        tool_messages = [m for m in last if isinstance(m, ToolMessage)]
        elided = [m for m in tool_messages if "较早结果已省略" in str(m.content)]
        self.assertEqual(len(elided), len(tool_messages) - 1)
        # 省略不能破坏 tool_call_id 配对
        self.assertTrue(all(m.tool_call_id for m in elided))

    def test_empty_question_rejected(self):
        with self.assertRaises(ValueError):
            ma.run_agent("   ", make_ctx(), model=ScriptedChat([]))


class FallbackModelTests(unittest.TestCase):
    """云端主模型失败时切本机 Qwen，并在结果里如实报告。"""

    class _Stub:
        def __init__(self, name: str, fail: bool = False, reply: BaseMessage | None = None):
            self.name = name
            self.fail = fail
            self.reply = reply or ai_text(name)
            self.calls = 0

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            self.calls += 1
            if self.fail:
                raise RuntimeError("cloud down")
            return self.reply

    def test_broken_primary_switches_once_and_shares_state(self):
        primary = self._Stub("cloud", fail=True)
        fallback = self._Stub("qwen")
        model = ma.FallbackChatModel(primary, fallback)
        bound = model.bind_tools([])
        self.assertEqual(bound.invoke([]).content, "qwen")
        self.assertEqual(bound.invoke([]).content, "qwen")
        self.assertEqual(primary.calls, 1)  # 失败一次后本轮不再重试，避免每步等超时
        self.assertTrue(model.state["used"])
        self.assertIn("cloud down", model.state["reason"])

    def test_run_agent_reports_fallback_model(self):
        cfg = dict(CFG, provider="deepseek", fallback_enabled=True,
                   fallback_model="qwen2.5:7b")
        model = ma.FallbackChatModel(self._Stub("cloud", fail=True), ScriptedChat([
            ai_text("你好，我是本地模型。"),
        ]))
        with mock.patch.object(ma, "config", return_value=cfg):
            result = ma.run_agent("你好", make_ctx(), model=model)
        self.assertTrue(result["fallback_used"])
        self.assertEqual(result["model"], "qwen2.5:7b")
        self.assertEqual(result["primary_model"], "fake-model")
        self.assertEqual(result["provider"], "deepseek")
        self.assertIn("cloud down", result["fallback_reason"])


class AvailabilityTests(unittest.TestCase):
    def test_missing_deps_report_unavailable(self):
        with mock.patch.object(ma, "_optional_imports", return_value=None):
            ok, reason = ma.available()
        self.assertFalse(ok)
        self.assertIn("langgraph", reason)

    def test_disabled_switch(self):
        with mock.patch.dict("os.environ", {"CITY_AGENT_ENABLED": "0"}):
            cfg = ma.config()
            ok, reason = ma.available()
        self.assertFalse(cfg["enabled"])
        self.assertFalse(ok)
        self.assertIn("关闭", reason)

    def test_status_exposes_tools_without_secrets(self):
        with mock.patch.object(ma, "config", return_value=dict(CFG)):
            status = ma.status()
        self.assertEqual(status["tools"], list(ma.TOOL_NAMES))
        self.assertTrue(status["local_only"])
        self.assertNotIn("api_key", status)

    def test_run_agent_without_deps_raises(self):
        with mock.patch.object(ma, "_optional_imports", return_value=None):
            with self.assertRaises(ma.AgentUnavailable):
                ma.run_agent("预算是多少？", make_ctx())


if __name__ == "__main__":
    unittest.main()
