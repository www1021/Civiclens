"""结构化路由（P4 第三步）：字段/缺项/摘要/对比走确定性逻辑，开放问题才走 RAG。

原则：**数字与枚举由代码算，LLM 不碰算术**。路由命中时直接返回结构化答案，
不让模型改写字段值，避免「项目名漏字」「金额算错」这类问题。

覆盖：

- ``field:<name>``：部门/文号/成文日期/金额/项目名称，按材料去重后回答并带引用；
- ``missing``：审批要件缺项；
- ``summary``：多文件结构化摘要；
- ``compare``：多文件差异对比（部门/主题/文号/日期/金额）；
- 其余返回空，交回 RAG。
"""
from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any

from . import assistant
from .document_intelligence import extract_amounts, extract_dates

FIELD_LABELS = {
    "department": "发文单位",
    "doc_number": "文号",
    "date": "成文日期",
    "amount": "金额",
    "project_name": "项目名称",
}

_VALUE_QUESTION_RE = re.compile(r"是什么|是多少|哪一天|什么时候|何时|哪个|多少|几号|谁发文|为多少")
_MATERIALS_RE = re.compile(r"哪些材料|哪些文件|哪几份|哪些页|有哪些材料|哪份材料|哪个材料|哪份|哪个文件")
_EXTREME_RE = re.compile(r"最高|最低|最大|最小")
_FIELD_PATTERNS = [
    ("project_name", re.compile(r"项目名称|项目名|工程名称")),
    ("doc_number", re.compile(r"文号|发文字号|文件编号")),
    ("date", re.compile(r"成文日期|印发日期|发布日期|签发日期|日期|哪一天|什么时候|何时")),
    ("amount", re.compile(r"金额|预算|经费|费用|多少钱")),
    ("department", re.compile(r"发文单位|发文机关|部门|哪个单位|谁发文")),
]

_AMOUNT_RE = re.compile(
    r"(?:申请金额|预算金额|合同金额|总金额|金额|预算)[:：]?\s*(?:安排|为|约|是)?\s*"
    r"((?:人民币|￥|¥)?\s*\d[\d,]*(?:\.\d+)?\s*(?:万元|元))"
)
_APPLICATION_AMOUNT_RE = re.compile(
    r"(?:申请金额|预算金额|合同金额|总金额)[:：]?\s*(?:安排|为|约|是)?\s*"
    r"((?:人民币|￥|¥)?\s*\d[\d,]*(?:\.\d+)?\s*(?:万元|元))"
)
_PROJECT_FIELD_RE = re.compile(r"项目名称[:：]\s*([^\n，。；]{2,80})")
_BOOK_TITLE_RE = re.compile(r"《([^》]{2,80})》")
_PROJECT_WORDS = re.compile(r"方案|预案|规划|计划|办法|条例|意见")
_GOV_RE = re.compile(r"^([\u4e00-\u9fa5]{2,30}?(?:人民政府|办公厅|办公室|委员会|管理局|厅|局|委))")
_GOV_TAIL_RE = re.compile(r"(?:人民政府|办公厅|办公室|委员会|管理局|厅|局|委)\s*$")
_DATE_IN_TEXT_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日")


def _norm(text: str) -> str:
    return re.sub(r"[\s\u3000，。、；：！？,.;:!?（）()\[\]【】《》〈〉“”\"'‘’·—\-–_/\\]+", "", str(text or "")).lower()


def _classify_of(file_: dict, classify_map: dict[str, dict]) -> dict:
    """优先用文档自带的分类结果（跨任务时 filename 可能重名）。"""
    value = file_.get("classify")
    if isinstance(value, dict) and value:
        return value
    return (classify_map or {}).get(str(file_.get("filename") or "")) or (
        classify_map or {}
    ).get(str(file_.get("source_filename") or ""), {})


def detect_route(question: str, file_count: int) -> str:
    """返回 ``field:<name>`` / ``missing`` / ``summary`` / ``compare`` / ``""``。"""
    q = str(question or "").strip()
    if not q:
        return ""
    if re.search(r"缺(什么|哪些)|要件|材料清单|还差|补什么", q):
        return "missing"
    if file_count >= 2 and re.search(r"对比|比较|差异|区别|不同", q):
        return "compare"
    if _MATERIALS_RE.search(q):
        return "materials"
    if re.search(r"总结|摘要|概括|讲了什么|主要内容|讲什么", q):
        return "summary"
    # 表格单元格问题、多字段问题不交给单字段路由（交给 RAG/后续表格抽取）
    if re.search(r"表格|表中|第.{1,3}行|第.{1,3}列|单元格", q):
        return ""
    matched = [field for field, pattern in _FIELD_PATTERNS if pattern.search(q)]
    if len(matched) == 1 and _VALUE_QUESTION_RE.search(q):
        return f"field:{matched[0]}"
    return ""


