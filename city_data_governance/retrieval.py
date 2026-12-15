"""切块与混合检索（P4 第二步 · 语义检索）。

把 OCR 结构化结果（blocks + tables）切成「可检索块」，同时支持两条召回通道：

1. **关键词通道（稀疏）**：jieba 分词 + 中文二元字组，BM25 打分；
   无向量模型时也能工作，是纯离线兜底。
2. **语义通道（稠密）**：本地 embedding 模型（默认 bge-m3）向量余弦。

两路结果用 RRF（Reciprocal Rank Fusion）融合，避免单一通道的偏置。
引用粒度仍落在 **block** 上：每个检索块记录来源 ``block_ids``，上层据此生成
``filename + block_id + bbox`` 的证据引用（与第一步结构化助手保持一致）。

设计要点：

- 块不是「一个 block 一句话」——太碎会丢上下文；按阅读顺序把相邻 block 合并到
  约 ``max_chars`` 字，并保留 1 个 block 的重叠，兼顾召回与上下文。
- 表格按行合并成块（``kind="table_row"``），让「预算/金额/期限」这类表格型问题
  也能被检索到，而不是只靠 OCR 文本块。
- 向量缓存由调用方注入（``cache``），本模块不直接依赖 SQLite；缓存未命中才调用
  向量模型，重复提问/新增任务不会重复编码。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Protocol, Sequence

RRF_K = 60
MAX_CHUNK_CHARS = 320
CHUNK_OVERLAP_BLOCKS = 1
EMBED_BATCH_SIZE = 16
PRODUCT_MODES = ("hybrid", "dense", "sparse")


def default_mode() -> str:
    """产品默认检索模式，可用 ``CITY_RETRIEVAL_MODE`` 覆盖（hybrid/dense/sparse）。

    P1 语义评测显示三路没有绝对赢家：单篇语义题 dense 的引用定位最好，
    跨材料题 hybrid 的完整召回最好，sparse 延迟低两个数量级。因此保留 hybrid
    为默认，同时留一个不用改代码就能切换的逃生口；非法值退回 hybrid，
    避免部署时写错一个字符串就让问答静默变成纯 BM25。
    """
    value = os.environ.get("CITY_RETRIEVAL_MODE", "hybrid").strip().lower()
    return value if value in PRODUCT_MODES else "hybrid"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])\s*")
_PUNCT_RE = re.compile(r"^[\s\W_]+$", re.UNICODE)
# 单字虚词：BM25 里「的/了/不」几乎出现在所有块中，不产生区分度，反而制造假命中
_STOP_CHARS = set("的了和与及在是为对等中以将由从按并或而其之上不下也不有无这那个我你他她它们就都还又很再才更最")
# 疑问/泛指词：对召回无帮助
_STOP_WORDS = {
    "什么", "怎么", "怎样", "如何", "哪些", "哪个", "是否", "多少", "请问",
    "这个", "那个", "我们", "你们", "他们", "可以", "能否", "一下", "以及",
}


# --------------------------------------------------------------------------- #
# 数据结构
# --------------------------------------------------------------------------- #
@dataclass
class Chunk:
    """可检索块。

    ``blocks`` 记录块内每个原始 block（id/文本/bbox），既用于生成引用，
    也用于检索后定位「最相关的那一个 block」，避免合并块引用过于笼统。
    """

    chunk_id: str
    task_id: str
    filename: str
    text: str
    blocks: list[dict] = field(default_factory=list)
    bbox: list[float] | None = None
    page: int | None = None
    kind: str = "text"

    @property
    def block_ids(self) -> list[str]:
        return [str(b.get("block_id") or "") for b in self.blocks]

    def citation(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "filename": self.filename,
            "block_id": self.block_ids[0] if self.block_ids else "",
            "block_ids": self.block_ids,
            "bbox": self.bbox,
            "chunk_bbox": self.bbox,
            "page": self.page,
            "kind": self.kind,
        }


class VectorCache(Protocol):
    """向量缓存接口（由 server 层用 SQLite 实现，测试可用内存实现）。"""

    def get_many(self, model: str, hashes: Sequence[str]) -> dict[str, list[float]]:
        ...

    def put_many(self, model: str, items: Sequence[tuple[str, list[float]]]) -> None:
        ...


# --------------------------------------------------------------------------- #
# 切块
# --------------------------------------------------------------------------- #
def _block_sort_key(block: dict) -> tuple:
    page = block.get("page_number")
    order = block.get("reading_order")
    return (
        page if isinstance(page, int) else 0,
        order if isinstance(order, int) else 0,
    )


def _union_bbox(boxes: list[list[float]]) -> list[float] | None:
    valid = [b for b in boxes if isinstance(b, (list, tuple)) and len(b) == 4]
    if not valid:
        return None
    return [
        min(b[0] for b in valid),
        min(b[1] for b in valid),
        max(b[2] for b in valid),
        max(b[3] for b in valid),
    ]


def _split_long_text(text: str, max_chars: int) -> list[str]:
    """超长 block 按句号切分；仍超长则硬切。"""
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    buf = ""
    for sent in _SENT_SPLIT_RE.split(text):
        if not sent:
            continue
        if buf and len(buf) + len(sent) > max_chars:
            pieces.append(buf)
            buf = sent
        else:
            buf += sent
        while len(buf) > max_chars:
            pieces.append(buf[:max_chars])
            buf = buf[max_chars:]
    if buf.strip():
        pieces.append(buf)
    return [p.strip() for p in pieces if p.strip()]


def build_chunks(documents: list[dict], max_chars: int = MAX_CHUNK_CHARS,
                 overlap_blocks: int = CHUNK_OVERLAP_BLOCKS) -> list[Chunk]:
    """把 ``documents`` 切成检索块。

    ``documents`` 元素：``{task_id, filename, blocks:[...], tables:[...]}``。
    """
    chunks: list[Chunk] = []
    for doc_index, doc in enumerate(documents):
        task_id = str(doc.get("task_id") or "")
        filename = str(doc.get("filename") or "")
        blocks = [b for b in (doc.get("blocks") or []) if str(b.get("text") or "").strip()]
        blocks.sort(key=_block_sort_key)

        buf_blocks: list[dict] = []
        buf_text = ""
        carry = 0  # 当前 buf 开头来自上一块的重叠 block 数

        def flush() -> None:
            nonlocal buf_blocks, buf_text, carry
            if not buf_blocks or not buf_text.strip():
                buf_blocks, buf_text, carry = [], "", 0
                return
            chunks.append(Chunk(
                chunk_id=f"c{len(chunks)}",
                task_id=task_id,
                filename=filename,
                text=buf_text.strip(),
                blocks=[
                    {"block_id": str(b.get("block_id") or ""), "text": str(b.get("text") or ""),
                     "bbox": b.get("bbox")}
                    for b in buf_blocks
                ],
                bbox=_union_bbox([b.get("bbox") for b in buf_blocks if b.get("bbox")]),
                page=buf_blocks[0].get("page_number"),
                kind="text",
            ))
            # 重叠若干 block，避免答案被切断在边界
            keep = buf_blocks[-overlap_blocks:] if overlap_blocks > 0 else []
            buf_blocks = list(keep)
            buf_text = "".join(str(b.get("text") or "") for b in keep)
            carry = len(keep)

        for block in blocks:
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            for piece in _split_long_text(text, max_chars):
                # 只有「新增了 block」才允许切分，避免重叠块自身反复成块
                if buf_text and len(buf_text) + len(piece) > max_chars and len(buf_blocks) > carry:
                    flush()
                buf_blocks.append(block)
                buf_text += piece
        flush()

        # 表格：一行一块（表头重复进块，保证脱离表格也能读懂；引用落到具体行）
        for t_index, table in enumerate(doc.get("tables") or []):
            rows = _table_rows_with_bboxes(table)
            t_bbox = table.get("bbox") if isinstance(table.get("bbox"), list) else None
            if not rows:
                continue
            header = " | ".join(c.strip() for c in rows[0][0] if c and c.strip())
            data_rows = rows[1:] if len(rows) > 1 else rows[:1]
            for offset, (cells, row_bbox) in enumerate(data_rows, start=1):
                line = " | ".join(c.strip() for c in cells if c and c.strip())
                if not line:
                    continue
                text = f"{header}\n{line}" if header and len(rows) > 1 else line
                chunks.append(Chunk(
                    chunk_id="",
                    task_id=task_id,
                    filename=filename,
                    text=text,
                    blocks=[{"block_id": f"t{t_index}r{offset}", "text": text,
                             "bbox": row_bbox or t_bbox}],
                    bbox=row_bbox or t_bbox,
                    kind="table_row",
                ))
    return chunks


def _table_rows_with_bboxes(table: dict) -> list[tuple[list[str], list[float] | None]]:
    """还原表格行文本与行 bbox（无单元格坐标时 bbox 为 None）。"""
    cells = table.get("cells") or []
    cols = int(table.get("cols") or 0)
    if cells and cols > 0:
        rows: dict[int, dict[int, str]] = {}
        boxes: dict[int, list[list[float]]] = {}
        for pos, cell in enumerate(cells):
            idx = cell.get("index")
            idx = int(idx) if isinstance(idx, int) else pos
            row, col = divmod(idx, cols)
            rows.setdefault(row, {})[col] = str(cell.get("text") or "")
            if isinstance(cell.get("bbox"), list):
                boxes.setdefault(row, []).append(cell["bbox"])
        out = []
        for row in sorted(rows):
            out.append(([rows[row].get(c, "") for c in range(cols)], _union_bbox(boxes.get(row, []))))
        return out
    # 无单元格结构时退回 html 文本
    html = str(table.get("html") or "")
    rows_html = re.findall(r"<tr.*?</tr>", html, re.S)
    return [
        ([re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)], None)
        for r in rows_html
    ]


# --------------------------------------------------------------------------- #
# 稀疏检索（BM25）
# --------------------------------------------------------------------------- #
def tokenize(text: str) -> list[str]:
    """jieba 分词 + 中文二元字组，兼顾词级与字级召回。

    结果按文本缓存（块文本在一次请求内会被 BM25 与 focus 定位重复分词）；
    调用方只读，不得原地修改返回列表。
    """
    return _tokenize_cached(str(text or ""))


@lru_cache(maxsize=8192)
def _tokenize_cached(text: str) -> list[str]:
    text = str(text or "")
    tokens: list[str] = []
    try:
        import jieba
        tokens = [t.strip() for t in jieba.lcut(text) if t.strip()]
    except Exception:  # pragma: no cover - jieba 不可用时退化为字组
        tokens = []
    tokens = [t for t in tokens if not _PUNCT_RE.match(t)]
    # 过滤单字虚词与疑问词（保留数字/英文等非中文单字，如「5」「A」）
    tokens = [
        t for t in tokens
        if not (len(t) == 1 and _CJK_RE.match(t)) and t not in _STOP_WORDS
    ]
    # 中文二元字组：中文域名/专有名词（如「低空经济」）分词不一致时的兜底
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


class _BM25:
    def __init__(self, docs_tokens: list[list[str]], k1: float = 1.2, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_tokens = docs_tokens
        self.doc_len = [len(t) for t in docs_tokens]
        self.avg_len = (sum(self.doc_len) / len(docs_tokens)) if docs_tokens else 0.0
        self.tf = [Counter(t) for t in docs_tokens]
        df: Counter = Counter()
        for tokens in docs_tokens:
            df.update(set(tokens))
        n = len(docs_tokens)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def scores(self, query_tokens: list[str]) -> list[float]:
        out = [0.0] * len(self.doc_tokens)
        if not self.doc_tokens:
            return out
        for i, tf in enumerate(self.tf):
            norm = self.k1 * (1 - self.b + self.b * (self.doc_len[i] / self.avg_len if self.avg_len else 0))
            total = 0.0
            for term in set(query_tokens):
                freq = tf.get(term, 0)
                if not freq:
                    continue
                total += self.idf.get(term, 0.0) * (freq * (self.k1 + 1)) / (freq + norm)
            out[i] = total
        return out


# --------------------------------------------------------------------------- #
# 混合检索
# --------------------------------------------------------------------------- #
def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def text_hash(text: str) -> str:
    return hashlib.sha1(str(text).encode("utf-8")).hexdigest()


def _question_type(query: str) -> str:
    """轻量问题类型识别，用于给「字段类」block 加定位权重（不参与生成）。"""
    q = str(query or "")
    if re.search(r"文号|发文字号|文件编号", q):
        return "doc_number"
    if re.search(r"日期|时间|哪一天|何时|什么时候", q):
        return "date"
    if re.search(r"金额|预算|经费|多少钱|费用|价格", q):
        return "amount"
    if re.search(r"发文单位|部门|机关|哪个单位|谁发文", q):
        return "department"
    if re.search(r"项目名称|项目名|方案名称", q):
        return "project_name"
    return ""


_DOC_NUM_TEXT_RE = re.compile(r"[〔【]\s*\d{4}\s*[〕】]\s*\d+\s*号")
_DATE_TEXT_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日")
_AMOUNT_TEXT_RE = re.compile(r"(?:人民币|￥|¥)?\s*\d[\d,]*(?:\.\d+)?\s*(?:万元|元)")
_DEPT_TAIL_RE = re.compile(r"(?:人民政府|办公厅|办公室|委员会|管理局|局|公司)\s*$")


def _type_bonus(text: str, qtype: str) -> int:
    """字段类问题的定位加成：文号/日期/金额/部门/项目名各有形态特征。"""
    text = str(text or "").strip()
    if not qtype or not text:
        return 0
    if qtype == "doc_number":
        if _DOC_NUM_TEXT_RE.search(text):
            return 3 if len(text) <= 40 else 1
    elif qtype == "date":
        if _DATE_TEXT_RE.search(text):
            return 3 if len(text) <= 40 else 1
    elif qtype == "amount":
        if _AMOUNT_TEXT_RE.search(text):
            return 2
    elif qtype == "department":
        if _DEPT_TAIL_RE.search(text[-24:]):
            return 3
        if "人民政府" in text or "办公厅" in text:
            return 1
    elif qtype == "project_name":
        bonus = 1 if "《" in text else 0
        if re.search(r"方案|行动计划|办法|规定|规划", text):
            bonus += 1
        return bonus
    return 0


def _focus_block(chunk: Chunk, query_tokens: list[str], query: str = "") -> tuple[dict | None, int, int]:
    """在合并块内定位与问题最相关的 block（用于精确引用）。

    合并块能把上下文一起召回，但直接引用「块首 block」会误导复核人员。
    这里用「问题词与 block 文本的 token 交集」+「字段形态加成」做轻量定位：
    文号/日期/金额/部门等字段问题即使没有词面重合，也能落到正确的行。

    返回 ``(block, index, score)``；``index`` 用于取相邻块组成展示窗口
    （字段名与字段值常被 OCR 切成相邻两块，如「申请金额:」+「人民币52,000元」）。
    """
    if not chunk.blocks:
        return None, -1, 0
    q = set(query_tokens)
    qtype = _question_type(query)
    best, best_idx, best_score = None, 0, 0
    for idx, block in enumerate(chunk.blocks):
        text = str(block.get("text") or "")
        score = len(q & set(tokenize(text))) + _type_bonus(text, qtype)
        if score > best_score:
            best, best_idx, best_score = block, idx, score
    if best is None:
        return chunk.blocks[0], 0, 0
    return best, best_idx, best_score


def _focus_window(chunk: Chunk, idx: int, max_chars: int = 220) -> tuple[str, list[float] | None]:
    """取命中块 ±1 的展示窗口（文本 + 合并 bbox），避免只显示字段名不显示值。"""
    if not chunk.blocks:
        return "", None
    start, end = max(0, idx - 1), min(len(chunk.blocks), idx + 2)
    window = chunk.blocks[start:end]
    text = "".join(str(b.get("text") or "") for b in window).strip()
    bbox = _union_bbox([b.get("bbox") for b in window if b.get("bbox")])
    return text[:max_chars], bbox


class HybridRetriever:
    """块级混合检索器。``embed`` 为 ``Callable[[list[str]], list[list[float]]]``。

    ``mode`` 用于 A/B 对比与消融实验（2026-10-19 新增）：

    - ``"hybrid"``（默认，线上行为不变）：BM25 + 向量，RRF 融合；
    - ``"sparse"``：只用 BM25——用于回答「向量到底有没有带来收益」；
    - ``"dense"``：只用向量——用于回答「BM25 到底有没有带来收益」；
    - ``"none"``：不做任何排序（按块序返回前 N）——作为召回天花板/下限的基线。

    这四种模式共用同一套切块结果，因此对比是**同语料只换排序策略**，
    差异只能归因于检索策略本身。
    """

    #: 合法的 mode 取值
    MODES = ("hybrid", "sparse", "dense", "none")

    def __init__(
        self,
        chunks: list[Chunk],
        embed: Callable[[list[str]], list[list[float]]] | None = None,
        cache: VectorCache | None = None,
        embed_model: str = "",
        mode: str = "hybrid",
    ):
        self.chunks = [c for c in chunks if c.text.strip()]
        for i, chunk in enumerate(self.chunks):
            if not chunk.chunk_id:
                chunk.chunk_id = f"c{i}"
        self.embed = embed
        self.cache = cache
        self.embed_model = embed_model
        # 配置写错时退回 hybrid 而不是抛异常：检索模式是实验开关，
        # 不该因为传错一个字符串就让线上问答 500。
        self.mode = mode if mode in self.MODES else "hybrid"
        self._vectors: list[list[float] | None] = [None] * len(self.chunks)
        self.dense_used = False
        self.dense_error = ""

    # -- 向量 ------------------------------------------------------------- #
    def _ensure_vectors(self) -> bool:
        if not self.embed or not self.chunks:
            return False
        # 幂等：预建过向量后再次调用必须直接返回，不能把已有向量覆盖成 None。
        # 早期版本没这个早返回，A/B 脚本「预建一次 + 每题 search 再调一次」会把向量
        # 全部清空 → 单数题退化 BM25、双数题重新编码，dense/hybrid 结果随题目顺序变化。
        if all(v is not None for v in self._vectors):
            return True

        hashes = [text_hash(c.text) for c in self.chunks]
        cached: dict[str, list[float]] = {}
        if self.cache and self.embed_model:
            try:
                cached = self.cache.get_many(self.embed_model, sorted(set(hashes)))
            except Exception:  # pragma: no cover - 缓存故障不影响检索
                cached = {}

        for i, h in enumerate(hashes):
            if self._vectors[i] is None and h in cached:
                self._vectors[i] = cached[h]

        missing: dict[str, str] = {}
        for i, h in enumerate(hashes):
            if self._vectors[i] is None and h not in missing:
                missing[h] = self.chunks[i].text

        if missing:
            items = list(missing.items())
            try:
                for start in range(0, len(items), EMBED_BATCH_SIZE):
                    batch = items[start:start + EMBED_BATCH_SIZE]
                    vectors = self.embed([text for _, text in batch])
                    if len(vectors) != len(batch):
                        raise ValueError("embedding 数量与输入不一致")
                    for (h, _), vec in zip(batch, vectors):
                        cached[h] = vec
                    if self.cache and self.embed_model:
                        self.cache.put_many(self.embed_model, [(h, v) for (h, _), v in zip(batch, vectors)])
            except Exception as exc:  # 向量模型不可用 → 仅稀疏召回
                self.dense_error = f"{type(exc).__name__}: {exc}"[:200]
                return False

        for i, h in enumerate(hashes):
            if self._vectors[i] is None:
                self._vectors[i] = cached.get(h)
        return all(v is not None for v in self._vectors)

    # -- 检索 ------------------------------------------------------------- #
    def search(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        query = str(query or "").strip()
        if not query or not self.chunks:
            return []

        q_tokens = tokenize(query)
        sparse = _BM25([tokenize(c.text) for c in self.chunks]).scores(q_tokens)

        # "none" 模式：不做排序，作为「完全不检索」的基线（按块序取前 N）
        if self.mode == "none":
            order = list(range(min(limit, len(self.chunks))))
            return [self._hit(i, 0.0, float(sparse[i]), None, q_tokens, query) for i in order]

        dense: list[float] | None = None
        # "sparse" 模式不算查询向量——这正是要测的开销差异
        if self.mode in ("hybrid", "dense") and self._ensure_vectors():
            try:
                q_vec = self.embed([query])[0]  # type: ignore[misc]
                dense = [_cosine(q_vec, v or []) for v in self._vectors]
                self.dense_used = True
            except Exception as exc:  # pragma: no cover - 查询向量失败
                self.dense_error = f"{type(exc).__name__}: {exc}"[:200]
                dense = None

        # RRF 融合：只对进入各自 top-N 的候选计分
        pool_size = max(limit * 5, 20)
        sparse_rank = {i: r for r, i in enumerate(sorted(range(len(sparse)), key=lambda i: -sparse[i])[:pool_size]) if sparse[i] > 0}
        dense_rank: dict[int, int] = {}
        if dense is not None:
            dense_rank = {i: r for r, i in enumerate(sorted(range(len(dense)), key=lambda i: -dense[i])[:pool_size])}

        # 分模式构造打分：single 模式只用自己那路的排名分（RRF 的 k=RRF_K+1 形式，
        # 保证与 hybrid 的量纲可比——单路就是「只有一路参与融合」）
        fused: list[tuple[int, float]] = []
        if self.mode == "sparse":
            for i, r in sparse_rank.items():
                fused.append((i, 1.0 / (RRF_K + r + 1)))
        elif self.mode == "dense":
            if dense_rank:
                for i, r in dense_rank.items():
                    fused.append((i, 1.0 / (RRF_K + r + 1)))
            elif sparse_rank:
                # 向量不可用（模型没起）时 dense 退化为 sparse，并记录说明，
                # 避免报告里出现「dense=0 召回」这种无法区分是策略差还是环境问题的假象
                for i, r in sparse_rank.items():
                    fused.append((i, 1.0 / (RRF_K + r + 1)))
                self.dense_error = self.dense_error or "向量不可用，dense 模式已退化为 BM25"
        else:  # hybrid
            for i in set(sparse_rank) | set(dense_rank):
                score = 0.0
                if i in sparse_rank:
                    score += 1.0 / (RRF_K + sparse_rank[i] + 1)
                if i in dense_rank:
                    score += 1.0 / (RRF_K + dense_rank[i] + 1)
                fused.append((i, score))
        fused.sort(key=lambda x: -x[1])

        return [self._hit(i, score, float(sparse[i]),
                          float(dense[i]) if dense is not None else None, q_tokens, query)
                for i, score in fused[:limit]]

    def _hit(self, i: int, score: float, sparse_score: float,
             dense_score: float | None, q_tokens: list[str], query: str) -> dict[str, Any]:
        """构造单条命中（各 mode 共用，保证对比时只差排序、不差后处理）。"""
        chunk = self.chunks[i]
        focus, focus_idx, focus_score = _focus_block(chunk, q_tokens, query)
        focus_text, focus_bbox = _focus_window(chunk, focus_idx)
        return {
            **chunk.citation(),
            "block_id": str((focus or {}).get("block_id") or ""),
            "bbox": focus_bbox or (focus or {}).get("bbox") or chunk.bbox,
            "focus_text": focus_text or str((focus or {}).get("text") or "")[:300],
            "chunk_bbox": chunk.bbox,
            "focus_score": focus_score,
            "chunk_id": chunk.chunk_id,
            "text": chunk.text,
            "score": round(score, 6),
            "sparse_score": round(sparse_score, 4),
            "dense_score": round(dense_score, 4) if dense_score is not None else None,
        }


def retrieve(
    documents: list[dict],
    query: str,
    limit: int = 6,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
    cache: VectorCache | None = None,
    embed_model: str = "",
    mode: str | None = None,
) -> dict[str, Any]:
    """便捷入口：切块 + 检索，返回 ``{hits, mode, dense_error}``。

    ``mode`` 透传给 :class:`HybridRetriever`（见其文档），用于 A/B 对比；
    不传时取 ``CITY_RETRIEVAL_MODE``（默认 hybrid）。
    """
    chunks = build_chunks(documents)
    retriever = HybridRetriever(chunks, embed=embed, cache=cache,
                               embed_model=embed_model, mode=mode or default_mode())
    hits = retriever.search(query, limit=limit)
    # `retrieval_mode` 如实反映**实际生效**的策略，供 UI 与实验报告判断：
    # 请求 dense 但向量不可用（模型没起）时退化为 BM25，必须报 sparse，
    # 否则界面会显示「用了向量检索」而实际没有——这个信号被用来诊断降级状态。
    if retriever.mode == "none":
        effective = "none"
    elif retriever.mode == "sparse" or not retriever.dense_used:
        effective = "sparse"
    elif retriever.mode == "dense":
        effective = "dense"
    else:
        effective = "hybrid"
    return {
        "hits": hits,
        "mode": effective,
        "requested_mode": retriever.mode,
        "dense_error": retriever.dense_error,
    }
