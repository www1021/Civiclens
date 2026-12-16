"""真实 OCR 端到端并发压测（多用户经 Nginx → 多 API → Redis/RQ → 多 worker）。

做的事：
1. 用管理员账号创建（或复用）N 个压测用户；
2. 每轮每人并发提交 K 个真实 OCR 任务（K = 每用户并发配额，默认 3），
   上传合成的政务表单图片（``docs/vision_baseline/synthetic/*.png``），
   每个请求带独立 ``Idempotency-Key``；
3. 轮询到全部终态，统计提交延迟、排队等待、执行耗时、端到端耗时、吞吐、attempts 与失败数。

前置：compose 全栈已启动（``docker compose up -d``），管理员密码为默认或通过参数传入。
用法::

    .venv/bin/python scripts/benchmark_ocr_e2e.py \
        --base-url http://127.0.0.1 --users 8 --rounds 2 --per-user 3 \
        --out /tmp/civiclens_bench.json

注意：这是真实 OCR（CPU 推理）压测，会占用宿主机 CPU 数十秒；结果受
CPU 核数、图片分辨率与 worker 并发数影响，默认 8×2×3=48 任务约耗时 1.5 分钟。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import glob
import json
import os
import time
from datetime import datetime

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_IMAGES = sorted(glob.glob(os.path.join(ROOT, "docs", "vision_baseline", "synthetic", "*.png")))


def pct(xs, p):
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round((p / 100) * (len(xs) - 1)))))
    return xs[k]


def parse_ts(s):
    if not s:
        return 0.0
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def login(client, username, password):
    last = None
    for _ in range(3):
        r = client.post("/api/auth/login", json={"username": username, "password": password})
        last = r
        if r.status_code == 200:
            return r.json()["token"]
        time.sleep(0.5)
    raise RuntimeError(f"登录失败 {username}: {last.status_code} {last.text[:150]}")


def main():
    ap = argparse.ArgumentParser(description="Civiclens 真实 OCR 并发压测")
    ap.add_argument("--base-url", default="http://127.0.0.1")
    ap.add_argument("--admin", default="admin")
    ap.add_argument("--admin-password", default="admin123")
    ap.add_argument("--users", type=int, default=8, help="压测用户数")
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--per-user", type=int, default=3, help="每用户每轮并发任务数（= 每用户并发配额）")
    ap.add_argument("--user-password", default="Bench#2026x")
    ap.add_argument("--images", nargs="*", default=DEFAULT_IMAGES)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    if not args.images:
        ap.error("没有可用的压测图片，请用 --images 指定")

    client = httpx.Client(base_url=args.base_url, timeout=120)
    admin_tok = login(client, args.admin, args.admin_password)
    ah = {"Authorization": f"Bearer {admin_tok}"}
    users = [f"bench{i:02d}" for i in range(1, args.users + 1)]
    for u in users:
        r = client.post("/api/users", headers=ah,
                        json={"username": u, "password": args.user_password, "role": "operator"})
        if r.status_code not in (200, 201, 400, 409):
            raise RuntimeError(f"创建用户 {u} 失败: {r.status_code} {r.text[:150]}")
    tokens = {u: login(client, u, args.user_password) for u in users}

    all_tasks = []
    submit_lat = []
    submit_errors = []
    t_all0 = time.perf_counter()

    for rnd in range(args.rounds):
        jobs = []
        for ui, u in enumerate(users):
            for k in range(args.per_user):
                img = args.images[(rnd * args.users * args.per_user + ui * args.per_user + k) % len(args.images)]
                jobs.append((u, img, f"bench-{rnd}-{u}-{k}-{time.time_ns()}"))

        def submit(u, img, idem):
            h = {"Authorization": f"Bearer {tokens[u]}", "Idempotency-Key": idem}
            t0 = time.perf_counter()
            try:
                with open(img, "rb") as f:
                    r = client.post("/api/tasks/ocr_parse", headers=h,
                                    files=[("files", (os.path.basename(img), f, "image/png"))])
                dt = time.perf_counter() - t0
                if r.status_code == 200:
                    return {"task_id": r.json()["task_id"], "owner": u, "lat": dt}
                return {"error": r.status_code, "body": r.text[:200], "owner": u, "lat": dt}
            except Exception as exc:  # noqa: BLE001
                return {"error": type(exc).__name__, "body": str(exc)[:200], "owner": u, "lat": dt}

        round_tasks = []
        with cf.ThreadPoolExecutor(max_workers=len(jobs)) as ex:
            for res in ex.map(lambda a: submit(*a), jobs):
                if "task_id" in res:
                    submit_lat.append(res["lat"])
                    round_tasks.append(res)
                else:
                    submit_errors.append(res)

        round_t0 = time.time()
        pending = {t["task_id"]: t for t in round_tasks}
        finals = {}
        while pending:
            for tid in list(pending):
                u = pending[tid]["owner"]
                r = client.get(f"/api/tasks/{tid}", headers={"Authorization": f"Bearer {tokens[u]}"})
                if r.status_code == 200 and r.json().get("status") in ("succeeded", "failed"):
                    finals[tid] = r.json()
                    pending.pop(tid)
            if pending:
                if time.time() - round_t0 > 300:
                    print(f"等待超时，未完成 {len(pending)} 个任务")
                    break
                time.sleep(1.0)
        for t in round_tasks:
            t["final"] = finals.get(t["task_id"], {})
        all_tasks.extend(round_tasks)
        print(f"round {rnd + 1}: {len(round_tasks)} submitted, {len(finals)} finished, "
              f"wall={time.time() - round_t0:.1f}s, submit_errors={len(submit_errors)}")

    total_wall = time.perf_counter() - t_all0
    statuses, queue_wait, exec_s, e2e, attempts = {}, [], [], [], {}
    for t in all_tasks:
        f = t.get("final") or {}
        st = f.get("status", "missing")
        statuses[st] = statuses.get(st, 0) + 1
        attempts[str(f.get("attempts"))] = attempts.get(str(f.get("attempts")), 0) + 1
        c, s, fi = parse_ts(f.get("created_at")), parse_ts(f.get("started_at")), parse_ts(f.get("finished_at"))
        if c and s:
            queue_wait.append(s - c)
        if s and fi:
            exec_s.append(fi - s)
        if c and fi:
            e2e.append(fi - c)

    succeeded = statuses.get("succeeded", 0)
    created = [parse_ts((t.get("final") or {}).get("created_at")) for t in all_tasks]
    finished = [parse_ts((t.get("final") or {}).get("finished_at")) for t in all_tasks]
    created = [x for x in created if x]
    finished = [x for x in finished if x]
    completion_window = (max(finished) - min(created)) if created and finished else 0.0
    out = {
        "config": {"users": args.users, "rounds": args.rounds, "per_user_per_round": args.per_user,
                   "total_tasks": len(all_tasks), "base_url": args.base_url},
        "submit": {"count": len(submit_lat),
                   "p50_ms": round(pct(submit_lat, 50) * 1000, 1),
                   "p95_ms": round(pct(submit_lat, 95) * 1000, 1),
                   "max_ms": round(max(submit_lat) * 1000, 1) if submit_lat else 0,
                   "error_count": len(submit_errors), "errors": submit_errors[:5]},
        "statuses": statuses,
        "attempts": attempts,
        "queue_wait_s": {"p50": round(pct(queue_wait, 50), 2), "p95": round(pct(queue_wait, 95), 2),
                         "max": round(max(queue_wait), 2) if queue_wait else 0},
        "exec_s": {"p50": round(pct(exec_s, 50), 2), "p95": round(pct(exec_s, 95), 2),
                   "max": round(max(exec_s), 2) if exec_s else 0},
        "e2e_s": {"p50": round(pct(e2e, 50), 2), "p95": round(pct(e2e, 95), 2),
                  "max": round(max(e2e), 2) if e2e else 0},
        "throughput": {
            "script_wall_s": round(total_wall, 1),
            "first_created_to_last_finish_s": round(completion_window, 1),
            "tasks_per_s_completion_window": round(succeeded / completion_window, 2) if completion_window > 0 else 0,
        },
        "note": "queue_wait/exec/e2e 来自任务表秒级时间戳，粒度约 1s",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"summary": out, "tasks": [
                {"task_id": t["task_id"], "owner": t["owner"], "submit_lat": t["lat"],
                 "final": {k: (t.get("final") or {}).get(k) for k in
                           ("status", "attempts", "created_at", "started_at", "finished_at", "error")}}
                for t in all_tasks]}, f, ensure_ascii=False, indent=2)
        print(f"saved -> {args.out}")


if __name__ == "__main__":
    main()
