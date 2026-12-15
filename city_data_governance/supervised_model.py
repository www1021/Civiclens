"""监督分类器的共享训练配置（生产训练与模型注册表共用同一份参数）。

把参数集中在这里，避免「注册表里记录的参数」和「线上实际训练参数」各写一份、
时间一长悄悄漂移，导致版本清单失去复现意义。
"""

from __future__ import annotations

from typing import Any

from .text_model import tokenize


SUPERVISED_TRAINING_PARAMS: dict[str, Any] = {
    "vectorizer": {
        "max_features": 1500,
        "token_pattern": r"(?u)\b\w+\b",
        "lowercase": False,
        "min_df": 1,
        "ngram_range": (1, 2),
    },
    "classifier": {
        "max_iter": 1200,
        "class_weight": "balanced",
        "random_state": 42,
    },
}


def tokenize_docs(texts, tokenizer_backend: str = "auto") -> list[str]:
    return [" ".join(tokenize(text, tokenizer_backend)) for text in texts.fillna("").astype(str)]


def build_pipeline():
    """返回未训练的 ``(TfidfVectorizer, LogisticRegression)``。"""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression

    params = SUPERVISED_TRAINING_PARAMS
    vectorizer = TfidfVectorizer(**params["vectorizer"])
    model = LogisticRegression(**params["classifier"])
    return vectorizer, model
