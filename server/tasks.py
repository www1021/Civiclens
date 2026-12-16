"""后台任务队列（P1）：进程内线程池 或 DB 抢占式外置队列。

用于承载「扫描 / 多页解析」等耗时任务，接口立即返回 ``task_id``，避免阻塞同步
HTTP 请求。状态机：queued → processing → succeeded / failed；failed 可重试。

## 三种队列模式（``CITY_TASK_QUEUE``）

- ``local``（默认）：提交后由进程内 ``ThreadPoolExecutor`` 执行（默认 1 个 worker），
  保持「下载即用、不依赖外部服务」的单机体验。
- ``db``：提交只写 ``async_tasks``，由独立 worker 进程（``python -m server.worker``）
  用 ``claim_next()`` 原子认领并执行。API 进程与推理/OCR 进程解耦，worker 可横扩。
- ``rq``（多人在线推荐）：提交写 ``async_tasks`` 后把任务投递到 Redis/RQ 队列
  （``server.queue_rq``），独立 worker 进程（``python -m server.rq_worker``）消费。
  队列由 Redis 承担，状态/进度/配额仍落数据库；worker 崩溃由 RQ 与租约回收兜底，
  失败按 ``max_attempts`` 退避重试。适合 API 多实例 + worker 多实例部署。

## 为什么还保留 db 模式

- 单机没有 Redis 时也能多进程消费（SQLite 单文件 + WAL 的写锁完全够用）；
- 业务状态机与测试在 local/db/rq 三种模式下共享同一份实现；
- 原子性在 db 模式下靠 ``UPDATE ... WHERE task_id = (SELECT ... LIMIT 1) RETURNING``
  一条语句完成，SQLite 串行化写入保证同一任务不会被两个 worker 同时认领。

## 多人相关保障

- **幂等键**：``submit_task(..., idempotency_key=...)`` 在同一 owner 下重复提交返回
  同一 ``task_id``（唯一索引兜底）。
- **租约 / 心跳**：worker 认领时写入 ``worker_id`` 与 ``lease_expires_at``，执行期间
  由心跳与 ``progress()`` 续租；进程崩溃后租约过期，任务被回收重排。
- **重试预算**：每次认领 ``attempts + 1``；租约过期且次数用尽则标记 failed。
- **配额**：每用户同时排队/处理中的任务数、每日提交数、全局排队深度，超限抛
  ``QuotaExceeded``（接口层转 429）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from .database import get_conn

logger = logging.getLogger("civiclens.tasks")

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUSES = (STATUS_QUEUED, STATUS_PROCESSING, STATUS_SUCCEEDED, STATUS_FAILED)

# 任务类型 → handler(params: dict, progress: Callable[[int,int], None]) -> dict
_HANDLERS: dict[str, Callable] = {}

_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


class QuotaExceeded(Exception):
    """用户或系统级并发配额已满；接口层应转 429 并带 Retry-After。"""

    def __init__(self, message: str, retry_after: int = 30) -> None:
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


class QueueUnavailable(RuntimeError):
    """外部队列（Redis/RQ）不可用；接口层应返回 503。"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def queue_mode() -> str:
    """``local``（默认）/ ``db``（DB 抢占）/ ``rq``（Redis + RQ）。"""
    raw = str(os.environ.get("CITY_TASK_QUEUE", "local")).strip().lower()
    if raw in {"rq", "redis", "redis-rq", "redis_rq"}:
        return "rq"
    if raw in {"db", "worker", "external"}:
        return "db"
    return "local"


def _local_workers() -> int:
    # 0/负值按 1 处理，否则 ThreadPoolExecutor 会抛 ValueError。
    return max(1, _env_int("CITY_TASK_WORKERS", 1))


def _lease_seconds() -> int:
    return max(10, _env_int("CITY_TASK_LEASE_SECONDS", 300))


