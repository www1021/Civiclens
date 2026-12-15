from __future__ import annotations

import hashlib
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .model_registry import load_index, load_model_artifact
from .supervised_model import build_pipeline, tokenize_docs
from .text_model import compute_quality, tokenize


TEXT_COLUMNS = ["正文片段", "正文", "文本", "content", "content_preview", "全文"]
LABEL_COLUMNS = ["正确类别", "人工类别", "分类名称", "topic_name", "label"]
DEPARTMENT_COLUMNS = ["正确部门", "人工部门", "识别部门", "department"]
FILENAME_COLUMNS = ["文件名", "filename", "文件编号", "doc_id"]
REVIEW_COLUMNS = ["是否需要复核", "人工复核", "suggest_manual_review"]


@dataclass
class SupervisedPrediction:
    label: str
    confidence: float
    top2_label: str
    model_source: str


@dataclass
class _Artifact:
    vectorizer: Any
    model: Any
    source: str


class SupervisedTextClassifier:
    def __init__(
        self,
        labeled_samples_path: str | Path | None,
        tokenizer_backend: str = "auto",
        min_samples: int = 12,
        registry_dir: str | Path | None = None,
        model_version: str | None = None,
        canary_version: str | None = None,
        canary_fraction: float = 0.0,
    ):
        self.labeled_samples_path = Path(labeled_samples_path) if labeled_samples_path else None
        self.tokenizer_backend = tokenizer_backend
        self.min_samples = min_samples
        self.registry_dir = Path(registry_dir) if registry_dir else None
        self.requested_version = model_version or ""
        self.version = ""
        self.canary_version = canary_version or ""
        self.canary_fraction = min(max(float(canary_fraction or 0.0), 0.0), 1.0)
        self.ready = False
        self.reason = "未配置标注样本"
        self.load_note = ""
        self.sample_count = 0
        self.label_count = 0
        self.labels_: list[str] = []
        self.vectorizer_: Any = None
        self.model_: Any = None
        self.backend_used = "disabled"
        self._active: _Artifact | None = None
        self._canary: _Artifact | None = None
        self._init_model()

    def predict(self, texts: pd.Series) -> list[SupervisedPrediction | None]:
        if not self.ready or self._active is None:
            return [None for _ in range(len(texts))]

        text_list = texts.fillna("").astype(str).tolist()
        results: list[SupervisedPrediction | None] = [None] * len(text_list)
        buckets: dict[int, tuple[_Artifact, list[tuple[int, str]]]] = {}
        for idx, text in enumerate(text_list):
            artifact = self._route(text)
            buckets.setdefault(id(artifact), (artifact, []))[1].append((idx, text))
        for artifact, items in buckets.values():
            predictions = self._predict_batch([text for _, text in items], artifact)
            for (idx, _), prediction in zip(items, predictions):
                results[idx] = prediction
        return results

    def summary(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "reason": self.reason,
            "backend": self.backend_used,
            "version": self.version,
            "canary_version": self.canary_version,
            "canary_fraction": self.canary_fraction,
            "registry_dir": str(self.registry_dir) if self.registry_dir else "",
            "load_note": self.load_note,
            "sample_count": self.sample_count,
            "label_count": self.label_count,
            "labels": self.labels_,
            "labeled_samples_path": str(self.labeled_samples_path) if self.labeled_samples_path else "",
        }

    def _init_model(self) -> None:
        if self._load_from_registry():
            return
        self._train_from_gold()

    def _load_from_registry(self) -> bool:
        """优先加载注册表里的 active/固定版本；失败时记录原因并回退到金标准训练。"""
        if self.registry_dir is None:
            return False
        version = self.requested_version
        if not version:
            try:
                version = str(load_index(self.registry_dir).get("active") or "")
            except (OSError, ValueError) as exc:
                self.load_note = f"注册表读取失败：{exc}"
                return False
        if not version:
            self.load_note = "注册表没有 active 版本"
            return False
        try:
            loaded = load_model_artifact(version, self.registry_dir)
        except (OSError, ValueError, KeyError) as exc:
            self.load_note = f"版本 {version} 加载失败：{exc}"
            return False

        dataset = loaded["manifest"].get("dataset", {})
        self._active = _Artifact(
            vectorizer=loaded["vectorizer"],
            model=loaded["model"],
            source=f"supervised_logistic_regression@{version}",
        )
        self.version = version
        self.sample_count = int(dataset.get("sample_count", 0) or 0)
        self.label_count = int(dataset.get("label_count", 0) or 0)
        self.labels_ = list(loaded.get("labels") or [])
        self.ready = True
        self.backend_used = "supervised_logistic_regression"

        if self.canary_version and self.canary_fraction > 0 and self.canary_version != version:
            try:
                canary = load_model_artifact(self.canary_version, self.registry_dir)
                self._canary = _Artifact(
                    vectorizer=canary["vectorizer"],
                    model=canary["model"],
                    source=f"supervised_logistic_regression@{self.canary_version}",
                )
            except (OSError, ValueError, KeyError) as exc:
                self.load_note = f"灰度版本 {self.canary_version} 加载失败，未启用灰度：{exc}"
                self.canary_version = ""
                self.canary_fraction = 0.0
        elif self.canary_version:
            self.canary_version = ""

        self.reason = f"已加载模型版本 {version}"
        return True

    def _train_from_gold(self) -> None:
        if self.labeled_samples_path is None:
            self.reason = "未配置标注样本"
            return
        if not self.labeled_samples_path.exists():
            self.reason = "标注样本表不存在"
            return
        if importlib.util.find_spec("sklearn") is None:
            self.reason = "缺少 scikit-learn，监督分类器未启用"
            return

        df = load_labeled_samples(self.labeled_samples_path)
        df = df[df["correct_category"].str.strip().ne("")]
        self.sample_count = int(len(df))
        self.label_count = int(df["correct_category"].nunique())
        self.labels_ = sorted(df["correct_category"].dropna().astype(str).unique().tolist())
        if self.sample_count < self.min_samples or self.label_count < 2:
            self.reason = f"标注样本不足：{self.sample_count} 条 / {self.label_count} 类"
            return

        docs = tokenize_docs(df["text"], self.tokenizer_backend)
        self.vectorizer_, self.model_ = build_pipeline()
        matrix = self.vectorizer_.fit_transform(docs)
        self.model_.fit(matrix, df["correct_category"].astype(str))
        self._active = _Artifact(self.vectorizer_, self.model_, "supervised_logistic_regression")
        self.ready = True
        self.reason = "已启用标注样本监督分类"
        self.backend_used = "supervised_logistic_regression"

    def _route(self, text: str) -> _Artifact:
        """按文本稳定哈希决定走灰度还是正式版本（同一文档每次结果一致）。"""
        if self._canary is None or self.canary_fraction <= 0:
            return self._active
        bucket = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big") / 2**64
        return self._canary if bucket < self.canary_fraction else self._active

    def _predict_batch(self, texts: list[str], artifact: _Artifact) -> list[SupervisedPrediction]:
        docs = [" ".join(tokenize(text, self.tokenizer_backend)) for text in texts]
        matrix = artifact.vectorizer.transform(docs)
        labels = artifact.model.predict(matrix)

        confidences = np.ones(len(labels), dtype=float) * 0.55
        top2_labels = list(labels)
        if hasattr(artifact.model, "predict_proba"):
            probabilities = artifact.model.predict_proba(matrix)
            order = np.argsort(probabilities, axis=1)[:, ::-1]
            classes = list(artifact.model.classes_)
            confidences = probabilities[np.arange(len(probabilities)), order[:, 0]]
            top2_labels = [classes[row[1]] if len(row) > 1 else classes[row[0]] for row in order]
        elif hasattr(artifact.model, "decision_function"):
            decision = np.asarray(artifact.model.decision_function(matrix))
            if decision.ndim == 1:
                decision = np.vstack([-decision, decision]).T
            order = np.argsort(decision, axis=1)[:, ::-1]
            shifted = decision - decision.max(axis=1, keepdims=True)
            exp = np.exp(shifted)
            probabilities = exp / np.maximum(exp.sum(axis=1, keepdims=True), 1e-9)
            classes = list(artifact.model.classes_)
            confidences = probabilities[np.arange(len(probabilities)), order[:, 0]]
            top2_labels = [classes[row[1]] if len(row) > 1 else classes[row[0]] for row in order]

        return [
            SupervisedPrediction(
                label=str(label),
                confidence=round(float(conf), 4),
                top2_label=str(top2),
                model_source=artifact.source,
            )
            for label, conf, top2 in zip(labels, confidences, top2_labels)
        ]