def _full_text(file_: dict) -> str:
    text = str(file_.get("full_text") or "")
    if text:
        return text
    return "\n".join(str(b.get("text") or "") for b in file_.get("blocks") or [])


def _sources(file_: dict, value: str) -> list[dict]:
    """字段值的来源引用（block 级；跨块字段用相邻块拼接定位）。"""
    target = _norm(value)
    blocks = list(file_.get("blocks") or [])

    def cite(block: dict) -> dict:
        return {
            "task_id": file_.get("task_id", ""),
            "filename": file_.get("filename", ""),
            "block_id": str(block.get("block_id") or ""),
            "block_ids": [str(block.get("block_id") or "")],
            "bbox": block.get("bbox"),
            "page": block.get("page_number") or file_.get("page_number"),
            "kind": "text",
            "text": str(block.get("text") or "")[:300],
        }

    hits = [cite(block) for block in blocks if target and target in _norm(str(block.get("text") or ""))]
    if hits:
        return hits

    # 字段值被 OCR 切成相邻多块（标题/多行项目名）
    texts = [_norm(str(b.get("text") or "")) for b in blocks]
    for size in (2, 3, 4):
        for i in range(len(blocks) - size + 1):
            if target and target in "".join(texts[i:i + size]):
                return [cite(block) for block in blocks[i:i + size]]
    return []


def _labelled_amount(text: str) -> str | None:
    """只认带「申请金额/预算金额/合同金额/总金额」标签的金额（跨材料比大小用）。"""
    m = _APPLICATION_AMOUNT_RE.search(text)
    return m.group(1).strip() if m else None


def _extract_amount(text: str) -> str | None:
    m = _AMOUNT_RE.search(text)
    if m:
        return m.group(1).strip()
    amounts = extract_amounts(text)
    return amounts[0] if amounts else None


def _extract_date(file_: dict) -> str | None:
    """成文日期取「页面最靠下的日期块」（落款日期），避免取到正文中的引用日期。"""
    candidates = []
    for block in file_.get("blocks") or []:
        text = str(block.get("text") or "")
        m = _DATE_IN_TEXT_RE.search(text)
        if not m:
            continue
        bbox = block.get("bbox") or [0, 0, 0, 0]
        candidates.append((float(bbox[3] if len(bbox) == 4 else 0), m.group(0)))
    if candidates:
        return max(candidates, key=lambda item: item[0])[1]
    dates = extract_dates(_full_text(file_))
    return dates[-1] if dates else None


def _extract_project_name(file_: dict) -> str | None:
    text = _full_text(file_)
    m = _PROJECT_FIELD_RE.search(text)
    if m:
        return m.group(1).strip()
    candidates = [name.strip() for name in _BOOK_TITLE_RE.findall(text) if _PROJECT_WORDS.search(name)]
    if candidates:
        # 标题区（前 8 块）优先，其次最长
        early = "".join(str(b.get("text") or "") for b in (file_.get("blocks") or [])[:8])
        for name in candidates:
            if _norm(name) in _norm(early):
                return name
        return max(candidates, key=len)
    # 标题拼接：「…关于公布/印发 XXX 的通知」→ 取 XXX
    title_blocks = [
        str(b.get("text") or "").strip()
        for b in (file_.get("blocks") or [])
        if str(b.get("type") or "") != "header" and str(b.get("text") or "").strip()
    ][:4]
    title = "".join(title_blocks)
    m = re.search(r"关于(?:公布|印发|发布|同意|批复)?(.{4,120}?)(?:结果)?(?:的通知|公告|批复|决定)", title)
    if m:
        name = m.group(1).strip().strip("《》")
        if len(name) >= 4:
            return name
    first = title_blocks[0] if title_blocks else ""
    if 4 <= len(first) <= 60 and not re.search(r"关于$|印发$", first):
        return first
    return None


