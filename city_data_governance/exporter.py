from __future__ import annotations

import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd


def create_export_zip(
    results: list[dict[str, Any]],
    output_root: str | Path = "outputs/upload_jobs",
    correction_rows: list[dict[str, Any]] | None = None,
    completeness: dict[str, Any] | None = None,
    lifecycle: dict[str, Any] | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    output_root = Path(output_root)
    if job_id:
        # 显式传 job_id 是「复用既有任务目录」（保存修正 / 重打包），必须允许目录已存在。
        job_id = sanitize_path_part(job_id)
        job_dir = output_root / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
    else:
        # job_id 同时是目录名、ZIP 名前缀、下载 URL 段与数据库主键。目录已存在就说明
        # 这个 ID 被占用：重新生成并抢占目录，避免极小概率碰撞后被 record_job 的
        # INSERT OR IGNORE 静默合并成同一批次（会覆盖明细且不报错）。
        # 用 mkdir(exist_ok=False) 抢占而不是「先 exists() 再 mkdir」，
        # 顺带挡住并发上传时两个请求拿到同一个 ID 的竞态。
        for _ in range(8):
            candidate = uuid.uuid4().hex[:12]
            if (output_root / f"{candidate}_classified.zip").exists():
                continue
            try:
                (output_root / candidate).mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            job_id = candidate
            break
        else:
            raise RuntimeError("连续 8 次都无法生成唯一的任务目录编号")
        job_dir = output_root / job_id
    sorted_dir = job_dir / "classified_files"
    if sorted_dir.exists():
        # 复用既有任务目录时重建分类子目录，避免残留旧分类下的文件
        shutil.rmtree(sorted_dir)
    sorted_dir.mkdir(parents=True, exist_ok=True)

    manifest_rows = []
    for item in results:
        source = Path(str(item["source_path"]))
        department = sanitize_path_part(str(item.get("department") or "未识别部门"))
        category = sanitize_path_part(
            f"{item.get('classification_code', 'C00')}_{item.get('topic_name', '未分类')}"
        )
        target_dir = sorted_dir / department / category
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = unique_target_path(target_dir / sanitize_path_part(source.name, keep_ext=True))
        if source.exists():
            shutil.copy2(source, target_file)

        row = {
            "文件名": item.get("filename", ""),
            "识别部门": item.get("department", ""),
            "部门置信度": item.get("department_confidence", ""),
            "分类号": item.get("classification_code", ""),
            "分类名称": item.get("topic_name", ""),
            "模型来源": item.get("model_source", ""),
            "分类置信度": item.get("confidence", ""),
            "第二候选类别": item.get("top2_label", ""),
            "归属强度": item.get("membership_strength", ""),
            "归属边际": item.get("membership_margin", ""),
            "质量分": item.get("quality_score", ""),
            "版式类型": item.get("layout_type", ""),
            "页数": item.get("page_count", ""),
            "是否含表格": item.get("has_table", ""),
            "是否疑似有印章": item.get("has_stamp", ""),
            "OCR置信度": item.get("ocr_confidence", ""),
            "抽取金额": item.get("extracted_amount", ""),
            "抽取日期": item.get("extracted_date", ""),
            "命中关键词": item.get("hit_keywords", ""),
            "分类依据片段": item.get("evidence_text", ""),
            "综合风险分": item.get("risk_score", ""),
            "风险等级": item.get("risk_level", ""),
            "风险因素": item.get("risk_factors", ""),
            "处理建议": item.get("action_suggestion", ""),
            "复核建议": "建议复核" if int(item.get("suggest_manual_review", 0) or 0) else "常规归档",
            "复核原因": item.get("review_reason", ""),
            "输出路径": str(target_file.relative_to(job_dir)),
        }
        manifest_rows.append(row)

    summary_path = job_dir / "分类结果汇总.xlsx"
    manifest_path = job_dir / "manifest.json"
    corrections_path = job_dir / "人工修正记录.xlsx"
    completeness_path = job_dir / "审批材料完整性检查.json"
    lifecycle_path = job_dir / "项目生命周期关系.json"
    pd.DataFrame(manifest_rows).to_excel(summary_path, index=False)
    if correction_rows:
        pd.DataFrame(correction_rows).to_excel(corrections_path, index=False)
    if completeness:
        completeness_path.write_text(json.dumps(completeness, ensure_ascii=False, indent=2), encoding="utf-8")
    if lifecycle:
        lifecycle_path.write_text(json.dumps(lifecycle, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_path.write_text(json.dumps({
        "job_id": job_id,
        "file_count": len(results),
        "results": results,
        "summary": manifest_rows,
        "corrections": correction_rows or [],
        "completeness": completeness or {},
        "lifecycle": lifecycle or {},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    zip_path = output_root / f"{job_id}_classified.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in job_dir.rglob("*"):
            if file_path.is_file():
                zf.write(file_path, file_path.relative_to(job_dir))

    return {
        "job_id": job_id,
        "job_dir": str(job_dir),
        "zip_path": str(zip_path),
        "file_count": len(results),
        "summary_path": str(summary_path),
        "manifest_path": str(manifest_path),
        "corrections_path": str(corrections_path) if correction_rows else "",
        "completeness_path": str(completeness_path) if completeness else "",
        "lifecycle_path": str(lifecycle_path) if lifecycle else "",
    }


def sanitize_path_part(value: str, keep_ext: bool = False) -> str:
    value = str(value).strip() or "未命名"
    if keep_ext:
        stem = Path(value).stem
        suffix = Path(value).suffix
        return sanitize_path_part(stem) + suffix
    value = re.sub(r"[\\/:*?\"<>|]+", "_", value)
    value = re.sub(r"\s+", " ", value).strip()
    # "." / ".." 不含分隔符，但拼进路径后会指向当前或上级目录
    if set(value) <= {"."}:
        return "未命名"
    return value[:80] or "未命名"


def unique_target_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    index = 2
    while True:
        candidate = parent / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1