def load_labeled_samples(path: str | Path) -> pd.DataFrame:
    source = Path(path)
    df = pd.read_excel(source) if source.suffix.lower() in {".xlsx", ".xls"} else pd.read_csv(source)
    df = df.copy()
    df.columns = [str(col).strip() for col in df.columns]
    text_col = pick_column(df, TEXT_COLUMNS)
    label_col = pick_column(df, LABEL_COLUMNS)
    department_col = pick_column(df, DEPARTMENT_COLUMNS)
    filename_col = pick_column(df, FILENAME_COLUMNS)
    review_col = pick_column(df, REVIEW_COLUMNS)
    if not text_col or not label_col:
        raise ValueError("标注样本表至少需要“正文片段”和“正确类别”列")

    out = pd.DataFrame({
        "filename": df[filename_col].fillna("").astype(str) if filename_col else "",
        "text": df[text_col].fillna("").astype(str),
        "correct_category": df[label_col].fillna("").astype(str),
        "correct_department": df[department_col].fillna("").astype(str) if department_col else "",
        "needs_review": df[review_col].fillna("").astype(str) if review_col else "",
    })
    quality = compute_quality(out["text"])
    out["cleaned_text"] = quality["cleaned_text"]
    return out[out["cleaned_text"].str.strip().ne("")].reset_index(drop=True)


