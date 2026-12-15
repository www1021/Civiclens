from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


URGENCY_KEYWORDS = ["紧急", "立即", "尽快", "限期", "截止", "报送", "提交", "审批", "逾期", "公示"]
FUNDING_KEYWORDS = ["资金", "预算", "经费", "补助", "财政", "贷款", "融资", "金融", "万元", "亿元", "拨付"]


def score_review_priority(df: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    out = df.copy()
    membership = pd.to_numeric(out["membership_strength"], errors="coerce").fillna(0)
    margin = pd.to_numeric(out["membership_margin"], errors="coerce").fillna(0)
    quality = pd.to_numeric(out["quality_score"], errors="coerce").fillna(0)
    text = out["content"].fillna("").astype(str)

    margin_risk = np.clip(1 - margin / 0.12, 0, 1)
    out["misclassification_risk_score"] = np.clip((1 - membership) * 0.55 + margin_risk * 0.25 + (1 - quality) * 0.20, 0, 1)
    out["urgency_score"] = text.map(lambda s: keyword_score(s, URGENCY_KEYWORDS))
    out["funding_sensitivity_score"] = text.map(lambda s: keyword_score(s, FUNDING_KEYWORDS))
    out["review_necessity_score"] = np.clip(
        0.45 * out["misclassification_risk_score"] + 0.35 * (1 - quality) + 0.20 * (margin < 0.08).astype(float),
        0,
        1,
    )

    weights = normalize_weights(weights)
    out["priority_score"] = (
        weights["misclassification_risk"] * out["misclassification_risk_score"]
        + weights["urgency"] * out["urgency_score"]
        + weights["review_need"] * out["review_necessity_score"]
        + weights["funding_sensitivity"] * out["funding_sensitivity_score"]
    )
    out["priority_level"] = pd.cut(
        out["priority_score"],
        bins=[-0.01, 0.40, 0.65, 1.01],
        labels=["低", "中", "高"],
    ).astype(str)
    out["review_minutes"] = (
        5
        + 6 * (quality < 0.45).astype(float)
        + 4 * (margin < 0.08).astype(float)
        + 3 * (out["funding_sensitivity_score"] > 0).astype(float)
        + 2 * (out["urgency_score"] > 0).astype(float)
    )
    out["suggest_manual_review"] = (
        (out["priority_score"] >= 0.40)
        | (out["membership_strength"] < 0.44)
        | (out["membership_margin"] < 0.014)
        | (out["quality_score"] < 0.35)
    ).astype(int)
    out["review_reason"] = out.apply(review_reason, axis=1)
    return out.sort_values(["priority_score", "misclassification_risk_score"], ascending=False).reset_index(drop=True)


def keyword_score(text: str, keywords: list[str]) -> float:
    hits = sum(1 for kw in keywords if kw in text)
    return min(hits / 3.0, 1.0)


def normalize_weights(weights: dict[str, float]) -> dict[str, float]:
    defaults = {
        "misclassification_risk": 0.34,
        "urgency": 0.22,
        "review_need": 0.29,
        "funding_sensitivity": 0.15,
    }
    merged = {**defaults, **weights}
    total = sum(max(v, 0) for v in merged.values()) or 1
    return {k: max(v, 0) / total for k, v in merged.items()}


def review_reason(row: pd.Series) -> str:
    reasons = []
    if row["misclassification_risk_score"] >= 0.65:
        reasons.append("归属风险高")
    if row["quality_score"] < 0.35:
        reasons.append("文本质量低")
    if row["urgency_score"] > 0:
        reasons.append("存在时效要求")
    if row["funding_sensitivity_score"] > 0:
        reasons.append("涉及资金敏感信息")
    if not reasons:
        reasons.append("常规抽检")
    return "；".join(reasons)


def load_resource_scenarios(path: str | None, candidate_count: int) -> pd.DataFrame:
    if path and Path(path).exists():
        df = pd.read_excel(path, sheet_name=0)
        scenario_col = find_col(df, ["场景编号", "场景", "scenario"])
        hours_col = find_col(df, ["每日可用人工工时", "工时", "小时"])
        count_col = find_col(df, ["人工复核能力上限", "复核数量", "数量上限"])
        return pd.DataFrame({
            "scenario": df[scenario_col].astype(str) if scenario_col else [f"S{i+1}" for i in range(len(df))],
            "max_hours": pd.to_numeric(df[hours_col], errors="coerce") if hours_col else np.nan,
            "max_review_count": pd.to_numeric(df[count_col], errors="coerce") if count_col else np.nan,
        })

    return pd.DataFrame({
        "scenario": ["S1_资源紧张", "S2_常规资源", "S3_资源充足"],
        "max_hours": [60, 80, 100],
        "max_review_count": [max(1, int(candidate_count * r)) for r in (0.15, 0.30, 0.50)],
    })


def find_col(df: pd.DataFrame, keywords: list[str]) -> str | None:
    for col in df.columns:
        col_s = str(col)
        if any(kw in col_s for kw in keywords):
            return col
    return None


def select_review_queues(df_priority: pd.DataFrame, scenario_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    candidates = df_priority[df_priority["suggest_manual_review"] == 1].copy()
    selected_frames = []
    summary_rows = []
    for _, scenario in scenario_df.iterrows():
        max_count = int(scenario["max_review_count"]) if pd.notna(scenario["max_review_count"]) else len(candidates)
        max_minutes = float(scenario["max_hours"]) * 60 if pd.notna(scenario["max_hours"]) else float("inf")
        selected = []
        used_minutes = 0.0
        for _, row in candidates.iterrows():
            if len(selected) >= max_count:
                break
            if used_minutes + float(row["review_minutes"]) > max_minutes:
                continue
            selected.append(row)
            used_minutes += float(row["review_minutes"])
        selected_df = pd.DataFrame(selected)
        if not selected_df.empty:
            selected_df["scenario"] = scenario["scenario"]
            selected_df["scenario_rank"] = np.arange(1, len(selected_df) + 1)
            selected_frames.append(selected_df)
        high_total = int((candidates["priority_level"] == "高").sum())
        high_selected = int((selected_df["priority_level"] == "高").sum()) if not selected_df.empty else 0
        summary_rows.append({
            "场景名称": scenario["scenario"],
            "候选复核总数": len(candidates),
            "选中复核数量": len(selected_df),
            "使用人工分钟": round(used_minutes, 2),
            "高优先级覆盖数": high_selected,
            "高优先级总数": high_total,
            "高优先级覆盖率": round(high_selected / high_total, 4) if high_total else 1.0,
            "平均优先级得分": round(float(selected_df["priority_score"].mean()), 4) if not selected_df.empty else 0,
        })
    all_selected = pd.concat(selected_frames, ignore_index=True) if selected_frames else pd.DataFrame()
    return all_selected, pd.DataFrame(summary_rows)
