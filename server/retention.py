"""任务产物与记录保留策略（P6 · 任务清理策略）。

## 为什么需要

上传目录 ``outputs/upload_jobs`` **只增不减**：每次上传都新建 ``uploads_xxx/`` 临时目录、
``pdf_pages/`` 渲染页、``preprocessed/`` 处理图，导出再落 ``export_xxx/`` 与
``*_classified.zip``。数据库里 ``async_tasks.result_json`` 也逐条变大。跑久了磁盘会被
无声吃满，而且没人知道哪些是垃圾、哪些是有人在复核的成果。

## 设计原则：**宁可留，不可误删**

人工成果是本系统的核心产出（复核闭环、标注金标准）。因此清理有一条硬规则：

    **任何带人工痕迹的任务，永远不删。**

具体判定（任一命中即受保护）：

- 有 ``block_corrections`` / ``table_cell_corrections`` / ``classification_corrections``；
- 有 ``block_type_annotations`` / ``field_annotations``；
- 该 job 仍有 ``待复核`` 状态的条目（复核没做完）；
- 处于 ``queued`` / ``processing`` 的任务（还在跑，删了会丢结果）；
- 落在 ``min_age_days`` 保护期内（默认 7 天，给「刚传完就发现传错」留反悔窗口）。

删除动作一律 ``--dry-run`` 优先：:func:`plan_cleanup` 只算不删，:func:`run_cleanup` 才落刀。

## 两套触发条件

- **保留窗口**（``--max-age-days``，默认 30 天）：超过且无人工痕迹的产物才可删；
- **磁盘配额**（``--max-total-mb``，默认 2048MB）：超了就从最旧的可删项开始删，
  直到落回配额内。这条保证「即使都不超期，磁盘也不会无限涨」。

两者都只对**可删项**生效，受保护项一个字节都不动。
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .database import get_conn

# 默认策略（均可通过 CLI / 环境变量覆盖）
DEFAULT_MAX_AGE_DAYS = 30       # 超过这个天数的「无人工痕迹」产物才可清理
DEFAULT_MIN_AGE_DAYS = 7        # 保护期：最近 N 天一律不删
DEFAULT_MAX_TOTAL_MB = 2048     # upload_jobs 总配额

# 会占用磁盘的临时目录前缀（都在 UPLOAD_ROOT 下）。仅作文档说明用——
# 清理不按名字白名单，而是「扫全量 + 按年龄与人工痕迹判定」，避免新命名的目录漏网。
TEMP_PREFIXES = ("uploads_", "export_", "preprocessed", "pdf_pages")

# 这些表记录「人工痕迹」，有记录的任务受保护
HUMAN_TRACE_TABLES = (
    "block_corrections",
    "table_cell_corrections",
    "classification_corrections",
    "block_type_annotations",
    "field_annotations",
)

# 仍在复核中的状态（未完成 = 人工还在用）
ACTIVE_REVIEW_STATUS = ("待复核",)


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _dir_size(path: Path) -> int:
    """目录占用字节数（递归；文件不存在返回 0）。"""
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


# --------------------------------------------------------------------------- #
# 受保护判定
# --------------------------------------------------------------------------- #
def protected_task_ids() -> set[str]:
    """返回**受保护**的 task_id / job_id 集合（有人工痕迹或仍在复核）。"""
    protected: set[str] = set()
    conn = get_conn()
    try:
        for table in HUMAN_TRACE_TABLES:
            try:
                rows = conn.execute(f"SELECT DISTINCT task_id FROM {table}").fetchall()
            except Exception:
                # 表可能不存在（首次启动）——忽略，不阻断清理
                continue
            protected.update(str(r[0]) for r in rows if r and r[0])
        # 仍在复核中的 job
        try:
            marks = ",".join("?" * len(ACTIVE_REVIEW_STATUS))
            rows = conn.execute(
                f"SELECT DISTINCT job_id FROM job_items WHERE review_status IN ({marks})",
                ACTIVE_REVIEW_STATUS,
            ).fetchall()
            protected.update(str(r[0]) for r in rows if r and r[0])
        except Exception:
            pass
        # 未完成的任务
        try:
            rows = conn.execute(
                "SELECT task_id FROM async_tasks WHERE status IN ('queued','processing')"
            ).fetchall()
            protected.update(str(r[0]) for r in rows if r and r[0])
        finally:
            conn.close()
    except Exception:
        pass
    return protected


# --------------------------------------------------------------------------- #
# 计划（只算不删）
# --------------------------------------------------------------------------- #
@dataclass
class CleanupPlan:
    """清理计划。``items`` 是候选动作，执行前可完整预览。"""

    removable: list[dict] = field(default_factory=list)
    protected_dirs: list[str] = field(default_factory=list)
    stale_dirs: list[str] = field(default_factory=list)   # 超龄但不可删（受保护）
    total_bytes: int = 0
    removable_bytes: int = 0
    protected_count: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_bytes": self.total_bytes,
            "total_mb": round(self.total_bytes / 1048576, 2),
            "removable_bytes": self.removable_bytes,
            "removable_mb": round(self.removable_bytes / 1048576, 2),
            "removable_count": len(self.removable),
            "protected_count": self.protected_count,
            "items": self.removable,
            "protected": self.protected_dirs,
            "stale_but_protected": self.stale_dirs,
            "notes": self.notes,
        }


def plan_cleanup(
    upload_root: Path,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    min_age_days: int = DEFAULT_MIN_AGE_DAYS,
    max_total_mb: int | None = None,
) -> CleanupPlan:
    """计算清理计划。**不删除任何文件。**

    可删集合 = **保留窗口 ∪ 磁盘配额**（并集，不是二选一）：

    - ``max_age_days``：超过此时长且无人工痕迹的产物可删，**与当前占用无关**；
    - ``max_total_mb``：给了就额外保证「总占用落回配额内」——超配额时**放宽删龄**，
      但保护期 ``min_age_days`` 仍兜底，从最旧的可删项开始补足。

    两套策略都只对**可删项**生效；有��工痕迹或仍在保护期内的，一个字节都不动。
    """
    plan = CleanupPlan()
    if not upload_root.exists():
        plan.notes.append(f"目录不存在：{upload_root}")
        return plan

    protected = protected_task_ids()
    now = _now()
    cutoff_delete = now - timedelta(days=max_age_days)
    cutoff_protect = now - timedelta(days=min_age_days)

    # 目录与文件统一扫一遍（upload_root 下两类并存）
    aged: list[dict] = []        # 已超删龄 → 按保留窗口即可删
    quota_pool: list[dict] = []  # 未超删龄但已过保护期 → 仅配额兜底时才动
    for child in sorted(upload_root.iterdir()):
        is_dir = child.is_dir()
        if not is_dir and not child.is_file():
            continue
        stat = child.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone()
        size = _dir_size(child)
        plan.total_bytes += size

        # zip 产物的归属 job 由文件名推导（<job_id>_classified.zip）
        owner = child.name.split("_classified")[0]
        if child.name in protected or owner in protected:
            # 有人工痕迹 → 永不动。记进 protected_dirs 供报告展示。
            plan.protected_count += 1
            plan.protected_dirs.append(child.name)
            if mtime < cutoff_delete:
                plan.stale_dirs.append(child.name)
            continue
        if mtime >= cutoff_protect:
            # 保护期内（给「刚传完就发现传错」留反悔窗口）
            plan.protected_count += 1
            plan.protected_dirs.append(child.name)
            continue

        item = {
            "name": child.name,
            "path": str(child),
            "size": size,
            "mtime": mtime.isoformat(timespec="seconds"),
            "kind": "job_dir" if is_dir else "file",
        }
        (quota_pool if mtime >= cutoff_delete else aged).append(item)

    plan.removable = sorted(aged, key=lambda x: x["mtime"])

    # 超配额 → 从 quota_pool（最旧优先）补足；受保护项依旧不动
    if max_total_mb is not None:
        budget = max_total_mb * 1048576
        freed_by_aged = sum(i["size"] for i in plan.removable)
        remaining = plan.total_bytes - freed_by_aged
        extra: list[dict] = []
        for item in sorted(quota_pool, key=lambda x: x["mtime"]):
            if remaining - sum(e["size"] for e in extra) <= budget:
                break
            extra.append(item)
        if extra:
            plan.notes.append(
                f"超出配额 {max_total_mb}MB，额外纳入 {len(extra)} 项（最旧优先）"
            )
            plan.removable.extend(extra)
            plan.removable.sort(key=lambda x: x["mtime"])

    plan.removable_bytes = sum(i["size"] for i in plan.removable)
    if plan.removable:
        plan.notes.append(
            f"可清理 {len(plan.removable)} 项，释放 {round(plan.removable_bytes / 1048576, 1)}MB"
        )
    if plan.stale_dirs:
        plan.notes.append(
            f"{len(plan.stale_dirs)} 项已超龄但有人工痕迹，受保护不删"
        )
    return plan


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #
def run_cleanup(plan: CleanupPlan) -> dict[str, Any]:
    """按计划删除产物。**返回实际删除结果**。

