from __future__ import annotations

import importlib.util
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


NOISE_WORDS = {
    "http", "https", "www", "com", "cn", "pdf", "docx", "xlsx", "jpg", "png",
    "附件", "如下", "以上", "有关", "相关", "进行", "说明", "其中",
}


def has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def clean_text(text: str) -> str:
    text = "" if pd.isna(text) else str(text)
    text = re.sub(r"https?://\S+|www\.\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9，。；：、,.!?！？（）()《》【】\- ]", " ", text)
    for word in NOISE_WORDS:
        text = text.replace(word, " ")
    return re.sub(r"\s+", " ", text).strip()


def tokenize(text: str, backend: str = "auto") -> list[str]:
    if backend in {"auto", "jieba"} and has_module("jieba"):
        return jieba_tokenize(text)
    return char_ngram_tokenize(text)


def jieba_tokenize(text: str) -> list[str]:
    import jieba

    text = clean_text(text)
    tokens: list[str] = []
    for tok in jieba.cut(text):
        tok = tok.strip().lower()
        if is_valid_token(tok):
            tokens.append(tok)
    return tokens


def char_ngram_tokenize(text: str) -> list[str]:
    text = clean_text(text)
    tokens: list[str] = []
    for chunk in re.findall(r"[\u4e00-\u9fa5]+|[A-Za-z0-9]+", text):
        if re.fullmatch(r"[A-Za-z0-9]+", chunk):
            if len(chunk) >= 3 and not chunk.isdigit():
                tokens.append(chunk.lower())
            continue
        for n in (2, 3, 4):
            if len(chunk) >= n:
                tokens.extend(chunk[i:i + n] for i in range(len(chunk) - n + 1))
    return [t for t in tokens if is_valid_token(t)]


def is_valid_token(token: str) -> bool:
    token = str(token).strip().lower()
    if len(token) < 2 or token in NOISE_WORDS or token.isdigit():
        return False
    if re.fullmatch(r"[-+]?\d+(\.\d+)?", token):
        return False
    return bool(re.search(r"[\u4e00-\u9fa5A-Za-z]", token))


def compute_quality(texts: pd.Series) -> pd.DataFrame:
    rows = []
    for raw in texts.fillna("").astype(str):
        cleaned = clean_text(raw)
        length = len(cleaned)
        chinese = len(re.findall(r"[\u4e00-\u9fa5]", cleaned))
        readable = len(re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]", cleaned))
        length_score = min(length / 260.0, 1.0)
        chinese_score = min(chinese / max(readable, 1), 1.0)
        readable_score = min(readable / max(length, 1), 1.0)
        quality = 0.45 * length_score + 0.35 * readable_score + 0.20 * chinese_score
        rows.append({
            "cleaned_text": cleaned,
            "quality_score": round(float(quality), 4),
            "text_length": length,
            "chinese_ratio": round(float(chinese_score), 4),
        })
    return pd.DataFrame(rows)


