"""OpenCV 图像预处理适配层（P1：扫描输入与图像预处理）。

把「扫描 / 手机拍摄」的原始图片经过传统图像处理，输出可复用的中间结果：

- 质量评估（模糊分 / 曝光分 / 启发式警告，与 ``scripts/image_quality.py`` 同阈值）
- EXIF 方向校正（90° 倍数无损旋转）
- 传统边缘 / 轮廓纸张检测 + 四点透视校正（手机拍摄的透视 + 倾斜）
- 去噪（non-local means）与灰度 + CLAHE 增强
- 原图 / 处理图版本管理与变换矩阵记录，不覆盖原文件

设计约束（见 ``agent.md`` / 路线图第 8 节）：

- **cv2 是可选依赖**。本模块顶层不 ``import cv2``，全部延迟加载；主演示环境
  ``.venv`` 未安装 cv2 时，``preprocess`` 依然可被调用并返回「降级」结果（不做
  图像处理，仅用 PIL 读尺寸 / EXIF，质量字段置 ``None``，``cv2_available=False``）。
- 输出对齐 ``docs/schemas/document-parse-result.schema.json`` 的 ``pages[].preprocess``
  结构（``operations`` / ``transform_matrix`` / ``quality``），并额外提供前端质量提示
  所需的字段（``document_detected`` / ``corners`` / ``rotation_applied_deg``）。

已知限制（首版，勿宣称已解决）：
- 自动方向检测（根据文字走向判断 0/90/180/270）需要 OCR 或 tesseract OSD，本机
  tesseract 缺失，故首版仅做 EXIF 方向校正 + 前端手动 90° 旋转；文字走向自动校正
  留待后续。
- 纸张检测使用传统 Canny + 轮廓 + 四边形近似，并用「外部干净度」校验防止把内容框
  （表格 / 表格外的页眉页脚）误当纸张裁切。实测合成数据（2026-10-13）：手机透视
  场景正确拉正；满幅扫描件的「整页装饰边框」会被判为边界并裁切——裁掉的是白边与
  装饰边框本身，框内内容无损，对 OCR 甚至有益，但 ``document_detected`` 语义实为
  「检测到可裁切边界」，而非严格的「独立纸张」。真实脱敏政务材料（尤其是整页密集
  表格型表单）仍需验证，失败样本应记录，作为是否引入 YOLO 页面检测器的依据。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

# 质量阈值与 scripts/image_quality.py 保持一致（改动需同步）。
BLUR_THRESHOLD = 50.0
DARK_THRESHOLD = 60.0
BRIGHT_THRESHOLD = 200.0

# 纸张检测参数（传统方法，首版保守取值）。
_CONTOUR_MIN_AREA_RATIO = 0.2   # 候选轮廓面积须 ≥ 全图面积 * 该比例，否则视为无纸张
_APPROX_EPSILON = 0.02          # approxPolyDP 精度（相对轮廓周长）
_OUTSIDE_STD_THRESHOLD = 30.0   # 候选四边形外部灰度标准差低于此值视为「干净背景」


# --------------------------------------------------------------------------- #
# 纯函数（无 cv2 依赖，主环境可测）
# --------------------------------------------------------------------------- #

def quality_warnings(
    blur: float,
    brightness: float,
    blur_threshold: float = BLUR_THRESHOLD,
    dark_threshold: float = DARK_THRESHOLD,
    bright_threshold: float = BRIGHT_THRESHOLD,
) -> list[str]:
    """根据模糊分与亮度分给出启发式警告（纯函数）。"""
    warnings: list[str] = []
    if blur < blur_threshold:
        warnings.append("blurry")
    if brightness < dark_threshold:
        warnings.append("underexposed")
    elif brightness > bright_threshold:
        warnings.append("overexposed")
    return warnings


def _load_cv2():
    """延迟加载 cv2；不可用时返回 None（不抛异常）。"""
    try:
        import cv2
    except Exception:  # pragma: no cover - 取决于部署环境
        return None
    return cv2


def cv2_available() -> bool:
    """当前进程是否可用 OpenCV。"""
    return _load_cv2() is not None


def _load_numpy():
    try:
        import numpy as np
    except Exception:  # pragma: no cover - numpy 主环境必有，防御性处理
        return None
    return np


def order_points(pts) -> list[list[float]]:
    """将 4 个角点按 左上/右上/右下/左下 顺序排序（纯 numpy，可测）。

    输入 4 个 ``(x, y)`` 点；输出按 tl/tr/br/bl 排序的列表。
    """
    np = _load_numpy()
    if np is None:  # pragma: no cover
        return [[float(x), float(y)] for x, y in pts]
    pts = np.asarray(pts, dtype="float32").reshape(4, 2)
    rect = np.zeros((4, 2), dtype="float32")

    # 左上 + 右下：x+y 最小 / 最大
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]

    # 右上 + 左下：y-x 最小（右上）/ 最大（左下）
    diff = np.diff(pts, axis=1).reshape(-1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]

    return [[float(p[0]), float(p[1])] for p in rect]


def _exif_orientation(image_path: str) -> int:
    """读取 JPEG 的 EXIF Orientation 标签（1/3/6/8），无 EXIF 时返回 1。"""
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:  # pragma: no cover - 非 JPEG 或读取失败
        return 1


# --------------------------------------------------------------------------- #
# cv2 依赖函数（延迟加载；调用前确保 cv2 可用）
# --------------------------------------------------------------------------- #

def _blur_score(gray, cv2) -> float:
    """Laplacian variance——模糊度（越高越清晰）。"""
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _brightness_score(gray) -> float:
    """平均亮度（0-255）。"""
    return float(gray.mean())


def _assess_quality_cv2(img, cv2) -> dict[str, Any]:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = _blur_score(gray, cv2)
    bright = _brightness_score(gray)
    return {
        "blur_score": round(blur, 2),
        "brightness_score": round(bright, 2),
        "warnings": quality_warnings(blur, bright),
    }


def _outside_is_clean(gray, pts, cv2) -> bool:
    """判断候选四边形外部是否接近均匀背景（无文字 / 内容）。

    纸张物理边界外应是背景（桌面 / 白底 / 旋转填充），灰度均匀（低标准差）；
    而内容框（表格 / 装饰边框）若外部还有标题、页眉页脚等文字，标准差会明显偏高。
    该判据用于避免把内容框误当纸张裁切，从而误删框外内容。
    """
    np = _load_numpy()
    if np is None:  # pragma: no cover
        return True
    h, w = gray.shape
    mask = np.zeros((h, w), dtype=np.uint8)
    quad = np.asarray(pts, dtype=np.int32).reshape(-1, 1, 2)
    cv2.fillConvexPoly(mask, quad, 255)
    outside = gray[mask == 0]
    if outside.size < 100:
        return True  # 四边形几乎贴满全图，外部无实质像素
    return float(outside.std()) < _OUTSIDE_STD_THRESHOLD


def detect_document_contour(gray, cv2) -> Optional[list[list[float]]]:
    """用传统边缘 / 轮廓方法检测纸张四角，返回 [[x,y]*4] 或 None。

    流程：高斯模糊 → Canny → 膨胀闭合 → 面积降序取轮廓 → approxPolyDP 四边形近似
    → 面积占比 + 外部干净度双重校验。
    检测失败（无轮廓 / 非四边形 / 面积过小 / 外部有内容）返回 None。
    """
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edged = cv2.Canny(blurred, 75, 200)
    edged = cv2.dilate(edged, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)), iterations=1)

    contours, _ = cv2.findContours(edged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None

    total_area = float(gray.shape[0] * gray.shape[1])
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        peri = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, _APPROX_EPSILON * peri, True)
        if len(approx) != 4:
            continue
        if cv2.contourArea(approx) < _CONTOUR_MIN_AREA_RATIO * total_area:
            continue
        ordered = order_points([[float(x), float(y)] for x, y in approx.reshape(-1, 2)])
        if not _outside_is_clean(gray, ordered, cv2):
            continue  # 外部仍有内容 → 这是内容框而非纸张边界
        return ordered
    return None


def four_point_transform(img, pts, cv2):
    """对四点角点做透视变换，返回校正后的图像（目标为轴对齐矩形）。"""
    np = _load_numpy()
    rect = order_points(pts)
    (tl, tr, br, bl) = [np.asarray(p, dtype="float32") for p in rect]

    width_a = float(np.linalg.norm(br - bl))
    width_b = float(np.linalg.norm(tr - tl))
    max_width = int(max(width_a, width_b))

    height_a = float(np.linalg.norm(tr - br))
    height_b = float(np.linalg.norm(tl - bl))
    max_height = int(max(height_a, height_b))

    dst = np.asarray(
        [[0, 0], [max_width - 1, 0], [max_width - 1, max_height - 1], [0, max_height - 1]],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(np.asarray(rect, dtype="float32"), dst)
    return cv2.warpPerspective(img, matrix, (max_width, max_height)), matrix


def _denoise(img, cv2):
    """non-local means 去噪（较慢，默认不开启）。"""
    if img.ndim == 3:
        return cv2.fastNlMeansDenoisingColored(img, None, 10, 10, 7, 21)
    return cv2.fastNlMeansDenoising(img, None, 10, 7, 21)


def _enhance(img, cv2):
    """灰度化 + CLAHE 对比度增强（面向 OCR 的常用预处理）。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


