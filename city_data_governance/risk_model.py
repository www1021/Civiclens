from __future__ import annotations

from typing import Any


def enrich_risk(row: dict[str, Any], completeness: dict[str, Any] | None = None) -> dict[str, Any]:
    confidence = to_float(row.get("confidence", row.get("membership_strength", 0)))
    quality = to_float(row.get("quality_score", 0))
    priority = to_float(row.get("priority_score", 0))
    funding = to_float(row.get("funding_sensitivity_score", 0))
    urgency = to_float(row.get("urgency_score", 0))
    completeness_risk = 0.0
    version_risk = 0.0
    if completeness:
        completeness_risk = 1 - to_float(completeness.get("completeness_score", 1))
        version_risk = 1.0 if any(item.get("type") == "版本冲突" for item in completeness.get("anomalies", [])) else 0.0

    classification_risk = max(0.0, 1 - confidence)
    quality_risk = max(0.0, 1 - quality)
    risk_score = min(
        1.0,
        0.30 * classification_risk
        + 0.22 * quality_risk
        + 0.16 * funding
        + 0.12 * urgency
        + 0.12 * completeness_risk
        + 0.08 * version_risk
        + 0.12 * priority,
    )
    factors = risk_factors(row, classification_risk, quality_risk, funding, urgency, completeness_risk, version_risk)
    level = risk_level(risk_score)
    return {
        "risk_score": round(risk_score, 4),
        "risk_level": level,
        "risk_factors": "；".join(factors) or "常规风险",
        "action_suggestion": action_suggestion(level, factors),
    }


def risk_factors(
    row: dict[str, Any],
    classification_risk: float,
    quality_risk: float,
    funding: float,
    urgency: float,
    completeness_risk: float,
    version_risk: float,
) -> list[str]:
    factors = []
    if classification_risk >= 0.5:
        factors.append("分类低置信")
    if quality_risk >= 0.65:
        factors.append("文本质量低")
    if funding > 0:
        factors.append("涉资金")
    if urgency > 0:
        factors.append("涉时效")
    if completeness_risk >= 0.2:
        factors.append("审批要件缺项")
    if version_risk > 0:
        factors.append("版本冲突")
    if str(row.get("department", "")) == "未识别部门":
        factors.append("部门未识别")
    return factors


def risk_level(score: float) -> str:
    if score >= 0.65:
        return "高"
    if score >= 0.4:
        return "中"
    return "低"


def action_suggestion(level: str, factors: list[str]) -> str:
    if level == "高":
        return "优先进入人工复核，核验材料归属、要件完整性和关键字段。"
    if "涉资金" in factors or "涉时效" in factors:
        return "建议抽检复核，重点查看金额、日期和办理时限。"
    if level == "中":
        return "建议按复核队列安排人工确认。"
    return "可常规归档，保留抽检记录。"


def to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0
