"""后台任务队列（P1）：进程内 ThreadPoolExecutor + SQLite 状态持久化。

用于承载「扫描 / 多页解析」等耗时任务，接口立即返回 ``task_id``，避免阻塞同步
HTTP 请求。状态机：queued → processing → succeeded / failed；failed 可重试。

单机演示约束（见 ``agent.md`` / 路线图 3.6）：
- 不用 Redis/Celery，用进程内线程池（默认 1 个 worker，串行）。
- 状态持久化到 SQLite ``async_tasks`` 表，重启后可查；重启时把遗留的非终态任务
  标记为 failed（服务已不在，可重试）。
- 多进程 / 分布式场景再迁移队列与对象存储。
"""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .database import get_conn

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUSES = (STATUS_QUEUED, STATUS_PROCESSING, STATUS_SUCCEEDED, STATUS_FAILED)

# 任务类型 → handler(params: dict, progress: Callable[[int,int], None]) -> dict
_HANDLERS: dict[str, Callable] = {}

_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="task")
    return _executor


def register_handler(task_type: str, handler: Callable) -> None:
    """注册任务类型处理器：``handler(params, progress) -> result_dict``。"""
    _HANDLERS[task_type] = handler


def recover_on_startup() -> int:
    """服务启动时，把上次遗留的非终态任务标记为 failed（可重试）。返回受影响条数。"""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE async_tasks SET status = ?, error = ? WHERE status IN (?, ?)",
            (STATUS_FAILED, "服务重启，任务中断", STATUS_QUEUED, STATUS_PROCESSING),
        )
    return cur.rowcount


def submit_task(task_type: str, owner: str, params: dict) -> str:
    """提交任务，立即返回 task_id；后台线程异步执行。"""
    if task_type not in _HANDLERS:
        raise ValueError(f"未知任务类型: {task_type}")
    task_id = uuid.uuid4().hex
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, params_json, owner, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, task_type, STATUS_QUEUED, json.dumps(params, ensure_ascii=False), owner, _now()),
        )
    _get_executor().submit(_run, task_id, task_type, params)
    return task_id


def _update(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    set_clause = ", ".join(f"{key} = ?" for key in fields)
    with get_conn() as conn:
        conn.execute(f"UPDATE async_tasks SET {set_clause} WHERE task_id = ?", [*fields.values(), task_id])


def _run(task_id: str, task_type: str, params: dict) -> None:
    handler = _HANDLERS[task_type]
    _update(task_id, status=STATUS_PROCESSING, started_at=_now())

    def progress(current: int, total: int, stage: str = "") -> None:
        # 阶段文案与进度写在同一条 UPDATE，避免前端读到「新进度 + 旧阶段」的错位组合。
        fields: dict[str, Any] = {"progress_current": int(current), "progress_total": int(total)}
        if stage:
            fields["stage"] = stage
        _update(task_id, **fields)

    try:
        result = handler(params, progress)
        # 成功即 100%。原本把「写满进度」的责任完全交给 handler：任何提前 return、
        # 新增任务类型忘记回调，都会留下「成功 + 98%」这种自相矛盾的状态。
        snapshot = get_task(task_id)
        total = snapshot["progress_total"] or 1
        _update(
            task_id,
            status=STATUS_SUCCEEDED,
            result_json=json.dumps(result or {}, ensure_ascii=False),
            finished_at=_now(),
            progress_current=total,
            progress_total=total,
            stage="完成",
        )
    except Exception as exc:  # 任务异常记录后终止，不拖垮 worker
        _update(
            task_id,
            status=STATUS_FAILED,
            error=f"{type(exc).__name__}: {exc}",
            finished_at=_now(),
            stage="失败",
        )


def get_task(task_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM async_tasks WHERE task_id = ?", (task_id,)).fetchone()
    if not row:
        raise KeyError(task_id)
    return _row_to_dict(row)


def list_tasks(owner: Optional[str] = None, limit: int = 50) -> list[dict]:
    if owner:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM async_tasks WHERE owner = ? ORDER BY created_at DESC LIMIT ?",
                (owner, limit),
            ).fetchall()
    else:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM async_tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def retry_task(task_id: str) -> str:
    """失败 / 成功任务重试：重置为 queued 并用原 params 重新入队。返回 task_id。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT task_type, owner, status, params_json FROM async_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
    if not row:
        raise KeyError(task_id)
    if row["status"] == STATUS_PROCESSING:
        raise ValueError("任务正在处理中，无法重试")
    if row["status"] == STATUS_QUEUED:
        raise ValueError("任务已在队列中")

    task_type = row["task_type"]
    owner = row["owner"]
    try:
        params = json.loads(row["params_json"]) if row["params_json"] else {}
    except json.JSONDecodeError:
        params = {}

    _update(
        task_id,
        status=STATUS_QUEUED,
        error="",
        result_json="",
        progress_current=0,
        progress_total=0,
        stage="",
        finished_at="",
    )
    _get_executor().submit(_run, task_id, task_type, params)
    return task_id


def _row_to_dict(row) -> dict:
    result = None
    if row["result_json"]:
        try:
            result = json.loads(row["result_json"])
        except json.JSONDecodeError:
            result = None
    params = None
    if row["params_json"]:
        try:
            params = json.loads(row["params_json"])
        except json.JSONDecodeError:
            params = None
    return {
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "status": row["status"],
        "progress_current": row["progress_current"],
        "progress_total": row["progress_total"],
        # 老库若还没跑过 _migrate（或测试里手工建表），不能让缺列把整个接口打挂。
        "stage": row["stage"] if "stage" in row.keys() else "",
        "result": result,
        "params": params,
        "error": row["error"],
        "owner": row["owner"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }
