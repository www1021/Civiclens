"""OCR 前的图像预处理编排（P1 第 1.2 项：预处理真正喂给 OCR）。

``preprocessing`` 只负责「怎么处理」，本模块负责「什么时候处理、用不用处理结果、
怎么记录」：

- ``off``：完全跳过（排障/对比用）；
- ``auto``（默认）：EXIF 方向校正 + 纸张检测/透视校正；只有在欠曝/过曝时自动 CLAHE；
- ``full``：在 auto 基础上加去噪（较慢，模糊/噪点重的材料再开）。

**坐标一致性**：OCR 在哪个图上跑，bbox 就是哪个图的坐标。因此只要发生了旋转/
裁切/透视，结果里的 ``page_image`` 必须指向处理图，否则前端高亮会错位。原图路径
仍保留在 ``preprocess.original_image`` 供审计与对比。

用环境变量 ``CITY_OCR_PREPROCESS=off|auto|full`` 控制；cv2 缺失时自动降级为
「不处理」，不影响 OCR 主流程。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def mode() -> str:
    raw = str(os.environ.get("CITY_OCR_PREPROCESS", "auto")).strip().lower()
    return raw if raw in {"off", "auto", "full"} else "auto"


def _relative(path: str | Path | None, upload_root: str | Path | None) -> str:
    if not path or not upload_root:
        return ""
    try:
        return Path(path).resolve().relative_to(Path(upload_root).resolve()).as_posix()
    except (ValueError, OSError):
        return ""


def _empty(mode_name: str, reason: str, available: bool = False) -> dict[str, Any]:
    return {
        "ocr_path": "",
        "width": 0,
        "height": 0,
        "used": "original",
        "reason": reason,
        "preprocess": {
            "mode": mode_name,
            "available": available,
            "applied": False,
            "operations": [],
            "quality": {"blur_score": None, "brightness_score": None, "warnings": []},
            "warnings": [reason],
            "document_detected": False,
            "rotation_applied_deg": 0,
            "original_image": "",
            "processed_image": "",
            "used": "original",
            "reason": reason,
        },
    }


def prepare_ocr_input(
    image_path: str,
    upload_root: str | Path | None = None,
) -> dict[str, Any]:
    """返回 ``{ocr_path, used, reason, preprocess}``。

    ``ocr_path`` 是实际应交给 OCR/表格识别的图片路径（可能是处理图）；
    ``preprocess`` 是可序列化的元数据，直接放进任务结果。
    """
    path = Path(image_path)
    mode_name = mode()
    if mode_name == "off":
        result = _empty(mode_name, "disabled")
        result["ocr_path"] = str(path)
        return result

    from . import preprocessing

    if not preprocessing.cv2_available():
        result = _empty(mode_name, "cv2_unavailable")
        result["ocr_path"] = str(path)
        return result

    out_dir = path.parent / "preprocess"
    try:
        info = preprocessing.preprocess(
            str(path),
            str(out_dir),
            auto_orient=True,
            detect_document=True,
            denoise=(mode_name == "full"),
            auto_enhance=True,
        )
    except Exception as exc:  # 预处理失败不得影响 OCR
        result = _empty(mode_name, f"preprocess_failed: {type(exc).__name__}")
        result["ocr_path"] = str(path)
        result["preprocess"]["available"] = True
        return result

    processed = info.get("processed_image")
    operations = list(info.get("operations") or [])
    # 只有实际改动了像素（旋转/透视/去噪/增强）才用处理图，否则保持原图，
    # 避免无谓的重编码与坐标疑义。
    use_processed = bool(processed) and bool(operations)
    ocr_path = str(processed) if use_processed else str(path)

    if use_processed:
        reason = "+".join(operations)
    elif not info.get("document_detected"):
        reason = "no_paper_detected"
    else:
        reason = "no_operations"

    return {
        "ocr_path": ocr_path,
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "used": "processed" if use_processed else "original",
        "reason": reason,
        "preprocess": {
            "mode": mode_name,
            "available": True,
            "applied": use_processed,
            "operations": operations,
            "quality": info.get("quality") or {},
            "warnings": list(info.get("warnings") or []),
            "document_detected": bool(info.get("document_detected")),
            "rotation_applied_deg": int(info.get("rotation_applied_deg") or 0),
            "original_image": _relative(path, upload_root),
            "processed_image": _relative(processed, upload_root) if processed else "",
            "used": "processed" if use_processed else "original",
            "reason": reason,
        },
    }
