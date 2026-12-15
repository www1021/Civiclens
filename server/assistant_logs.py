"""AI 助手问答审计（P4 第 5 条、P6 可追溯性）。

每次 ``/api/assistant/ask`` 记录：谁、什么时候、问什么、答什么、引用哪些 block、
走的是结构化路由还是 RAG、模型、耗时。Agent 版问答（``/api/agent/ask``）额外存逐步
工具轨迹，事后能复查「它到底调了哪几个工具、传了什么参数」。只追加，不修改业务数据。

隐私边界：问题与答案可能含材料内容，因此默认只允许本人查看；管理员/复核员可看全部。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from . import database


def record(
    username: str,
    task_id: str,
    scope: str,
    question: str,
    result: dict[str, Any],
    elapsed_ms: float,
    resolved_question: str = "",
) -> None:
    citations = result.get("citations") or []
    trace = result.get("trace") or []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with database.get_conn() as conn:
        # answer_channel 由 _migrate 给老库补列。测试里手工按 _SCHEMA 建的内存库可能
        # 没有这一列，因此动态探测后再决定是否写入——不能让审计把主流程或测试打挂。
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(assistant_qa_logs)")}
        has_channel = "answer_channel" in columns
        channel = str(result.get("answer_channel") or "material")
        conn.execute(
            "INSERT INTO assistant_qa_logs "
            "(username, task_id, scope, question, resolved_question, answer, route, "
            " retrieval_mode, prompt_version, citations_json, trace_json, grounded, degraded, "
            " model, elapsed_ms, created_at"
            + (", answer_channel)" if has_channel else ")")
            + " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            + (", ?)" if has_channel else ")"),
            (
                username,
                task_id or "",
                scope or "",
                str(question)[:4000],
                str(resolved_question or result.get("resolved_question") or question)[:4000],
                str(result.get("answer") or "")[:8000],
                str(result.get("route") or ""),
                str(result.get("retrieval_mode") or ""),
                str(result.get("prompt_version") or ""),
                json.dumps(citations, ensure_ascii=False)[:20000],
                json.dumps(trace, ensure_ascii=False)[:20000],
                1 if result.get("grounded") else 0,
                1 if result.get("degraded") else 0,
                str(result.get("model") or ""),
                round(float(elapsed_ms), 1),
                now,
            ) + ((channel,) if has_channel else ()),
        )


def list_logs(
    username: str | None = None,
    task_id: str = "",
    limit: int = 50,
) -> list[dict]:
    sql = "SELECT * FROM assistant_qa_logs WHERE 1 = 1"
    params: list[Any] = []
    if username:
        sql += " AND username = ?"
        params.append(username)
    if task_id:
        sql += " AND task_id = ?"
        params.append(task_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    with database.get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    logs = []
    for row in rows:
        item = dict(row)
        try:
            item["citations"] = json.loads(item.pop("citations_json") or "[]")
        except json.JSONDecodeError:
            item["citations"] = []
        try:
            item["trace"] = json.loads(item.pop("trace_json") or "[]")
        except json.JSONDecodeError:
            item["trace"] = []
        item["grounded"] = bool(item.get("grounded"))
        item["degraded"] = bool(item.get("degraded"))
        logs.append(item)
    return logs
