"""独立 RQ worker 进程（``CITY_TASK_QUEUE=rq``）：连接 Redis，消费 RQ 队列。

为什么不用 ``rq worker`` 命令行单进程：默认一个 RQ worker 进程一次只执行一个任务。
这里在单容器内拉起 ``--concurrency`` 个子进程，每个子进程是一个标准 RQ Worker，
配合容器横向扩容（多 worker 容器）即可水平扩展。

用法：

    CITY_TASK_QUEUE=rq CITY_REDIS_URL=redis://127.0.0.1:6379/0 \\
        python -m server.rq_worker --concurrency 4

优雅退出：父进程收到 SIGINT/SIGTERM 后向子进程转发 SIGTERM，等待当前任务结束。
"""
from __future__ import annotations

import argparse
import logging
import multiprocessing
import os
import signal
import socket
import sys

from . import database, tasks

logger = logging.getLogger("civiclens.rq_worker")


def _prepare_database() -> None:
    """初始化表结构，并释放父进程的 PG 连接池。

    ``init_db()`` 会创建 PostgreSQL 连接池；Linux 下子进程通过 fork 继承父进程内存，
    若不先释放，多个子进程会共享同一批数据库 socket，并发执行时出现
    ``ProgrammingError: the last operation didn't produce records``（实测 24 并发偶发 1 例）。
    释放后子进程各自懒建连接池。
    """
    database.init_db()
    database.reset_pg_pool()


def _worker_main(index: int, burst: bool = False) -> int:
    """子进程入口：一个标准 RQ Worker（阻塞消费）。"""
    from rq import Queue, Worker

    from . import queue_rq

    logging.basicConfig(
        level=os.environ.get("CITY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    redis = queue_rq.get_redis()
    queue = Queue(queue_rq.queue_name(), connection=redis)
    name = f"rq-{socket.gethostname()}-{os.getpid()}-{index}"
    worker = Worker([queue], connection=redis, name=name)
    worker.work(burst=burst)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.environ.get("CITY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Civiclens 独立 RQ worker（Redis 外置队列）")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=max(1, int(os.environ.get("CITY_RQ_WORKER_CONCURRENCY", "2") or 2)),
        help="本容器内并发 worker 子进程数（默认 2）",
    )
    parser.add_argument("--burst", action="store_true", help="消费完当前队列后退出（脚本/测试用）")
    args = parser.parse_args(argv)

    if tasks.queue_mode() != "rq":
        logger.error(
            "CITY_TASK_QUEUE=%s；RQ worker 需要 CITY_TASK_QUEUE=rq 才会启动",
            os.environ.get("CITY_TASK_QUEUE", "local"),
        )
        return 2

    try:
        from . import queue_rq
        from redis import Redis

        probe = Redis.from_url(queue_rq.redis_url(), socket_connect_timeout=3, socket_timeout=3)
        probe.ping()
        probe.close()
    except Exception as exc:  # Redis 不可用时快速失败，交给容器编排重启
        logger.error("无法连接 Redis（CITY_REDIS_URL=%s）：%s", os.environ.get("CITY_REDIS_URL", ""), exc)
        return 2

    _prepare_database()

    if args.burst:
        return _worker_main(0, burst=True)

    concurrency = max(1, int(args.concurrency))
    ctx = multiprocessing.get_context("spawn") if sys.platform == "darwin" else multiprocessing.get_context("fork")
    processes = [ctx.Process(target=_worker_main, args=(i,), name=f"rq-worker-{i}") for i in range(concurrency)]
    for proc in processes:
        proc.start()
    logger.info("RQ worker 启动：%d 个并发子进程，队列 %s", concurrency, os.environ.get("CITY_RQ_QUEUE", "civiclens"))

    stopping = {"flag": False}

    def _forward(signum, _frame):  # noqa: ANN001
        if stopping["flag"]:
            return
        stopping["flag"] = True
        logger.info("收到信号 %s，转发给 %d 个子进程等待其优雅退出", signum, len(processes))
        for proc in processes:
            if proc.is_alive():
                try:
                    os.kill(proc.pid, signal.SIGTERM)
                except OSError:
                    pass

    signal.signal(signal.SIGINT, _forward)
    signal.signal(signal.SIGTERM, _forward)

    # 等待所有子进程完成当前任务后退出（RQ 的 warm shutdown）
    while any(proc.is_alive() for proc in processes):
        for proc in processes:
            proc.join(timeout=0.5)
    logger.info("RQ worker 退出")
    failed = [proc.exitcode for proc in processes if proc.exitcode not in (0, None)]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
