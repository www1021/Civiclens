"""任务历史与复核状态流转：基于 SQLite 的任务登记、明细查询、复核状态更新与历史任务补录。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException

from .database import day_from_created_at, get_conn

REVIEW_STATUSES = ("无需复核", "待复核", "已复核", "已归档")
# 允许的状态流转：待复核 -> 已复核 -> 已归档；已复核可退回待复核
ALLOWED_TRANSITIONS = {
    "待复核": {"已复核", "无需复核"},
    "已复核": {"已归档", "待复核"},
    "已归档": set(),
    "无需复核": {"待复核"},
}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _review_status_for(suggest_manual_review) -> str:
    try:
        flag = int(suggest_manual_review)
    except (TypeError, ValueError):
        flag = 0
    return "待复核" if flag == 1 else "无需复核"


def _next_display_no(conn, created_at: str) -> str:
    """在同一事务内原子取「日期 + 当日序号」，形如 20261114-002。

    用序号表的 UPSERT ... RETURNING 而不是 SELECT MAX(jobs)：后者在并发上传时
    两个事务会读到同一个最大值，生成重复编号。序号允许跳号（回滚/并发重试），
    但绝不允许重复——这是给人念出来对批次用的。
    """
    day = day_from_created_at(created_at)
    row = conn.execute(
        "INSERT INTO job_display_sequence (day, last_no) VALUES (?, 1) "
        "ON CONFLICT(day) DO UPDATE SET last_no = last_no + 1 "
        "RETURNING last_no",
        (day,),
    ).fetchone()
    return f"{day}-{int(row['last_no']):03d}"


def record_job(job_id: str, uploader: str, results: list[dict], zip_path: str,
               created_at: str | None = None) -> str:
    """分类成功后登记任务及其明细，返回展示用批次编号。

    同一任务重新分类时保留原任务的创建时间、上传人与展示编号——否则复核员
    重跑分类会把任务「转移」到自己名下，业务人员再也看不到自己的历史任务。
    展示编号与主键分离：job_id 仍是目录名 / ZIP 名 / URL 段 / 外键，一个字符不动。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT display_no, created_at FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row:
            # 复用批次（重跑分类 / 保存修正）：创建时间与编号都不变
            stamp = row["created_at"]
            display_no = row["display_no"] or _next_display_no(conn, stamp)
        else:
            stamp = created_at or _now()
            display_no = _next_display_no(conn, stamp)
        conn.execute(
            "INSERT OR IGNORE INTO jobs "
            "(job_id, display_no, created_at, uploader, file_count, zip_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, display_no, stamp, uploader, len(results), zip_path),
        )
        conn.execute(
            "UPDATE jobs SET file_count = ?, zip_path = ? WHERE job_id = ?",
            (len(results), zip_path, job_id),
        )
        # 老库里已有但没编号的行，把刚取到的号补写回去（幂等）。
        conn.execute(
            "UPDATE jobs SET display_no = ? WHERE job_id = ? "
            "AND (display_no IS NULL OR display_no = '')",
            (display_no, job_id),
        )
        for item in results:
            suggest = item.get("suggest_manual_review", 0)
            conn.execute(
                """
                INSERT OR REPLACE INTO job_items
                (job_id, filename, department, classification_code, topic_name, risk_level,
                 suggest_manual_review, review_status, reviewer, reviewed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '')
                """,
                (
                    job_id,
                    str(item.get("filename", "")),
                    str(item.get("department", "")),
                    str(item.get("classification_code", "")),
                    str(item.get("topic_name", "")),
                    str(item.get("risk_level", "")),
                    int(suggest) if str(suggest).isdigit() or isinstance(suggest, int) else 0,
                    _review_status_for(suggest),
                ),
            )
        # 并发下 INSERT OR IGNORE 可能已被别人抢先，返回库里的实际编号而不是刚取的号。
        actual = conn.execute(
            "SELECT display_no FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
    return actual["display_no"] if actual else display_no


def list_jobs(uploader: str | None = None) -> list[dict]:
    """列出任务；传 uploader 时只返回该用户创建的任务（普通用户视角）。"""
    where = "" if uploader is None else "WHERE j.uploader = ?"
    params: tuple[str, ...] = () if uploader is None else (uploader,)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT j.job_id, j.display_no, j.created_at, j.uploader, j.file_count, j.zip_path,
                   COUNT(i.id) AS item_count,
                   SUM(CASE WHEN i.review_status = '待复核' THEN 1 ELSE 0 END) AS pending_count,
                   SUM(CASE WHEN i.review_status IN ('已复核', '已归档') THEN 1 ELSE 0 END) AS done_count
            FROM jobs j LEFT JOIN job_items i ON i.job_id = j.job_id
            {where}
            GROUP BY j.job_id
            ORDER BY j.created_at DESC
            """,
            params,
        ).fetchall()
    return [
        {
            "job_id": row["job_id"],
            "display_no": row["display_no"] or "",
            "created_at": row["created_at"],
            "uploader": row["uploader"] or "历史任务",
            "file_count": row["file_count"],
            "pending_count": row["pending_count"] or 0,
            "done_count": row["done_count"] or 0,
            "item_count": row["item_count"] or 0,
            "download_url": f"/api/download/{row['job_id']}" if row["zip_path"] else "",
        }
        for row in rows
    ]


def overall_stats(owner: str | None = None) -> dict:
    """跨任务统计：完成率、复核状态分布与风险等级分布。

    ``owner`` 给用户名时只统计该用户上传的批次，``None`` 表示全库（管理员/复核员）。
    历史批次 ``uploader`` 为空，与 ``_require_job_access`` 的口径一致：
    普通用户既看不到，也不计入其统计。
    """
    job_filter = " WHERE uploader = ?" if owner is not None else ""
    item_filter = " WHERE j.uploader = ?" if owner is not None else ""
    params: tuple[str, ...] = (owner,) if owner is not None else ()
    with get_conn() as conn:
        job_row = conn.execute(f"SELECT COUNT(*) AS n FROM jobs{job_filter}", params).fetchone()
        item_rows = conn.execute(
            "SELECT ji.review_status, ji.risk_level, COUNT(*) AS n "
            "FROM job_items ji JOIN jobs j ON j.job_id = ji.job_id"
            f"{item_filter} GROUP BY ji.review_status, ji.risk_level",
            params,
        ).fetchall()
    status_counts = {"无需复核": 0, "待复核": 0, "已复核": 0, "已归档": 0}
    risk_counts = {"高": 0, "中": 0, "低": 0}
    total_items = 0
    for row in item_rows:
        count = int(row["n"])
        total_items += count
        status = row["review_status"]
        risk = row["risk_level"]
        if status in status_counts:
            status_counts[status] += count
        if risk in risk_counts:
            risk_counts[risk] += count
    reviewable = status_counts["待复核"] + status_counts["已复核"] + status_counts["已归档"]
    done = status_counts["已复核"] + status_counts["已归档"]
    return {
        "job_count": int(job_row["n"]),
        "item_count": total_items,
        "status_counts": status_counts,
        "risk_counts": risk_counts,
        "reviewable_count": reviewable,
        "done_count": done,
        "completion_rate": round(done / reviewable, 4) if reviewable else 0.0,
    }


def get_job(job_id: str) -> dict:
    with get_conn() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="未找到该任务")
        items = conn.execute(
            "SELECT * FROM job_items WHERE job_id = ? ORDER BY id", (job_id,)
        ).fetchall()
    return {
        "job": {
            "job_id": job["job_id"],
            "display_no": job["display_no"] or "",
            "created_at": job["created_at"],
            "uploader": job["uploader"] or "历史任务",
            "file_count": job["file_count"],
            "download_url": f"/api/download/{job['job_id']}" if job["zip_path"] else "",
        },
        "items": [dict(item) for item in items],
    }


def get_display_no(job_id: str) -> str:
    """取展示编号供下载文件名使用；查不到返回空串，由调用方回退内部 ID。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT display_no FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
    return (row["display_no"] if row else "") or ""


def update_review_status(job_id: str, filenames: list[str], target_status: str, reviewer: str) -> int:
    """批量更新复核状态，返回实际更新条数。状态流转须符合 ALLOWED_TRANSITIONS。"""
    if target_status not in REVIEW_STATUSES:
        raise HTTPException(status_code=400, detail="非法的复核状态")
    if not filenames:
        raise HTTPException(status_code=400, detail="请至少选择一个文件")
    updated = 0
    now = _now()
    with get_conn() as conn:
        job = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="未找到该任务")
        for filename in filenames:
            row = conn.execute(
                "SELECT id, review_status FROM job_items WHERE job_id = ? AND filename = ?",
                (job_id, filename),
            ).fetchone()
            if not row:
                continue
            if target_status not in ALLOWED_TRANSITIONS.get(row["review_status"], set()):
                continue
            updated += conn.execute(
                "UPDATE job_items SET review_status = ?, reviewer = ?, reviewed_at = ? WHERE id = ?",
                (target_status, reviewer, now, row["id"]),
            ).rowcount
    return updated