def _lease_deadline() -> str:
    return (datetime.now(timezone.utc).astimezone() + timedelta(seconds=_lease_seconds())).isoformat(
        timespec="seconds"
    )


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=_local_workers(), thread_name_prefix="task")
    return _executor


def register_handler(task_type: str, handler: Callable) -> None:
    """注册任务类型处理器：``handler(params, progress) -> result_dict``。"""
    _HANDLERS[task_type] = handler


# ---------------------------------------------------------------------------
# 配额
# ---------------------------------------------------------------------------

def _quota_limits() -> dict[str, int]:
    """0 表示不限制（小团队部署可把每日上限调小，全局深度用于防止一次性压垮 worker）。"""
    return {
        "max_active": _env_int("CITY_MAX_ACTIVE_TASKS_PER_USER", 3),
        "max_daily": _env_int("CITY_MAX_DAILY_TASKS_PER_USER", 50),
        "max_queue": _env_int("CITY_MAX_QUEUE_DEPTH", 200),
    }


def _check_quota(conn, owner: str) -> None:
    limits = _quota_limits()
    if limits["max_active"] > 0:
        active = conn.execute(
            "SELECT COUNT(*) AS n FROM async_tasks WHERE owner = ? AND status IN (?, ?)",
            (owner, STATUS_QUEUED, STATUS_PROCESSING),
        ).fetchone()["n"]
        if active >= limits["max_active"]:
            raise QuotaExceeded(
                f"你有 {active} 个任务正在排队或处理中（上限 {limits['max_active']} 个），请等待完成后再提交",
                retry_after=30,
            )
    if limits["max_daily"] > 0:
        today = datetime.now().astimezone().strftime("%Y-%m-%d")
        daily = conn.execute(
            "SELECT COUNT(*) AS n FROM async_tasks WHERE owner = ? AND substr(created_at, 1, 10) = ?",
            (owner, today),
        ).fetchone()["n"]
        if daily >= limits["max_daily"]:
            raise QuotaExceeded(
                f"今日已提交 {daily} 个任务，达到每日上限 {limits['max_daily']} 个，请明天再试",
                retry_after=3600,
            )
    if limits["max_queue"] > 0:
        queued = conn.execute(
            "SELECT COUNT(*) AS n FROM async_tasks WHERE status = ?", (STATUS_QUEUED,)
        ).fetchone()["n"]
        if queued >= limits["max_queue"]:
            raise QuotaExceeded(
                f"当前排队任务较多（{queued} 个），请稍后再试",
                retry_after=60,
            )


def ensure_user_quota(owner: str, idempotency_key: str = "") -> None:
    """提交前的只读预检（接口层在保存上传文件前调用，避免配额已满还落盘临时文件）。

    幂等键命中已有任务时直接放行：重放请求不占新配额，也不该被配额挡住。
    """
    idem = str(idempotency_key or "").strip()[:128]
    conn = get_conn()
    try:
        if idem:
            existing = conn.execute(
                "SELECT task_id FROM async_tasks WHERE owner = ? AND idempotency_key = ?",
                (owner, idem),
            ).fetchone()
            if existing:
                return
        _check_quota(conn, owner)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 启动恢复 / 租约回收
# ---------------------------------------------------------------------------

def recover_on_startup() -> int:
    """服务启动时的遗留任务处理。

    - ``local`` 模式：进程内线程池已不存在，把非终态任务标记为 failed（可手动重试）。
    - ``db`` 模式：只回收租约已过期的 processing 任务（worker 进程崩溃/被杀的残留），
      绝不碰仍在排队的 queued（其他 worker 还在消费）。
    - ``rq`` 模式：回收过期 processing 后把 queued 任务（含刚回收的）重新投递到 Redis；
      重复投递是安全的——真正执行前由 ``claim_task_rq`` 原子认领，重复消息直接跳过。
    """
    mode = queue_mode()
    if mode == "db":
        return reclaim_expired()
    if mode == "rq":
        return _recover_rq()
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE async_tasks SET status = ?, error = ? WHERE status IN (?, ?)",
            (STATUS_FAILED, "服务重启，任务中断", STATUS_QUEUED, STATUS_PROCESSING),
        )
    return cur.rowcount


