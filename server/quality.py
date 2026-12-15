"""识别与分类质量指标（P3 第 6 条）：聚合 OCR 任务的质量信号 + 复核队列状态。

数据源：
- ``async_tasks``（``ocr_parse`` 已成功任务）：低置信块数/占比、平均置信度、处理时延。
- ``jobs`` / ``job_items``：复核状态分布与完成率（复用 ``store.overall_stats``）。

无真值标注时不计算 CER/字段准确率（那需要金标准，见 P2 真实材料采集），
这里只给「识别质量 + 系统 + 复核」可实时观测的指标。
"""

from __future__ import annotations

import json
from datetime import datetime

from .database import get_conn
from . import store

# 低置信材料判定：文件级低置信块占比达到该阈值即视为「识别不准」材料。
LOW_CONF_FILE_RATIO = 0.3


def _parse_delay_seconds(started_at: str, finished_at: str) -> float | None:
    if not started_at or not finished_at:
        return None
    try:
        start = datetime.fromisoformat(started_at)
        end = datetime.fromisoformat(finished_at)
        return max(0.0, (end - start).total_seconds())
    except (ValueError, TypeError):
        return None


def ocr_quality_metrics(owner: str | None = None) -> dict:
    """``owner`` 给用户名时只统计该用户的识别任务，``None`` 表示全库。

    与 ``/api/tasks`` 的归属口径一致：普通角色只看自己的任务质量。
    """
    sql = (
        "SELECT result_json, started_at, finished_at FROM async_tasks "
        "WHERE task_type = 'ocr_parse' AND status = 'succeeded'"
    )
    params: tuple[str, ...] = ()
    if owner is not None:
        sql += " AND owner = ?"
        params = (owner,)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    file_count = 0
    total_blocks = 0
    low_confidence_blocks = 0
    conf_sum = 0.0
    conf_count = 0
    low_confidence_files = 0
    delays: list[float] = []

    for row in rows:
        try:
            result = json.loads(row["result_json"]) if row["result_json"] else {}
        except json.JSONDecodeError:
            result = {}
        for f in result.get("files", []):
            file_count += 1
            total_blocks += int(f.get("block_count", 0) or 0)
            low_confidence_blocks += int(f.get("low_confidence_count", 0) or 0)
            mean_conf = f.get("mean_confidence")
            if mean_conf not in (None, ""):
                conf_sum += float(mean_conf)
                conf_count += 1
            if float(f.get("low_confidence_ratio", 0) or 0) >= LOW_CONF_FILE_RATIO:
                low_confidence_files += 1
        delay = _parse_delay_seconds(row["started_at"], row["finished_at"])
        if delay is not None:
            delays.append(delay)

    return {
        "task_count": len(rows),
        "file_count": file_count,
        "total_blocks": total_blocks,
        "low_confidence_blocks": low_confidence_blocks,
        "low_confidence_block_ratio": round(low_confidence_blocks / total_blocks, 4) if total_blocks else 0.0,
        "mean_confidence": round(conf_sum / conf_count, 4) if conf_count else 0.0,
        "low_confidence_files": low_confidence_files,
        "avg_latency_seconds": round(sum(delays) / len(delays), 2) if delays else 0.0,
        "review": store.overall_stats(owner),
    }
