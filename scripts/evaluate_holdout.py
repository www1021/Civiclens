"""固定 holdout 评测：bootstrap CI、per-class n、风险-覆盖曲线、错误分类法与 CI 门禁。

设计约束：
- 训练只使用协议里的非 holdout 样本，holdout 只用于评测；
- ``--public-view`` 可以把公开件语料（默认只取外部协议的**训练侧**）追加进训练集，
  用于评估「混训」配置；holdout 始终只有匿名金标准，两侧不会互串；
- 校验 holdout 正文哈希，防止评测集被静默改写；
- 指标池化 holdout 一次计算，并给 bootstrap 95% 置信区间；
- ``--gate`` 与基线比较，宏 F1 跌 >2pp、准确率跌 >2pp、或任一类（support≥10）
  召回跌 >5pp 时返回非零，供 CI 阻断。

用法::

    .venv/bin/python scripts/evaluate_holdout.py --write-baseline
    .venv/bin/python scripts/evaluate_holdout.py --gate
    .venv/bin/python scripts/evaluate_holdout.py --public-view windowed --gate \
        --baseline data/gd_demo/eval_baseline_mixed.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, f1_score, precision_recall_fscore_support
from sklearn.model_selection import train_test_split

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from city_data_governance.supervised_model import build_pipeline, tokenize_docs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
GOLD = PROJECT_ROOT / "data" / "gd_demo" / "gold_labeled_samples.xlsx"
PROTOCOL = PROJECT_ROOT / "data" / "gd_demo" / "eval_protocol.json"
BASELINE = PROJECT_ROOT / "data" / "gd_demo" / "eval_baseline.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "artifacts" / "eval_holdout"
GATE_MACRO_F1_DROP = 0.02
GATE_ACCURACY_DROP = 0.02
GATE_CLASS_RECALL_DROP = 0.05
MIN_SUPPORT_FOR_CLASS_GATE = 10


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _family(label: str) -> str:
    """粗类层面的相邻主题分组，用于把跨类混淆再细分为「类别相近 / 其他」。"""
    groups = {
        "治理与建设": ("公共管理", "工程建设"),
        "产业与创新": ("经济产业", "科教人才", "绿色低碳"),
        "文化与民生": ("文化民生",),
        "其他": ("其他",),
    }
    for family, prefixes in groups.items():
        if any(label.startswith(prefix) for prefix in prefixes):
            return family
    return "其他"


def _bootstrap_ci(y_true, y_pred, labels, n_boot: int = 1000, seed: int = 42):
    rng = np.random.default_rng(seed)
    y_true = np.asarray(y_true)
    y_pred = np.asarray(y_pred)
    accs, f1s = [], []
    for _ in range(n_boot):
        idx = rng.integers(0, len(y_true), len(y_true))
        accs.append(accuracy_score(y_true[idx], y_pred[idx]))
        f1s.append(f1_score(y_true[idx], y_pred[idx], labels=labels, average="macro", zero_division=0))
    return {
        "accuracy_ci95": [round(float(np.percentile(accs, 2.5)), 4), round(float(np.percentile(accs, 97.5)), 4)],
        "macro_f1_ci95": [round(float(np.percentile(f1s, 2.5)), 4), round(float(np.percentile(f1s, 97.5)), 4)],
    }


def _risk_coverage(y_true, y_pred, confidence) -> dict:
    thresholds = [round(value * 0.02, 2) for value in range(0, 50)]
    curve = []
    for threshold in thresholds:
        covered = confidence >= threshold
        if covered.sum() == 0:
            continue
        curve.append({
            "threshold": threshold,
            "coverage": round(float(covered.mean()), 4),
            "selective_accuracy": round(float(accuracy_score(
                np.asarray(y_true)[covered], np.asarray(y_pred)[covered]
            )), 4),
            "covered": int(covered.sum()),
        })
    # 阈值从低到高扫描，取「第一个仍达到 95% 准确率」的点：
    # 它对应最大的覆盖（复核率最低）；再往上提阈值只会多拒答。
    target = None
    for point in curve:
        if point["selective_accuracy"] >= 0.95 and point["covered"] >= 10:
            target = point
            break
    return {
        "curve": curve,
        "review_rate_at_95pct_accuracy": round(1 - target["coverage"], 4) if target else None,
        "threshold_at_95pct_accuracy": target["threshold"] if target else None,
    }


def _auto_error_tag(text: str, true_label: str, pred_label: str, length: int) -> str:
    if length < 120:
        return "短文本信息不足"
    if any(marker in text for marker in ("EN 搜索", "Aa 小 中 大", "当前位置", "知识库", "搜索")):
        return "导航/网页噪声"
    if any(marker in text for marker in ("同时", "此外", "一是", "二是", "另一方面")):
        return "多主题拼接"
    if _family(true_label) == _family(pred_label):
        return "类别相近"
    return "其他/待人工归类"


def _load(gold_path: Path, protocol_path: Path):
    gold = pd.read_excel(gold_path, sheet_name="金标准")
    gold["文件名"] = gold["文件名"].astype(str)
    protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
    holdout = protocol["holdout_docs"]
    missing = set(holdout) - set(gold["文件名"])
    if missing:
        raise SystemExit(f"holdout 中有 {len(missing)} 条不在金标准里：{sorted(missing)[:5]}")
    stale = []
    gold_by_id = gold.set_index("文件名")
    for sample_id, meta in holdout.items():
        if _sha256(str(gold_by_id.loc[sample_id, "正文片段"])) != meta["text_sha256"]:
            stale.append(sample_id)
    if stale:
        raise SystemExit(f"holdout 正文哈希不一致（评测集被改写）：{stale[:5]}")
    is_holdout = gold["文件名"].isin(holdout)
    return gold, is_holdout, protocol


def gate_failures(baseline: dict, metrics: dict, protocol_version: str) -> list[str]:
    """CI 门禁：协议变化、整体指标下滑、或任一大类召回下滑时返回失败原因。"""
    failures = []
    if baseline.get("protocol_version") != protocol_version:
        failures.append(f"协议版本变化：{baseline.get('protocol_version')} -> {protocol_version}")
    if baseline["macro_f1"] - metrics["macro_f1"] > GATE_MACRO_F1_DROP:
        failures.append(f"宏 F1 下滑 {baseline['macro_f1'] - metrics['macro_f1']:.4f} > {GATE_MACRO_F1_DROP}")
    if baseline["accuracy"] - metrics["accuracy"] > GATE_ACCURACY_DROP:
        failures.append(f"准确率下滑 {baseline['accuracy'] - metrics['accuracy']:.4f} > {GATE_ACCURACY_DROP}")
    for label, old_recall in baseline.get("per_class_recall", {}).items():
        support = metrics["per_class"].get(label, {}).get("n", 0)
        if support < MIN_SUPPORT_FOR_CLASS_GATE:
            continue
        new_recall = metrics["per_class"][label]["recall"]
        if old_recall - new_recall > GATE_CLASS_RECALL_DROP:
            failures.append(f"{label} 召回下滑 {old_recall - new_recall:.4f} > {GATE_CLASS_RECALL_DROP}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, default=GOLD)
    parser.add_argument("--protocol", type=Path, default=PROTOCOL)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--bootstrap", type=int, default=1000)
    parser.add_argument("--doc-type-column", default=None)
    parser.add_argument("--public-view", default="none", choices=("none", "full", "snippet", "windowed"),
                        help="追加公开件语料到训练集；holdout 不含公开件")
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args(argv)

    gold, is_holdout, protocol = _load(args.gold, args.protocol)
    public_note = ""
    if args.public_view != "none":
        from scripts.public_corpus import load_public_rows

        extra = pd.DataFrame(load_public_rows(view=args.public_view))
        gold = pd.concat([gold[["文件名", "正文片段", "正确类别"]], extra], ignore_index=True)
        is_holdout = gold["文件名"].isin(protocol["holdout_docs"])
        public_note = (f"训练集追加公开件 {len(extra)} 行（视图 {args.public_view}，"
                       f"仅外部协议训练侧）")
        print(public_note)
    texts = pd.Series(tokenize_docs(gold["正文片段"])).reset_index(drop=True)
    labels = sorted(gold["正确类别"].dropna().astype(str).unique())
    y = gold["正确类别"].astype(str)

    train_mask = ~is_holdout
    vectorizer, model = build_pipeline()
    vectorizer.fit(texts[train_mask])
    model.fit(vectorizer.transform(texts[train_mask]), y[train_mask])
    holdout_texts = texts[is_holdout.to_numpy()]
    y_true = y[is_holdout].tolist()
    y_pred = model.predict(vectorizer.transform(holdout_texts)).tolist()
    confidence = model.predict_proba(vectorizer.transform(holdout_texts)).max(axis=1)

    precision, recall, f1, support = precision_recall_fscore_support(
        y_true, y_pred, labels=labels, zero_division=0
    )
    per_class = {
        label: {
            "n": int(support[i]),
            "precision": round(float(precision[i]), 4),
            "recall": round(float(recall[i]), 4),
            "f1": round(float(f1[i]), 4),
        }
        for i, label in enumerate(labels)
    }
    metrics = {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=labels, average="macro", zero_division=0)), 4),
        "per_class": per_class,
    }
    metrics.update(_bootstrap_ci(y_true, y_pred, labels, n_boot=args.bootstrap))
    metrics["risk_coverage"] = _risk_coverage(y_true, y_pred, confidence)

    errors = []
    holdout_rows = gold[is_holdout].copy()
    holdout_rows["_pred"] = y_pred
    holdout_rows["_confidence"] = confidence
    for _, row in holdout_rows.iterrows():
        if str(row["正确类别"]) == str(row["_pred"]):
            continue
        text = str(row["正文片段"])
        errors.append({
            "文件名": row["文件名"],
            "真实类别": row["正确类别"],
            "预测类别": row["_pred"],
            "置信度": round(float(row["_confidence"]), 4),
            "字数": len(text),
            "自动归类": _auto_error_tag(text, str(row["正确类别"]), str(row["_pred"]), len(text)),
            "agent归类": "",
            "正文片段": text,
        })
    errors_df = pd.DataFrame(errors)

    by_doc_type = {}
    if args.doc_type_column and args.doc_type_column in gold.columns:
        for doc_type, subset in holdout_rows.groupby(args.doc_type_column, dropna=False):
            by_doc_type[str(doc_type)] = {
                "n": int(len(subset)),
                "accuracy": round(float((subset["正确类别"].astype(str) == subset["_pred"]).mean()), 4),
            }

    report = {
        "protocol_version": protocol["version"],
        "protocol_contaminated": protocol.get("contaminated", True),
        "protocol_note": protocol.get("note", ""),
        "train_count": int(train_mask.sum()),
        "public_train": public_note,
        "holdout_count": int(is_holdout.sum()),
        "labels": labels,
        "metrics": metrics,
        "by_doc_type": by_doc_type,
        "error_taxonomy": errors_df["自动归类"].value_counts().to_dict() if len(errors_df) else {},
        "boundary": "当前 holdout 已被用于历史选型，仅作回归基线；置信区间反映抽样不确定性，不代表跨文种泛化。",
    }

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    errors_df.to_csv(output_dir / "errors.csv", index=False, encoding="utf-8-sig")

    lines = [
        "# 固定 holdout 评测",
        "",
        f"- 协议：{report['protocol_version']}（train {report['train_count']} / holdout {report['holdout_count']}）",
        f"- 准确率：**{metrics['accuracy']:.4f}**（95% CI {metrics['accuracy_ci95'][0]:.4f}–{metrics['accuracy_ci95'][1]:.4f}）",
        f"- 宏 F1：**{metrics['macro_f1']:.4f}**（95% CI {metrics['macro_f1_ci95'][0]:.4f}–{metrics['macro_f1_ci95'][1]:.4f}）",
        "",
        "| 类别 | n | precision | recall | F1 |",
        "|---|---|---|---|---|",
    ]
    for label, item in per_class.items():
        lines.append(f"| {label} | {item['n']} | {item['precision']:.4f} | {item['recall']:.4f} | {item['f1']:.4f} |")
    risk = metrics["risk_coverage"]
    lines += [
        "",
        f"- 风险-覆盖：覆盖率达到 95% 准确率时，复核率 "
        f"**{risk['review_rate_at_95pct_accuracy'] if risk['review_rate_at_95pct_accuracy'] is not None else '无法达到'}**"
        f"（阈值 {risk['threshold_at_95pct_accuracy']}）",
        f"- 错误自动归类：{report['error_taxonomy']}",
    ]
    if by_doc_type:
        lines += ["", "| 文种 | n | 准确率 |", "|---|---|---|"]
        for doc_type, item in by_doc_type.items():
            lines.append(f"| {doc_type} | {item['n']} | {item['accuracy']:.4f} |")
    lines += ["", f"> {report['boundary']}"]
    (output_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))

    baseline_payload = {
        "protocol_version": protocol["version"],
        "accuracy": metrics["accuracy"],
        "macro_f1": metrics["macro_f1"],
        "per_class_recall": {label: item["recall"] for label, item in per_class.items()},
        "per_class_support": {label: item["n"] for label, item in per_class.items()},
    }
    if args.write_baseline:
        Path(args.baseline).write_text(json.dumps(baseline_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"基线写入 {args.baseline}")

    if args.gate:
        if not Path(args.baseline).exists():
            print(f"缺少基线 {args.baseline}，无法执行门禁")
            return 1
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        failures = gate_failures(baseline, metrics, protocol["version"])
        if failures:
            print("CI 门禁失败：\n- " + "\n- ".join(failures))
            return 1
        print("CI 门禁通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