def _extract_department(file_: dict, classify: dict) -> str | None:
    value = str((classify or {}).get("department") or "").strip()
    if value:
        return value
    candidates: list[tuple[float, str]] = []
    for block in file_.get("blocks") or []:
        text = str(block.get("text") or "").strip()
        if not text or len(text) > 60:
            continue
        # 正文句子里以「局/政府」结尾并不等于发文单位：排除含句读、冒号或虚词的整句
        if re.search(r"[。！？；，,;!?：:]", text) or re.search(r"[的得了在是为]", text):
            continue
        bbox = block.get("bbox") or [0, 0, 0, 0]
        y = float(bbox[3] if len(bbox) == 4 else 0)
        clean = text.rstrip("。；;，, ")
        if len(clean) <= 40 and _GOV_TAIL_RE.search(clean):
            candidates.append((y, clean))
            continue
        m = _GOV_RE.match(text)
        if m and len(m.group(1)) <= 30:
            candidates.append((y, m.group(1)))
    if candidates:
        # 取页面最靠下的署名单位（落款），避免把正文里的「经省人民政府」当成部门
        return max(candidates, key=lambda item: item[0])[1]
    return None


def _extract_one(file_: dict, field: str, classify: dict) -> str | None:
    text = _full_text(file_)
    if field == "department":
        return _extract_department(file_, classify)
    if field == "doc_number":
        return assistant.extract_doc_number(text)
    if field == "date":
        return _extract_date(file_)
    if field == "amount":
        return _extract_amount(text)
    if field == "project_name":
        return _extract_project_name(file_)
    return None


def extract_field_values(files: list[dict], field: str,
                         classify_map: dict[str, dict]) -> list[dict]:
    """跨文件抽字段并按值去重；返回 ``[{value, files, sources}]``。"""
    groups: "OrderedDict[str, dict]" = OrderedDict()
    for file_ in files:
        filename = str(file_.get("filename") or "")
        value = _extract_one(file_, field, _classify_of(file_, classify_map))
        if not value:
            continue
        key = _norm(value)
        bucket = groups.setdefault(key, {"value": value, "files": [], "sources": []})
        if filename not in bucket["files"]:
            bucket["files"].append(filename)
        bucket["sources"].extend(_sources(file_, value))
    return list(groups.values())


def _structured(question: str, answer: str, citations: list[dict], route: str,
                grounded: bool, data: dict | None = None) -> dict:
    return {
        "question": question,
        "answer": answer,
        "grounded": grounded,
        "citations": citations[:8],
        "evidence": [],
        "retrieval_mode": "structured",
        "dense_error": "",
        "degraded": False,
        "error": "",
        "model": "structured",
        "route": route,
        "data": data or {},
    }


def answer_field(question: str, field: str, files: list[dict],
                 classify_map: dict[str, dict]) -> dict:
    label = FIELD_LABELS.get(field, field)
    values = extract_field_values(files, field, classify_map)
    if not values:
        return _structured(
            question,
            f"未在材料中识别到{label}，建议人工核对原始材料。",
            [], f"field:{field}", grounded=False,
        )
    if len(values) == 1:
        value = values[0]
        answer = f"{label}：{value['value']}。"
        if field == "date":
            answer = f"{label}（按落款日期）：{value['value']}。"
    else:
        lines = [f"材料中出现 {len(values)} 个不同的{label}："]
        for item in values:
            lines.append(f"- {item['value']}（{'、'.join(item['files'])}）")
        answer = "\n".join(lines)

    citations = []
    for item in values:
        for source in item["sources"][:3]:
            src = dict(source)
            src["index"] = len(citations) + 1
            citations.append(src)
    if not citations:
        # 字段值有、但定位不到 block（如部门来自分类结果）→ 交回 RAG，避免无证据回答
        return None
    return _structured(question, answer, citations, f"field:{field}", grounded=True)


def summarize_files(question: str, files: list[dict],
                    classify_map: dict[str, dict]) -> dict:
    lines = [f"共 {len(files)} 份材料："]
    citations = []
    for file_ in files:
        filename = str(file_.get("filename") or "")
        summary = assistant.summarize_file(file_, _classify_of(file_, classify_map))
        fields = summary["fields"]
        parts = [summary.get("department") or "部门未识别", summary.get("topic_name") or "主题未识别"]
        if fields.get("doc_number"):
            parts.append(f"文号 {fields['doc_number']}")
        if fields.get("dates"):
            parts.append(f"日期 {fields['dates'][-1]}")
        if fields.get("amounts"):
            parts.append(f"金额 {fields['amounts'][0]}")
        lines.append(f"- {filename}：{'；'.join(parts)}。")
        for source in summary.get("key_blocks", [])[:1]:
            citations.append({
                "index": len(citations) + 1,
                "task_id": file_.get("task_id", ""),
                "filename": filename,
                "block_id": source.get("block_id", ""),
                "block_ids": [source.get("block_id", "")],
                "bbox": source.get("bbox"),
                "page": file_.get("page_number"),
                "kind": "text",
                "text": str(source.get("text") or "")[:300],
            })
    return _structured(question, "\n".join(lines), citations, "summary", grounded=True)


