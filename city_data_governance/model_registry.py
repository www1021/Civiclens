"""模型/数据集版本注册表：清单、离线对照门禁、激活与回滚（P5 版本化）。

设计取舍：
- **数据集必须可复盘**：注册时把干净标签快照（CSV）与指纹一起写入版本目录，
  金标准文件后续被追加修改也不会让旧版本的指标失去依据。
- **参数只有一份**：训练参数来自 ``supervised_model.SUPERVISED_TRAINING_PARAMS``，
  生产训练与注册表记录不会各写一份后悄悄漂移。
- **新版本默认是 candidate**，必须先通过离线对照门禁才能 ``promote``；激活后
  旧版本留存，``rollback`` 可一键切回。
- **不做训练集自评**：清单里的指标全部来自按文档分组的交叉验证。

安全边界：产物是 pickle，只允许加载本仓库 ``artifacts/model_registry`` 下由本工具
生成的版本；不要把它指向外部来源（pickle 反序列化等同于执行代码）。
"""

from __future__ import annotations

import hashlib
import json
import pickle
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .dataset_split import evaluate_classifier_cv
from .supervised_model import (
    SUPERVISED_TRAINING_PARAMS,
    build_pipeline,
    tokenize_docs,
)

SCHEMA_VERSION = 1
ARTIFACT_NAME = "model.pkl"
DEFAULT_REGISTRY_DIR = Path("artifacts/model_registry")
_MIN_EVAL_SAMPLES = 20


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def canonical_frame_hash(df: pd.DataFrame) -> str:
    """对 (文件名, 正文, 类别) 做顺序无关的稳定哈希。

    只看标签相关列，行序变化不影响指纹；正文/标签/文件名的任何改动都会改变指纹。
    """
    cols = [c for c in ("filename", "text", "correct_category") if c in df.columns]
    if not cols:
        raise ValueError("数据集缺少 filename/text/correct_category 列，无法计算指纹")
    rows = df[cols].fillna("").astype(str)
    rows = rows.sort_values(cols, kind="mergesort")
    digest = hashlib.sha256()
    for row in rows.itertuples(index=False):
        digest.update("\x1f".join(row).encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()


def dataset_fingerprint(df: pd.DataFrame, path: str | Path | None = None) -> dict[str, Any]:
    labels = df["correct_category"].astype(str)
    return {
        "path": str(path) if path else "",
        "frame_sha256": canonical_frame_hash(df),
        "sample_count": int(len(df)),
        "label_count": int(labels.nunique()),
        "label_counts": {str(k): int(v) for k, v in labels.value_counts().sort_index().items()},
        "group_count": int(df["filename"].fillna("").astype(str).nunique()) if "filename" in df.columns else 0,
    }


def _index_path(registry_dir: Path) -> Path:
    return registry_dir / "index.json"


def _empty_index() -> dict[str, Any]:
    return {"schema": SCHEMA_VERSION, "active": None, "previous_active": None, "versions": [], "events": []}


def load_index(registry_dir: str | Path = DEFAULT_REGISTRY_DIR) -> dict[str, Any]:
    return _read_json(_index_path(Path(registry_dir)), _empty_index())


def list_versions(registry_dir: str | Path = DEFAULT_REGISTRY_DIR) -> list[dict[str, Any]]:
    """按注册时间倒序返回版本摘要（不读 pickle）。"""
    index = load_index(registry_dir)
    return sorted(index["versions"], key=lambda v: (str(v.get("created_at", "")), str(v.get("version", ""))), reverse=True)


def load_manifest(version: str, registry_dir: str | Path = DEFAULT_REGISTRY_DIR) -> dict[str, Any]:
    path = Path(registry_dir) / "versions" / version / "manifest.json"
    if not path.exists():
        raise FileNotFoundError(f"模型版本不存在：{version}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_model_artifact(version: str, registry_dir: str | Path = DEFAULT_REGISTRY_DIR) -> dict[str, Any]:
    """加载某个版本的推理产物，返回 ``{manifest, vectorizer, model, labels}``。"""
    manifest = load_manifest(version, registry_dir)
    artifact_path = Path(registry_dir) / "versions" / version / ARTIFACT_NAME
    if not artifact_path.exists():
        raise FileNotFoundError(f"版本 {version} 缺少推理产物 {ARTIFACT_NAME}")
    with artifact_path.open("rb") as fh:
        payload = pickle.load(fh)
    if payload.get("version") != version:
        raise ValueError(f"产物版本标记不一致：{payload.get('version')} != {version}")
    return {
        "manifest": manifest,
        "vectorizer": payload["vectorizer"],
        "model": payload["model"],
        "labels": payload.get("labels", []),
    }


def active_manifest(registry_dir: str | Path = DEFAULT_REGISTRY_DIR) -> dict[str, Any] | None:
    index = load_index(registry_dir)
    version = index.get("active")
    if not version:
        return None
    try:
        return load_manifest(version, registry_dir)
    except FileNotFoundError:
        return None


def _unique_version(registry_dir: Path, frame_hash: str) -> str:
    base = f"sup-{datetime.now().strftime('%Y%m%dT%H%M%S')}-{frame_hash[:8]}"
    version = base
    suffix = 2
    while (registry_dir / "versions" / version).exists():
        version = f"{base}-{suffix}"
        suffix += 1
    return version


def _evaluate(samples: pd.DataFrame, tokenizer_backend: str, n_splits: int) -> tuple[dict[str, Any] | None, str]:
    if len(samples) < _MIN_EVAL_SAMPLES:
        return None, f"样本数 {len(samples)} < {_MIN_EVAL_SAMPLES}，不生成评测指标"
    if samples["correct_category"].nunique() < 2:
        return None, "类别数 < 2，不生成评测指标"
    metrics = evaluate_classifier_cv(
        samples,
        tokenizer_backend=tokenizer_backend,
        n_splits=n_splits,
    )
    metrics["method"] = "GroupKFold（按文件名分组，同文档不跨训练/测试）"
    return metrics, ""


def _render_report(manifest: dict[str, Any], eval_note: str) -> str:
    dataset = manifest["dataset"]
    metrics = manifest["evaluation"]
    lines = [
        f"# 模型版本 {manifest['version']}",
        "",
        f"- 状态：{manifest['status']}",
        f"- 注册时间：{manifest['created_at']}",
        f"- 数据集：`{dataset['path'] or '(未记录)'}`",
        f"- 数据集指纹：`{dataset['frame_sha256']}`",
        f"- 样本 {dataset['sample_count']} 条 / {dataset['label_count']} 类 / {dataset['group_count']} 个文件分组",
        "",
        "## 类别分布",
        "",
        "| 类别 | 条数 |",
        "| --- | ---: |",
    ]
    lines += [f"| {label} | {count} |" for label, count in dataset["label_counts"].items()]
    lines += [
        "",
        "## 训练参数",
        "",
        "```json",
        json.dumps(manifest["training"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 离线评测",
        "",
    ]
    if metrics is None:
        lines.append(f"未生成：{eval_note}")
    else:
        lines += [
            f"方法：{metrics['method']}，{metrics['n_splits']} 折。",
            "",
            f"- 准确率：{metrics['accuracy']['mean']:.4f} ± {metrics['accuracy']['std']:.4f}",
            f"- 宏平均 F1：{metrics['macro_f1']['mean']:.4f} ± {metrics['macro_f1']['std']:.4f}",
            f"- Brier：{metrics['brier_score']:.4f}",
            "",
            "| 类别 | 召回率 |",
            "| --- | ---: |",
        ]
        lines += [
            f"| {label} | {value['mean']:.4f} ± {value['std']:.4f} |"
            for label, value in metrics["per_class_recall"].items()
        ]
    lines += [
        "",
        "## 上线门禁",
        "",
        "该版本注册后为 candidate。`promote` 会与当前 active 版本比较宏平均 F1，",
        "低于 active 时拒绝激活（可用 `--force` 人工覆盖）；激活后旧版本保留，",
        "`rollback` 可切回 previous_active。",
    ]
    return "\n".join(lines) + "\n"


def register_supervised_model(
    df: pd.DataFrame,
    dataset_path: str | Path | None,
    registry_dir: str | Path = DEFAULT_REGISTRY_DIR,
    *,
    tokenizer_backend: str = "auto",
    n_splits: int = 5,
    note: str = "",
) -> dict[str, Any]:
    """训练并登记一个 candidate 版本（不改变 active）。"""
    samples = df[df["correct_category"].fillna("").astype(str).str.strip().ne("")].reset_index(drop=True)
    if samples.empty:
        raise ValueError("数据集中没有带类别的样本")
    if samples["correct_category"].nunique() < 2:
        raise ValueError("至少需要 2 个类别才能训练")

    registry_dir = Path(registry_dir)
    fingerprint = dataset_fingerprint(samples, dataset_path)
    version = _unique_version(registry_dir, fingerprint["frame_sha256"])
    version_dir = registry_dir / "versions" / version
    version_dir.mkdir(parents=True, exist_ok=False)

    snapshot = version_dir / "dataset.csv"
    samples.to_csv(snapshot, index=False, encoding="utf-8-sig")
    fingerprint["snapshot"] = "dataset.csv"
    fingerprint["snapshot_sha256"] = sha256_file(snapshot)

    docs = tokenize_docs(samples["text"], tokenizer_backend)
    vectorizer, model = build_pipeline()
    vectorizer.fit(docs)
    matrix = vectorizer.transform(docs)
    model.fit(matrix, samples["correct_category"].astype(str))

    with (version_dir / ARTIFACT_NAME).open("wb") as fh:
        pickle.dump({
            "version": version,
            "vectorizer": vectorizer,
            "model": model,
            "labels": sorted(samples["correct_category"].astype(str).unique().tolist()),
        }, fh, protocol=5)

    metrics, eval_note = _evaluate(samples, tokenizer_backend, n_splits)
    manifest: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "version": version,
        "kind": "supervised_logistic_regression",
        "status": "candidate",
        "created_at": _now(),
        "note": note,
        "dataset": fingerprint,
        "training": {
            "tokenizer_backend": tokenizer_backend,
            "params": SUPERVISED_TRAINING_PARAMS,
            "artifact": ARTIFACT_NAME,
            "trained_on": "full_dataset",
        },
        "evaluation": metrics,
        "evaluation_note": eval_note,
    }
    _write_json(version_dir / "manifest.json", manifest)
    (version_dir / "report.md").write_text(_render_report(manifest, eval_note), encoding="utf-8")

    index = load_index(registry_dir)
    index["versions"].append({
        "version": version,
        "status": "candidate",
        "created_at": manifest["created_at"],
        "macro_f1": None if metrics is None else metrics["macro_f1"]["mean"],
        "sample_count": fingerprint["sample_count"],
        "frame_sha256": fingerprint["frame_sha256"],
    })
    index["events"].append({"at": manifest["created_at"], "action": "register", "version": version})
    _write_json(_index_path(registry_dir), index)
    return manifest


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def promotion_verdict(
    candidate: dict[str, Any],
    active: dict[str, Any] | None,
    min_delta: float = 0.0,
    force: bool = False,
) -> dict[str, Any]:
    """离线对照门禁：候选宏平均 F1 不得低于 active（默认零容忍）。"""
    if force:
        return {"ok": True, "reasons": ["force：跳过离线对照门禁"]}
    candidate_f1 = ((candidate.get("evaluation") or {}).get("macro_f1") or {}).get("mean")
    if candidate_f1 is None:
        return {"ok": False, "reasons": ["候选版本没有可用的离线评测指标，无法对照"]}
    if active is None:
        return {"ok": True, "reasons": ["当前没有 active 版本"]}
    active_f1 = ((active.get("evaluation") or {}).get("macro_f1") or {}).get("mean")
    if active_f1 is None:
        return {"ok": True, "reasons": ["active 版本缺少评测指标，无法比较"]}
    delta = round(float(candidate_f1) - float(active_f1), 4)
    if delta < -abs(min_delta):
        return {
            "ok": False,
            "reasons": [f"候选宏 F1 {candidate_f1:.4f} 低于 active {active_f1:.4f}（Δ {delta:+.4f}）"],
            "delta": delta,
        }
    return {"ok": True, "reasons": [f"候选宏 F1 {candidate_f1:.4f} ≥ active {active_f1:.4f}（Δ {delta:+.4f}）"], "delta": delta}


def promote(
    version: str,
    registry_dir: str | Path = DEFAULT_REGISTRY_DIR,
    *,
    min_delta: float = 0.0,
    force: bool = False,
) -> dict[str, Any]:
    """把 candidate 激活为 active；旧 active 变为 previous_active 供回滚。"""
    registry_dir = Path(registry_dir)
    index = load_index(registry_dir)
    candidate = load_manifest(version, registry_dir)
    current = active_manifest(registry_dir)
    verdict = promotion_verdict(candidate, current, min_delta=min_delta, force=force)
    if not verdict["ok"]:
        raise ValueError("离线对照未通过：" + "；".join(verdict["reasons"]))

    now = _now()
    previous_version = index.get("active")
    index["previous_active"] = previous_version
    index["active"] = version
    for item in index["versions"]:
        if item["version"] == version:
            item["status"] = "active"
        elif item["version"] == previous_version:
            item["status"] = "archived"
    candidate["status"] = "active"
    candidate["activated_at"] = now
    _write_json(registry_dir / "versions" / version / "manifest.json", candidate)
    if previous_version:
        previous = load_manifest(previous_version, registry_dir)
        previous["status"] = "archived"
        _write_json(registry_dir / "versions" / previous_version / "manifest.json", previous)
    index["events"].append({
        "at": now, "action": "promote", "version": version,
        "previous": previous_version, "verdict": verdict,
    })
    _write_json(_index_path(registry_dir), index)
    return {"active": version, "previous_active": previous_version, "verdict": verdict}


def rollback(registry_dir: str | Path = DEFAULT_REGISTRY_DIR, *, to: str | None = None) -> dict[str, Any]:
    """回滚到 previous_active（或显式指定版本）。"""
    registry_dir = Path(registry_dir)
    index = load_index(registry_dir)
    current = index.get("active")
    target = to or index.get("previous_active")
    if not target:
        raise ValueError("没有可回滚的版本（index 中 previous_active 为空）")
    if target == current:
        raise ValueError(f"版本 {target} 已是 active")
    load_manifest(target, registry_dir)

    now = _now()
    index["previous_active"] = current
    index["active"] = target
    for item in index["versions"]:
        if item["version"] == target:
            item["status"] = "active"
        elif item["version"] == current:
            item["status"] = "rolled_back"
    for version, status in ((target, "active"), (current, "rolled_back")):
        if not version:
            continue
        manifest = load_manifest(version, registry_dir)
        manifest["status"] = status
        manifest["status_changed_at"] = now
        _write_json(registry_dir / "versions" / version / "manifest.json", manifest)
    index["events"].append({"at": now, "action": "rollback", "version": target, "from": current})
    _write_json(_index_path(registry_dir), index)
    return {"active": target, "rolled_back_from": current}
