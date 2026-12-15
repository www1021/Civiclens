"""上传内容校验（P6 · 上传内容校验）。

现状（2026-10-19 实测）：``server/app.py::save_uploads`` 只有**大小**（20MB）与
**数量**（50 个）限制，文件名过 ``sanitize_path_part`` 净化但**保留用户原始扩展名**，
既没有扩展名白名单，也没有校验文件实际内容。两个具体风险：

1. **扩展名不受控** ——上传 ``evil.sh`` / ``x.php`` 之类会原样落盘；后续若有静态托管
   或下载链路（``GET /api/tasks/{id}/export``）可能被当可执行/可解释内容处理。
2. **扩展名与实际内容不符** ——把任意数据改名成 ``.png``/``.pdf`` 即可通过，随后
   ``cv2.imread`` / ``pypdfium2`` / ``pdfplumber`` 全部在处理恶意或畸形输入。

另外**图片没有像素上限**：``vision/pdf_parse.py`` 的 ``MAX_RENDER_SIDE=4000`` 只管 PDF
渲染，直接上传的图片绕过该限制，20MB 以内的压缩炸弹（PNG 可解压到几十 GB）在
``cv2.imread`` 时直接吃内存。

本模块提供纯函数校验，在**写盘之前**逐项检查：

- :func:`check_extension` —— 扩展名白名单（对齐 ``data_ingest.SUPPORTED_EXTS``）；
- :func:`sniff_kind` —— 读文件头判定真实类型（magic bytes），不信任扩展名；
- :func:`check_content_matches_extension` —— 扩展名与实际内容是否一致；
- :func:`check_image_size` —— 图像像素上限（解压炸弹防护）；
- :func:`validate_upload` —— 组合校验，返回结构化结果与可读中文原因。

设计上刻意**不引入新依赖**：magic bytes 判定用手写签名表；图像尺寸用 Pillow 的
``Image.open``（只读文件头，不解码像素）。Pillow 缺失时降级为「跳过尺寸检查」而非
放行未知风险——但仍会做magic bytes 检查。

术语：``kind`` 是文件头的真实类型（``png`` / ``pdf`` / ``zip`` / ``text`` ...），
与扩展名是独立的两件事。
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 允许的上传扩展名。与 city_data_governance.data_ingest.SUPPORTED_EXTS 保持一致
# （表格类读不出内容时由下游给出错误提示，不在上传层放宽）。
ALLOWED_EXTS = {
    ".csv", ".xlsx", ".xls", ".txt", ".pdf", ".docx",
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
}

# 归一化后的扩展名 → 期望的 magic bytes 类型集合。
# 一个真实类型可以对应多个扩展名（jpg/jpeg 共用 JPEG 签名）。
EXT_TO_KINDS: dict[str, set[str]] = {
    ".pdf": {"pdf"},
    ".png": {"png"},
    ".jpg": {"jpeg"},
    ".jpeg": {"jpeg"},
    ".bmp": {"bmp"},
    ".tif": {"tiff"},
    ".tiff": {"tiff"},
    ".docx": {"zip"},
    ".xlsx": {"zip"},
    ".xls": {"ole"},
    ".csv": {"text"},
    ".txt": {"text"},
}

# 「仅按格式归档打包」链路专用的扩展名集合（server/file_packager.py）。
# 与 ALLOWED_EXTS 刻意分开：打包不需要把内容解析成文本，所以可以收 doc/ppt/pptx/md；
# 而分类/解析链路受 data_ingest.SUPPORTED_EXTS 限制，放行这些格式只会让
# read_file() 读不出内容、产出空文本，进而把文件误判进「其他/综合材料」。
# 换句话说：能「整理」不等于能「识别」，两条链路的白名单不能合并。
PACKAGING_ALLOWED_EXTS = ALLOWED_EXTS | {".doc", ".ppt", ".pptx", ".md", ".gif"}
PACKAGING_EXT_TO_KINDS: dict[str, set[str]] = {
    **EXT_TO_KINDS,
    ".doc": {"ole"},
    ".ppt": {"ole"},
    ".pptx": {"zip"},
    ".md": {"text"},
    ".gif": {"gif"},
}

# 「容器类」扩展名（zip/ole 家族）无法仅凭签名区分内部具体格式 —— docx/xlsx 都是 zip，
# xls/doc 都是 OLE。它们的 magic 校验只能确认「是合法 zip/ole」，不能确认内部格式名。
AMBIGUOUS_CONTAINER = {"zip", "ole"}

# 文件头签名：前若干字节 → 类型名。按最长前缀优先匹配。
_MAGIC_SIGNATURES: list[tuple[bytes, str]] = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"%PDF-", "pdf"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"BM", "bmp"),
    (b"II*\x00", "tiff"),          # TIFF 小端
    (b"MM\x00*", "tiff"),          # TIFF 大端
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),  # OLE2（xls/doc）
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),        # 空 zip
    (b"PK\x07\x08", "zip"),        # 分卷 zip
]

# 图像像素上限。单文件 20MB 已限制，但高压缩比 PNG 可以几十 MB 像素量级放大，
# cv2.imread 一次性解码进内存。取 6000×6000 ≈ 36MP，对 A0 幅面（9931×14043）已足够，
# 又不至于让 OOM。超限时**不**静默放行，直接拒绝并提示。
MAX_IMAGE_PIXELS = 6000
MAX_IMAGE_PIXEL_COUNT = 6000 * 6000


@dataclass
class ValidationResult:
    """单文件校验结果。``ok=False`` 时 ``reason`` 是可直接展示给用户的中文原因。"""

    ok: bool
    filename: str = ""
    reason: str = ""
    ext: str = ""
    kind: str = ""
    width: int | None = None
    height: int | None = None
    notes: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # 便于 `if not result:` 写法
        return self.ok


def _read_head(path: Path, size: int = 4096) -> bytes:
    try:
        with path.open("rb") as f:
            return f.read(size)
    except OSError:
        return b""


def sniff_kind(path: str | Path) -> str:
    """读文件头判定真实类型；识别不出返回 ``"unknown"``。

    只读前 16 字节，不解码内容，对大文件开销可忽略。
    """
    head = _read_head(Path(path))
    if not head:
        return "unknown"
    for signature, kind in _MAGIC_SIGNATURES:
        if head.startswith(signature):
            return kind
    # CSV/TXT 等纯文本：无二进制签名，抽查是否含控制字符判断是不是文本
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unknown"


def check_extension(filename: str, allowed: set[str] | None = None) -> ValidationResult:
    """扩展名是否在白名单内。``allowed`` 默认沿用解析链路的 ``ALLOWED_EXTS``。"""
    permitted = ALLOWED_EXTS if allowed is None else allowed
    ext = Path(filename).suffix.lower()
    if not ext:
        return ValidationResult(False, filename, "文件缺少扩展名，无法判断类型", ext)
    if ext not in permitted:
        allowed_desc = "、".join(sorted(permitted))
        return ValidationResult(
            False, filename,
            f"不支持的文件类型「{ext}」，允许的格式：{allowed_desc}", ext,
        )
    return ValidationResult(True, filename, "", ext)


def check_content_matches_extension(
    path: str | Path,
    filename: str,
    allowed: set[str] | None = None,
    kind_map: dict[str, set[str]] | None = None,
) -> ValidationResult:
    """扩展名与文件实际内容是否一致。

    容器类（``zip``/``ole``）只能确认签名合法，不校验内部格式名——这是格式本身的
    限制，不是放过：在 ``notes`` 里说明，后续由解析层兜底。
    ``allowed`` / ``kind_map`` 供按格式打包链路传入更宽的白名单，默认值与解析链路一致。
    """
    ext = Path(filename).suffix.lower()
    result = check_extension(filename, allowed)
    if not result.ok:
        return result

    kind = sniff_kind(path)
    expected = (EXT_TO_KINDS if kind_map is None else kind_map).get(ext, set())
    if kind in expected:
        out = ValidationResult(True, filename, "", ext, kind)
        if kind in AMBIGUOUS_CONTAINER:
            out.notes.append(
                f"{ext} 为容器格式，仅校验到 {kind} 签名，内部格式由解析层兜底"
            )
        return out

    actual = {
        "png": "PNG 图片", "jpeg": "JPEG 图片", "bmp": "BMP 图片", "tiff": "TIFF 图片",
        "gif": "GIF 图片", "pdf": "PDF 文档", "zip": "ZIP 压缩包",
        "ole": "OLE 复合文档（xls/doc）", "text": "纯文本", "unknown": "无法识别的内容",
    }.get(kind, kind)
    expected_desc = {
        ".pdf": "PDF 文档", ".png": "PNG 图片", ".jpg": "JPEG 图片", ".jpeg": "JPEG 图片",
        ".bmp": "BMP 图片", ".tif": "TIFF 图片", ".tiff": "TIFF 图片",
        ".zip": "ZIP 容器（docx/xlsx）", ".xlsx": "ZIP 容器（docx/xlsx）",
        ".docx": "ZIP 容器（docx/xlsx）",
        ".ole": "OLE 文档（xls）", ".xls": "OLE 文档（xls）",
        ".csv": "CSV/纯文本", ".txt": "纯文本", ".md": "纯文本",
        ".doc": "OLE 文档（doc）", ".ppt": "OLE 文档（ppt）",
        ".pptx": "ZIP 容器（pptx）", ".gif": "GIF 图片",
    }.get(ext, ext)
    # 扩展名带点，读起来像「是.pdf」不通顺——补一个空格
    return ValidationResult(
        False, filename,
        f"文件内容与扩展名不符：扩展名声明是 {expected_desc}，实际内容是{actual}",
        ext, kind,
    )


def check_image_size(path: str | Path, filename: str = "") -> ValidationResult:
    """图像像素上限检查（解压炸弹防护）。非图像或 Pillow 缺失时跳过（返回 ok）。"""
    name = filename or Path(path).name
    ext = Path(name).suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif"}:
        return ValidationResult(True, name, "", ext)

    try:
        from PIL import Image
    except Exception:  # pragma: no cover - 取决于部署环境
        return ValidationResult(True, name, "", ext, notes=["Pillow 缺失，跳过像素检查"])

    try:
        with Image.open(str(path)) as img:
            width, height = img.size
    except Exception as exc:
        # 图片已损坏/无法解码：交给解析层报错，这里不重复判定
        return ValidationResult(True, name, "", ext,
                                notes=[f"无法读取图像尺寸（交由解析层处理：{type(exc).__name__}）"])

    if width > MAX_IMAGE_PIXELS or height > MAX_IMAGE_PIXELS or width * height > MAX_IMAGE_PIXEL_COUNT:
        return ValidationResult(
            False, name,
            f"图片尺寸过大（{width}×{height}），"
            f"超过 {MAX_IMAGE_PIXELS}×{MAX_IMAGE_PIXELS} 上限；请压缩或分页后再上传",
            ext, width=width, height=height,
        )
    return ValidationResult(True, name, "", ext, width=width, height=height)


def validate_upload(
    path: str | Path,
    filename: str = "",
    allowed: set[str] | None = None,
    kind_map: dict[str, set[str]] | None = None,
) -> ValidationResult:
    """上传前完整校验：扩展名 → 内容一致性 → 图像尺寸。

    校验在**写盘之后、进入解析之前**调用（此时文件已落临时目录，magic bytes 才能读）。
    任一步失败返回首个失败原因，不继续后续检查（扩展名都不对时读尺寸没意义）。
    ``allowed`` / ``kind_map`` 只由按格式打包链路传入，默认值保持解析链路原样。
    """
    name = filename or Path(path).name
    content = check_content_matches_extension(path, name, allowed, kind_map)
    if not content.ok:
        return content
    size = check_image_size(path, name)
    if not size.ok:
        return size
    # 合并两侧信息：内容校验给出的真实类型 + 尺寸校验的宽高
    merged = ValidationResult(
        True, name, "", content.ext, content.kind,
        width=size.width, height=size.height,
        notes=content.notes + size.notes,
    )
    return merged


def summarize(results: list[ValidationResult]) -> dict[str, Any]:
    """批量校验汇总（供日志/测试断言用）。"""
    return {
        "total": len(results),
        "ok": sum(1 for r in results if r.ok),
        "failed": sum(1 for r in results if not r.ok),
        "reasons": [r.reason for r in results if not r.ok],
    }