#!/usr/bin/env python3
"""图像质量评估（P2 视觉元数据）：模糊分、曝光分、质量警告。

对应 ``document-parse-result`` schema 的 ``pages[].preprocess.quality`` 字段。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def blur_score(gray) -> float:
    """Laplacian variance——模糊度指标（越高越清晰）。"""
    import cv2
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def brightness_score(gray) -> float:
    """平均亮度（0-255）。"""
    return float(gray.mean())


def quality_warnings(blur: float, brightness: float,
                     blur_threshold: float = 50.0,
                     dark_threshold: float = 60.0,
                     bright_threshold: float = 200.0) -> list[str]:
    """根据模糊分与亮度分给出启发式警告（纯函数，可测）。"""
    warnings: list[str] = []
    if blur < blur_threshold:
        warnings.append("blurry")
    if brightness < dark_threshold:
        warnings.append("underexposed")
    elif brightness > bright_threshold:
        warnings.append("overexposed")
    return warnings


def assess_quality(image_path: str) -> dict:
    """评估图片质量，返回 {blur_score, brightness_score, warnings}。"""
    import cv2
    img = cv2.imread(image_path)
    if img is None:
        return {"blur_score": None, "brightness_score": None, "warnings": ["unreadable"]}
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = blur_score(gray)
    bright = brightness_score(gray)
    return {
        "blur_score": round(blur, 2),
        "brightness_score": round(bright, 2),
        "warnings": quality_warnings(blur, bright),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True, help="input image path")
    p.add_argument("--out", default=None, help="optional JSON output path")
    a = p.parse_args()

    result = assess_quality(a.image)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
