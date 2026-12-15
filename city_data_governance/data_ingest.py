from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Iterable

import pandas as pd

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


SUPPORTED_EXTS = {
    ".csv", ".xlsx", ".xls", ".txt", ".pdf", ".docx", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
}

CONTENT_COLUMNS = ["content", "正文片段", "正文", "文本", "全文", "文件内容", "描述", "摘要", "title", "标题"]
ID_COLUMNS = ["doc_id", "文件编号", "编号", "id", "ID", "filename", "文件名", "名称"]
TIME_COLUMNS = ["时间信息", "时间", "日期", "date", "created_at"]


def load_sources(sources: Iterable[str], max_rows_per_source: int | None = None) -> pd.DataFrame:
    frames = []
    for source in sources:
        path = Path(source)
        if not path.exists():
            raise FileNotFoundError(f"输入源不存在：{path}")

        paths = sorted([p for p in path.rglob("*") if p.is_file()]) if path.is_dir() else [path]
        for p in paths:
            if p.suffix.lower() not in SUPPORTED_EXTS:
                continue
            df = read_file(p)
            if max_rows_per_source:
                df = df.head(max_rows_per_source)
            frames.append(df)

    if not frames:
        return empty_frame()

    out = pd.concat(frames, ignore_index=True)
    out["doc_id"] = out["doc_id"].fillna("").astype(str)
    missing_id = out["doc_id"].str.strip().eq("")
    out.loc[missing_id, "doc_id"] = [f"DOC{i:05d}" for i in range(1, int(missing_id.sum()) + 1)]
    out["content"] = out["content"].fillna("").astype(str)
    out["title"] = out["title"].fillna("").astype(str)
    out["source_name"] = out["source_path"].map(lambda x: Path(str(x)).name)
    out["content_length"] = out["content"].str.len()
    return out


def empty_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "doc_id", "title", "content", "observed_time", "source_path", "source_name", "file_type", "source_sheet",
    ])


def read_file(path: Path) -> pd.DataFrame:
    ext = path.suffix.lower()
    if ext == ".csv":
        return read_csv(path)
    if ext in {".xlsx", ".xls"}:
        return read_excel(path)
    if ext == ".txt":
        text = read_text_file(path)
    elif ext == ".pdf":
        text = extract_pdf(path)
    elif ext == ".docx":
        text = extract_docx(path)
    elif ext in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
        text = extract_image(path)
    else:
        text = ""

    return pd.DataFrame([{
        "doc_id": path.stem,
        "title": path.stem,
        "content": text,
        "observed_time": "",
        "source_path": str(path),
        "file_type": ext.lstrip("."),
        "source_sheet": "",
    }])


def read_csv(path: Path) -> pd.DataFrame:
    encodings = ["utf-8-sig", "utf-8", "gb18030", "gbk"]
    last_error = None
    for enc in encodings:
        try:
            df = pd.read_csv(path, encoding=enc)
            return normalize_table(df, path, "")
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"CSV 读取失败：{path}，最后错误：{last_error}")


def read_excel(path: Path) -> pd.DataFrame:
    sheets = pd.read_excel(path, sheet_name=None)
    frames = []
    for sheet_name, df in sheets.items():
        frames.append(normalize_table(df, path, sheet_name))
    return pd.concat(frames, ignore_index=True) if frames else empty_frame()


def normalize_table(df: pd.DataFrame, path: Path, sheet_name: str) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    content_col = pick_column(df.columns, CONTENT_COLUMNS)
    id_col = pick_column(df.columns, ID_COLUMNS)
    time_col = pick_column(df.columns, TIME_COLUMNS)

    if content_col:
        content = df[content_col].fillna("").astype(str)
    else:
        content = df.apply(lambda row: " ".join(str(v) for v in row.tolist() if pd.notna(v)), axis=1)

    title = df[id_col].fillna("").astype(str) if id_col else content.str.slice(0, 32)
    doc_id = df[id_col].fillna("").astype(str) if id_col else ""
    observed_time = df[time_col].fillna("").astype(str) if time_col else ""

    out = pd.DataFrame({
        "doc_id": doc_id,
        "title": title,
        "content": content,
        "observed_time": observed_time,
        "source_path": str(path),
        "file_type": path.suffix.lower().lstrip("."),
        "source_sheet": sheet_name,
    })
    out = out[out["content"].str.strip().ne("")]
    return out.reset_index(drop=True)


def pick_column(columns: Iterable[str], candidates: list[str]) -> str | None:
    lower = {str(c).lower(): c for c in columns}
    for cand in candidates:
        if cand in columns:
            return cand
        if cand.lower() in lower:
            return lower[cand.lower()]
    return None


def read_text_file(path: Path) -> str:
    for enc in ["utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"]:
        try:
            return clean_utf8(path.read_text(encoding=enc))
        except UnicodeDecodeError:
            continue
    return ""


def extract_pdf(path: Path) -> str:
    if pdfplumber is not None:
        try:
            with pdfplumber.open(str(path)) as pdf:
                return clean_utf8("\n".join(page.extract_text() or "" for page in pdf.pages))
        except Exception:
            pass

    if PdfReader is not None:
        try:
            reader = PdfReader(str(path))
            return clean_utf8("\n".join(page.extract_text() or "" for page in reader.pages))
        except Exception:
            pass
    return "[PDF 文本抽取失败]"


def extract_docx(path: Path) -> str:
    if Document is None:
        return "[缺少 python-docx，无法读取 docx]"
    try:
        doc = Document(str(path))
        return clean_utf8("\n".join(p.text for p in doc.paragraphs))
    except Exception as exc:
        return f"[读取 docx 出错: {exc}]"


def extract_image(path: Path) -> str:
    if Image is None or pytesseract is None:
        return "[缺少 pillow/pytesseract，图片 OCR 未启用]"
    try:
        return clean_utf8(pytesseract.image_to_string(Image.open(path), lang="chi_sim+eng"))
    except Exception as exc:
        return f"[OCR 识别出错: {exc}]"


def clean_utf8(value: str) -> str:
    value = str(value).encode("utf-8", errors="ignore").decode("utf-8")
    value = re.sub(r"\s+", " ", value).strip()
    return value
