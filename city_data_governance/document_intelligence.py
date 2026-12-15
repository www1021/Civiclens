from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

from .review_optimizer import FUNDING_KEYWORDS, URGENCY_KEYWORDS

try:
    import pdfplumber
except Exception:  # pragma: no cover - optional dependency
    pdfplumber = None

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover - optional dependency
    PdfReader = None

try:
    from docx import Document
except Exception:  # pragma: no cover - optional dependency
    Document = None

try:
    from PIL import Image
except Exception:  # pragma: no cover - optional dependency
    Image = None

try:
    import pytesseract
except Exception:  # pragma: no cover - optional dependency
    pytesseract = None


AMOUNT_RE = re.compile(r"(?:(?:人民币)?\s*)?(\d[\d,]*(?:\.\d+)?)\s*(万元|亿元|元)")
DATE_RE = re.compile(r"\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?|\d{4}年\d{1,2}月")
STAMP_KEYWORDS = ["盖章", "印章", "公章", "签章", "盖单位章", "加盖"]
FORM_KEYWORDS = ["申请表", "登记表", "审批表", "申报表", "备案表"]
PROOF_KEYWORDS = ["证明", "承诺书", "说明", "函", "通知"]
TABLE_KEYWORDS = ["序号", "金额", "日期", "单位", "项目名称", "合计"]


def analyze_document(path: Path, text: str, table_frame: pd.DataFrame | None = None) -> dict[str, Any]:
    ext = path.suffix.lower()
    content = str(text or "")
    page_count = estimate_page_count(path, ext)
    has_table = detect_table(path, content, table_frame)
    amounts = extract_amounts(content)
    dates = extract_dates(content)
    ocr_confidence = extract_ocr_confidence(path, ext)

    return {
        "ocr_text": content if ext in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"} else "",
        "ocr_confidence": ocr_confidence,
        "low_confidence_count": 0,
        "low_confidence_ratio": 0.0,
        "layout_type": infer_layout_type(ext, content, has_table),
        "page_count": page_count,
        "has_table": int(has_table),
        "has_stamp": int(any(keyword in content for keyword in STAMP_KEYWORDS)),
        "extracted_amount": "；".join(amounts[:5]),
        "extracted_date": "；".join(dates[:5]),
    }


def build_classification_evidence(
    text: str,
    topic_name: str,
    topic_profiles: dict[str, list[str]],
    extra_keywords: list[str] | None = None,
) -> dict[str, Any]:
    content = str(text or "")
    keywords = list(topic_profiles.get(topic_name, []))
    keywords.extend(extra_keywords or [])
    keywords.extend(FUNDING_KEYWORDS + URGENCY_KEYWORDS)
    seen: set[str] = set()
    hits = []
    for keyword in keywords:
        keyword = str(keyword).strip()
        if keyword and keyword not in seen and keyword in content:
            seen.add(keyword)
            hits.append(keyword)
    return {
        "hit_keywords": "；".join(hits[:12]),
        "evidence_text": evidence_snippet(content, hits),
    }


def estimate_page_count(path: Path, ext: str) -> int:
    if ext == ".pdf":
        if pdfplumber is not None:
            try:
                with pdfplumber.open(str(path)) as pdf:
                    return len(pdf.pages)
            except Exception:
                pass
        if PdfReader is not None:
            try:
                return len(PdfReader(str(path)).pages)
            except Exception:
                pass
    if ext == ".docx" and Document is not None:
        try:
            doc = Document(str(path))
            paragraph_count = len([p for p in doc.paragraphs if p.text.strip()])
            return max(1, round(paragraph_count / 18))
        except Exception:
            return 1
    return 1


def detect_table(path: Path, text: str, table_frame: pd.DataFrame | None) -> bool:
    if table_frame is not None and not table_frame.empty:
        return True
    ext = path.suffix.lower()
    if ext in {".xlsx", ".xls", ".csv"}:
        return True
    if ext == ".docx" and Document is not None:
        try:
            return bool(Document(str(path)).tables)
        except Exception:
            pass
    return sum(1 for keyword in TABLE_KEYWORDS if keyword in str(text or "")) >= 3


def extract_ocr_confidence(path: Path, ext: str) -> float | str:
    if ext not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
        return ""
    if Image is None or pytesseract is None:
        return ""
    try:
        data = pytesseract.image_to_data(Image.open(path), lang="chi_sim+eng", output_type=pytesseract.Output.DICT)
        values = [float(v) for v in data.get("conf", []) if str(v).strip() not in {"", "-1"}]
        if not values:
            return ""
        return round(sum(values) / len(values) / 100, 4)
    except Exception:
        return ""


def infer_layout_type(ext: str, text: str, has_table: bool) -> str:
    content = str(text or "")
    if has_table:
        return "表格型材料"
    if any(keyword in content for keyword in FORM_KEYWORDS):
        return "申请表单"
    if any(keyword in content for keyword in PROOF_KEYWORDS):
        return "证明/承诺材料"
    if ext == ".pdf" and len(content) < 80:
        return "扫描件/图片PDF"
    return "正文材料"


def extract_amounts(text: str) -> list[str]:
    return [f"{value}{unit}" for value, unit in AMOUNT_RE.findall(str(text or ""))]


def extract_dates(text: str) -> list[str]:
    return DATE_RE.findall(str(text or ""))


def evidence_snippet(text: str, hits: list[str], width: int = 90) -> str:
    content = re.sub(r"\s+", " ", str(text or "")).strip()
    if not content:
        return ""
    positions = [content.find(keyword) for keyword in hits if keyword and content.find(keyword) >= 0]
    if positions:
        start = max(0, min(positions) - 24)
        return content[start:start + width]
    return content[:width]
