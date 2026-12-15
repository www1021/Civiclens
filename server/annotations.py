"""标注工具后端（P5 / 真实材料标注准备）：block 类型标注 + 文件级字段标注 + 金标准导出。

- ``block_type_annotations``：block 级类型修正（title/paragraph/table/header/footer/
  stamp_candidate/signature_candidate/image/unknown）。
- ``field_annotations``：文件级业务字段（department/project_name/date/amount）。
- ``build_ground_truth``：把 OCR 结果 + 人工修正/标注合并成金标准 JSON（对齐
  ``docs/vision_baseline/synthetic/ground_truth.json`` 的 page 结构）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .database import get_conn

# 文件级业务字段（与 ground_truth 的 business_fields 对齐）
FIELD_NAMES = ("department", "project_name", "date", "amount")
FIELD_LABELS = {
    "department": "部门",
    "project_name": "项目名称",
    "date": "日期",
    "amount": "金额",
}

# block 类型（与 document-parse-result schema 的 type enum 对齐）
BLOCK_TYPES = (
    "title", "paragraph", "table", "header", "footer",
    "stamp_candidate", "signature_candidate", "image", "unknown",
)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def save_block_types(task_id: str, annotations: list[dict], operator: str) -> int:
    """保存 block 类型标注（upsert），返回保存条数。"""
    now = _now()
    saved = 0
    with get_conn() as conn:
        for item in annotations:
            filename = str(item.get("filename", ""))
            block_id = str(item.get("block_id", ""))
            corrected_type = str(item.get("corrected_type", ""))
            if not filename or not block_id or corrected_type not in BLOCK_TYPES:
                continue
            conn.execute(
                """
                INSERT INTO block_type_annotations
                    (task_id, filename, block_id, corrected_type, operator, annotated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, filename, block_id)
                DO UPDATE SET corrected_type = excluded.corrected_type,
                              operator = excluded.operator,
                              annotated_at = excluded.annotated_at
                """,
                (task_id, filename, block_id, corrected_type, operator, now),
            )
            saved += 1
    return saved


def save_field_annotations(task_id: str, annotations: list[dict], operator: str) -> int:
    """保存文件级字段标注（upsert），返回保存条数。

    ``annotations`` 元素须含 ``filename`` / ``field_name`` / ``field_value``。
    """
    now = _now()
    saved = 0
    with get_conn() as conn:
        for item in annotations:
            filename = str(item.get("filename", ""))
            field_name = str(item.get("field_name", ""))
            field_value = str(item.get("field_value", ""))
            if not filename or field_name not in FIELD_NAMES:
                continue
            conn.execute(
                """
                INSERT INTO field_annotations
                    (task_id, filename, field_name, field_value, operator, annotated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, filename, field_name)
                DO UPDATE SET field_value = excluded.field_value,
                              operator = excluded.operator,
                              annotated_at = excluded.annotated_at
                """,
                (task_id, filename, field_name, field_value, operator, now),
            )
            saved += 1
    return saved


def list_block_types(task_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM block_type_annotations WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def list_field_annotations(task_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM field_annotations WHERE task_id = ? ORDER BY id", (task_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def build_ground_truth(
    task_id: str,
    files: list[dict],
    image_dims: dict[str, tuple[int, int]],
    corrections_map: dict[tuple[str, str], str],
    block_types_map: dict[tuple[str, str], str],
    field_annotations_map: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """合并 OCR 结果 + 人工修正/标注，产出金标准 JSON（对齐 synthetic ground_truth 结构）。"""
    pages = []
    for idx, f in enumerate(files, start=1):
        filename = str(f.get("filename", ""))
        width, height = image_dims.get(filename, (0, 0))
        blocks = []
        for block in f.get("blocks") or []:
            block_id = str(block.get("block_id", ""))
            key = (filename, block_id)
            text = corrections_map.get(key, str(block.get("text", "")))
            block_type = block_types_map.get(key, str(block.get("type", "paragraph")))
            human_edited = key in corrections_map or key in block_types_map
            blocks.append({
                "block_id": block_id,
                "type": block_type,
                "text": text,
                "bbox": [float(v) for v in (block.get("bbox") or [0, 0, 0, 0])][:4],
                "confidence": block.get("confidence"),
                "reading_order": int(block.get("reading_order", 0) or 0),
                "source": "human" if human_edited else str(block.get("source", "ocr")),
            })
        field_values = field_annotations_map.get(filename, {})
        business_fields = {k: v for k, v in field_values.items() if v}
        pages.append({
            "sample_id": filename,
            "capture_condition": "unknown",
            "geometry_reliable": True,
            "width": int(width),
            "height": int(height),
            "coordinate_space": "original_pixel",
            "fields": list(business_fields.keys()),
            "business_fields": business_fields,
            "blocks": blocks,
            "image_file": filename,
        })
    return {
        "dataset_id": task_id,
        "schema_version": "0.1.0",
        "notice": "人工标注金标准（ground truth），供 OCR/字段评测使用",
        "pages": pages,
    }
