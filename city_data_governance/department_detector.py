from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ORG_PATTERN = re.compile(
    r"([\u4e00-\u9fa5]{2,32}(?:局|厅|委|办|处|中心|政府|大学|学院|研究院|集团|公司|协会|部门))"
)


@dataclass
class DepartmentMatch:
    department: str
    raw_matches: list[str]
    confidence: float


class DepartmentDetector:
    def __init__(self, rules_path: str | Path):
        self.rules_path = Path(rules_path)
        self.rules = self._load_rules(self.rules_path)
        self.default_department = str(self.rules.get("default_department", "未识别部门"))
        self.departments: list[dict[str, Any]] = list(self.rules.get("departments", []))

    def detect(self, filename: str, text: str, title: str = "") -> DepartmentMatch:
        leading_text = (text or "")[:500]
        combined = f"{filename}\n{title or ''}\n{text or ''}"
        raw_matches = unique_keep_order(ORG_PATTERN.findall(combined))
        scores: dict[str, float] = {}

        for item in self.departments:
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            score = 0.0
            score += self._score_terms([name], filename, title, leading_text, text, raw_matches, 6.0)
            score += self._score_terms(item.get("aliases", []), filename, title, leading_text, text, raw_matches, 4.6)
            score += self._score_terms(item.get("children", []), filename, title, leading_text, text, raw_matches, 4.2)
            score += self._score_terms(item.get("regions", []), filename, title, leading_text, text, raw_matches, 1.2)
            score += self._score_terms(item.get("business_keywords", []), filename, title, leading_text, text, raw_matches, 1.0)
            score += self._score_terms(item.get("keywords", []), filename, title, leading_text, text, raw_matches, 1.5)
            scores[name] = score

        if scores:
            best_name, best_score = max(scores.items(), key=lambda pair: pair[1])
            if best_score > 0:
                return DepartmentMatch(
                    department=best_name,
                    raw_matches=raw_matches[:5],
                    confidence=round(min(best_score / 12.0, 1.0), 4),
                )

        if raw_matches:
            return DepartmentMatch(
                department=raw_matches[0],
                raw_matches=raw_matches[:5],
                confidence=0.45,
            )

        return DepartmentMatch(
            department=self.default_department,
            raw_matches=[],
            confidence=0.0,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "rules_path": str(self.rules_path),
            "default_department": self.default_department,
            "departments": [
                {
                    "name": item.get("name", ""),
                    "alias_count": len(item.get("aliases", [])),
                    "child_count": len(item.get("children", [])),
                    "keyword_count": len(item.get("business_keywords", item.get("keywords", []))),
                    "keywords_preview": item.get("business_keywords", item.get("keywords", []))[:6],
                }
                for item in self.departments
            ],
        }

    @staticmethod
    def mine_unrecognized(matches: list[list[str]] | list[str], known_departments: set[str] | None = None) -> list[dict[str, Any]]:
        known = known_departments or set()
        flattened: list[str] = []
        for item in matches:
            if isinstance(item, list):
                flattened.extend(item)
            else:
                flattened.append(str(item))
        counts: dict[str, int] = {}
        for value in flattened:
            value = str(value).strip()
            if value and value not in known:
                counts[value] = counts.get(value, 0) + 1
        return [
            {"candidate": name, "count": count}
            for name, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:20]
        ]

    @staticmethod
    def _load_rules(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {"default_department": "未识别部门", "departments": []}
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def _score_terms(
        terms: list[str],
        filename: str,
        title: str,
        leading_text: str,
        text: str,
        raw_matches: list[str],
        base_weight: float,
    ) -> float:
        score = 0.0
        for raw_term in terms:
            term = str(raw_term).strip()
            if not term:
                continue
            if term in filename:
                score += base_weight * 1.35
            if title and term in title:
                score += base_weight * 1.15
            if term in leading_text:
                score += base_weight * 0.75
            elif term in text:
                score += base_weight * 0.38
            if any(term in match or match in term for match in raw_matches):
                score += base_weight * 0.8
        return score


def unique_keep_order(values: list[str]) -> list[str]:
    seen = set()
    out = []
    for value in values:
        normalized = str(value).strip()
        if normalized and normalized not in seen:
            out.append(normalized)
            seen.add(normalized)
    return out
