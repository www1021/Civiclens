"""RQ 任务入口：``run_task_job(task_id)`` 由 RQ worker 调用。

执行流程：

1. 加载任务处理器（复用 API 侧注册表）；
2. ``claim_task_rq`` 原子认领：只有仍为 ``queued`` 的任务会被置为 ``processing``
   并 ``attempts + 1``；重复投递/已完成的任务直接跳过；
3. 执行处理器并持续续租（心跳线程）；
4. 失败时：若还有重试预算，``tasks._run`` 会把状态改回 ``queued`` 并抛出异常，
   由 RQ 按 ``Retry`` 策略重新调度；次数用尽则落 ``failed`` 后抛出，RQ 记为失败。
"""
from __future__ import annotations

import logging
import os
import socket
import threading

from . import tasks, worker

logger = logging.getLogger("civiclens.rq_jobs")


def _worker_id() -> str:
    return f"rq-{socket.gethostname()}-{os.getpid()}"


def run_task_job(task_id: str) -> dict:
    """RQ 队列消费入口；参数只传 task_id，任务参数从数据库读取。"""
    worker._load_handlers()
    worker_id = _worker_id()
    task = tasks.claim_task_rq(task_id, worker_id)
    if not task:
        # 重复投递 / 已被其他 worker 完成 / 已失败：幂等跳过
        return {"task_id": task_id, "skipped": True}

    stop_beat = threading.Event()
    interval = max(5.0, tasks._lease_seconds() / 3.0)

    def heartbeat() -> None:
        while not stop_beat.wait(interval):
            try:
                tasks.renew_lease(task_id, worker_id)
            except Exception:  # 续租失败不打断任务；最坏是租约过期被重排
                logger.exception("续租失败 task=%s", task_id)

    beat = threading.Thread(target=heartbeat, name=f"hb-{task_id[:8]}", daemon=True)
    beat.start()
    try:
        ok = tasks.execute_claimed(task, worker_id, retry_on_failure=True)
        return {"task_id": task_id, "ok": bool(ok), "skipped": False}
    finally:
        stop_beat.set()
        beat.join(timeout=1.0)
