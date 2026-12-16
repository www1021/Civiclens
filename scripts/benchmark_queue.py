"""队列吞吐压测：DB 抢占模式下「多用户并发提交 + 多 worker 消费」的真实调度开销。

注意口径：本脚本的 handler 是模拟任务（纯 sleep，默认 10ms），**测的是队列/调度本身**，
不是 OCR/推理耗时。要测 OCR 吞吐请用真实文件走 /api/tasks 接口单独压测。

用法：
    .venv/bin/python scripts/benchmark_queue.py --users 200 --tasks-per-user 3 --workers 4 --work-ms 10
    .venv/bin/python scripts/benchmark_queue.py --users 300 --tasks-per-user 2 --workers 8 --out /tmp/qbench.json

输出：提交延迟、端到端延迟的 p50/p95/max、总吞吐、吞吐随 worker 数的变化。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def run_once(users: int, tasks_per_user: int, workers: int, work_ms: float) -> dict:
    # 延迟导入：先设好环境变量与临时库路径，再初始化数据库模块的状态
    os.environ["CITY_TASK_QUEUE"] = "db"
    os.environ["CITY_MAX_ACTIVE_TASKS_PER_USER"] = "0"
    os.environ["CITY_MAX_DAILY_TASKS_PER_USER"] = "0"
    os.environ["CITY_MAX_QUEUE_DEPTH"] = "0"
    os.environ["CITY_TASK_MAX_ATTEMPTS"] = "3"
    os.environ["CITY_TASK_LEASE_SECONDS"] = "60"

    from server import database, tasks

    tmp = tempfile.TemporaryDirectory(prefix="civiclens-bench-")
    database.DB_PATH = Path(tmp.name) / "bench.db"
    database.init_db()

    def handler(params, progress):
        if work_ms > 0:
            time.sleep(work_ms / 1000.0)
        return {"ok": True}

    tasks.register_handler("bench_task", handler)

    total = users * tasks_per_user
    stop = threading.Event()
    results = {"submitted": [], "submitted_lock": threading.Lock(), "errors": []}

    def submitter(user_idx: int):
        u_name = f"bench-user-{user_idx}"
        for i in range(tasks_per_user):
            t0 = time.perf_counter()
            try:
                tid = tasks.submit_task("bench_task", u_name, {"i": i})
            except Exception as exc:  # 记录后继续，不掩盖并发问题
                with results["submitted_lock"]:
                    results["errors"].append(f"{type(exc).__name__}: {exc}")
                continue
            t1 = time.perf_counter()
            with results["submitted_lock"]:
                results["submitted"].append({"task_id": tid, "t0": t0, "t1": t1, "user": u_name})

    def worker_loop(name: str):
        while not stop.is_set():
            task = tasks.claim_next(name)
            if not task:
                stop.wait(0.01)
                continue
            tasks.execute_claimed(task, name)

    worker_threads = [threading.Thread(target=worker_loop, args=(f"bench-w{i}",), daemon=True) for i in range(workers)]
    for t in worker_threads:
        t.start()

    t_start = time.perf_counter()
    submit_threads = [threading.Thread(target=submitter, args=(u,)) for u in range(users)]
    for t in submit_threads:
        t.start()
    for t in submit_threads:
        t.join()
    t_submitted = time.perf_counter()

    # 轮询所有任务直到终态（记录端到端完成时间）
    pending = {item["task_id"]: item for item in results["submitted"]}
    e2e: dict[str, float] = {}
    deadline = time.perf_counter() + max(30.0, total * (work_ms / 1000.0) * 4 + 30)
    while pending and time.perf_counter() < deadline:
        for tid in list(pending.keys()):
            try:
                task = tasks.get_task(tid)
            except Exception:
                continue
            if task["status"] in (tasks.STATUS_SUCCEEDED, tasks.STATUS_FAILED):
                e2e[tid] = time.perf_counter() - pending[tid]["t0"]
                pending.pop(tid, None)
        if pending:
            time.sleep(0.01)
    t_end = time.perf_counter()
    stop.set()
    for t in worker_threads:
        t.join(timeout=2)

    submit_lat = [item["t1"] - item["t0"] for item in results["submitted"]]
    e2e_vals = list(e2e.values())
    duration = max(1e-6, t_end - t_start)
    summary = {
        "users": users,
        "tasks_per_user": tasks_per_user,
        "total_tasks": total,
        "workers": workers,
        "simulated_work_ms": work_ms,
        "submitted": len(results["submitted"]),
        "completed": len(e2e_vals),
        "errors": len(results["errors"]),
        "wall_seconds": round(duration, 3),
        "throughput_tasks_per_sec": round(len(e2e_vals) / duration, 1),
        "submit_p50_ms": round(_pct(submit_lat, 50) * 1000, 2),
        "submit_p95_ms": round(_pct(submit_lat, 95) * 1000, 2),
        "e2e_p50_ms": round(_pct(e2e_vals, 50) * 1000, 2),
        "e2e_p95_ms": round(_pct(e2e_vals, 95) * 1000, 2),
        "e2e_max_ms": round(max(e2e_vals, default=0.0) * 1000, 2),
        "submit_span_sec": round(t_submitted - t_start, 3),
    }
    if results["errors"]:
        summary["error_sample"] = results["errors"][:3]
    tmp.cleanup()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Civiclens DB 队列吞吐压测（模拟任务）")
    parser.add_argument("--users", type=int, default=200, help="并发提交的用户线程数")
    parser.add_argument("--tasks-per-user", type=int, default=3)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--work-ms", type=float, default=10.0, help="每个模拟任务的处理耗时（毫秒）")
    parser.add_argument("--out", default="", help="结果 JSON 写入路径")
    parser.add_argument("--sweep", action="store_true", help="在 1/2/4/8 worker 下各跑一遍对比")
    args = parser.parse_args()

    worker_counts = [1, 2, 4, 8] if args.sweep else [args.workers]
    rows = []
    for w in worker_counts:
        row = run_once(args.users, args.tasks_per_user, w, args.work_ms)
        rows.append(row)
        print(
            f"workers={w:>2}  tasks={row['completed']}/{row['total_tasks']}  "
            f"throughput={row['throughput_tasks_per_sec']:>7} tasks/s  "
            f"submit p50/p95={row['submit_p50_ms']}/{row['submit_p95_ms']} ms  "
            f"e2e p50/p95/max={row['e2e_p50_ms']}/{row['e2e_p95_ms']}/{row['e2e_max_ms']} ms  "
            f"errors={row['errors']}"
        )
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON 已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