# --------------------------------------------------------------------------- #
# 服务入口
# --------------------------------------------------------------------------- #

class ImagePreprocessor:
    """无状态图像预处理服务。"""

    def preprocess(
        self,
        image_path: str,
        out_dir: Optional[str] = None,
        *,
        auto_orient: bool = True,
        detect_document: bool = True,
        denoise: bool = False,
        enhance: bool = False,
        auto_enhance: bool = False,
    ) -> dict[str, Any]:
        """预处理单张图片，返回可序列化的结果 dict。

        ``out_dir`` 非空且实际执行了处理时，处理图落盘为
        ``<stem>_processed.<ext>``；否则 ``processed_image`` 为 ``None``。
        原图永不覆盖。
        """
        path = Path(image_path)
        cv2 = _load_cv2()

        # 用 PIL 读原始尺寸（cv2 缺失时也可用）。
        try:
            from PIL import Image
            with Image.open(path) as im:
                original_w, original_h = im.size
        except Exception:  # pragma: no cover
            original_w = original_h = 0

        if cv2 is None:
            return {
                "original_image": str(path),
                "processed_image": None,
                "width": 0,
                "height": 0,
                "original_width": original_w,
                "original_height": original_h,
                "quality": {"blur_score": None, "brightness_score": None,
                            "warnings": []},
                "operations": [],
                "transform_matrix": None,
                "document_detected": False,
                "corners": None,
                "rotation_applied_deg": 0,
                "cv2_available": False,
                "warnings": ["cv2_unavailable"],
            }

        img = cv2.imread(str(path))
        if img is None:
            return {
                "original_image": str(path),
                "processed_image": None,
                "width": 0,
                "height": 0,
                "original_width": original_w,
                "original_height": original_h,
                "quality": {"blur_score": None, "brightness_score": None,
                            "warnings": []},
                "operations": [],
                "transform_matrix": None,
                "document_detected": False,
                "corners": None,
                "rotation_applied_deg": 0,
                "cv2_available": True,
                "warnings": ["unreadable"],
            }

        operations: list[str] = []
        rotation_applied = 0
        transform_matrix: Optional[list[list[float]]] = None
        document_detected = False
        corners: Optional[list[list[float]]] = None

        # 1) EXIF 方向校正
        if auto_orient:
            orientation = _exif_orientation(str(path))
            rotate_map = {
                3: (cv2.ROTATE_180, 180),
                6: (cv2.ROTATE_90_CLOCKWISE, 90),
                8: (cv2.ROTATE_90_COUNTERCLOCKWISE, -90),
            }
            if orientation in rotate_map:
                rotate_code, deg = rotate_map[orientation]
                img = cv2.rotate(img, rotate_code)
                rotation_applied = deg
                operations.append("exif_orient")

        # 2) 质量评估（在方向校正后的原图上）
        quality = _assess_quality_cv2(img, cv2)

        # 2.1) 自动增强：欠曝时才做 CLAHE。
        # 注意不能按 overexposed 触发：白底黑字的正常公文亮度普遍 >200，
        # 会被误判成过曝；灰度化 + CLAHE 反而削弱笔画对比。
        if auto_enhance and not enhance and quality.get("warnings"):
            if "underexposed" in quality["warnings"]:
                enhance = True

        # 3) 纸张检测 + 透视校正
        if detect_document:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            pts = detect_document_contour(gray, cv2)
            if pts is not None:
                img, matrix = four_point_transform(img, pts, cv2)
                document_detected = True
                corners = pts
                transform_matrix = [[round(float(v), 4) for v in row] for row in matrix.tolist()]
                operations.append("perspective")

        # 4) 去噪
        if denoise:
            img = _denoise(img, cv2)
            operations.append("denoise")

        # 5) 增强（灰度 + CLAHE）
        if enhance:
            img = _enhance(img, cv2)
            operations.append("enhance")

        processed_h, processed_w = img.shape[:2]
        processed_image: Optional[str] = None
        if out_dir and operations:
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            target = out / f"{path.stem}_processed{path.suffix}"
            cv2.imwrite(str(target), img)
            processed_image = str(target)

        result_warnings: list[str] = []
        if detect_document and not document_detected:
            result_warnings.append("document_not_detected")

        return {
            "original_image": str(path),
            "processed_image": processed_image,
            "width": processed_w,
            "height": processed_h,
            "original_width": original_w,
            "original_height": original_h,
            "quality": quality,
            "operations": operations,
            "transform_matrix": transform_matrix,
            "document_detected": document_detected,
            "corners": corners,
            "rotation_applied_deg": rotation_applied,
            "cv2_available": True,
            "warnings": result_warnings,
        }


def preprocess(image_path: str, out_dir: Optional[str] = None, **kwargs) -> dict[str, Any]:
    """模块级便捷入口。"""
    return ImagePreprocessor().preprocess(image_path, out_dir, **kwargs)
