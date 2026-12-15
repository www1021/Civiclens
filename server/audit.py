"""认证与账号事件审计（P7）。

单独成一个模块的理由：``auth.py``（登录校验）与 ``accounts.py``（注册审批）
都要写事件，事件写入放在任意一边都会形成循环导入。这里只负责「落一条不可变
记录」，不含任何业务判断。

## 为什么是 append-only

政务场景要回答「谁在什么时候批了谁的账号」「某次登录失败来自哪个 IP」。
这些问题的答案一旦可以被覆盖或删除，审计就失去意义。因此本表只增不改，
删账号也不删事件（``auth_events.username`` 是文本，不是外键）。

## 为什么吞异常

审计写失败不应该让登录或审批失败——那是把可观测性问题变成可用性问题。
但也不能静默：异常走 logger.exception，交给 uvicorn 的日志输出。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from .database import get_conn

logger = logging.getLogger(__name__)

# 单条 detail 的最大长度，防止调用方把整个 payload 塞进来撑大库
_DETAIL_LIMIT = 500


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log_event(
    event: str,
    *,
    username: str = "",
    actor: str = "",
    ip: str = "",
    detail: str = "",
) -> None:
    """写一条认证/账号事件。

    Args:
        event: 事件名，如 ``login_ok`` / ``login_fail`` / ``register`` /
            ``approve`` / ``reject`` / ``password_change`` / ``disable``。
        username: 事件主体（被登录、被审批、被改密的账号）。
        actor: 操作者。审批场景里是管理员，其余与 username 相同。
        ip: 请求来源 IP。
        detail: 补充说明（原因、受理号等），超长截断。
    """
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO auth_events (at, event, username, actor, ip, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (_now(), event[:40], username[:64], actor[:64], ip[:64], detail[:_DETAIL_LIMIT]),
            )
    except Exception:  # noqa: BLE001 - 审计失败不得阻断业务
        logger.exception("写认证事件失败: event=%s username=%s", event, username)


def recent_events(
    *,
    username: str = "",
    limit: int = 50,
    event: str = "",
) -> list[dict]:
    """读取最近事件，供管理员排障与前端「登录记录」展示。"""
    sql = "SELECT at, event, username, actor, ip, detail FROM auth_events"
    clauses: list[str] = []
    params: list[str] = []
    if username:
        clauses.append("username = ?")
        params.append(username)
    if event:
        clauses.append("event = ?")
        params.append(event)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(str(max(1, min(limit, 500))))

    with get_conn() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [dict(row) for row in rows]