def _row(file_: dict, classify: dict) -> dict:
    text = _full_text(file_)
    amounts = extract_amounts(text)
    return {
        "filename": str(file_.get("filename") or ""),
        "task_id": file_.get("task_id", ""),
        "department": str((classify or {}).get("department") or ""),
        "topic_name": str((classify or {}).get("topic_name") or ""),
        "risk_level": str((classify or {}).get("risk_level") or ""),
        "doc_number": assistant.extract_doc_number(text) or "",
        "date": _extract_date(file_) or "",
        "amounts": "、".join(amounts[:3]),
    }


def compare_files(question: str, files: list[dict],
                  classify_map: dict[str, dict]) -> dict:
    rows = [_row(file_, _classify_of(file_, classify_map)) for file_ in files]
    lines = [f"共比较 {len(rows)} 份材料："]
    diffs = 0
    for key, label in (("department", "部门"), ("topic_name", "主题"),
                       ("doc_number", "文号"), ("date", "成文日期"), ("amounts", "金额")):
        values = {row[key] for row in rows if row[key]}
        if len(values) > 1:
            diffs += 1
            parts = [f"{row['filename']}：{row[key]}" for row in rows if row[key]]
            lines.append(f"- {label}不一致：" + "；".join(parts))
    if not diffs:
        lines.append("- 各部门/主题/文号/日期/金额未发现差异。")
    if any(row["risk_level"] for row in rows):
        lines.append("- 风险等级：" + "；".join(f"{row['filename']}：{row['risk_level']}" for row in rows))

    citations = []
    for file_ in files:
        filename = str(file_.get("filename") or "")
        row = next((r for r in rows if r["filename"] == filename), {})
        value = row.get("department") or row.get("doc_number") or ""
        for source in _sources(file_, value)[:1] if value else []:
            source["index"] = len(citations) + 1
            citations.append(source)
    return _structured(question, "\n".join(lines), citations, "compare", grounded=True)


def format_missing(question: str, completeness: dict | None) -> dict:
    explanation = assistant.explain_missing(completeness)
    if not explanation.get("available"):
        return _structured(question, explanation.get("suggestion") or "暂无审批要件检查结果。",
                           [], "missing", grounded=False)
    lines = [f"审批要件：已匹配 {explanation['matched']}/{explanation['required']}。"]
    if explanation["missing"]:
        lines.append("缺项：" + "、".join(item["name"] for item in explanation["missing"]) + "。")
    else:
        lines.append("要件齐全，未发现缺项。")
    if explanation.get("suggestion"):
        lines.append(f"建议：{explanation['suggestion']}")
    return _structured(question, "\n".join(lines), [], "missing", grounded=True)


# --------------------------------------------------------------------------- #
# 跨文档材料检索（哪些材料提到 X / 哪份金额最高 / 哪些是某部门发文）
# --------------------------------------------------------------------------- #
def _page_label(file_: dict) -> str:
    name = str(file_.get("filename") or "")
    page = file_.get("page_number")
    return f"{name}（第{page}页）" if page else name


def _amount_value(text: str) -> float | None:
    m = re.search(r"(?:人民币|￥|¥)?\s*(\d[\d,]*(?:\.\d+)?)\s*(万元|亿元|元)", str(text or ""))
    if not m:
        return None
    scale = {"万元": 10000.0, "亿元": 100000000.0, "元": 1.0}[m.group(2)]
    try:
        return float(m.group(1).replace(",", "")) * scale
    except ValueError:
        return None


def _extract_keyword(question: str) -> str:
    m = re.search(r"[「“\"《]([^」”\"》]{2,30})[」”\"》]", question)
    if m:
        return m.group(1).strip()
    m = re.search(r"文号是\s*([^\s？?，。；]+)", question)
    if m:
        return m.group(1).strip()
    m = re.search(r"(?:提到|涉及|包含|关于)(.{2,20}?)(?:的(?:材料|文件)|[？?]?$)", question)
    return m.group(1).strip("，。； ").lstrip("了的") if m else ""


