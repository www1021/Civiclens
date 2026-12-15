#!/usr/bin/env python3
"""两遍版面标注的一致性审计。

两遍都来自同一规则族（OCR 行框 + 表格线 + 印章色块），第二遍扰动行间距、
表格内部竖线数、印章饱和度与闭运算核。这里报告的是**参数扰动一致性**，
不是两个独立标注者之间的一致性；用于暴露规则边界，不当作正确率。

用法:
    .venv/bin/python scripts/audit_layout_agreement.py
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "data" / "yolo_layout_v2"
A_PATH = CORPUS / "independent_regions.json"
B_PATH = CORPUS / "independent_regions_b.json"
OUT_MD = ROOT / "artifacts" / "yolo_layout" / "layout_pass_agreement.md"
OUT_JSON = ROOT / "artifacts" / "yolo_layout" / "layout_pass_agreement.json"
CLASSES = ["body_text", "title", "header", "table", "seal"]
IOU_MATCH = 0.5


def iou(a: list[float], b: list[float]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1e-9, union)


def match(regions_a: list[dict], regions_b: list[dict]) -> tuple[list[float], int, int]:
    pairs = []
    for i, a in enumerate(regions_a):
        for j, b in enumerate(regions_b):
            score = iou(a["bbox"], b["bbox"])
            if score >= IOU_MATCH:
                pairs.append((score, i, j))
    used_a, used_b, ious = set(), set(), []
    for score, i, j in sorted(pairs, reverse=True):
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        ious.append(score)
    return ious, len(regions_a) - len(used_a), len(regions_b) - len(used_b)


def main() -> int:
    pages_a = json.loads(A_PATH.read_text(encoding="utf-8"))["pages"]
    pages_b = json.loads(B_PATH.read_text(encoding="utf-8"))["pages"]
    stats = {name: Counter() for name in CLASSES}
    page_disputes = []
    pages_identical = 0
    for key, page_a in pages_a.items():
        page_b = pages_b.get(key) or {"regions": []}
        same = True
        for name in CLASSES:
            ra = [r for r in page_a["regions"] if r["label"] == name]
            rb = [r for r in page_b["regions"] if r["label"] == name]
            ious, only_a, only_b = match(ra, rb)
            stats[name]["matched"] += len(ious)
            stats[name]["only_a"] += only_a
            stats[name]["only_b"] += only_b
            stats[name]["iou_sum"] += sum(ious)
            if len(ra) != len(rb) or len(ious) != len(ra):
                same = False
                page_disputes.append({
                    "page": key, "class": name, "a": len(ra), "b": len(rb),
                    "matched": len(ious), "only_a": only_a, "only_b": only_b,
                })
        if same:
            pages_identical += 1

    rows = []
    for name in CLASSES:
        item = stats[name]
        tp, fn, fp = item["matched"], item["only_a"], item["only_b"]
        precision = tp / max(1, tp + fp)
        recall = tp / max(1, tp + fn)
        rows.append({
            "class": name, "pass_a": tp + fn, "pass_b": tp + fp,
            "matched": tp, "only_a": fn, "only_b": fp,
            "precision": round(precision, 4), "recall": round(recall, 4),
            "f1": round(2 * precision * recall / max(1e-9, precision + recall), 4),
            "mean_iou": round(item["iou_sum"] / max(1, tp), 4),
        })

    result = {
        "iou_match": IOU_MATCH,
        "pages": len(pages_a),
        "pages_identical_all_classes": pages_identical,
        "pass_a_regions": sum(r["pass_a"] for r in rows),
        "pass_b_regions": sum(r["pass_b"] for r in rows),
        "classes": rows,
        "disputes": sorted(page_disputes, key=lambda d: -(d["only_a"] + d["only_b"]))[:20],
        "note": "同一规则族的参数扰动一致性，不是独立标注者一致性，也不是正确率。",
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 版面标注两遍一致性（参数扰动）", "",
        "> 两遍都来自同一规则族，第二遍只扰动参数。数字衡量**规则稳定性**，"
        "不是标注正确率，也不能替代人工真值。", "",
        f"- 页面：{result['pages']}；所有类别框完全一致的页面：{pages_identical}", "",
        "| 类别 | A 框数 | B 框数 | 匹配 | 仅 A | 仅 B | P | R | F1 | 平均 IoU |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {row['class']} | {row['pass_a']} | {row['pass_b']} | {row['matched']} | "
            f"{row['only_a']} | {row['only_b']} | {row['precision']:.3f} | "
            f"{row['recall']:.3f} | {row['f1']:.3f} | {row['mean_iou']:.3f} |")
    lines += ["", "## 差异最大的页面", ""]
    for dispute in result["disputes"][:12]:
        lines.append(
            f"- `{dispute['page']}` {dispute['class']}：A {dispute['a']} / B {dispute['b']}，"
            f"匹配 {dispute['matched']}，仅 A {dispute['only_a']}，仅 B {dispute['only_b']}")
    lines += [
        "", "## 边界", "",
        "- 第二遍未使用不同 OCR 引擎或不同标注者，一致性偏高；它只能说明参数不敏感，"
        "不能说明框正确。",
        "- 印章类两遍都基于红色色块，对褪色印章仍会共同漏检（如官渡 p5 斜盖章）。",
        "",
    ]
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
