"""表格结构识别的**单图**入口（P2 兼容层）。

阶段 1.3 起，主流程不再逐页调用 ``extract_tables``（原实现每页起一次子进程、每次
重载 PP-DocLayout + SLANet，约 3s/页，PDF 多页线性放大）。整份材料的版面 + 表格
统一走 ``vision/layout.py::extract_layout_batch``：模型只加载一次，逐页只做推理。

本模块保留为**单图薄包装**，服务于：

- 离线脚本与排障（"这张图的表格结构对不对"）；
- 既有调用方与测试的向后兼容。

它复用同一个子进程脚本（``scripts/vision_pipeline_subprocess.py``），因此可用性
契约与降级行为和主流程完全一致：

- ``table_available()`` 仅判断环境是否就绪（不实际推理）；
- ``extract_tables()`` 返回 ``{available, tables, error}``，``available=False``
  表示环境不可用或子进程失败/超时（调用方应降级，忽略表格）。
"""
from __future__ import annotations

from typing import Any

from .layout import extract_layout_batch, layout_available

__all__ = ["table_available", "extract_tables"]


def table_available() -> bool:
    """判断 .venv-vision 环境与子进程脚本是否就绪（不实际推理）。"""
    return layout_available()


def extract_tables(image_path: str, timeout: int = 240) -> dict[str, Any]:
    """提取单张图片中的表格结构。返回 ``{available, tables, error}``。"""
    if not table_available():
        return {"available": False, "tables": [], "error": "vision_env_unavailable"}
    result = extract_layout_batch(
        [{"key": "0", "image": image_path}], with_tables=True, timeout=timeout
    )
    if not result.get("available"):
        return {"available": False, "tables": [], "error": result.get("error", "")}
    page = (result.get("pages") or {}).get("0", {})
    return {
        "available": True,
        "tables": page.get("tables") or [],
        "error": page.get("error", ""),
    }