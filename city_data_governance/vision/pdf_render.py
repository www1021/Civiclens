"""PDF 逐页渲染（P1 扫描输入）：用 pypdfium2 把 PDF 每页渲染成缩略图 PNG。

用途：前端多页材料预览。正式解析（高清渲染 + OCR）由 ``scripts/pdf_to_parse.py``
负责，二者职责分离——这里只产低分辨率预览图，不重复实现解析逻辑。

pypdfium2 是轻量依赖（内置 pdfium 二进制），主环境可安装；缺失时本模块导入即失败，
由调用方（API 层）兜底。渲染按最长边 ``max_side`` 等比缩放，保持页面比例。
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional


def render_pdf_pages(
    pdf_path: str,
    out_dir: str,
    max_side: int = 640,
    progress: Optional[Callable[[int, int], None]] = None,
) -> list[dict]:
    """渲染 PDF 每页为 PNG 缩略图，返回 ``[{page_number, width, height, path}]``。

    输出文件名 ``page_0001.png`` 起，像素宽高为缩放后的实际尺寸。
    ``progress`` 可选，每渲染完一页回调 ``progress(current, total)``。
    """
    import pypdfium2 as pdfium

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    pdf = pdfium.PdfDocument(str(pdf_path))
    total = len(pdf)
    pages: list[dict] = []
    try:
        for i, page in enumerate(pdf, start=1):
            w_pt, h_pt = page.get_size()
            scale = min(1.0, max_side / max(w_pt, h_pt))
            bitmap = page.render(scale=scale)
            try:
                pil = bitmap.to_pil()
                target = out / f"page_{i:04d}.png"
                pil.save(str(target))
                pages.append({
                    "page_number": i,
                    "width": pil.size[0],
                    "height": pil.size[1],
                    "path": str(target),
                })
            finally:
                bitmap.close()
            if progress:
                progress(i, total)
    finally:
        pdf.close()
    return pages