def sync_corrections(job_id: str, merged_results: list[dict]) -> None:
    """人工修正保存后，同步任务明细的部门/类别/复核建议与状态。"""
    with get_conn() as conn:
        exists = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not exists:
            return
        for item in merged_results:
            filename = str(item.get("filename", ""))
            suggest = item.get("suggest_manual_review", 0)
            try:
                suggest_int = int(suggest)
            except (TypeError, ValueError):
                suggest_int = 0
            row = conn.execute(
                "SELECT id, review_status, classification_code, risk_level FROM job_items "
                "WHERE job_id = ? AND filename = ?",
                (job_id, filename),
            ).fetchone()
            if not row:
                continue
            new_status = row["review_status"]
            if new_status in ("无需复核", "待复核"):
                new_status = _review_status_for(suggest_int)
            # 修正入口只带部门/类别时，不能把分类号和风险等级清空——它们不随
            # 主题改判失效，清空会让明细变成「低风险 + 无分类号」。
            code = str(item.get("classification_code") or row["classification_code"] or "")
            risk = str(item.get("risk_level") or row["risk_level"] or "")
            conn.execute(
                """
                UPDATE job_items
                SET department = ?, classification_code = ?, topic_name = ?,
                    risk_level = ?, suggest_manual_review = ?, review_status = ?
                WHERE id = ?
                """,
                (
                    str(item.get("department", "")),
                    code,
                    str(item.get("topic_name", "")),
                    risk,
                    suggest_int,
                    new_status,
                    row["id"],
                ),
            )


