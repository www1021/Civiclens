"""复核资源调度：复用管道的优先级评分与资源约束算法，为 Web 端生成复核队列。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from city_data_governance.config import load_config
from city_data_governance.pipeline import attach_topic_result, enrich_quality, load_and_split_data
from city_data_governance.review_optimizer import (
    load_resource_scenarios,
    score_review_priority,
    select_review_queues,
)
from city_data_governance.text_model import TopicModel

# 每个场景返回前端的队列条数上限，避免响应过大
QUEUE_PREVIEW_LIMIT = 120


@lru_cache(maxsize=1)
def compute_review_schedule(config_path: str) -> dict:
    """按配置重算一次复核调度：优先级评分 + 资源场景 + 复核队列，结果进程内缓存。"""
    cfg = load_config(config_path)
    history, incremental = load_and_split_data(cfg)
    history = enrich_quality(history)
    incremental = enrich_quality(incremental)

    model = TopicModel(
        topic_count=cfg.topic_count,
        max_features=cfg.max_features,
        topic_profiles=cfg.topic_profiles,
        random_state=cfg.random_state,
        model_backend=cfg.model_backend,
        tokenizer_backend=cfg.tokenizer_backend,
        svd_components=cfg.svd_components,
    )
    labels, membership = model.fit_predict(history["cleaned_text"])
    inc_labels, inc_membership = model.predict(incremental["cleaned_text"])
    archive = attach_topic_result(incremental, inc_labels, inc_membership, model)
    priority = score_review_priority(archive, cfg.weights)

    candidate_count = int(priority["suggest_manual_review"].sum())
    scenario_df = load_resource_scenarios(cfg.resource_rules_path, candidate_count)
    queue_df, summary_df = select_review_queues(priority, scenario_df)

    total = len(priority)
    scenarios = []
    for row in summary_df.to_dict(orient="records"):
        scenario_name = str(row.get("场景名称", ""))
        constraint = scenario_df[scenario_df["scenario"] == scenario_name]
        scenarios.append({
            "scenario": scenario_name,
            "max_hours": float(constraint["max_hours"].iloc[0]) if not constraint.empty else None,
            "max_review_count": int(constraint["max_review_count"].iloc[0]) if not constraint.empty else None,
            "candidate_count": int(row.get("候选复核总数", 0)),
            "selected_count": int(row.get("选中复核数量", 0)),
            "used_minutes": float(row.get("使用人工分钟", 0)),
            "high_total": int(row.get("高优先级总数", 0)),
            "high_selected": int(row.get("高优先级覆盖数", 0)),
            "high_coverage": float(row.get("高优先级覆盖率", 0)),
            "avg_priority_score": float(row.get("平均优先级得分", 0)),
        })

    queues: dict[str, list[dict]] = {}
    if not queue_df.empty:
        for scenario_name, group in queue_df.groupby("scenario"):
            queues[str(scenario_name)] = [
                {
                    "rank": int(item.get("scenario_rank", index + 1)),
                    "doc_id": str(item.get("doc_id", "")),
                    "topic_name": str(item.get("topic_name", "")),
                    "priority_level": str(item.get("priority_level", "")),
                    "priority_score": round(float(item.get("priority_score", 0)), 4),
                    "membership_strength": round(float(item.get("membership_strength", 0)), 4),
                    "membership_margin": round(float(item.get("membership_margin", 0)), 4),
                    "review_minutes": float(item.get("review_minutes", 0)),
                    "review_reason": str(item.get("review_reason", "")),
                    "content_preview": str(item.get("content_preview", ""))[:120],
                }
                for index, (_, item) in enumerate(group.head(QUEUE_PREVIEW_LIMIT).iterrows())
            ]

    return {
        "total_materials": total,
        "candidate_count": candidate_count,
        "reduction_rate": round(1 - candidate_count / max(total, 1), 4),
        "avg_quality": round(float(priority["quality_score"].mean()), 4) if total else 0,
        "high_priority_count": int((priority["priority_level"] == "高").sum()),
        "scenarios": scenarios,
        "queues": queues,
        "source": {
            "history_rows": len(history),
            "incremental_rows": len(incremental),
            "model_backend": model.backend_used_,
            "tokenizer": model.tokenizer_used_,
        },
    }
