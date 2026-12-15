from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .approval_checker import DEFAULT_APPROVAL_REQUIREMENT_PROFILES
from .taxonomy import COARSE_TOPIC_PROFILES, FINE_TOPIC_PROFILES, OTHER_TOPIC  # noqa: F401

# 对外分类体系（2026-10-24）：9 个细类收敛为 6 个主题类 + 其他/综合材料。
# 细类画像保留在 taxonomy.FINE_TOPIC_PROFILES，供历史数据与复核记录追溯。
DEFAULT_TOPIC_PROFILES = COARSE_TOPIC_PROFILES


@dataclass
class PipelineConfig:
    project_name: str
    # 目标场景与数据说明（2026-10-19 起替代原先的赛事赛道字段：
    # 项目已转向「真实可用」定位，赛道号对使用者没有意义）。
    # 字段名保留是为了不破坏已有配置文件；新内容是中性的场景描述。
    recommended_track: str
    backup_track: str
    history_sources: list[str]
    incremental_sources: list[str]
    resource_rules_path: str | None = None
    # 训练用的金标准（2026-10-24 收敛为 6 个主题类 + 其他/综合材料，378 条）。
    # 原始「系统初标」表 data/gd_demo_public/标注样本表.xlsx 仍保留，供标签复核页继续追加候选。
    labeled_samples_path: str | None = "data/gd_demo_public/gold_labeled_samples.xlsx"
    # 模型版本注册表（P5）。设为目录后优先加载其中 active 版本，加载失败再用金标准现场训练；
    # ``supervised_model_version`` 可固定版本（优先级高于 active），便于回滚与复现。
    supervised_registry_dir: str | None = None
    supervised_model_version: str | None = None
    supervised_canary_version: str | None = None
    supervised_canary_fraction: float = 0.0
    output_dir: str = "outputs/gd_city_governance_demo"
    model_backend: str = "auto"
    tokenizer_backend: str = "auto"
    topic_count: int = 6
    max_features: int = 900
    svd_components: int = 80
    max_rows_per_source: int | None = None
    demo_split_if_same_source: bool = True
    demo_history_rows: int = 800
    demo_incremental_rows: int | None = 1200
    random_state: int = 42
    topic_profiles: dict[str, list[str]] = field(default_factory=lambda: DEFAULT_TOPIC_PROFILES.copy())
    approval_requirement_profiles: dict[str, dict[str, Any]] = field(
        default_factory=lambda: DEFAULT_APPROVAL_REQUIREMENT_PROFILES.copy()
    )
    weights: dict[str, float] = field(default_factory=lambda: {
        "misclassification_risk": 0.34,
        "urgency": 0.22,
        "review_need": 0.29,
        "funding_sensitivity": 0.15,
    })


def load_config(path: str | Path) -> PipelineConfig:
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as f:
        raw: dict[str, Any] = json.load(f)

    base_dir = config_path.parent.parent.resolve()

    def resolve_maybe(value: str | None) -> str | None:
        if not value:
            return value
        p = Path(value)
        return str(p if p.is_absolute() else (base_dir / p).resolve())

    for key in ("history_sources", "incremental_sources"):
        raw[key] = [resolve_maybe(v) for v in raw.get(key, [])]

    raw["resource_rules_path"] = resolve_maybe(raw.get("resource_rules_path"))
    raw["labeled_samples_path"] = resolve_maybe(raw.get("labeled_samples_path", "data/gd_demo_public/gold_labeled_samples.xlsx"))
    raw["supervised_registry_dir"] = resolve_maybe(raw.get("supervised_registry_dir"))
    raw["output_dir"] = str((base_dir / raw.get("output_dir", "outputs/gd_city_governance_demo")).resolve())

    return PipelineConfig(**raw)