def list_materials(question: str, files: list[dict],
                   classify_map: dict[str, dict] | None = None) -> dict:
    """跨文件材料检索：关键词 / 部门 / 表格 / 金额极值 / 全部清单。"""
    classify_map = classify_map or {}
    q = question
    citations: list[dict] = []

    def cite(file_: dict, block: dict) -> dict:
        return {
            "index": len(citations) + 1,
            "task_id": file_.get("task_id", ""),
            "filename": file_.get("filename", ""),
            "block_id": str(block.get("block_id") or ""),
            "block_ids": [str(block.get("block_id") or "")],
            "bbox": block.get("bbox"),
            "page": block.get("page_number") or file_.get("page_number"),
            "kind": "text",
            "text": str(block.get("text") or "")[:300],
        }

    # 1) 表格清单
    if re.search(r"表格|表单", q):
        matched = [f for f in files if f.get("tables")]
        if not matched:
            return _structured(question, "现有材料中没有识别到表格。", [], "materials", grounded=False)
        answer = f"共 {len(matched)} 份材料含表格：\n" + "\n".join(f"- {_page_label(f)}" for f in matched)
        return _structured(question, answer, [], "materials", grounded=True,
                           data={"files": [f.get("filename", "") for f in matched]})

    # 2) 金额最高/最低
    if _EXTREME_RE.search(q) and re.search(r"金额|预算|经费", q):
        scored = []
        for file_ in files:
            amount_text = _labelled_amount(_full_text(file_))
            value = _amount_value(amount_text or "")
            if amount_text and value is not None:
                scored.append((value, amount_text, file_))
        if not scored:
            return _structured(question, "未在材料中识别到可比较的金额。", [], "materials", grounded=False)
        chosen = (max if "最高" in q or "最大" in q else min)(scored, key=lambda item: item[0])
        label = "最高" if "最高" in q or "最大" in q else "最低"
        _, amount_text, file_ = chosen
        answer = f"金额{label}：{_page_label(file_)}，{amount_text}。"
        for source in _sources(file_, amount_text)[:2]:
            source["index"] = len(citations) + 1
            citations.append(source)
        return _structured(question, answer, citations, "materials", grounded=True,
                           data={"files": [file_.get("filename", "")], "values": [amount_text]})

    # 3) 按发文部门筛选
    m = re.search(r"(?:是|属于)(.{2,30}?)(?:发文的|出具的|发布的|的文件|的部门)", q)
    if m:
        target = m.group(1).strip()
        matched = []
        for file_ in files:
            dept = str(_classify_of(file_, classify_map).get("department") or "") or (
                _extract_department(file_, {}) or ""
            )
            if target and target in dept:
                matched.append((file_, dept))
        if not matched:
            return _structured(question, f"未找到由「{target}」发文的材料。", [], "materials", grounded=False)
        answer = f"共找到 {len(matched)} 份材料：\n" + "\n".join(
            f"- {_page_label(file_)}：{dept or target}" for file_, dept in matched
        )
        return _structured(question, answer, [], "materials", grounded=True,
                           data={"files": [file_.get("filename", "") for file_, _ in matched]})

    # 4) 关键词命中
    keyword = _extract_keyword(q)
    if keyword:
        matched = []
        for file_ in files:
            hits = [
                b for b in (file_.get("blocks") or [])
                if _norm(keyword) in _norm(str(b.get("text") or ""))
            ]
            if hits:
                matched.append((file_, hits[0]))
        if not matched:
            return _structured(question, f"未找到包含「{keyword}」的材料。", [], "materials", grounded=False)
        lines = [f"共找到 {len(matched)} 份材料提到「{keyword}」："]
        for file_, block in matched[:20]:
            snippet = str(block.get("text") or "")[:80].replace("\n", " ")
            lines.append(f"- {_page_label(file_)}：{snippet}")
            if len(citations) < 8:
                citations.append(cite(file_, block))
        return _structured(question, "\n".join(lines), citations, "materials", grounded=True,
                           data={"files": [file_.get("filename", "") for file_, _ in matched]})

    # 5) 全部材料清单
    lines = [f"共 {len(files)} 份材料："]
    for file_ in files[:30]:
        dept = str(_classify_of(file_, classify_map).get("department") or "") or "部门未识别"
        lines.append(f"- {_page_label(file_)}：{dept}")
    return _structured(question, "\n".join(lines), [], "materials", grounded=True,
                       data={"files": [file_.get("filename", "") for file_ in files]})
