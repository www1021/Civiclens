"""把公开件语料按输入视图展开成训练行（正文不入 git，需先用抓取脚本重建）。

评测与训练都要用到 `data/public_docs/` 下的公开政策文件，但正文按许可只留本机
（`.gitignore` 排除了 `data/public_docs/text/`）。这里提供唯一的加载入口，
保证三件事在任何脚本里口径一致：

1. 只用协议文件里登记过的 id，并逐条校验正文哈希，防止悄悄改写；
2. 只取指定侧（默认 `train_docs`），batch1 的测试侧与 batch2 永远不会混进训练；
3. 输入视图（整份 / 首片段 / 均匀窗口）决定模型见到的文本长度，
   换视图必须显式声明，不允许靠默认值漂移。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

VIEWS = ("full", "snippet", "windowed")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOL = PROJECT_ROOT / "data/public_docs/external_protocol.json"
DEFAULT_TEXT_DIR = PROJECT_ROOT / "data/public_docs/text"
SNIPPET_CHARS = 200
WINDOWS_PER_DOC = 3


def windows(text: str, count: int, chars: int = SNIPPET_CHARS) -> list[str]:
    """从整份正文均匀切出 count 段窗口：比只取开头更接近全文语义，又保持训练长度。"""
    if len(text) <= chars:
        return [text]
    step = max(1, (len(text) - chars) // max(1, count - 1))
    return [text[min(i * step, len(text) - chars):][:chars] for i in range(count)]


def load_public_rows(
    protocol_path: Path | None = None,
    text_dir: Path | None = None,
    *,
    view: str = "windowed",
    sides: tuple[str, ...] = ("train_docs",),
    include_other: bool = False,
    windows_per_doc: int = WINDOWS_PER_DOC,
) -> list[dict]:
    """返回 `文件名 / 正文片段 / 正确类别 / 文种 / 来源批次` 结构的训练行。

    缺正文文件时直接报错而不是跳过——少了一半语料的训练集与注册表里的指标对不上，
    比失败更难发现。
    """
    import json

    if view not in VIEWS:
        raise ValueError(f"未知输入视图 {view!r}，可选 {VIEWS}")
    protocol_path = protocol_path or DEFAULT_PROTOCOL
    text_dir = text_dir or DEFAULT_TEXT_DIR
    protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
    rows: list[dict] = []
    for side in sides:
        for doc_id, meta in protocol.get(side, {}).items():
            if not include_other and meta["label"].startswith("其他"):
                continue
            path = text_dir / f"{doc_id}.txt"
            if not path.exists():
                raise FileNotFoundError(
                    f"缺少公开件正文 {path}；先运行 scripts/fetch_public_materials.py 重建（原文不入库）")
            text = path.read_text(encoding="utf-8").strip()
            if hashlib.sha256(text.encode("utf-8")).hexdigest() != meta["text_sha256"]:
                raise ValueError(f"公开件正文哈希不一致：{doc_id}（协议 {protocol['version']} 已失效）")
            chunks = ([text] if view == "full" else
                      [text[:SNIPPET_CHARS]] if view == "snippet" else
                      windows(text, windows_per_doc))
            for index, chunk in enumerate(chunks):
                rows.append({
                    "文件名": f"public:{protocol['version']}:{side}:{doc_id}:{index}",
                    "正文片段": chunk,
                    "正确类别": meta["label"],
                    "文种": meta.get("doc_type", ""),
                    "来源批次": side,
                })
    return rows