删除范围由 :func:`plan_cleanup` 算好——它已经按「保留窗口 ∪ 磁盘配额」取了并集
（见该函数 ``quota_force`` 参数），这里只负责按顺序执行，不二次判断策略。
"""
    deleted: list[dict] = []
    freed = 0
    for item in plan.removable:
        path = Path(item["path"])
        try:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            else:
                continue
            deleted.append(item)
            freed += item["size"]
        except Exception as exc:  # 单项失败不阻断整批
            item["error"] = f"{type(exc).__name__}: {exc}"[:120]
    return {
        "deleted_count": len(deleted),
        "freed_bytes": freed,
        "freed_mb": round(freed / 1048576, 2),
        "deleted": deleted,
        "failed": [i for i in plan.removable if i.get("error")],
    }


def cleanup_db_records(
    keep_days: int = 90,
    dry_run: bool = False,
) -> dict[str, Any]:
    """清理数据库里的过期任务记录（``async_tasks``）。

    与文件清理**分开**且更保守：数据库记录很小但承载历史，且 ``result_json``
    可能很大。默认保留 90 天，且受保护任务不删。
    """
    protected = protected_task_ids()
    cutoff = (_now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT task_id, created_at, LENGTH(result_json) FROM async_tasks "
            "WHERE created_at < ? AND status IN ('succeeded','failed')",
            (cutoff,),
        ).fetchall()
        victims = [
            {"task_id": r[0], "created_at": r[1], "result_bytes": r[2] or 0}
            for r in rows if r and r[0] not in protected
        ]
        if not victims or dry_run:
            return {"candidates": len(victims), "deleted": 0,
                    "freed_bytes": sum(v["result_bytes"] for v in victims),
                    "items": victims[:20], "dry_run": dry_run}
        ids = [(v["task_id"],) for v in victims]
        conn.executemany("DELETE FROM async_tasks WHERE task_id = ?", ids)
        conn.commit()
        return {"candidates": len(victims), "deleted": len(victims),
                "freed_bytes": sum(v["result_bytes"] for v in victims),
                "items": victims[:20], "dry_run": dry_run}
    except Exception as exc:
        return {"candidates": 0, "deleted": 0, "freed_bytes": 0,
                "error": f"{type(exc).__name__}: {exc}"[:160], "dry_run": dry_run}
    finally:
        conn.close()