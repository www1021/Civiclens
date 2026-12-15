"""block 级人工修正留痕（P3）：保存 OCR 文本块的修正前后值 + 操作人 + 时间。

修正记录按 (task_id, filename, block_id) upsert：``original_text`` 保留首次修正前的
原始值，``corrected_text`` 为最新修正值，``operator`` / ``corrected_at`` 记录最后一次操作。
"""

from __future__ import annotations

from datetime import datetime, timezone

from .database import get_conn


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def save_block_corrections(task_id: str, corrections: list[dict], operator: str) -> int:
    """批量保存 block 修正（upsert），返回实际保存条数。

    ``corrections`` 元素须含 ``filename`` / ``block_id`` / ``original_text`` /
    ``corrected_text``。
    """
    now = _now()
    saved = 0
    with get_conn() as conn:
        for item in corrections:
            filename = str(item.get("filename", ""))
            block_id = str(item.get("block_id", ""))
            if not filename or not block_id:
                continue
            existing = conn.execute(
                "SELECT original_text FROM block_corrections "
                "WHERE task_id = ? AND filename = ? AND block_id = ?",
                (task_id, filename, block_id),
            ).fetchone()
            original = existing["original_text"] if existing else str(item.get("original_text", ""))
            conn.execute(
                """
                INSERT INTO block_corrections
                    (task_id, filename, block_id, original_text, corrected_text, operator, corrected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, filename, block_id)
                DO UPDATE SET corrected_text = excluded.corrected_text,
                              operator = excluded.operator,
                              corrected_at = excluded.corrected_at
                """,
                (task_id, filename, block_id, original,
                 str(item.get("corrected_text", "")), operator, now),
            )
            saved += 1
    return saved


def list_block_corrections(task_id: str) -> list[dict]:
    """查询某任务的所有 block 修正记录（按插入顺序）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM block_corrections WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def save_classification_corrections(task_id: str, corrections: list[dict], operator: str) -> int:
    """批量保存文件级分类修正（部门/主题，upsert），保留首次原值 + 最新修正值。

    ``corrections`` 元素须含 ``filename`` / ``original_department`` / ``corrected_department`` /
    ``original_topic_name`` / ``corrected_topic_name``。
    """
    now = _now()
    saved = 0
    with get_conn() as conn:
        for item in corrections:
            filename = str(item.get("filename", ""))
            if not filename:
                continue
            existing = conn.execute(
                "SELECT original_department, original_topic_name FROM classification_corrections "
                "WHERE task_id = ? AND filename = ?",
                (task_id, filename),
            ).fetchone()
            orig_dept = existing["original_department"] if existing else str(item.get("original_department", ""))
            orig_topic = existing["original_topic_name"] if existing else str(item.get("original_topic_name", ""))
            conn.execute(
                """
                INSERT INTO classification_corrections
                    (task_id, filename, original_department, corrected_department,
                     original_topic_name, corrected_topic_name, operator, corrected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, filename)
                DO UPDATE SET corrected_department = excluded.corrected_department,
                              corrected_topic_name = excluded.corrected_topic_name,
                              operator = excluded.operator,
                              corrected_at = excluded.corrected_at
                """,
                (task_id, filename, orig_dept,
                 str(item.get("corrected_department", "")),
                 orig_topic,
                 str(item.get("corrected_topic_name", "")),
                 operator, now),
            )
            saved += 1
    return saved


def list_classification_corrections(task_id: str) -> list[dict]:
    """查询某任务的所有分类修正记录（按插入顺序）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM classification_corrections WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def save_table_cell_corrections(task_id: str, corrections: list[dict], operator: str) -> int:
    """批量保存表格单元格修正（upsert），保留首次原值 + 最新修正值。

    ``corrections`` 元素须含 ``filename`` / ``table_index`` / ``cell_index`` /
    ``original_text`` / ``corrected_text``。
    """
    now = _now()
    saved = 0
    with get_conn() as conn:
        for item in corrections:
            filename = str(item.get("filename", ""))
            if not filename:
                continue
            table_index = int(item.get("table_index", 0) or 0)
            cell_index = int(item.get("cell_index", 0) or 0)
            existing = conn.execute(
                "SELECT original_text FROM table_cell_corrections "
                "WHERE task_id = ? AND filename = ? AND table_index = ? AND cell_index = ?",
                (task_id, filename, table_index, cell_index),
            ).fetchone()
            original = existing["original_text"] if existing else str(item.get("original_text", ""))
            conn.execute(
                """
                INSERT INTO table_cell_corrections
                    (task_id, filename, table_index, cell_index, original_text, corrected_text,
                     operator, corrected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, filename, table_index, cell_index)
                DO UPDATE SET corrected_text = excluded.corrected_text,
                              operator = excluded.operator,
                              corrected_at = excluded.corrected_at
                """,
                (task_id, filename, table_index, cell_index, original,
                 str(item.get("corrected_text", "")), operator, now),
            )
            saved += 1
    return saved


def list_table_cell_corrections(task_id: str) -> list[dict]:
    """查询某任务的所有表格单元格修正记录（按插入顺序）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM table_cell_corrections WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(row) for row in rows]
