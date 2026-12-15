from __future__ import annotations

from typing import Any


def build_lifecycle_summary(results: list[dict[str, Any]], completeness: dict[str, Any] | None = None) -> dict[str, Any]:
    departments = sorted({str(item.get("department", "")) for item in results if item.get("department")})
    topics = sorted({str(item.get("topic_name", "")) for item in results if item.get("topic_name")})
    high_risk = [item for item in results if str(item.get("risk_level", "")) == "高"]
    review_items = [item for item in results if int(item.get("suggest_manual_review", 0) or 0) == 1]
    amounts = [str(item.get("extracted_amount", "")) for item in results if str(item.get("extracted_amount", "")).strip()]
    dates = [str(item.get("extracted_date", "")) for item in results if str(item.get("extracted_date", "")).strip()]

    nodes = []
    for department in departments:
        nodes.append({"type": "部门", "name": department})
    for topic in topics:
        nodes.append({"type": "审批事项/材料类别", "name": topic})
    for item in results[:80]:
        nodes.append({
            "type": "材料",
            "name": str(item.get("filename", "")),
            "department": item.get("department", ""),
            "topic_name": item.get("topic_name", ""),
            "risk_level": item.get("risk_level", ""),
        })

    return {
        "project_name": infer_project_name(results),
        "file_count": len(results),
        "department_count": len(departments),
        "topic_count": len(topics),
        "review_count": len(review_items),
        "high_risk_count": len(high_risk),
        "departments": departments,
        "topics": topics,
        "amounts": amounts[:8],
        "dates": dates[:8],
        "completeness_level": (completeness or {}).get("completeness_level", ""),
        "nodes": nodes,
    }


def infer_project_name(results: list[dict[str, Any]]) -> str:
    for item in results:
        title = str(item.get("title") or item.get("filename") or "").strip()
        if "工程" in title or "项目" in title:
            return title[:40]
    return "上传材料包"