def append_labeled_samples(path: str | Path | None, rows: list[dict]) -> int:
    if not path or not rows:
        return 0
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    new_rows = pd.DataFrame([{
        "文件名": row.get("filename", ""),
        "正文片段": row.get("content_preview", ""),
        "正确部门": row.get("department", ""),
        "正确类别": row.get("topic_name", ""),
        "是否需要复核": row.get("suggest_manual_review", ""),
        "复核原因": row.get("review_reason", ""),
        "样本来源": "前端人工修正",
    } for row in rows if str(row.get("topic_name", "")).strip()])
    if new_rows.empty:
        return 0

    if target.exists():
        old = pd.read_excel(target) if target.suffix.lower() in {".xlsx", ".xls"} else pd.read_csv(target)
        combined = pd.concat([old, new_rows], ignore_index=True)
    else:
        combined = new_rows
    duplicate_cols = [col for col in ["文件名", "正文片段", "正确类别", "正确部门"] if col in combined.columns]
    if duplicate_cols:
        combined = combined.drop_duplicates(subset=duplicate_cols, keep="last")

    if target.suffix.lower() in {".xlsx", ".xls"}:
        combined.to_excel(target, index=False)
    else:
        combined.to_csv(target, index=False, encoding="utf-8-sig")
    return int(len(new_rows))


def pick_column(df: pd.DataFrame, candidates: list[str]) -> str | None:
    lower = {str(col).lower(): col for col in df.columns}
    for candidate in candidates:
        if candidate in df.columns:
            return candidate
        if candidate.lower() in lower:
            return lower[candidate.lower()]
    return None