def _recover_rq() -> int:
    now = _now()
    with get_conn() as conn:
        conn.execute(
            "UPDATE async_tasks SET status = ?, error = ?, finished_at = ?, "
            "worker_id = '', lease_expires_at = '' "
            "WHERE status = ? AND (lease_expires_at = '' OR lease_expires_at < ?) "
            "AND attempts >= MAX(max_attempts, 1)",
            (STATUS_FAILED, "任务执行超时（worker 中断），已用尽重试次数", now, STATUS_PROCESSING, now),
        )
        conn.execute(
            "UPDATE async_tasks SET status = ?, worker_id = '', lease_expires_at = '' "
            "WHERE status = ? AND (lease_expires_at = '' OR lease_expires_at < ?)",
            (STATUS_QUEUED, STATUS_PROCESSING, now),
        )
        rows = conn.execute(
            "SELECT task_id, max_attempts FROM async_tasks WHERE status = ?", (STATUS_QUEUED,)
        ).fetchall()
    from . import queue_rq

    requeued = 0
    for row in rows:
        try:
            queue_rq.enqueue_task(row["task_id"], int(row["max_attempts"] or 3))
            requeued += 1
        except Exception:  # 队列不可用时保留 queued 状态，下次启动/手动重试再投递
            logger.exception("RQ 重新入队失败 task=%s", row["task_id"])
    return requeued


def reclaim_expired() -> int:
    """回收租约过期的 processing 任务：未用尽重试则重排为 queued，否则标记 failed。"""
    now = _now()
    conn = get_conn()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        cur_fail = conn.execute(
            "UPDATE async_tasks SET status = ?, error = ?, finished_at = ?, "
            "worker_id = '', lease_expires_at = '' "
            "WHERE status = ? AND (lease_expires_at = '' OR lease_expires_at < ?) "
            "AND attempts >= MAX(max_attempts, 1)",
            (STATUS_FAILED, "任务执行超时（worker 中断），已用尽重试次数", now, STATUS_PROCESSING, now),
        )
        cur_requeue = conn.execute(
            "UPDATE async_tasks SET status = ?, worker_id = '', lease_expires_at = '' "
            "WHERE status = ? AND (lease_expires_at = '' OR lease_expires_at < ?)",
            (STATUS_QUEUED, STATUS_PROCESSING, now),
        )
        conn.execute("COMMIT")
        return cur_fail.rowcount + cur_requeue.rowcount
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def renew_lease(task_id: str, worker_id: str) -> None:
    """worker 心跳续租：只续自己仍持有的 processing 任务。"""
    with get_conn() as conn:
        conn.execute(
            "UPDATE async_tasks SET lease_expires_at = ? "
            "WHERE task_id = ? AND worker_id = ? AND status = ?",
            (_lease_deadline(), task_id, worker_id, STATUS_PROCESSING),
        )


# ---------------------------------------------------------------------------
# 提交 / 认领 / 执行
# ---------------------------------------------------------------------------

