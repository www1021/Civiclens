from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .config import load_config
from .data_ingest import load_sources
from .review_optimizer import load_resource_scenarios, score_review_priority, select_review_queues
from .text_model import TopicModel, compute_quality


def run_pipeline(config_path: str) -> dict[str, Path]:
    cfg = load_config(config_path)
    out_dir = Path(cfg.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    history, incremental = load_and_split_data(cfg)
    history = enrich_quality(history)
    incremental = enrich_quality(incremental)

    model = TopicModel(
        topic_count=cfg.topic_count,
        max_features=cfg.max_features,
        topic_profiles=cfg.topic_profiles,
        random_state=cfg.random_state,
        model_backend=cfg.model_backend,
        tokenizer_backend=cfg.tokenizer_backend,
        svd_components=cfg.svd_components,
    )

    labels, membership = model.fit_predict(history["cleaned_text"])
    history_result = attach_topic_result(history, labels, membership, model)

    inc_labels, inc_membership = model.predict(incremental["cleaned_text"])
    archive_result = attach_topic_result(incremental, inc_labels, inc_membership, model)
    priority_result = score_review_priority(archive_result, cfg.weights)

    scenario_df = load_resource_scenarios(cfg.resource_rules_path, int(priority_result["suggest_manual_review"].sum()))
    queue_result, scenario_summary = select_review_queues(priority_result, scenario_df)

    model.save(out_dir / "city_governance_topic_model.json")
    files = save_outputs(out_dir, history_result, priority_result, queue_result, scenario_summary, cfg, model)
    return files


def load_and_split_data(cfg):
    same_sources = set(cfg.history_sources) == set(cfg.incremental_sources)
    history_all = load_sources(cfg.history_sources, cfg.max_rows_per_source)
    if cfg.demo_split_if_same_source and same_sources:
        history = history_all.head(cfg.demo_history_rows).copy()
        rest = history_all.iloc[cfg.demo_history_rows:].copy()
        if cfg.demo_incremental_rows:
            rest = rest.head(cfg.demo_incremental_rows)
        incremental = rest if not rest.empty else history_all.tail(min(len(history_all), cfg.demo_history_rows)).copy()
    else:
        history = history_all
        incremental = load_sources(cfg.incremental_sources, cfg.max_rows_per_source)

    if history.empty or incremental.empty:
        raise ValueError("历史数据或增量数据为空，请检查配置中的输入源")
    return history.reset_index(drop=True), incremental.reset_index(drop=True)


def enrich_quality(df: pd.DataFrame) -> pd.DataFrame:
    q = compute_quality(df["content"])
    out = pd.concat([df.reset_index(drop=True), q], axis=1)
    out["governance_stage"] = "待处理"
    return out


def attach_topic_result(df: pd.DataFrame, labels: np.ndarray, membership: np.ndarray, model: TopicModel) -> pd.DataFrame:
    out = df.copy()
    out["topic_id"] = [f"T{int(label) + 1}" for label in labels]
    out["topic_name"] = [model.topic_name(int(label)) for label in labels]
    sorted_membership = np.sort(membership, axis=1)[:, ::-1] if len(membership) else np.zeros((0, 1))
    out["membership_strength"] = sorted_membership[:, 0] if len(sorted_membership) else []
    out["membership_margin"] = (
        sorted_membership[:, 0] - sorted_membership[:, 1]
        if sorted_membership.shape[1] > 1
        else sorted_membership[:, 0]
    )
    out["membership_strength"] = out["membership_strength"].round(4)
    out["membership_margin"] = out["membership_margin"].round(4)
    out["content_preview"] = out["cleaned_text"].str.slice(0, 180)
    return out


def save_outputs(
    out_dir: Path,
    history_result: pd.DataFrame,
    priority_result: pd.DataFrame,
    queue_result: pd.DataFrame,
    scenario_summary: pd.DataFrame,
    cfg,
    model: TopicModel,
) -> dict[str, Path]:
    columns = [
        "doc_id", "title", "observed_time", "source_name", "topic_id", "topic_name",
        "membership_strength", "membership_margin", "quality_score", "content_preview",
    ]
    priority_columns = columns + [
        "priority_score", "priority_level", "misclassification_risk_score", "urgency_score",
        "funding_sensitivity_score", "suggest_manual_review", "review_reason", "review_minutes",
    ]

    files = {
        "history": out_dir / "历史数据治理_主题发现结果.csv",
        "archive": out_dir / "增量数据归档_分类与风险结果.csv",
        "review_candidates": out_dir / "复核资源优化_候选队列.csv",
        "scenario_summary": out_dir / "复核资源优化_场景汇总.csv",
        "model_diagnostics": out_dir / "模型诊断_主题质量.csv",
        "workbook": out_dir / "城市治理数据归档与复核优化_演示结果.xlsx",
        "dashboard": out_dir / "dashboard.html",
    }
    model_diagnostics = model.diagnostics_frame()
    history_result[columns].to_csv(files["history"], index=False, encoding="utf-8-sig")
    priority_result[priority_columns].to_csv(files["archive"], index=False, encoding="utf-8-sig")
    if not queue_result.empty:
        queue_result[[c for c in ["scenario", "scenario_rank"] + priority_columns if c in queue_result.columns]].to_csv(
            files["review_candidates"], index=False, encoding="utf-8-sig"
        )
    else:
        pd.DataFrame().to_csv(files["review_candidates"], index=False, encoding="utf-8-sig")
    scenario_summary.to_csv(files["scenario_summary"], index=False, encoding="utf-8-sig")
    model_diagnostics.to_csv(files["model_diagnostics"], index=False, encoding="utf-8-sig")

    with pd.ExcelWriter(files["workbook"]) as writer:
        history_result[columns].head(1500).to_excel(writer, index=False, sheet_name="历史数据治理")
        priority_result[priority_columns].head(1500).to_excel(writer, index=False, sheet_name="增量数据归档")
        scenario_summary.to_excel(writer, index=False, sheet_name="资源场景汇总")
        model_diagnostics.to_excel(writer, index=False, sheet_name="模型诊断")
        if not queue_result.empty:
            queue_result[[c for c in ["scenario", "scenario_rank"] + priority_columns if c in queue_result.columns]].head(1500).to_excel(
                writer, index=False, sheet_name="复核候选队列"
            )

    write_dashboard(files["dashboard"], history_result, priority_result, queue_result, scenario_summary, cfg, model)
    return files


def write_dashboard(
    path: Path,
    history: pd.DataFrame,
    priority: pd.DataFrame,
    queue: pd.DataFrame,
    scenario: pd.DataFrame,
    cfg,
    model: TopicModel,
) -> None:
    def records(df: pd.DataFrame, cols: list[str], limit: int | None = None) -> list[dict]:
        use_cols = [c for c in cols if c in df.columns]
        temp = df[use_cols].copy()
        if limit:
            temp = temp.head(limit)
        temp = temp.replace({np.nan: ""})
        return temp.to_dict(orient="records")

    def safe_json(value) -> str:
        return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")

    topic_counts = priority["topic_name"].value_counts().reset_index()
    topic_counts.columns = ["topic_name", "count"]
    review_count = int(priority["suggest_manual_review"].sum())
    reduction_rate = 1 - review_count / max(len(priority), 1)
    avg_quality = float(priority["quality_score"].mean())
    diagnostics = model.diagnostics_ or {}
    scenario_records = records(scenario, list(scenario.columns))
    archive_records = records(priority, [
        "doc_id", "observed_time", "topic_name", "priority_level", "membership_strength",
        "membership_margin", "quality_score", "priority_score", "suggest_manual_review",
        "review_reason", "content_preview",
    ])
    queue_records = records(queue, [
        "scenario", "scenario_rank", "doc_id", "topic_name", "priority_level", "priority_score",
        "membership_strength", "membership_margin", "review_reason", "content_preview",
    ])
    topic_records = topic_counts.to_dict(orient="records")
    diagnostic_records = model.diagnostics_frame().replace({np.nan: ""}).to_dict(orient="records")
    profile_records = [{"name": name, "terms": terms[:8]} for name, terms in cfg.topic_profiles.items()]
    card_records = [
        {"label": "增量材料", "value": f"{len(priority):,}", "hint": "本轮自动归档样例数"},
        {"label": "复核候选", "value": f"{review_count:,}", "hint": "进入人工复核池"},
        {"label": "复核压缩", "value": f"{reduction_rate * 100:.1f}%", "hint": "相对全量人工复核"},
        {"label": "平均质量", "value": f"{avg_quality:.3f}", "hint": "文本质量评分均值"},
        {"label": "模型后端", "value": model.backend_used_, "hint": f"{model.tokenizer_used_} 分词"},
        {"label": "轮廓系数", "value": f"{diagnostics.get('silhouette', 0):.4f}", "hint": "聚类可分性参考"},
    ]

    path.write_text(f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(cfg.project_name)}</title>
  <style>
    :root {{
      --bg: oklch(0.972 0.008 220);
      --surface: oklch(1 0 0);
      --surface-2: oklch(0.946 0.012 220);
      --ink: oklch(0.215 0.025 235);
      --muted: oklch(0.45 0.025 235);
      --line: oklch(0.89 0.014 225);
      --accent: oklch(0.52 0.14 228);
      --accent-soft: oklch(0.93 0.035 228);
      --warn: oklch(0.58 0.13 62);
      --danger: oklch(0.55 0.16 25);
      --success: oklch(0.54 0.12 155);
      --focus: oklch(0.62 0.16 228);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: var(--ink);
      background: var(--bg);
    }}
    button, input, select {{ font: inherit; }}
    button:focus-visible, input:focus-visible, select:focus-visible {{
      outline: 3px solid color-mix(in oklch, var(--focus), white 55%);
      outline-offset: 2px;
    }}
    .app-shell {{ min-height: 100vh; }}
    .topbar {{
      background: var(--surface);
      border-bottom: 1px solid var(--line);
      position: sticky;
      top: 0;
      z-index: 10;
    }}
    .topbar-inner {{
      max-width: 1440px;
      margin: 0 auto;
      padding: 18px 28px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 18px;
    }}
    .brand h1 {{ margin: 0; font-size: 20px; line-height: 1.3; text-wrap: balance; }}
    .brand p {{ margin: 4px 0 0; color: var(--muted); font-size: 13px; }}
    .status-line {{ display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }}
    .pill {{
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      padding: 4px 10px;
      border-radius: 999px;
      background: var(--surface-2);
      color: var(--ink);
      font-size: 12px;
      border: 1px solid var(--line);
      white-space: nowrap;
    }}
    .pill.accent {{ background: var(--accent-soft); color: oklch(0.32 0.10 228); border-color: color-mix(in oklch, var(--accent), white 72%); }}
    main {{ max-width: 1440px; margin: 0 auto; padding: 24px 28px 42px; }}
    .metrics {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }}
    .metric {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
      min-height: 96px;
    }}
    .metric span {{ color: var(--muted); font-size: 12px; }}
    .metric b {{ display: block; margin-top: 8px; font-size: 24px; line-height: 1.1; }}
    .metric small {{ display: block; margin-top: 8px; color: var(--muted); font-size: 12px; line-height: 1.35; }}
    .layout {{
      display: grid;
      grid-template-columns: minmax(0, 1.1fr) minmax(360px, 0.9fr);
      gap: 16px;
      align-items: start;
    }}
    .panel {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
    }}
    .panel + .panel {{ margin-top: 16px; }}
    .panel-head {{
      padding: 15px 16px;
      border-bottom: 1px solid var(--line);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }}
    .panel-title {{ margin: 0; font-size: 16px; }}
    .panel-subtitle {{ color: var(--muted); font-size: 12px; }}
    .panel-body {{ padding: 16px; }}
    .toolbar {{
      display: grid;
      grid-template-columns: minmax(220px, 1.4fr) repeat(3, minmax(130px, 0.55fr));
      gap: 10px;
      margin-bottom: 12px;
    }}
    .control {{
      min-height: 38px;
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 7px;
      background: white;
      color: var(--ink);
      padding: 8px 10px;
    }}
    .tabs {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .tab {{
      border: 1px solid var(--line);
      background: var(--surface);
      color: var(--ink);
      min-height: 34px;
      padding: 7px 11px;
      border-radius: 7px;
      cursor: pointer;
    }}
    .tab[aria-selected="true"] {{ background: var(--accent); border-color: var(--accent); color: white; }}
    .table-wrap {{ overflow: auto; max-height: 560px; border-top: 1px solid var(--line); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ border-bottom: 1px solid var(--line); padding: 10px 12px; text-align: left; vertical-align: top; }}
    th {{ position: sticky; top: 0; background: var(--surface-2); z-index: 1; color: var(--muted); font-weight: 650; }}
    td.preview {{ min-width: 320px; max-width: 520px; line-height: 1.5; }}
    .num {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .badge {{
      display: inline-flex;
      align-items: center;
      border-radius: 999px;
      min-height: 24px;
      padding: 3px 8px;
      border: 1px solid var(--line);
      background: var(--surface-2);
      white-space: nowrap;
      font-size: 12px;
    }}
    .badge.mid {{ background: oklch(0.94 0.035 80); color: oklch(0.38 0.09 75); border-color: oklch(0.84 0.06 78); }}
    .badge.high {{ background: oklch(0.94 0.035 25); color: var(--danger); border-color: oklch(0.84 0.07 25); }}
    .badge.review {{ background: var(--accent-soft); color: oklch(0.32 0.10 228); border-color: color-mix(in oklch, var(--accent), white 72%); }}
    .topic-list {{ display: grid; gap: 10px; }}
    .topic-row {{ display: grid; grid-template-columns: minmax(130px, 1fr) minmax(120px, 2fr) 46px; gap: 10px; align-items: center; }}
    .topic-name {{ font-size: 13px; line-height: 1.35; }}
    .track {{ height: 10px; background: var(--surface-2); border-radius: 999px; overflow: hidden; }}
    .fill {{ height: 100%; background: var(--accent); border-radius: inherit; }}
    .scenario-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }}
    .scenario {{
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      background: var(--surface);
    }}
    .scenario strong {{ display: block; margin-bottom: 8px; }}
    .scenario dl {{ display: grid; grid-template-columns: 1fr auto; gap: 6px 10px; margin: 0; font-size: 12px; }}
    .scenario dt {{ color: var(--muted); }}
    .scenario dd {{ margin: 0; font-variant-numeric: tabular-nums; }}
    .diagnostics {{ display: grid; gap: 8px; }}
    .diag-row {{ border: 1px solid var(--line); border-radius: 8px; padding: 10px; }}
    .diag-row strong {{ display: block; font-size: 13px; }}
    .diag-row p {{ margin: 6px 0 0; color: var(--muted); font-size: 12px; line-height: 1.45; }}
    .empty {{ color: var(--muted); padding: 22px; text-align: center; }}
    @media (max-width: 1080px) {{
      .layout {{ grid-template-columns: 1fr; }}
      .toolbar {{ grid-template-columns: 1fr 1fr; }}
      .scenario-grid {{ grid-template-columns: 1fr; }}
    }}
    @media (max-width: 720px) {{
      .topbar-inner {{ align-items: flex-start; flex-direction: column; padding: 16px; }}
      main {{ padding: 16px; }}
      .toolbar {{ grid-template-columns: 1fr; }}
      .metric b {{ font-size: 21px; }}
      .table-wrap {{ max-height: 480px; }}
      td.preview {{ min-width: 240px; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      *, *::before, *::after {{ scroll-behavior: auto !important; transition: none !important; }}
    }}
  </style>
</head>
<body>
  <div class="app-shell">
    <header class="topbar">
      <div class="topbar-inner">
        <div class="brand">
          <h1>{html.escape(cfg.project_name)}</h1>
          <p>材料智能审查工作台：自动归档、风险筛查、复核队列和模型诊断</p>
        </div>
        <div class="status-line">
          <span class="pill accent">{html.escape(cfg.recommended_track)}</span>
          <span class="pill">{html.escape(cfg.backup_track)}</span>
        </div>
      </div>
    </header>
    <main>
      <section class="metrics" id="metrics"></section>
      <section class="layout">
        <div>
          <section class="panel">
            <div class="panel-head">
              <div>
                <h2 class="panel-title">增量材料归档结果</h2>
                <div class="panel-subtitle" id="archiveSummary">按主题、优先级和复核建议筛选</div>
              </div>
              <span class="pill" id="visibleCount"></span>
            </div>
            <div class="panel-body">
              <div class="toolbar">
                <input class="control" id="searchInput" type="search" placeholder="搜索编号、主题、原因或正文片段" />
                <select class="control" id="topicFilter"></select>
                <select class="control" id="priorityFilter">
                  <option value="">全部优先级</option>
                  <option value="高">高</option>
                  <option value="中">中</option>
                  <option value="低">低</option>
                </select>
                <select class="control" id="reviewFilter">
                  <option value="">全部材料</option>
                  <option value="1">仅复核候选</option>
                  <option value="0">无需优先复核</option>
                </select>
              </div>
            </div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>编号</th>
                    <th>主题</th>
                    <th>优先级</th>
                    <th>归属</th>
                    <th>复核</th>
                    <th>原因与片段</th>
                  </tr>
                </thead>
                <tbody id="archiveRows"></tbody>
              </table>
            </div>
          </section>
          <section class="panel">
            <div class="panel-head">
              <div>
                <h2 class="panel-title">复核队列</h2>
                <div class="panel-subtitle">按资源场景查看可执行复核清单</div>
              </div>
              <div class="tabs" id="scenarioTabs" role="tablist"></div>
            </div>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>排名</th>
                    <th>编号</th>
                    <th>主题</th>
                    <th>得分</th>
                    <th>复核原因</th>
                  </tr>
                </thead>
                <tbody id="queueRows"></tbody>
              </table>
            </div>
          </section>
        </div>
        <aside>
          <section class="panel">
            <div class="panel-head">
              <h2 class="panel-title">主题分布</h2>
              <span class="panel-subtitle">增量材料</span>
            </div>
            <div class="panel-body">
              <div class="topic-list" id="topicBars"></div>
            </div>
          </section>
          <section class="panel">
            <div class="panel-head">
              <h2 class="panel-title">资源约束场景</h2>
              <span class="panel-subtitle">复核能力</span>
            </div>
            <div class="panel-body">
              <div class="scenario-grid" id="scenarioCards"></div>
            </div>
          </section>
          <section class="panel">
            <div class="panel-head">
              <h2 class="panel-title">模型诊断</h2>
              <span class="panel-subtitle">{html.escape(model.backend_used_)} / {html.escape(model.tokenizer_used_)}</span>
            </div>
            <div class="panel-body">
              <div class="diagnostics" id="diagnostics"></div>
            </div>
          </section>
        </aside>
      </section>
    </main>
  </div>
  <script type="application/json" id="cards-data">{safe_json(card_records)}</script>
  <script type="application/json" id="archive-data">{safe_json(archive_records)}</script>
  <script type="application/json" id="queue-data">{safe_json(queue_records)}</script>
  <script type="application/json" id="topic-data">{safe_json(topic_records)}</script>
  <script type="application/json" id="scenario-data">{safe_json(scenario_records)}</script>
  <script type="application/json" id="diagnostic-data">{safe_json(diagnostic_records)}</script>
  <script type="application/json" id="profile-data">{safe_json(profile_records)}</script>
  <script>
    const readJson = (id) => JSON.parse(document.getElementById(id).textContent);
    const cards = readJson("cards-data");
    const archive = readJson("archive-data");
    const queue = readJson("queue-data");
    const topics = readJson("topic-data");
    const scenarios = readJson("scenario-data");
    const diagnostics = readJson("diagnostic-data");
    let activeScenario = scenarios[0]?.["场景名称"] || queue[0]?.scenario || "";

    const fmt = (value, digits = 3) => {{
      const n = Number(value);
      return Number.isFinite(n) ? n.toFixed(digits) : String(value ?? "");
    }};
    const escapeText = (value) => String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
    const badgeClass = (level) => level === "高" ? "high" : level === "中" ? "mid" : "";

    function renderMetrics() {{
      document.getElementById("metrics").innerHTML = cards.map(card => `
        <article class="metric">
          <span>${{escapeText(card.label)}}</span>
          <b>${{escapeText(card.value)}}</b>
          <small>${{escapeText(card.hint)}}</small>
        </article>
      `).join("");
    }}

    function initFilters() {{
      const topicFilter = document.getElementById("topicFilter");
      topicFilter.innerHTML = `<option value="">全部主题</option>` + topics
        .map(t => `<option value="${{escapeText(t.topic_name)}}">${{escapeText(t.topic_name)}}</option>`)
        .join("");
      ["searchInput", "topicFilter", "priorityFilter", "reviewFilter"].forEach(id => {{
        document.getElementById(id).addEventListener("input", renderArchive);
      }});
    }}

    function renderArchive() {{
      const query = document.getElementById("searchInput").value.trim().toLowerCase();
      const topic = document.getElementById("topicFilter").value;
      const priority = document.getElementById("priorityFilter").value;
      const review = document.getElementById("reviewFilter").value;
      const filtered = archive.filter(row => {{
        const haystack = [
          row.doc_id, row.topic_name, row.priority_level, row.review_reason, row.content_preview
        ].join(" ").toLowerCase();
        return (!query || haystack.includes(query))
          && (!topic || row.topic_name === topic)
          && (!priority || row.priority_level === priority)
          && (!review || String(row.suggest_manual_review) === review);
      }});
      document.getElementById("visibleCount").textContent = `${{filtered.length}} / ${{archive.length}}`;
      document.getElementById("archiveSummary").textContent = `当前显示 ${{filtered.length}} 条，表格最多渲染前 120 条`;
      const rows = filtered.slice(0, 120).map(row => `
        <tr>
          <td class="num">${{escapeText(row.doc_id)}}</td>
          <td>${{escapeText(row.topic_name)}}</td>
          <td><span class="badge ${{badgeClass(row.priority_level)}}">${{escapeText(row.priority_level)}}</span></td>
          <td class="num">强度 ${{fmt(row.membership_strength)}}<br>边际 ${{fmt(row.membership_margin)}}</td>
          <td>${{Number(row.suggest_manual_review) ? '<span class="badge review">建议复核</span>' : '<span class="badge">常规归档</span>'}}</td>
          <td class="preview"><strong>${{escapeText(row.review_reason)}}</strong><br>${{escapeText(row.content_preview)}}</td>
        </tr>
      `).join("");
      document.getElementById("archiveRows").innerHTML = rows || `<tr><td colspan="6" class="empty">没有匹配的材料</td></tr>`;
    }}

    function renderTopicBars() {{
      const maxCount = Math.max(...topics.map(t => Number(t.count)), 1);
      document.getElementById("topicBars").innerHTML = topics.map(t => {{
        const pct = Number(t.count) * 100 / maxCount;
        return `<div class="topic-row">
          <div class="topic-name">${{escapeText(t.topic_name)}}</div>
          <div class="track"><div class="fill" style="width:${{pct.toFixed(1)}}%"></div></div>
          <div class="num">${{escapeText(t.count)}}</div>
        </div>`;
      }}).join("");
    }}

    function renderScenarios() {{
      document.getElementById("scenarioCards").innerHTML = scenarios.map(s => `
        <article class="scenario">
          <strong>${{escapeText(s["场景名称"])}}</strong>
          <dl>
            <dt>候选总数</dt><dd>${{escapeText(s["候选复核总数"])}}</dd>
            <dt>选中数量</dt><dd>${{escapeText(s["选中复核数量"])}}</dd>
            <dt>人工分钟</dt><dd>${{escapeText(s["使用人工分钟"])}}</dd>
            <dt>平均得分</dt><dd>${{escapeText(s["平均优先级得分"])}}</dd>
          </dl>
        </article>
      `).join("");
      const tabs = scenarios.map((s, index) => {{
        const name = s["场景名称"];
        return `<button class="tab" type="button" role="tab" aria-selected="${{name === activeScenario}}" data-scenario="${{escapeText(name)}}">${{escapeText(name)}}</button>`;
      }}).join("");
      document.getElementById("scenarioTabs").innerHTML = tabs;
      document.querySelectorAll("#scenarioTabs .tab").forEach(tab => {{
        tab.addEventListener("click", () => {{
          activeScenario = tab.dataset.scenario;
          renderScenarios();
          renderQueue();
        }});
      }});
    }}

    function renderQueue() {{
      const rowsForScenario = queue.filter(row => row.scenario === activeScenario).slice(0, 120);
      const rows = rowsForScenario.map(row => `
        <tr>
          <td class="num">${{escapeText(row.scenario_rank)}}</td>
          <td class="num">${{escapeText(row.doc_id)}}</td>
          <td>${{escapeText(row.topic_name)}}</td>
          <td class="num">${{fmt(row.priority_score)}}</td>
          <td class="preview">${{escapeText(row.review_reason)}}<br>${{escapeText(row.content_preview)}}</td>
        </tr>
      `).join("");
      document.getElementById("queueRows").innerHTML = rows || `<tr><td colspan="5" class="empty">该场景暂无复核队列</td></tr>`;
    }}

    function renderDiagnostics() {{
      const metric = diagnostics[0] || {{}};
      const summary = [
        ["样本", metric.sample_count],
        ["特征", metric.feature_count],
        ["聚类", metric.cluster_count],
        ["SVD", metric.svd_components_used],
        ["Silhouette", metric.silhouette],
        ["CH", metric.calinski_harabasz],
        ["DB", metric.davies_bouldin],
      ].map(([k, v]) => `<span class="pill">${{escapeText(k)}}：${{escapeText(v ?? "-")}}</span>`).join(" ");
      const rows = diagnostics.slice(0, 6).map(row => `
        <div class="diag-row">
          <strong>${{escapeText(row.topic_id)}} · ${{escapeText(row.topic_name)}}</strong>
          <p>${{escapeText(row.top_terms)}}</p>
        </div>
      `).join("");
      document.getElementById("diagnostics").innerHTML = `<div class="status-line">${{summary}}</div>${{rows}}`;
    }}

    renderMetrics();
    initFilters();
    renderArchive();
    renderTopicBars();
    renderScenarios();
    renderQueue();
    renderDiagnostics();
  </script>
</body>
</html>
""", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run city-governance data archiving and review optimization demo.")
    parser.add_argument("--config", default="configs/gd_city_governance_demo.json", help="Path to pipeline config JSON.")
    args = parser.parse_args()
    files = run_pipeline(args.config)
    print("运行完成，输出文件：")
    for name, path in files.items():
        print(f"- {name}: {path}")


if __name__ == "__main__":
    main()
