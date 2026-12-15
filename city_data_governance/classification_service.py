from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .config import PipelineConfig, load_config
from .data_ingest import read_file
from .department_detector import DepartmentDetector
from .approval_checker import check_completeness
from .document_intelligence import analyze_document, build_classification_evidence
from .lifecycle import build_lifecycle_summary
from .review_optimizer import score_review_priority
from .risk_model import enrich_risk
from .supervised_classifier import SupervisedTextClassifier
from .taxonomy import OTHER_TOPIC
from .text_model import TopicModel, compute_quality

# 路由阈值（2026-10-25 在 6 类固定 holdout + 118 条真外部公开件上重标）：
# 粗类下监督模型比关键词规则更稳，因此改为监督优先；规则只在监督置信不足时兜底。
# 监督阈值从 0.42 降到 0.20：落在 [0.20, 0.42) 的文档若交给规则兜底，在真外部集上
# 那部分只有 0.33 准确率（模型自己低置信的猜测反而更准），内部 holdout 上也是净负。
# 改后内部 holdout 0.6842 → 0.7500、真外部 0.7117 → 0.7658，覆盖率两边都不降；
# 代价是覆盖内准确率下降，因为原先拒判的难样本现在会被回答。
# KMeans 兜底已停用：holdout 上整体准确率 0.474，归属强度 ≥0.55 的仅 8 条
# （准确率 0.625），证据不足以让它自动判类，失败样本一律归入「其他/综合材料」。
SUPERVISED_MIN_CONFIDENCE = 0.20
RULE_MIN_CONFIDENCE = 0.45


@dataclass
class UploadedDocument:
    file_path: Path
    filename: str
    title: str
    content: str
    file_type: str
    intelligence: dict[str, Any]


