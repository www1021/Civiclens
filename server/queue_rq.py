"""Redis + RQ 外置任务队列封装（``CITY_TASK_QUEUE=rq``）。

职责边界：
- 本模块只负责「把 task_id 投递到 Redis 队列」与重试策略配置；
- 任务状态机、幂等、配额、进度仍全部落在数据库（``server.tasks``）；
- 队列消费端见 ``server.rq_worker`` / ``server.rq_jobs``。

环境变量：
- ``CITY_REDIS_URL``：Redis 连接串，默认 ``redis://127.0.0.1:6379/0``；
- ``CITY_RQ_QUEUE``：队列名，默认 ``civiclens``；
- ``CITY_TASK_JOB_TIMEOUT_SECONDS``：单个任务在 RQ 中的超时秒数（默认 1800）；
- ``CITY_TASK_RETRY_DELAY_SECONDS``：失败重试间隔秒数（默认 5）。
"""
from __future__ import annotations

import logging
import os
import threading
import uuid

logger = logging.getLogger("civiclens.queue_rq")

_redis_client = None
_redis_lock = threading.Lock()


def redis_url() -> str:
    return os.environ.get("CITY_REDIS_URL", "redis://127.0.0.1:6379/0").strip() or "redis://127.0.0.1:6379/0"


def queue_name() -> str:
    return os.environ.get("CITY_RQ_QUEUE", "civiclens").strip() or "civiclens"


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def get_redis():
    """懒初始化进程内共享的 Redis 客户端（socket_connect_timeout 防止请求无限挂起）。"""
    global _redis_client
    with _redis_lock:
        if _redis_client is None:
            from redis import Redis

            timeout = max(1, _env_int("CITY_REDIS_TIMEOUT_SECONDS", 5))
            _redis_client = Redis.from_url(
                redis_url(),
                decode_responses=False,
                socket_connect_timeout=timeout,
                socket_timeout=timeout,
                health_check_interval=30,
            )
        return _redis_client


def get_queue():
    from rq import Queue

    return Queue(queue_name(), connection=get_redis())


def _retry_policy(max_attempts: int):
    """RQ 重试策略：总尝试次数 max_attempts → 最多 max_attempts - 1 次重试。"""
    from rq import Retry

    max_retries = max(0, int(max_attempts) - 1)
    if max_retries <= 0:
        return None
    interval = max(1, _env_int("CITY_TASK_RETRY_DELAY_SECONDS", 5))
    return Retry(max=max_retries, interval=interval)


def enqueue_task(task_id: str, max_attempts: int = 3):
    """把任务投递到 RQ；返回 RQ Job。

    使用随机 job_id（``task_id-xxxxxxxx``）：业务幂等由数据库状态机保证，
    重复投递的消息会在认领时因「不再是 queued」被直接跳过。
    """
    from . import rq_jobs

    queue = get_queue()
    job_timeout = max(30, _env_int("CITY_TASK_JOB_TIMEOUT_SECONDS", 1800))
    options: dict = {
        "job_id": f"{task_id}-{uuid.uuid4().hex[:8]}",
        "job_timeout": job_timeout,
        "result_ttl": 3600,
        "failure_ttl": 86400,
        "description": f"civiclens task {task_id}",
    }
    retry = _retry_policy(max_attempts)
    if retry is not None:
        options["retry"] = retry
    return queue.enqueue(rq_jobs.run_task_job, task_id, **options)