@dataclass
class TopicModel:
    topic_count: int
    max_features: int
    topic_profiles: dict[str, list[str]]
    random_state: int = 42
    model_backend: str = "auto"
    tokenizer_backend: str = "auto"
    svd_components: int = 80
    vocabulary_: list[str] | None = None
    idf_: np.ndarray | None = None
    centroids_: np.ndarray | None = None
    topic_names_: dict[int, str] | None = None
    top_terms_: dict[int, list[str]] | None = None
    backend_used_: str = "lightweight"
    tokenizer_used_: str = "char_ngram"
    diagnostics_: dict[str, Any] | None = None
    vectorizer_: Any = None
    svd_: Any = None
    cluster_model_: Any = None

    def fit_predict(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        if self._should_use_sklearn():
            return self._fit_predict_sklearn(texts)
        return self._fit_predict_lightweight(texts)

    def predict(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        if self.backend_used_ in {"sklearn", "embedding_tfidf_svd", "hybrid_tfidf_svd"}:
            return self._predict_sklearn(texts)
        return self._predict_lightweight(texts)

    def topic_name(self, label: int) -> str:
        names = self.topic_names_ or {}
        return names.get(int(label), f"主题{int(label) + 1}")

    def diagnostics_frame(self) -> pd.DataFrame:
        rows = []
        top_terms = self.top_terms_ or {}
        names = self.topic_names_ or {}
        for label in sorted(top_terms):
            rows.append({
                "topic_id": f"T{int(label) + 1}",
                "topic_name": names.get(int(label), f"主题{int(label) + 1}"),
                "top_terms": "、".join(top_terms[label][:15]),
                "backend": self.backend_used_,
                "tokenizer": self.tokenizer_used_,
                **(self.diagnostics_ or {}),
            })
        return pd.DataFrame(rows)

    def save(self, path: str | Path) -> None:
        payload = {
            "topic_count": self.topic_count,
            "max_features": self.max_features,
            "svd_components": self.svd_components,
            "model_backend": self.model_backend,
            "tokenizer_backend": self.tokenizer_backend,
            "backend_used": self.backend_used_,
            "tokenizer_used": self.tokenizer_used_,
            "topic_profiles": self.topic_profiles,
            "random_state": self.random_state,
            "vocabulary": self.vocabulary_,
            "idf": self.idf_.tolist() if self.idf_ is not None else None,
            "centroids": self.centroids_.tolist() if self.centroids_ is not None else None,
            "topic_names": self.topic_names_,
            "top_terms": self.top_terms_,
            "diagnostics": self.diagnostics_,
        }
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _should_use_sklearn(self) -> bool:
        if self.model_backend == "lightweight":
            return False
        if self.model_backend not in {"auto", "sklearn", "embedding", "hybrid"}:
            raise ValueError(f"未知模型后端：{self.model_backend}")
        return has_module("sklearn")

    def _tokenize_many(self, texts: pd.Series) -> list[list[str]]:
        tokenizer = "jieba" if self.tokenizer_backend in {"auto", "jieba"} and has_module("jieba") else "char_ngram"
        self.tokenizer_used_ = tokenizer
        return [tokenize(t, tokenizer) for t in texts.fillna("").astype(str)]

    def _fit_predict_sklearn(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        from sklearn.cluster import KMeans
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics import calinski_harabasz_score, davies_bouldin_score, silhouette_score
        from sklearn.preprocessing import normalize

        tokenized = self._tokenize_many(texts)
        docs = [" ".join(tokens) for tokens in tokenized]
        self.vectorizer_ = TfidfVectorizer(
            max_features=self.max_features,
            token_pattern=r"(?u)\b\w+\b",
            lowercase=False,
            min_df=1,
        )
        tfidf = self.vectorizer_.fit_transform(docs)
        self.vocabulary_ = list(self.vectorizer_.get_feature_names_out())

        max_components = max(1, min(tfidf.shape[0] - 1, tfidf.shape[1] - 1, self.svd_components))
        if max_components >= 2:
            self.svd_ = TruncatedSVD(n_components=max_components, random_state=self.random_state)
            matrix = self.svd_.fit_transform(tfidf)
            matrix = normalize(matrix)
        else:
            matrix = normalize(tfidf).toarray()

        k = max(1, min(self.topic_count, len(matrix)))
        self.cluster_model_ = KMeans(n_clusters=k, random_state=self.random_state, n_init=20)
        labels = self.cluster_model_.fit_predict(matrix)
        self.centroids_ = self.cluster_model_.cluster_centers_
        self.topic_names_, self.top_terms_ = self._name_topics_from_feature_matrix(tfidf, labels)
        if self.model_backend == "embedding":
            self.backend_used_ = "embedding_tfidf_svd"
        elif self.model_backend == "hybrid":
            self.backend_used_ = "hybrid_tfidf_svd"
        else:
            self.backend_used_ = "sklearn"

        metrics: dict[str, Any] = {
            "sample_count": int(len(matrix)),
            "feature_count": int(tfidf.shape[1]),
            "cluster_count": int(k),
            "svd_components_used": int(max_components if self.svd_ is not None else 0),
        }
        if k > 1 and len(matrix) > k:
            sample_size = min(len(matrix), 700)
            metrics["silhouette"] = round(float(silhouette_score(matrix, labels, sample_size=sample_size, random_state=self.random_state)), 4)
            metrics["calinski_harabasz"] = round(float(calinski_harabasz_score(matrix, labels)), 4)
            metrics["davies_bouldin"] = round(float(davies_bouldin_score(matrix, labels)), 4)
        self.diagnostics_ = metrics
        return labels, self._membership(matrix)

    def _predict_sklearn(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        from sklearn.preprocessing import normalize

        if self.vectorizer_ is None or self.cluster_model_ is None:
            raise RuntimeError("sklearn TopicModel 尚未训练")
        tokenized = self._tokenize_many(texts)
        docs = [" ".join(tokens) for tokens in tokenized]
        tfidf = self.vectorizer_.transform(docs)
        if self.svd_ is not None:
            matrix = normalize(self.svd_.transform(tfidf))
        else:
            matrix = normalize(tfidf).toarray()
        labels = self.cluster_model_.predict(matrix)
        return labels, self._membership(matrix)

    def _fit_predict_lightweight(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        tokenized = self._tokenize_many(texts)
        matrix = self._fit_vectorize(tokenized)
        labels, centroids = kmeans(matrix, min(self.topic_count, max(1, len(matrix))), self.random_state)
        self.centroids_ = centroids
        self.topic_names_, self.top_terms_ = self._name_topics_from_feature_matrix(matrix, labels)
        self.backend_used_ = "lightweight"
        self.diagnostics_ = {
            "sample_count": int(len(matrix)),
            "feature_count": int(matrix.shape[1] if matrix.ndim == 2 else 0),
            "cluster_count": int(len(set(labels.tolist())) if len(labels) else 0),
            "svd_components_used": 0,
        }
        return labels, self._membership(matrix)

    def _predict_lightweight(self, texts: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        if self.centroids_ is None:
            raise RuntimeError("TopicModel 尚未训练")
        tokenized = self._tokenize_many(texts)
        matrix = self._transform(tokenized)
        distances = pairwise_distances(matrix, self.centroids_)
        labels = distances.argmin(axis=1)
        return labels, self._membership(matrix)

    def _fit_vectorize(self, tokenized: list[list[str]]) -> np.ndarray:
        freq: dict[str, int] = {}
        doc_freq: dict[str, int] = {}
        profile_terms = {term for terms in self.topic_profiles.values() for term in terms}
        for tokens in tokenized:
            seen = set(tokens)
            for tok in tokens:
                freq[tok] = freq.get(tok, 0) + 1
            for tok in seen:
                doc_freq[tok] = doc_freq.get(tok, 0) + 1
        ordered = sorted(freq, key=lambda t: (t not in profile_terms, -freq[t], t))[:self.max_features]
        self.vocabulary_ = ordered
        n_docs = max(len(tokenized), 1)
        self.idf_ = np.array([math.log((1 + n_docs) / (1 + doc_freq.get(t, 0))) + 1 for t in ordered])
        return self._tokens_to_matrix(tokenized)

    def _transform(self, tokenized: list[list[str]]) -> np.ndarray:
        if self.vocabulary_ is None or self.idf_ is None:
            raise RuntimeError("TopicModel 尚未训练")
        return self._tokens_to_matrix(tokenized)

    def _tokens_to_matrix(self, tokenized: list[list[str]]) -> np.ndarray:
        vocab = self.vocabulary_ or []
        index = {term: i for i, term in enumerate(vocab)}
        mat = np.zeros((len(tokenized), len(vocab)), dtype=float)
        for row, tokens in enumerate(tokenized):
            counts: dict[int, int] = {}
            for tok in tokens:
                if tok in index:
                    counts[index[tok]] = counts.get(index[tok], 0) + 1
            total = sum(counts.values()) or 1
            for col, count in counts.items():
                mat[row, col] = count / total
        mat *= self.idf_
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        return mat / np.where(norms == 0, 1, norms)

    def _membership(self, matrix: np.ndarray) -> np.ndarray:
        distances = pairwise_distances(matrix, self.centroids_)
        return 1.0 / (1.0 + distances)

    def _name_topics_from_feature_matrix(self, feature_matrix: Any, labels: np.ndarray) -> tuple[dict[int, str], dict[int, list[str]]]:
        names: dict[int, str] = {}
        top_terms: dict[int, list[str]] = {}
        vocab = self.vocabulary_ or []
        for label in sorted(set(labels.tolist())):
            sub = feature_matrix[labels == label]
            row_count = sub.shape[0] if hasattr(sub, "shape") else len(sub)
            mean = np.asarray(sub.mean(axis=0)).ravel() if row_count else np.zeros(len(vocab))
            term_ids = mean.argsort()[::-1][:15]
            terms = [vocab[i] for i in term_ids if i < len(vocab) and mean[i] > 0]
            top_terms[int(label)] = terms
            names[int(label)] = self._best_profile_name(terms, int(label))
        return names, top_terms

    def _best_profile_name(self, terms: list[str], label: int) -> str:
        best_name = "城市治理综合材料"
        best_score = -1
        for profile_name, profile_terms in self.topic_profiles.items():
            score = sum(3 if term in terms else 0 for term in profile_terms)
            score += sum(1 for t in terms for p in profile_terms if p in t or t in p)
            if score > best_score:
                best_name = profile_name
                best_score = score
        return best_name if best_score > 0 else f"城市治理主题{label + 1}"


def kmeans(matrix: np.ndarray, k: int, random_state: int, max_iter: int = 80) -> tuple[np.ndarray, np.ndarray]:
    if len(matrix) == 0:
        return np.array([], dtype=int), np.zeros((0, matrix.shape[1] if matrix.ndim == 2 else 0))
    rng = np.random.default_rng(random_state)
    k = max(1, min(k, len(matrix)))
    initial_ids = rng.choice(len(matrix), size=k, replace=False)
    centroids = matrix[initial_ids].copy()
    labels = np.zeros(len(matrix), dtype=int)
    for _ in range(max_iter):
        distances = pairwise_distances(matrix, centroids)
        new_labels = distances.argmin(axis=1)
        if np.array_equal(labels, new_labels):
            break
        labels = new_labels
        for cluster in range(k):
            members = matrix[labels == cluster]
            if len(members):
                centroids[cluster] = members.mean(axis=0)
    norms = np.linalg.norm(centroids, axis=1, keepdims=True)
    centroids = centroids / np.where(norms == 0, 1, norms)
    return labels, centroids


def pairwise_distances(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if a.size == 0 or b.size == 0:
        return np.zeros((len(a), len(b)))
    aa = np.sum(a * a, axis=1, keepdims=True)
    bb = np.sum(b * b, axis=1, keepdims=True).T
    return np.sqrt(np.maximum(aa + bb - 2 * a @ b.T, 0.0))