class ClassificationService:
    def __init__(
        self,
        config_path: str | Path = "configs/gd_city_governance_demo.json",
        department_rules_path: str | Path = "configs/department_rules.json",
    ):
        self.config_path = Path(config_path)
        self.department_rules_path = Path(department_rules_path)
        self.cfg = load_config(self.config_path)
        self.department_detector = DepartmentDetector(self.department_rules_path)
        self.model = self._train_model(self.cfg)
        self.supervised_classifier = SupervisedTextClassifier(
            self.cfg.labeled_samples_path,
            tokenizer_backend=self.cfg.tokenizer_backend,
            registry_dir=self.cfg.supervised_registry_dir,
            model_version=self.cfg.supervised_model_version,
            canary_version=self.cfg.supervised_canary_version,
            canary_fraction=self.cfg.supervised_canary_fraction,
        )
        self.topic_code_by_name = self._build_topic_codes_by_name()
        self.topic_code_by_label = self._build_topic_codes_by_label()

    def health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "model_backend": self.model.backend_used_,
            "tokenizer": self.model.tokenizer_used_,
            "topic_count": len(self.topic_code_by_label),
            "diagnostics": self.model.diagnostics_ or {},
            "supervised_classifier": self.supervised_classifier.summary(),
        }

    def model_summary(self) -> dict[str, Any]:
        topics = []
        for label, code in self.topic_code_by_label.items():
            topics.append({
                "label": int(label),
                "classification_code": code,
                "topic_name": self.model.topic_name(label),
                "top_terms": (self.model.top_terms_ or {}).get(label, [])[:12],
            })
        return {
            "topics": topics,
            "diagnostics": self.model.diagnostics_ or {},
            "backend": self.model.backend_used_,
            "tokenizer": self.model.tokenizer_used_,
            "supervised_classifier": self.supervised_classifier.summary(),
            "category_code_map": self.topic_code_by_name,
        }

    def classify_paths(self, file_paths: list[Path]) -> list[dict[str, Any]]:
        documents = [self._read_uploaded_document(path) for path in file_paths]
        if not documents:
            return []
        return self._classify_documents(documents)

    def classify_texts(self, texts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """接收 ``[{filename, title, content, file_type, ocr?}]``，复用分类核心逻辑（不读文件）。

        用于把 OCR 识别文本（含人工修正后）接入部门识别 / 主题分类 / 风险 / 复核流程。
        可选 ``ocr`` 字段携带页面级 OCR 质量汇总（``low_confidence_count / low_confidence_ratio /
        mean_confidence``），用于低置信自动进人工复核（P3 第 4 条）；缺省时按无 OCR 信息处理。
        """
        documents = [
            UploadedDocument(
                file_path=Path(str(t.get("filename", ""))),
                filename=str(t.get("filename", "")),
                title=str(t.get("title", "") or t.get("filename", "")),
                content=str(t.get("content", "")),
                file_type=str(t.get("file_type", "txt")),
                intelligence=self._ocr_intelligence(str(t.get("content", "")), t.get("ocr") or {}),
            )
            for t in texts
        ]
        if not documents:
            return []
        return self._classify_documents(documents)

    def _classify_documents(self, documents: list[UploadedDocument]) -> list[dict[str, Any]]:
        quality = compute_quality(pd.Series([doc.content for doc in documents]))
        labels, membership = self.model.predict(quality["cleaned_text"])
        supervised_predictions = self.supervised_classifier.predict(quality["cleaned_text"])
        rows = []
        sorted_membership = np.sort(membership, axis=1)[:, ::-1] if len(membership) else np.zeros((0, 1))

        for idx, doc in enumerate(documents):
            label = int(labels[idx])
            kmeans_topic = self.model.topic_name(label)
            rule_prediction = self._predict_by_profile(doc.content)
            supervised = supervised_predictions[idx]
            final_topic, model_source, confidence, top2_label = self._choose_topic(
                kmeans_topic=kmeans_topic,
                rule_prediction=rule_prediction,
                supervised=supervised,
            )
            department = self.department_detector.detect(doc.filename, doc.content, doc.title)
            membership_strength = float(sorted_membership[idx, 0]) if len(sorted_membership) else 0.0
            membership_margin = (
                float(sorted_membership[idx, 0] - sorted_membership[idx, 1])
                if sorted_membership.shape[1] > 1
                else membership_strength
            )
            evidence = build_classification_evidence(
                doc.content,
                final_topic,
                self.cfg.topic_profiles,
                [department.department, rule_prediction[0], top2_label],
            )
            rows.append({
                "source_path": str(doc.file_path),
                "filename": doc.filename,
                "title": doc.title,
                "content": doc.content,
                "content_preview": quality.iloc[idx]["cleaned_text"][:220],
                "file_type": doc.file_type,
                "topic_label": label,
                "classification_code": self.topic_code_by_name.get(final_topic, self.topic_code_by_label[label]),
                "topic_name": final_topic,
                "kmeans_topic_name": kmeans_topic,
                "model_source": model_source,
                "predicted_label": final_topic,
                "confidence": round(float(confidence), 4),
                "top2_label": top2_label,
                "department": department.department,
                "department_confidence": department.confidence,
                "department_raw_matches": department.raw_matches,
                "membership_strength": round(membership_strength, 4),
                "membership_margin": round(membership_margin, 4),
                "quality_score": float(quality.iloc[idx]["quality_score"]),
                **doc.intelligence,
                **evidence,
            })

        scored = score_review_priority(pd.DataFrame(rows), self.cfg.weights)
        scored["needs_review_reason"] = scored.apply(self._needs_review_reason, axis=1)
        scored.loc[scored["needs_review_reason"].str.strip().ne(""), "suggest_manual_review"] = 1
        scored["review_reason"] = scored.apply(
            lambda row: join_reasons(str(row.get("review_reason", "")), str(row.get("needs_review_reason", ""))),
            axis=1,
        )
        completeness = self.check_completeness(scored.replace({np.nan: ""}).to_dict(orient="records"))
        risk_rows = scored.apply(lambda row: enrich_risk(row.to_dict(), completeness), axis=1)
        risk_df = pd.DataFrame(risk_rows.tolist())
        scored = pd.concat([scored.reset_index(drop=True), risk_df.reset_index(drop=True)], axis=1)
        output_cols = [
            "source_path", "filename", "title", "file_type", "classification_code", "topic_name",
            "kmeans_topic_name", "model_source", "predicted_label", "confidence", "top2_label",
            "department", "department_confidence", "department_raw_matches", "membership_strength",
            "membership_margin", "quality_score", "priority_score", "priority_level",
            "suggest_manual_review", "review_reason", "needs_review_reason", "ocr_text",
            "ocr_confidence", "low_confidence_count", "low_confidence_ratio", "layout_type",
            "page_count", "has_table", "has_stamp",
            "extracted_amount", "extracted_date", "evidence_text", "hit_keywords",
            "risk_score", "risk_level", "risk_factors", "action_suggestion", "content_preview",
        ]
        return scored.reindex(columns=output_cols, fill_value="").replace({np.nan: ""}).to_dict(orient="records")

    def check_completeness(self, results: list[dict[str, Any]], profile_name: str = "工程建设审批材料包") -> dict[str, Any]:
        profile = self.cfg.approval_requirement_profiles.get(profile_name)
        return check_completeness(results, profile)

    def lifecycle_summary(self, results: list[dict[str, Any]], completeness: dict[str, Any] | None = None) -> dict[str, Any]:
        return build_lifecycle_summary(results, completeness)

    def _train_model(self, cfg: PipelineConfig) -> TopicModel:
        history = self._load_history_training_data(cfg)
        quality = compute_quality(history["content"])
        model = TopicModel(
            topic_count=cfg.topic_count,
            max_features=cfg.max_features,
            topic_profiles=cfg.topic_profiles,
            random_state=cfg.random_state,
            model_backend=cfg.model_backend,
            tokenizer_backend=cfg.tokenizer_backend,
            svd_components=cfg.svd_components,
        )
        model.fit_predict(quality["cleaned_text"])
        return model

    def _load_history_training_data(self, cfg: PipelineConfig) -> pd.DataFrame:
        from .data_ingest import load_sources

        df = load_sources(cfg.history_sources, cfg.max_rows_per_source)
        if cfg.demo_split_if_same_source:
            df = df.head(cfg.demo_history_rows).copy()
        if df.empty:
            raise ValueError("历史训练数据为空，无法训练分类模型")
        return df.reset_index(drop=True)

    def _build_topic_codes_by_label(self) -> dict[int, str]:
        labels = sorted((self.model.top_terms_ or {}).keys())
        return {
            int(label): self.topic_code_by_name.get(self.model.topic_name(label), f"C{idx + 1:02d}")
            for idx, label in enumerate(labels)
        }

    def _build_topic_codes_by_name(self) -> dict[str, str]:
        names = list(self.cfg.topic_profiles.keys())
        for label in sorted((self.model.top_terms_ or {}).keys()):
            name = self.model.topic_name(label)
            if name not in names:
                names.append(name)
        if self.supervised_classifier.labels_:
            for name in self.supervised_classifier.labels_:
                if name not in names:
                    names.append(name)
        if OTHER_TOPIC not in names:
            names.append(OTHER_TOPIC)
        return {name: f"C{idx + 1:02d}" for idx, name in enumerate(names)}

    def _read_uploaded_document(self, path: Path) -> UploadedDocument:
        df = read_file(path)
        if df.empty:
            content = ""
            title = path.stem
        else:
            content = "\n".join(df["content"].fillna("").astype(str).tolist())
            title = str(df.iloc[0].get("title", path.stem))
        intelligence = analyze_document(path, content, df if path.suffix.lower() in {".xlsx", ".xls", ".csv"} else None)
        return UploadedDocument(
            file_path=path,
            filename=path.name,
            title=title or path.stem,
            content=content,
            file_type=path.suffix.lower().lstrip("."),
            intelligence=intelligence,
        )

    def _predict_by_profile(self, text: str) -> tuple[str, float]:
        text = str(text or "")
        scores: dict[str, float] = {}
        for topic_name, terms in self.cfg.topic_profiles.items():
            score = 0.0
            for term in terms:
                term = str(term)
                if term and term in text:
                    score += 1.0 + min(text.count(term), 3) * 0.25
            scores[topic_name] = score
        if not scores:
            return "", 0.0
        best_name, best_score = max(scores.items(), key=lambda pair: pair[1])
        total = sum(scores.values()) or 1.0
        confidence = min(0.95, best_score / max(total, 1.0) + min(best_score / 12.0, 0.35))
        return (best_name, round(float(confidence), 4)) if best_score >= 2.0 else ("", 0.0)

    @staticmethod
    def _choose_topic(
        kmeans_topic: str,
        rule_prediction: tuple[str, float],
        supervised: Any,
    ) -> tuple[str, str, float, str]:
        rule_topic, rule_confidence = rule_prediction
        if supervised is not None and supervised.confidence >= SUPERVISED_MIN_CONFIDENCE:
            return supervised.label, supervised.model_source, supervised.confidence, supervised.top2_label
        if rule_topic and rule_confidence >= RULE_MIN_CONFIDENCE:
            return rule_topic, "profile_rule", rule_confidence, supervised.top2_label if supervised else kmeans_topic
        top2 = (
            (supervised.top2_label if supervised else "")
            or rule_topic
            or kmeans_topic
        )
        return OTHER_TOPIC, "abstain", 0.0, top2

    @staticmethod
    def _needs_review_reason(row: pd.Series) -> str:
        reasons = []
        if str(row.get("department", "")) == "未识别部门":
            reasons.append("部门未识别")
        if float(row.get("confidence", 0) or 0) < 0.5:
            reasons.append("模型置信度低")
        if row.get("top2_label") and row.get("top2_label") != row.get("topic_name") and float(row.get("confidence", 0) or 0) < 0.62:
            reasons.append("类别存在冲突")
        if float(row.get("quality_score", 0) or 0) < 0.35:
            reasons.append("文本质量低")
        # 阈值与触发条件经 36 页真实政务材料标定（2026-10-17）：0.9 拦 98.8% 错误字符；
        # 页面级触发由「占比≥30%」改为「存在低置信正文块即触发」（宁严勿松，页码已排除）。
        if int(row.get("low_confidence_count", 0) or 0) >= 1:
            reasons.append("存在 OCR 低置信块")
        content = str(row.get("content", "") or "")
        if any(kw in content for kw in ["资金", "预算", "造价", "合同金额", "万元", "亿元"]) \
                and not str(row.get("extracted_amount", "")).strip():
            reasons.append("关键金额字段不确定")
        if any(kw in content for kw in ["日期", "工期", "开工", "竣工", "截止"]) \
                and not str(row.get("extracted_date", "")).strip():
            reasons.append("关键日期字段不确定")
        return "；".join(reasons)

    @staticmethod
    def _ocr_intelligence(content: str, ocr_quality: dict[str, Any] | None = None) -> dict[str, Any]:
        """为 OCR 文本构造 intelligence 占位（不读文件），保证输出字段完整。

        ``ocr_quality`` 为页面级 OCR 质量汇总（见 ``vision.ocr.compute_ocr_quality``），
        用于把「识别不准」信号（低置信块占比、平均置信度）带入分类与复核判定。
        """
        from .document_intelligence import extract_amounts, extract_dates
        ocr_quality = ocr_quality or {}
        mean_conf = ocr_quality.get("mean_confidence")
        return {
            "ocr_text": content,
            "ocr_confidence": round(float(mean_conf), 4) if mean_conf not in (None, "") else "",
            "low_confidence_count": int(ocr_quality.get("low_confidence_count", 0) or 0),
            "low_confidence_ratio": float(ocr_quality.get("low_confidence_ratio", 0.0) or 0.0),
            "layout_type": "扫描件/图片OCR" if content else "",
            "page_count": int(ocr_quality.get("page_count", 1) or 1),
            "has_table": int(ocr_quality.get("has_table", 0) or 0),
            "has_stamp": int(ocr_quality.get("has_stamp", 0) or 0),
            "extracted_amount": "；".join(extract_amounts(content)[:5]),
            "extracted_date": "；".join(extract_dates(content)[:5]),
        }


def join_reasons(*values: str) -> str:
    seen = set()
    reasons = []
    for value in values:
        for part in str(value or "").replace(",", "；").split("；"):
            part = part.strip()
            if part and part not in seen:
                seen.add(part)
                reasons.append(part)
    return "；".join(reasons)
