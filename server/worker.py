"""独立任务 worker：消费 ``async_tasks`` 队列（``CITY_TASK_QUEUE=db`` 时）。

## 为什么单独一个进程

OCR / 版面 / 长文档解析是 CPU 密集任务。原来它和 FastAPI 跑在同一个进程里，
默认 1 个 worker 串行：第一个人提交长 PDF，后面所有人只能等，且阻塞会挤占
HTTP 进程资源。多人使用时拆成：

- API 进程（uvicorn，可 2~4 个）：只负责鉴权、上传、入队、查询进度；
- worker 进程（本模块，可多进程 × 多并发）：从 DB 原子认领任务执行。

## 用法

    CITY_TASK_QUEUE=db python -m server.worker --concurrency 4

常用环境变量：
- ``CITY_TASK_QUEUE=db``（必须，否则拒绝启动，避免和 local 模式抢任务）
- ``CITY_WORKER_CONCURRENCY`` / ``--concurrency``：本进程内并发执行的任务数
- ``CITY_WORKER_POLL_SECONDS``：队列为空时的轮询间隔（默认 0.5s）
- ``CITY_TASK_LEASE_SECONDS``：任务租约时长（默认 300s，执行期间心跳自动续租）

优雅退出：收到 SIGINT / SIGTERM 后不再认领新任务，等当前任务执行完再退出。
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import uuid

from . import database, tasks

logger = logging.getLogger("civiclens.worker")


def _load_handlers() -> None:
    """复用 API 侧的任务处理器定义（不启动 HTTP 服务，也不触发 lifespan）。"""
    from . import app as app_module

    app_module.register_task_handlers()


def _execute(task: dict, worker_id: str) -> None:
    """执行单个已认领任务，并在执行期间独立心跳续租。"""
    task_id = task["task_id"]
    stop_beat = threading.Event()
    interval = max(5.0, tasks._lease_seconds() / 3.0)

    def heartbeat() -> None:
        while not stop_beat.wait(interval):
            try:
                tasks.renew_lease(task_id, worker_id)
            except Exception:  # 续租失败不应打断任务；最坏情况是租约过期被重排
                logger.exception("续租失败 task=%s", task_id)

    beat = threading.Thread(target=heartbeat, name=f"hb-{task_id[:8]}", daemon=True)
    beat.start()
    try:
        tasks.execute_claimed(task, worker_id)
    finally:
        stop_beat.set()
        beat.join(timeout=1.0)


def _loop(worker_id: str, stop: threading.Event) -> None:
    poll = max(0.05, float(os.environ.get("CITY_WORKER_POLL_SECONDS", "0.5")))
    while not stop.is_set():
        try:
            task = tasks.claim_next(worker_id)
        except Exception:
            logger.exception("认领任务失败 worker=%s", worker_id)
            stop.wait(1.0)
            continue
        if not task:
            stop.wait(poll)
            continue
        logger.info(
            "认领任务 %s (%s) attempt=%s/%s",
            task["task_id"], task["task_type"], task["attempts"], task["max_attempts"],
        )
        try:
            _execute(task, worker_id)
        except Exception:  # execute_claimed 内部已把失败写回任务状态
            logger.exception("执行任务异常 %s", task["task_id"])


def _run_once(worker_id: str) -> int:
    """把当前队列消费到空后退出（压测 / 脚本用）。"""
    done = 0
    while True:
        task = tasks.claim_next(worker_id)
        if not task:
            return done
        _execute(task, worker_id)
        done += 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.environ.get("CITY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Civiclens 独立任务 worker（DB 抢占队列）")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=max(1, int(os.environ.get("CITY_WORKER_CONCURRENCY", "2") or 2)),
        help="本进程内并发执行的任务数（默认 2）",
    )
    parser.add_argument("--once", action="store_true", help="消费到队列为空后退出")
    args = parser.parse_args(argv)

    if tasks.queue_mode() != "db":
        logger.error(
            "CITY_TASK_QUEUE=%s；worker 需要 CITY_TASK_QUEUE=db 才会启动（避免与 local 线程池重复执行任务）",
            os.environ.get("CITY_TASK_QUEUE", "local"),
        )
        return 2

    database.init_db()
    _load_handlers()
    base = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"

    if args.once:
        count = _run_once(f"{base}-once")
        logger.info("队列已消费完，共执行 %d 个任务", count)
        return 0

    stop = threading.Event()

    def _on_signal(signum, _frame):  # noqa: ANN001
        logger.info("收到信号 %s，等待当前任务结束后退出", signum)
        stop.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    threads = [
        threading.Thread(target=_loop, args=(f"{base}-{i}", stop), name=f"worker-{i}", daemon=False)
        for i in range(max(1, args.concurrency))
    ]
    logger.info("worker 启动：%d 并发，worker 前缀 %s", len(threads), base)
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    logger.info("worker 退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
