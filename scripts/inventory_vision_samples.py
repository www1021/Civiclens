#!/usr/bin/env python3
"""Privacy-preserving inventory of document sample files.

Only reads filesystem metadata (extension and byte size); never opens document contents,
prints filenames, or emits per-file paths. Useful before collecting OCR benchmark data.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}
DOC_EXTS = IMAGE_EXTS | {".pdf", ".docx", ".doc", ".txt", ".csv", ".xlsx", ".xls", ".rtf", ".odt"}


def inventory(root: Path) -> dict:
    counts: Counter[str] = Counter()
    sizes: defaultdict[str, int] = defaultdict(int)
    total_bytes = 0
    skipped_symlinks = 0
    for path in root.rglob("*"):
        if path.is_symlink():
            skipped_symlinks += 1
            continue
        if not path.is_file():
            continue
        ext = path.suffix.lower() or "[no extension]"
        try:
            size = path.stat().st_size
        except OSError:
            continue
        counts[ext] += 1
        sizes[ext] += size
        total_bytes += size
    return {
        "root_label": root.name or str(root),
        "exists": root.exists(),
        "total_files": sum(counts.values()),
        "document_files": sum(count for ext, count in counts.items() if ext in DOC_EXTS),
        "image_files": sum(count for ext, count in counts.items() if ext in IMAGE_EXTS),
        "pdf_files": counts[".pdf"],
        "total_bytes": total_bytes,
        "extensions": [
            {"extension": ext, "count": counts[ext], "total_bytes": sizes[ext]}
            for ext in sorted(counts)
        ],
        "skipped_symlinks": skipped_symlinks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", type=Path, default=[Path("data/gd_demo")],
                        help="文件夹根路径；仅枚举扩展名和大小，不读取文件内容")
    args = parser.parse_args()
    for root in args.roots:
        result = inventory(root)
        print(f"[{result['root_label']}] exists={result['exists']} files={result['total_files']} "
              f"docs={result['document_files']} images={result['image_files']} pdf={result['pdf_files']} "
              f"bytes={result['total_bytes']} symlinks_skipped={result['skipped_symlinks']}")
        for row in result["extensions"]:
            print(f"  {row['extension']}: {row['count']} file(s), {row['total_bytes']} bytes")


if __name__ == "__main__":
    main()
