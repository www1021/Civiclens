"""标注样本版本化 + 按文档分组隔离的划分与交叉验证评估（P5 第 1/2 条）。

核心原则（防同源泄漏）：同一份文档（``group_col``，默认「文件名」）拆出的多条样本
必须落在同一集合（train 或 test），否则评估会因同一文档的样本同时出现在训练集和
测试集而虚高。当前种子样本每文档 1 条、泄漏暂不显著，但真实脱敏材料逐块/逐页标注
会产生同文档多样本，此隔离是前瞻性基础设施。

同时提供 TF-IDF + LogisticRegression 的按文档分组交叉验证评估：宏平均 F1、准确率、
每类召回率、Brier 分数（概率校准）。不做训练集自评（会虚高）。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .text_model import tokenize

# 与 supervised_classifier.load_labeled_samples 的输出列保持一致（英文列名）。
GROUP_COL = "filename"


def _groups(df: pd.DataFrame, group_col: str) -> pd.Series:
    return df[group_col].fillna("__unknown__").astype(str)


def split_train_val_test(
    df: pd.DataFrame,
    group_col: str = GROUP_COL,
    test_size: float = 0.2,
    val_size: float = 0.1,
    random_state: int = 42,
) -> dict[str, pd.DataFrame]:
    """按 ``group_col`` 分组划分 train/val/test，同组样本不跨集合。"""
    from sklearn.model_selection import GroupShuffleSplit

    groups = _groups(df, group_col)
    gss = GroupShuffleSplit(n_splits=1, test_size=test_size, random_state=random_state)
    train_idx, test_idx = next(gss.split(df, groups=groups))
    train_df = df.iloc[train_idx]
    test_df = df.iloc[test_idx]

    if val_size <= 0:
        return {
            "train": train_df.reset_index(drop=True),
            "val": pd.DataFrame(columns=df.columns),
            "test": test_df.reset_index(drop=True),
        }

    val_ratio = val_size / max(1.0 - test_size, 1e-9)
    gss2 = GroupShuffleSplit(n_splits=1, test_size=val_ratio, random_state=random_state)
    train2_idx, val_idx = next(gss2.split(train_df, groups=_groups(train_df, group_col)))
    return {
        "train": train_df.iloc[train2_idx].reset_index(drop=True),
        "val": train_df.iloc[val_idx].reset_index(drop=True),
        "test": test_df.reset_index(drop=True),
    }


def group_kfold_indices(
    df: pd.DataFrame, group_col: str = GROUP_COL, n_splits: int = 5
) -> list[dict[str, np.ndarray]]:
    """GroupKFold：返回每折的 train/test 索引（按 group 隔离）。"""
    from sklearn.model_selection import GroupKFold

    n_splits = min(n_splits, max(2, _groups(df, group_col).nunique()))
    gkf = GroupKFold(n_splits=n_splits)
    return [
        {"train": train, "test": test}
        for train, test in gkf.split(df, groups=_groups(df, group_col))
    ]


def snapshot_samples(
    df: pd.DataFrame,
    version_dir: str | Path,
    version: str | None = None,
    meta: dict[str, Any] | None = None,
    group_col: str = GROUP_COL,
) -> Path:
    """保存带版本号的样本快照（CSV + manifest.json），返回快照目录。"""
    version = version or datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(version_dir) / version
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "samples.csv", index=False, encoding="utf-8-sig")
    info = dict(meta or {})
    info.update({
        "version": version,
        "sample_count": int(len(df)),
        "group_count": int(_groups(df, group_col).nunique()) if group_col in df.columns else 0,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    (out_dir / "manifest.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out_dir


def _aligned_proba(model, matrix, all_classes: list[str]) -> np.ndarray:
    """把模型 predict_proba 对齐到全量类别顺序（缺失类别补 0）。"""
    proba = model.predict_proba(matrix)
    cols = list(model.classes_)
    out = np.zeros((proba.shape[0], len(all_classes)))
    for j, cls in enumerate(cols):
        if cls in all_classes:
            out[:, all_classes.index(cls)] = proba[:, j]
    return out


def evaluate_classifier_cv(
    df: pd.DataFrame,
    group_col: str = GROUP_COL,
    text_col: str = "text",
    label_col: str = "correct_category",
    tokenizer_backend: str = "auto",
    n_splits: int = 5,
    random_state: int = 42,
) -> dict[str, Any]:
    """按文档分组交叉验证评估 TF-IDF + LogisticRegression。

    返回 ``{folds, accuracy_mean, accuracy_std, macro_f1_mean, macro_f1_std,
    per_class_recall, brier_score}``。Brier 分数对 OvR 二值化逐类平均（越低校准越好）。
    """
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, brier_score_loss, f1_score, recall_score

    texts = df[text_col].fillna("").astype(str)
    y = df[label_col].astype(str)
    docs = [" ".join(tokenize(t, tokenizer_backend)) for t in texts]

    all_classes = sorted(set(y))

    folds: list[dict[str, float]] = []
    per_class_recall_acc: dict[str, list[float]] = {c: [] for c in all_classes}
    brier_values: list[float] = []

    for fold_idx, indices in enumerate(group_kfold_indices(df, group_col, n_splits), start=1):
        train_idx = list(indices["train"])
        test_idx = list(indices["test"])
        vectorizer = TfidfVectorizer(
            max_features=1500, token_pattern=r"(?u)\b\w+\b",
            lowercase=False, min_df=1, ngram_range=(1, 2),
        )
        x_train = vectorizer.fit_transform([docs[i] for i in train_idx])
        x_test = vectorizer.transform([docs[i] for i in test_idx])
        y_train = y.iloc[train_idx]
        y_test = y.iloc[test_idx]

        model = LogisticRegression(max_iter=1200, class_weight="balanced", random_state=random_state)
        model.fit(x_train, y_train)
        pred = model.predict(x_test)

        accuracy = float(accuracy_score(y_test, pred))
        macro_f1 = float(f1_score(y_test, pred, average="macro", labels=all_classes, zero_division=0))
        folds.append({"fold": fold_idx, "accuracy": round(accuracy, 4), "macro_f1": round(macro_f1, 4)})

        for cls in all_classes:
            recall = float(recall_score(y_test, pred, labels=[cls], average=None, zero_division=0)[0])
            per_class_recall_acc[cls].append(recall)

        # Brier：逐类 OvR（手动 one-hot，避免 LabelBinarizer 二分类单列错位）
        y_test_bin = np.zeros((len(y_test), len(all_classes)))
        for i, label in enumerate(y_test):
            if label in all_classes:
                y_test_bin[i, all_classes.index(label)] = 1.0
        proba = _aligned_proba(model, x_test, all_classes)
        class_brier = [
            brier_score_loss(y_test_bin[:, j], proba[:, j]) for j in range(len(all_classes))
        ]
        brier_values.append(float(np.mean(class_brier)))

    def _mean_std(values: list[float]) -> dict[str, float]:
        return {"mean": round(float(np.mean(values)), 4), "std": round(float(np.std(values)), 4)}

    return {
        "folds": folds,
        "accuracy": _mean_std([f["accuracy"] for f in folds]),
        "macro_f1": _mean_std([f["macro_f1"] for f in folds]),
        "per_class_recall": {
            cls: _mean_std(vals) for cls, vals in per_class_recall_acc.items()
        },
        "brier_score": round(float(np.mean(brier_values)), 4),
        "n_splits": len(folds),
    }
