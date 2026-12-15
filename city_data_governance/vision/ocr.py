"""RapidOCR 文字识别适配层（P2 OCR 接入主流程）。

rapidocr（onnxruntime 后端）为**可选依赖**：主环境缺失时优雅降级，
``ocr_available()`` 返回 False，``ocr_image`` 返回降级结果而非抛异常。
契约对齐 ``document-parse-result`` schema 的 ``blocks``（text/bbox/confidence/
reading_order/source），坐标原始像素。

注意：本模块只做「纯文字 OCR」。版面分析（PP-DocLayout）与表格结构（SLANet）
是 Paddle 生态重依赖，仍锁 ``.venv-vision``，不在此模块职责内。
"""

from __future__ import annotations

from typing import Any

import re

_OCR = None  # lazy-init singleton

# 低置信阈值：block.confidence 低于该值视为「识别不准」，触发人工复核信号（P3 第 4 条）。
# 0.9 由 36 页真实政务材料标定（2026-10-17）：0.9 拦住 98.8% 的错误字符（82/83），
# 误拦仅 3 个短块；原 0.6 在真实材料上永不触发（RapidOCR 置信度分布严重右偏，p5=0.973）。
LOW_CONF_THRESHOLD = 0.9

# 页码模式：页脚页码（如「— 2 —」「-13」「4/5」）置信度普遍偏低但非正文，
# 不计入低置信统计，避免所有带页码的页面被误触发复核。
PAGE_NUM_RE = re.compile(r"^[-—一\s]*\d{1,3}(?:\s*[/／]\s*\d{1,3})?[-—一\s]*$")


def is_page_number(text: str) -> bool:
    """判断块文本是否为页码（页脚装饰，低置信不代表识别质量问题）。"""
    t = str(text or "").strip()
    return bool(t) and len(t) <= 8 and bool(PAGE_NUM_RE.match(t))


def compute_ocr_quality(blocks: list[dict]) -> dict[str, Any]:
    """由 blocks 计算页面级 OCR 质量汇总（纯函数，无引擎依赖，便于测试）。

    返回 ``{low_confidence_count, low_confidence_ratio, mean_confidence}``。
    低置信判定以 ``block.confidence < LOW_CONF_THRESHOLD`` 为准，单一数据源，
    不依赖 block 上是否已带 ``low_confidence`` 标记。页码模式块排除在低置信
    统计之外（页码天然低置信，不代表识别质量）。
    """
    body = [b for b in blocks if not is_page_number(b.get("text", ""))]
    confidences = [float(b.get("confidence", 0.0)) for b in body]
    low_count = sum(1 for c in confidences if c < LOW_CONF_THRESHOLD)
    mean = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
    ratio = round(low_count / len(body), 4) if body else 0.0
    return {
        "low_confidence_count": low_count,
        "low_confidence_ratio": ratio,
        "mean_confidence": mean,
    }


def ocr_available() -> bool:
    """当前进程是否可用 RapidOCR（onnxruntime）。"""
    try:
        import rapidocr  # noqa: F401
        import cv2  # noqa: F401
        return True
    except Exception:  # pragma: no cover - 取决于部署环境
        return False


def _get_ocr():
    global _OCR
    if _OCR is not None:
        return _OCR
    from rapidocr import RapidOCR
    _OCR = RapidOCR()
    return _OCR


def ocr_image(image_path: str) -> dict[str, Any]:
    """识别单张图片，返回 ``{available, blocks, full_text, block_count}``。

    - available=False 表示 rapidocr 不可用（降级）。
    - 每 block 为 {block_id, type, text, bbox:[x1,y1,x2,y2], confidence,
      reading_order, source}，坐标原始像素。
    """
    if not ocr_available():
        return {
            "available": False, "blocks": [], "full_text": "", "block_count": 0,
            **compute_ocr_quality([]),
        }

    import cv2
    bgr = cv2.imread(image_path)
    if bgr is None:
        return {
            "available": True, "blocks": [], "full_text": "", "block_count": 0,
            "error": "unreadable", **compute_ocr_quality([]),
        }

    ocr = _get_ocr()
    res = ocr(image_path)
    texts = list(res.txts) if res.txts else []
    scores = [float(s) for s in (res.scores or [])]

    blocks: list[dict] = []
    for i, (txt, score, quad) in enumerate(zip(texts, scores, res.boxes if res.boxes is not None else [])):
        xs = [float(v) for v in quad[:, 0]]
        ys = [float(v) for v in quad[:, 1]]
        blocks.append({
            "block_id": f"l{i}",
            "type": "paragraph",
            "text": txt,
            "bbox": [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)],
            "confidence": round(score, 4),
            "low_confidence": bool(score < LOW_CONF_THRESHOLD),
            "reading_order": i + 1,
            "source": "ocr",
        })

    return {
        "available": True,
        "blocks": blocks,
        "full_text": "\n".join(texts),
        "block_count": len(blocks),
        **compute_ocr_quality(blocks),
    }