def submit_task(
    task_type: str,
    owner: str,
    params: dict,
    *,
    idempotency_key: str = "",
    max_attempts: Optional[int] = None,
) -> str:
    """提交任务，立即返回 task_id。

    ``idempotency_key`` 非空时，同一 owner 下重复提交直接返回已有 task_id（幂等重放）。
    配额超限抛 ``QuotaExceeded``；未知任务类型抛 ``ValueError``。
    """
    if task_type not in _HANDLERS:
        raise ValueError(f"未知任务类型: {task_type}")
    idem = str(idempotency_key or "").strip()[:128]
    task_id = uuid.uuid4().hex
    attempts_cap = max(1, int(max_attempts or _env_int("CITY_TASK_MAX_ATTEMPTS", 3) or 3))

    conn = get_conn()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        if idem:
            existing = conn.execute(
                "SELECT task_id FROM async_tasks WHERE owner = ? AND idempotency_key = ?",
                (owner, idem),
            ).fetchone()
            if existing:
                conn.execute("COMMIT")
                return existing["task_id"]
        _check_quota(conn, owner)
        conn.execute(
            "INSERT INTO async_tasks (task_id, task_type, status, params_json, owner, created_at, "
            "idempotency_key, attempts, max_attempts) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                task_id,
                task_type,
                STATUS_QUEUED,
                json.dumps(params, ensure_ascii=False),
                owner,
                _now(),
                idem,
                attempts_cap,
            ),
        )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()

    mode = queue_mode()
    if mode == "local":
        _get_executor().submit(_run, task_id, task_type, params)
    elif mode == "rq":
        try:
            from . import queue_rq

            queue_rq.enqueue_task(task_id, attempts_cap)
        except Exception as exc:  # Redis 不可用：任务落 failed，接口层转 503
            _update(
                task_id,
                status=STATUS_FAILED,
                error=f"任务队列不可用: {type(exc).__name__}: {exc}"[:500],
                finished_at=_now(),
                stage="失败",
            )
            raise QueueUnavailable(f"任务队列不可用: {exc}") from exc
    return task_id


