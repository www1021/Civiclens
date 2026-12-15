from __future__ import annotations

import re
from typing import Any


DEFAULT_APPROVAL_REQUIREMENT_PROFILES: dict[str, dict[str, Any]] = {
    "工程建设审批材料包": {
        "required_items": [
            {"name": "申请表", "keywords": ["申请表", "申报表", "审批表"]},
            {"name": "主体证明", "keywords": ["营业执照", "身份证", "法人", "主体证明"]},
            {"name": "项目基本信息", "keywords": ["项目名称", "建设单位", "项目地址", "工程名称"]},
            {"name": "土地或规划材料", "keywords": ["土地", "规划", "用地", "选址", "许可证"]},
            {"name": "施工或设计材料", "keywords": ["施工", "设计", "图纸", "合同", "监理"]},
            {"name": "资金或造价材料", "keywords": ["资金", "预算", "造价", "合同金额", "万元"]},
            {"name": "时间节点材料", "keywords": ["开工", "竣工", "截止", "工期", "日期"]},
            {"name": "承诺书或证明文件", "keywords": ["承诺书", "证明", "说明", "函"]},
        ]
    }
}


def check_completeness(
    results: list[dict[str, Any]],
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profile = profile or DEFAULT_APPROVAL_REQUIREMENT_PROFILES["工程建设审批材料包"]
    required_items = list(profile.get("required_items", []))
    matched_items = []
    missing_items = []
    texts = [joined_text(item) for item in results]

    for requirement in required_items:
        name = str(requirement.get("name", "未命名要件"))
        keywords = [str(keyword) for keyword in requirement.get("keywords", []) if str(keyword).strip()]
        matches = [
            item.get("filename", "")
            for item, text in zip(results, texts)
            if any(keyword in text for keyword in keywords)
        ]
        if matches:
            matched_items.append({"name": name, "matched_files": matches[:5], "keywords": keywords})
        else:
            missing_items.append({"name": name, "keywords": keywords})

    anomalies = detect_anomalies(results, texts)
    total = max(len(required_items), 1)
    completeness_score = round((total - len(missing_items)) / total, 4)
    return {
        "profile_name": str(profile.get("name") or "工程建设审批材料包"),
        "file_count": len(results),
        "required_count": len(required_items),
        "matched_count": len(matched_items),
        "missing_count": len(missing_items),
        "completeness_score": completeness_score,
        "completeness_level": level_for_score(completeness_score),
        "matched_items": matched_items,
        "missing_items": missing_items,
        "anomalies": anomalies,
        "overall_suggestion": build_suggestion(missing_items, anomalies),
    }


def detect_anomalies(results: list[dict[str, Any]], texts: list[str]) -> list[dict[str, str]]:
    anomalies: list[dict[str, str]] = []
    if any("过期" in text or "逾期" in text for text in texts):
        anomalies.append({"type": "日期异常", "message": "材料中出现过期或逾期表述，建议复核办理时效。"})

    amount_files = [str(item.get("filename", "")) for item in results if str(item.get("extracted_amount", "")).strip()]
    funding_docs = [text for text in texts if any(keyword in text for keyword in ["资金", "预算", "造价", "合同金额", "万元", "亿元"])]
    if funding_docs and not amount_files:
        anomalies.append({"type": "金额异常", "message": "存在资金或造价表述，但未抽取到明确金额字段。"})

    project_names = sorted({name for text in texts for name in extract_project_names(text)})
    if len(project_names) > 1:
        anomalies.append({"type": "名称不一致", "message": "材料中出现多个疑似项目名称：" + "、".join(project_names[:5])})

    versions = [text for text in texts if re.search(r"修订版|变更|补充协议|第\s*\d+\s*版", text)]
    if len(versions) >= 2:
        anomalies.append({"type": "版本冲突", "message": "材料包中存在多个变更或修订版本，建议人工确认最终版本。"})

    return anomalies


def joined_text(item: dict[str, Any]) -> str:
    return " ".join(str(item.get(key, "")) for key in [
        "filename", "title", "topic_name", "content_preview", "evidence_text", "review_reason",
    ])


def extract_project_names(text: str) -> list[str]:
    names = []
    for pattern in [r"项目名称[:：]\s*([\u4e00-\u9fa5A-Za-z0-9（）()_-]{3,32})", r"工程名称[:：]\s*([\u4e00-\u9fa5A-Za-z0-9（）()_-]{3,32})"]:
        names.extend(re.findall(pattern, text))
    return names


def level_for_score(score: float) -> str:
    if score >= 0.85:
        return "完整"
    if score >= 0.6:
        return "基本完整"
    return "缺项较多"


def build_suggestion(missing_items: list[dict[str, Any]], anomalies: list[dict[str, str]]) -> str:
    if not missing_items and not anomalies:
        return "材料包要件较完整，可进入常规归档或抽检复核。"
    parts = []
    if missing_items:
        parts.append("补充" + "、".join(item["name"] for item in missing_items[:4]))
    if anomalies:
        parts.append("人工核验" + "、".join(item["type"] for item in anomalies[:3]))
    return "建议" + "，并".join(parts) + "。"
