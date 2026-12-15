"""按真实文件格式分目录打包（确定性归档，不经过分类模型）。

为什么单独一条链路
------------------
``city_data_governance.exporter.create_export_zip`` 按「部门 / 分类号_类别名」
归档，依赖分类模型的结果；而「把 PPT 放一个文件夹、Word 放另一个文件夹」是
**确定性任务**：文件格式由扩展名 + 文件头（magic bytes）即可判定，不需要 OCR、
不需要模型，也不会因为「分不出主题」而落进拒判桶。把这两件事绑在同一条流水线
上，既慢（要跑完整识别分类），又会引入本来不存在的误差。

因此本模块提供独立的轻量通道：判格式 → 分目录 → 打 ZIP。一次遍历、不复制文件、
不写数据库；源文件通过 ``zf.write`` 直接进包，临时产物只有 ZIP 本身。

格式判定不盲信扩展名：先用 ``upload_guard.sniff_kind`` 读文件头，对 zip / OLE
容器再看内部结构（``word/``、``ppt/``、``xl/``）确定到底是 Word / PPT / Excel；
扩展名与**强类型**判据冲突时以内容为准，并在整理清单里注明。纯文本没有二进制
签名，属于弱判据，不能用来推翻扩展名（否则 csv 会被误当成 txt）。
"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from city_data_governance.exporter import sanitize_path_part

from . import upload_guard

GROUP_WORD = "01_Word 文档"
GROUP_PPT = "02_PPT 演示"
GROUP_EXCEL = "03_Excel 表格"
GROUP_PDF = "04_PDF 文件"
GROUP_IMAGE = "05_图片"
GROUP_TEXT = "06_文本文件"
GROUP_OTHER = "99_其他格式"

FORMAT_GROUPS = (
    GROUP_WORD, GROUP_PPT, GROUP_EXCEL, GROUP_PDF,
    GROUP_IMAGE, GROUP_TEXT, GROUP_OTHER,
)

# 扩展名 → 归档文件夹。这里的扩展名集合比解析链路（data_ingest.SUPPORTED_EXTS）
# 更宽：打包只需要「认出是什么格式」，不需要把内容解析成文本。
EXT_GROUP: dict[str, str] = {
    ".doc": GROUP_WORD, ".docx": GROUP_WORD,
    ".ppt": GROUP_PPT, ".pptx": GROUP_PPT,
    ".xls": GROUP_EXCEL, ".xlsx": GROUP_EXCEL, ".csv": GROUP_EXCEL,
    ".pdf": GROUP_PDF,
    ".png": GROUP_IMAGE, ".jpg": GROUP_IMAGE, ".jpeg": GROUP_IMAGE,
    ".bmp": GROUP_IMAGE, ".tif": GROUP_IMAGE, ".tiff": GROUP_IMAGE,
    ".gif": GROUP_IMAGE,
    ".txt": GROUP_TEXT, ".md": GROUP_TEXT,
}

# 有二进制签名的文件头类型 → 归档文件夹。text / unknown 刻意不在表里：
# 它们是弱判据，只能用于「扩展名未知时兜底」，不能推翻用户声明的扩展名。
STRONG_KIND_GROUP: dict[str, str] = {
    "pdf": GROUP_PDF,
    "png": GROUP_IMAGE, "jpeg": GROUP_IMAGE, "bmp": GROUP_IMAGE,
    "tiff": GROUP_IMAGE, "gif": GROUP_IMAGE,
}

# zip / OLE 是容器：光看签名只能确认「是容器」，具体是 Word/PPT/Excel 要看内部。
CONTAINER_SUBTYPE_GROUP: dict[str, str] = {
    "word": GROUP_WORD, "ppt": GROUP_PPT, "excel": GROUP_EXCEL,
}

_CSV_FIELDS = ("原文件名", "归入文件夹", "扩展名", "文件头类型", "判定依据", "大小(KB)", "包内路径", "备注")


@dataclass(frozen=True)
class FormatDecision:
    """单个文件的格式判定结果，可直接写进整理清单。"""

    group: str
    ext: str
    kind: str
    evidence: str
    note: str = ""


def _container_subtype(path: Path, kind: str) -> str:
    """从容器内部结构判断 word / ppt / excel；判不出返回空串。

    zip 容器（docx/pptx/xlsx）直接看压缩包里的条目前缀，ole 容器（doc/ppt/xls）
    看目录流里的 UTF-16LE 名字。都是标准库、零新依赖，且只读元数据不解压内容。
    """
    if kind == "zip":
        try:
            with zipfile.ZipFile(path) as zf:
                names = zf.namelist()
        except (OSError, zipfile.BadZipFile):
            return ""
        lowered = [name.lower() for name in names]
        if any(name.startswith("word/") for name in lowered):
            return "word"
        if any(name.startswith("ppt/") for name in lowered):
            return "ppt"
        if any(name.startswith("xl/") for name in lowered):
            return "excel"
        return ""

    if kind == "ole":
        try:
            with path.open("rb") as f:
                head = f.read(512 * 1024)
        except OSError:
            return ""
        for marker, label in (
            ("WordDocument", "word"),
            ("PowerPoint Document", "ppt"),
            ("Workbook", "excel"),
        ):
            if marker.encode("utf-16-le") in head:
                return label
        return ""

    return ""


def detect_format(path: str | Path) -> FormatDecision:
    """判定单个文件应该落到哪个文件夹。

    优先级：扩展名声明 + 内容一致 → 用扩展名；内容给出更强且冲突的判据 → 用内容；
    扩展名未知 → 用内容兜底；都判不出 → 其他格式（绝不静默丢弃）。
    """
    path = Path(path)
    ext = path.suffix.lower()
    declared = EXT_GROUP.get(ext)
    kind = upload_guard.sniff_kind(path)
    subtype = _container_subtype(path, kind) if kind in {"zip", "ole"} else ""

    real: str | None = CONTAINER_SUBTYPE_GROUP.get(subtype) or STRONG_KIND_GROUP.get(kind)
    container_declared = ext in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}

    # zip/ole 本身不在 STRONG_KIND_GROUP 里，只有探出子类型才会给出 real；
    # 所以「容器没探出子类型」时 real 为 None，自然走扩展名分支，不会误判冲突。
    if declared and real and real != declared:
        return FormatDecision(
            real, ext, kind, "文件头真实类型（与扩展名冲突，以内容为准）",
            f"扩展名声明为 {ext}，实际内容判定为 {real}，已按内容归档",
        )
    if declared:
        evidence = "扩展名 + 文件头一致" if real == declared else "扩展名（文件头未给出更强判据）"
        note = ""
        if container_declared and kind in {"zip", "ole"} and not subtype:
            note = "容器签名合法，但未能从内部结构确认子类型，按扩展名归档"
        return FormatDecision(declared, ext, kind, evidence, note)
    if real:
        return FormatDecision(real, ext, kind, "文件头真实类型", "扩展名未登记，按内容归档")
    if kind == "text":
        return FormatDecision(GROUP_TEXT, ext, kind, "纯文本文件头", "扩展名未登记，按纯文本归档")
    return FormatDecision(GROUP_OTHER, ext, kind, "无法识别", "无法识别格式，请人工确认")


def _unique_arc(arc: str, used: set[str]) -> str:
    if arc not in used:
        used.add(arc)
        return arc
    path = Path(arc)
    index = 2
    while True:
        candidate = f"{path.parent}/{path.stem}_{index}{path.suffix}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        index += 1


def build_format_zip(
    files: Iterable[str | Path],
    zip_path: str | Path,
    *,
    allowed_root: str | Path | None = None,
    notes: Iterable[str] | None = None,
) -> dict:
    """把文件按格式分目录打成 ZIP，并附一份 UTF-8 BOM 的整理清单 CSV。

    ``allowed_root`` 是安全边界：只允许打包该目录内的源文件，避免历史 manifest
    里的绝对路径把服务器上任意文件带进下载包。越界文件跳过并记入清单，不抛异常。
    """
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    root = Path(allowed_root).resolve() if allowed_root else None

    rows: list[dict[str, str]] = []
    entries: list[tuple[Path, str]] = []
    used: set[str] = set()
    skipped: list[str] = []

    for item in files:
        source = Path(item)
        if not source.is_file():
            skipped.append(source.name)
            rows.append({
                "原文件名": source.name, "归入文件夹": "未打包", "扩展名": source.suffix.lower(),
                "文件头类型": "", "判定依据": "源文件不存在", "大小(KB)": "",
                "包内路径": "", "备注": "原始文件已不存在，且归档目录中找不到副本",
            })
            continue
        if root is not None and not source.resolve().is_relative_to(root):
            skipped.append(source.name)
            rows.append({
                "原文件名": source.name, "归入文件夹": "未打包", "扩展名": source.suffix.lower(),
                "文件头类型": "", "判定依据": "路径越界", "大小(KB)": "",
                "包内路径": "", "备注": "源文件不在上传目录内，出于安全考虑已跳过",
            })
            continue

        decision = detect_format(source)
        safe_name = sanitize_path_part(source.name, keep_ext=True)
        arc = _unique_arc(f"{decision.group}/{safe_name}", used)
        entries.append((source, arc))
        rows.append({
            "原文件名": source.name,
            "归入文件夹": decision.group,
            "扩展名": decision.ext or "（无）",
            "文件头类型": decision.kind,
            "判定依据": decision.evidence,
            "大小(KB)": f"{source.stat().st_size / 1024:.1f}",
            "包内路径": arc,
            "备注": decision.note,
        })

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_CSV_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    # BOM：政务/行政用户基本都用 Excel 打开清单，没 BOM 中文会乱码。
    manifest_csv = "\ufeff" + buffer.getvalue()

    extra_notes = [str(note) for note in (notes or []) if str(note).strip()]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for source, arc in entries:
            zf.write(source, arc)
        zf.writestr("整理清单.csv", manifest_csv.encode("utf-8"))
        if extra_notes:
            zf.writestr("整理说明.txt", ("\n".join(extra_notes) + "\n").encode("utf-8"))

    group_counts = {
        group: sum(1 for row in rows if row["归入文件夹"] == group)
        for group in FORMAT_GROUPS
    }
    return {
        "zip_path": str(zip_path),
        "file_count": len(entries),
        "group_counts": {k: v for k, v in group_counts.items() if v},
        "skipped": skipped,
        "rows": rows,
    }


def files_from_job(job_dir: str | Path, upload_root: str | Path) -> tuple[list[Path], list[str]]:
    """为历史任务取回可打包的源文件。

    顺序：manifest 里的 ``source_path`` 原件 → ``classified_files/`` 下的归档副本。
    原件会被清理策略（server/retention.py）按龄删除，副本还在就能继续整理。
    返回的说明文字用于写进响应头/日志，便于解释「为什么少打了几个文件」。
    """
    job_dir = Path(job_dir).resolve()
    root = Path(upload_root).resolve()
    sorted_dir = job_dir / "classified_files"
    manifest_path = job_dir / "manifest.json"

    declared: list[tuple[Path, str]] = []
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
        for item in manifest.get("results", []) or []:
            raw = str(item.get("source_path") or "").strip()
            if raw:
                declared.append((Path(raw), str(item.get("filename") or Path(raw).name)))

    files: list[Path] = []
    seen: set[Path] = set()
    fallback_count = 0
    notes: list[str] = []

    def add(path: Path) -> None:
        nonlocal fallback_count
        resolved = path.resolve()
        if not path.is_file() or not resolved.is_relative_to(root) or resolved in seen:
            return
        seen.add(resolved)
        files.append(path)

    for original, _display_name in declared:
        if original.is_file():
            add(original)
            continue
        name = sanitize_path_part(original.name, keep_ext=True)
        matches = sorted(q for q in sorted_dir.rglob(name) if q.is_file()) if sorted_dir.exists() else []
        if matches:
            add(matches[0])
            fallback_count += 1

    if not declared and sorted_dir.exists():
        # 老任务没有 manifest：直接用按主题归档目录下的副本，仍能按格式重打包。
        for path in sorted(sorted_dir.rglob("*")):
            if path.is_file():
                add(path)
        if files:
            notes.append("任务缺少 manifest，改用归档副本打包")

    if fallback_count:
        notes.append(f"{fallback_count} 个原始文件已被清理，改用归档副本")
    return files, notes