def claim_task_rq(task_id: str, worker_id: str) -> Optional[dict]:
    """RQ worker 按 task_id 原子认领任务（只有仍为 queued 的任务会被执行）。

    返回字典与 ``claim_next`` 一致；任务已完成/正在执行/重复投递时返回 None。
    """
    now = _now()
    lease = _lease_deadline()
    with get_conn() as conn:
        row = conn.execute(
            "UPDATE async_tasks SET status = ?, worker_id = ?, started_at = ?, "
            "lease_expires_at = ?, attempts = attempts + 1 "
            "WHERE task_id = ? AND status = ? "
            "RETURNING task_id, task_type, params_json, owner, attempts, max_attempts, worker_id",
            (STATUS_PROCESSING, worker_id, now, lease, task_id, STATUS_QUEUED),
        ).fetchone()
    if not row:
        return None
    return {
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "params_json": row["params_json"],
        "owner": row["owner"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "worker_id": row["worker_id"],
    }


def claim_next(worker_id: str) -> Optional[dict]:
    """原子认领最早一条 queued 任务并置为 processing；队列为空返回 None。

    一条 UPDATE ... RETURNING 完成「选一条 + 独占标记」，避免两个 worker 同时拿到同一任务。
    """
    reclaim_expired()
    now = _now()
    lease = _lease_deadline()
    conn = get_conn()
    try:
        conn.isolation_level = None
        row = conn.execute(
            "UPDATE async_tasks SET status = ?, worker_id = ?, started_at = ?, "
            "lease_expires_at = ?, attempts = attempts + 1 "
            "WHERE task_id = (SELECT task_id FROM async_tasks WHERE status = ? "
            "ORDER BY created_at LIMIT 1) "
            "RETURNING task_id, task_type, params_json, owner, attempts, max_attempts, worker_id",
            (STATUS_PROCESSING, worker_id, now, lease, STATUS_QUEUED),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "params_json": row["params_json"],
        "owner": row["owner"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "worker_id": row["worker_id"],
    }


def _update(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    set_clause = ", ".join(f"{key} = ?" for key in fields)
    with get_conn() as conn:
        conn.execute(f"UPDATE async_tasks SET {set_clause} WHERE task_id = ?", [*fields.values(), task_id])


def _run(
    task_id: str,
    task_type: str,
    params: dict,
    worker_id: str = "",
    retry_on_failure: bool = False,
) -> bool:
    _update(
        task_id,
        status=STATUS_PROCESSING,
        started_at=_now(),
        worker_id=worker_id,
        lease_expires_at=_lease_deadline() if worker_id else "",
    )

    def progress(current: int, total: int, stage: str = "") -> None:
        # 阶段文案与进度写在同一条 UPDATE，避免前端读到「新进度 + 旧阶段」的错位组合。
        fields: dict[str, Any] = {"progress_current": int(current), "progress_total": int(total)}
        if stage:
            fields["stage"] = stage
        if worker_id:
            # 逐页上报同时充当心跳，长任务不会因租约过期被误回收。
            fields["lease_expires_at"] = _lease_deadline()
        _update(task_id, **fields)

    try:
        result = _HANDLERS[task_type](params, progress)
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
            lease_expires_at="",
        )
        return True
    except Exception as exc:  # 任务异常记录后终止，不拖垮 worker
        message = f"{type(exc).__name__}: {exc}"
        if retry_on_failure:
            snapshot = get_task(task_id)
            attempts = int(snapshot.get("attempts") or 0)
            cap = max(1, int(snapshot.get("max_attempts") or 1))
            if attempts < cap:
                # 还有重试预算：回到 queued，由 RQ 的 Retry 重新调度本次任务。
                _update(
                    task_id,
                    status=STATUS_QUEUED,
                    error=message,
                    stage="重试排队",
                    progress_current=0,
                    progress_total=0,
                    worker_id="",
                    lease_expires_at="",
                    finished_at="",
                )
            else:
                _update(
                    task_id,
                    status=STATUS_FAILED,
                    error=message,
                    finished_at=_now(),
                    stage="失败",
                    lease_expires_at="",
                )
            raise
        _update(
            task_id,
            status=STATUS_FAILED,
            error=message,
            finished_at=_now(),
            stage="失败",
            lease_expires_at="",
        )
        return False


def execute_claimed(task: dict, worker_id: str, retry_on_failure: bool = False) -> bool:
    """worker 执行刚认领到的任务：解析参数并调用统一执行体。

    ``retry_on_failure=True``（RQ worker）时失败会抛回给 RQ 以触发重试；
    DB/local 模式保持原行为：异常在内部消化并落 failed。
    """
    task_id = task["task_id"]
    task_type = task["task_type"]
    if task_type not in _HANDLERS:
        _update(
            task_id,
            status=STATUS_FAILED,
            error=f"未知任务类型: {task_type}",
            finished_at=_now(),
            stage="失败",
            lease_expires_at="",
        )
        return False
    try:
        params = json.loads(task["params_json"]) if task["params_json"] else {}
    except json.JSONDecodeError:
        params = {}
    return _run(task_id, task_type, params, worker_id=worker_id, retry_on_failure=retry_on_failure)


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
            "SELECT task_type, owner, status, params_json, max_attempts FROM async_tasks WHERE task_id = ?",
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
        attempts=0,
        worker_id="",
        lease_expires_at="",
    )
    mode = queue_mode()
    if mode == "local":
        _get_executor().submit(_run, task_id, task_type, params)
    elif mode == "rq":
        try:
            from . import queue_rq

            queue_rq.enqueue_task(task_id, max(1, int(row["max_attempts"] or 3)))
        except Exception as exc:
            raise QueueUnavailable(f"任务队列不可用: {exc}") from exc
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
    keys = row.keys()
    return {
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "status": row["status"],
        "progress_current": row["progress_current"],
        "progress_total": row["progress_total"],
        # 老库若还没跑过 _migrate（或测试里手工建表），不能让缺列把整个接口打挂。
        "stage": row["stage"] if "stage" in keys else "",
        "result": result,
        "params": params,
        "error": row["error"],
        "owner": row["owner"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "attempts": row["attempts"] if "attempts" in keys else 0,
        "max_attempts": row["max_attempts"] if "max_attempts" in keys else 0,
        "worker_id": row["worker_id"] if "worker_id" in keys else "",
    }
