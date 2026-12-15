"""P4 第二步的服务层粘合：文档装配 + 向量缓存（SQLite）。

``city_data_governance`` 里的检索/问答逻辑保持无存储依赖；本模块负责：

- 从 OCR 任务结果装配检索文档（``{task_id, filename, blocks, tables}``）；
- 用 SQLite ``assistant_embeddings`` 表缓存向量，按 ``(模型, 文本哈希)`` 复用；
- 向 API 暴露缓存统计。

缓存只存「文本 → 向量」，不含原文，也不改变任何业务表。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

import numpy as np

from city_data_governance import llm

from . import database

_VECTOR_DTYPE = np.float32


class SqliteVectorCache:
    """向量缓存实现（满足 ``retrieval.VectorCache`` 协议）。"""

    def get_many(self, model: str, hashes: Sequence[str]) -> dict[str, list[float]]:
        hashes = [h for h in hashes if h]
        if not hashes:
            return {}
        out: dict[str, list[float]] = {}
        with database.get_conn() as conn:
            # SQLite 变量上限保守取 500，分批查
            for start in range(0, len(hashes), 500):
                part = hashes[start:start + 500]
                placeholders = ",".join("?" * len(part))
                rows = conn.execute(
                    f"SELECT text_hash, vector FROM assistant_embeddings "
                    f"WHERE model = ? AND text_hash IN ({placeholders})",
                    (model, *part),
                ).fetchall()
                for row in rows:
                    vec = np.frombuffer(row["vector"], dtype=_VECTOR_DTYPE)
                    out[row["text_hash"]] = vec.tolist()
        return out

    def put_many(self, model: str, items: Sequence[tuple[str, list[float]]]) -> None:
        if not items:
            return
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        rows = []
        for text_hash, vector in items:
            arr = np.asarray(vector, dtype=_VECTOR_DTYPE)
            rows.append((model, text_hash, int(arr.size), arr.tobytes(), now))
        with database.get_conn() as conn:
            conn.executemany(
                "INSERT INTO assistant_embeddings (model, text_hash, dim, vector, created_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(model, text_hash) DO UPDATE SET "
                "dim = excluded.dim, vector = excluded.vector, created_at = excluded.created_at",
                rows,
            )


def cache_stats() -> dict[str, Any]:
    """向量缓存统计（条数/模型/维度），供状态接口展示。"""
    try:
        with database.get_conn() as conn:
            rows = conn.execute(
                "SELECT model, COUNT(*) AS n, MAX(dim) AS dim FROM assistant_embeddings GROUP BY model"
            ).fetchall()
    except Exception:  # pragma: no cover - 未初始化时静默
        return {"available": False, "models": []}
    return {
        "available": True,
        "models": [{"model": r["model"], "count": r["n"], "dim": r["dim"]} for r in rows],
    }


def embedding_callable():
    """返回向量函数；LLM 关闭时返回 None（检索退化为纯关键词）。"""
    if not llm.config()["enabled"]:
        return None
    return llm.embed


def documents_from_task(
    task: dict,
    correction_map: dict[tuple[str, str], str] | None = None,
    classify_map: dict[str, dict] | None = None,
) -> list[dict]:
    """把一个 OCR 任务装配成检索文档列表。

    ``correction_map``：``(filename, block_id) -> corrected_text``，人工修正优先。
    ``classify_map``：``filename -> 分类结果``，供结构化路由直接使用。
    """
    result = task.get("result") or {}
    documents = []
    for file_ in result.get("files") or []:
        blocks = []
        filename = str(file_.get("filename", ""))
        for block in file_.get("blocks") or []:
            item = dict(block)
            corrected = (correction_map or {}).get((filename, block.get("block_id", "")))
            if corrected is not None:
                item["text"] = corrected
            blocks.append(item)
        documents.append({
            "task_id": task.get("task_id", ""),
            "filename": filename,
            "source_filename": file_.get("source_filename") or filename,
            "page_number": file_.get("page_number"),
            "blocks": blocks,
            "tables": file_.get("tables") or [],
            # PDF 页的分类结果落在源文件（source_filename）上，逐页文件需回查
            "classify": (classify_map or {}).get(filename)
            or (classify_map or {}).get(str(file_.get("source_filename") or ""), {}),
            # 修正后的全文：供结构化摘要/字段抽取使用（原任务里的 full_text 不含修正）
            "full_text": "\n".join(str(b.get("text") or "") for b in blocks),
        })
    return documents


def documents_from_tasks(
    tasks: Iterable[dict],
    classify_maps: dict[str, dict[str, dict]] | None = None,
) -> list[dict]:
    documents: list[dict] = []
    for task in tasks:
        documents.extend(
            documents_from_task(task, classify_map=(classify_maps or {}).get(task.get("task_id", "")))
        )
    return documents


def document_stats(documents: list[dict]) -> dict[str, Any]:
    return {
        "files": len(documents),
        "blocks": sum(len(d.get("blocks") or []) for d in documents),
        "tables": sum(len(d.get("tables") or []) for d in documents),
    }