def backfill_from_upload_root(upload_root: Path) -> int:
    """扫描 outputs/upload_jobs 下的历史任务目录，补录进任务历史。返回新补录数量。"""
    if not upload_root.exists():
        return 0
    added = 0
    for job_dir in sorted(upload_root.iterdir()):
        if not job_dir.is_dir():
            continue
        manifest_path = job_dir / "manifest.json"
        if not manifest_path.exists():
            continue
        job_id = job_dir.name
        with get_conn() as conn:
            exists = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if exists:
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        zip_path = upload_root / f"{job_id}_classified.zip"
        created_at = datetime.fromtimestamp(job_dir.stat().st_mtime).astimezone().isoformat(timespec="seconds")
        results = manifest.get("results", [])
        with get_conn() as conn:
            # 历史目录补录也要有展示编号；按目录 mtime 归到对应那天，序号接着走。
            display_no = _next_display_no(conn, created_at)
            conn.execute(
                "INSERT OR IGNORE INTO jobs "
                "(job_id, display_no, created_at, uploader, file_count, zip_path) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, display_no, created_at, "", len(results),
                 str(zip_path) if zip_path.exists() else ""),
            )
            for item in results:
                suggest = item.get("suggest_manual_review", 0)
                try:
                    suggest_int = int(suggest)
                except (TypeError, ValueError):
                    suggest_int = 0
                conn.execute(
                    """
                    INSERT OR IGNORE INTO job_items
                    (job_id, filename, department, classification_code, topic_name, risk_level,
                     suggest_manual_review, review_status, reviewer, reviewed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '')
                    """,
                    (
                        job_id,
                        str(item.get("filename", "")),
                        str(item.get("department", "")),
                        str(item.get("classification_code", "")),
                        str(item.get("topic_name", "")),
                        str(item.get("risk_level", "")),
                        suggest_int,
                        _review_status_for(suggest_int),
                    ),
                )
        added += 1
    return added
