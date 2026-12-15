// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { CheckCircle2, ChevronDown, ChevronUp, Download, RotateCw, Save, Search } from "lucide-react";
import { API_BASE, AuthError, apiFetch } from "../../api/client";
import type { LabelItem, LabelStats } from "../../shared/types";
import { highlightText } from "../../shared/ui";

export function LabelReview({ token, onAuthError }: { token: string; onAuthError: () => void }) {
  const [stats, setStats] = React.useState<LabelStats | null>(null);
  const [items, setItems] = React.useState<LabelItem[]>([]);
  const [total, setTotal] = React.useState(0);
  const [source, setSource] = React.useState<"base" | "supplement">("base");
  const [status, setStatus] = React.useState<"pending" | "reviewed" | "all">("pending");
  const [priority, setPriority] = React.useState("");
  const [category, setCategory] = React.useState("");
  const [query, setQuery] = React.useState("");
  const [appliedQuery, setAppliedQuery] = React.useState("");
  const [disagreementOnly, setDisagreementOnly] = React.useState(false);
  const [samplePlan, setSamplePlan] = React.useState(false);
  const [offset, setOffset] = React.useState(0);
  const [drafts, setDrafts] = React.useState<Record<string, { department: string; category: string; reason: string }>>({});
  const [expanded, setExpanded] = React.useState<string | null>(null);
  const [cursor, setCursor] = React.useState(0);
  // 当前展开部门候选菜单的样本 id（null = 都没展开）
  const [deptPicker, setDeptPicker] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState("");
  const [error, setError] = React.useState("");
  const [session, setSession] = React.useState({ start: Date.now(), count: 0 });
  const cardRefs = React.useRef<Record<string, HTMLElement | null>>({});
  const busyRef = React.useRef(false);
  const pageSize = 20;

  const load = React.useCallback(async () => {
    setLoading("list");
    try {
      const params = new URLSearchParams({
        source, status, limit: String(pageSize), offset: String(offset),
      });
      if (priority) params.set("priority", priority);
      if (category) params.set("category", category);
      if (appliedQuery.trim()) params.set("q", appliedQuery.trim());
      if (disagreementOnly) params.set("disagreement", "true");
      if (samplePlan) params.set("sample_plan", "true");
      const data = await apiFetch<{ total: number; items: LabelItem[] }>(
        `/api/label-review/items?${params.toString()}`, token
      );
      setItems(data.items);
      setTotal(data.total);
      setCursor((prev) => Math.min(prev, Math.max(0, data.items.length - 1)));
      const st = await apiFetch<LabelStats>(`/api/label-review/stats?source=${source}`, token);
      setStats(st);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "加载复核队列失败");
    } finally {
      setLoading("");
    }
  }, [token, source, status, priority, category, appliedQuery, disagreementOnly, samplePlan, offset, onAuthError]);

  React.useEffect(() => {
    void load();
  }, [load]);

  React.useEffect(() => {
    setCursor(0);
  }, [source, status, priority, category, appliedQuery, disagreementOnly, samplePlan]);

  React.useEffect(() => {
    const item = items[cursor];
    if (item) {
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      cardRefs.current[item.sample_id]?.scrollIntoView({ block: "nearest", behavior: reduced ? "auto" : "smooth" });
    }
  }, [cursor, items]);

  function draftOf(item: LabelItem) {
    return drafts[item.sample_id] || {
      department: item.department,
      category: item.category,
      reason: "",
    };
  }

  function updateDraft(item: LabelItem, patch: Partial<{ department: string; category: string; reason: string }>) {
    setDrafts((prev) => ({ ...prev, [item.sample_id]: { ...draftOf(item), ...patch } }));
  }

  function isChanged(item: LabelItem, draft = draftOf(item)): boolean {
    return draft.department !== item.department || draft.category !== item.category;
  }

  async function decide(
    item: LabelItem,
    action: "confirm" | "correct" | "skip",
    override?: { department: string; category: string; reason: string }
  ) {
    if (busyRef.current) return;
    const draft = override || draftOf(item);
    if (action !== "skip" && !draft.category) {
      setError("请先选择类别（可点规则建议，或按 1/2/3）");
      return;
    }
    busyRef.current = true;
    setLoading(item.sample_id);
    setError("");
    try {
      const data = await apiFetch<{ stats: LabelStats }>("/api/label-review/decision", token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sample_id: item.sample_id,
          department: draft.department,
          category: draft.category,
          action,
          reason: draft.reason,
          source,
        }),
      });
      setStats(data.stats);
      setSession((prev) => ({ ...prev, count: prev.count + 1 }));
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[item.sample_id];
        return next;
      });
      await load();
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "保存复核结果失败");
    } finally {
      busyRef.current = false;
      setLoading("");
    }
  }

  async function undo(item: LabelItem) {
    setLoading(item.sample_id);
    try {
      const data = await apiFetch<{ stats: LabelStats }>(
        `/api/label-review/decision/${encodeURIComponent(item.sample_id)}?source=${source}`,
        token, { method: "DELETE" }
      );
      setStats(data.stats);
      await load();
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "撤销失败");
    } finally {
      setLoading("");
    }
  }

  async function batchGroup(groupCategory: string, groupItems: LabelItem[]) {
    if (busyRef.current) return;
    const sampleIds = groupItems.map((item) => item.sample_id);
    const allSame = groupItems.every((item) => item.category === groupCategory);
    if (!window.confirm(
      `将 ${sampleIds.length} 条统一标为「${groupCategory}」？\n` +
      "批量操作风险较高，请确认已抽查过该组正文。"
    )) return;
    busyRef.current = true;
    setLoading("batch");
    try {
      const data = await apiFetch<{ stats: LabelStats }>("/api/label-review/batch", token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sample_ids: sampleIds,
          department: "",
          category: groupCategory,
          action: allSame ? "confirm" : "correct",
          reason: "按规则建议分组批量",
          source,
        }),
      });
      setStats(data.stats);
      setSession((prev) => ({ ...prev, count: prev.count + sampleIds.length }));
      await load();
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "批量保存失败");
    } finally {
      busyRef.current = false;
      setLoading("");
    }
  }

  async function exportGold() {
    setLoading("export");
    try {
      const res = await fetch(`${API_BASE}/api/label-review/export`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.status === 401) return onAuthError();
      if (!res.ok) throw new Error(`导出失败：${res.status}`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "gold_labeled_samples.xlsx";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出失败");
    } finally {
      setLoading("");
    }
  }

  // 键盘流：J/K 移动，Enter 确认/保存，1/2/3 采纳建议并保存，S 跳过，U 撤销
  React.useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (document.querySelector('[aria-modal="true"]')) return;
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName || "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || target?.isContentEditable) {
        return;
      }
      // 按钮上的 Enter/Space 交给按钮自身，避免「正文」按钮被回车时又确认一条
      if (tag === "BUTTON" && (event.key === "Enter" || event.key === " ")) return;
      const item = items[cursor];
      if (!item) return;
      const draft = draftOf(item);
      if (event.key === "j" || event.key === "ArrowDown") {
        event.preventDefault();
        setCursor((prev) => Math.min(prev + 1, items.length - 1));
      } else if (event.key === "k" || event.key === "ArrowUp") {
        event.preventDefault();
        setCursor((prev) => Math.max(prev - 1, 0));
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (!item.reviewed) void decide(item, isChanged(item, draft) ? "correct" : "confirm", draft);
      } else if (["1", "2", "3"].includes(event.key)) {
        const suggestion = item.rule_top3[Number(event.key) - 1];
        if (suggestion) {
          event.preventDefault();
          const next = { ...draft, category: suggestion.category };
          setDrafts((prev) => ({ ...prev, [item.sample_id]: next }));
          void decide(item, "correct", next);
        }
      } else if (event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (!item.reviewed) void decide(item, "skip", draft);
      } else if (event.key.toLowerCase() === "u") {
        event.preventDefault();
        if (item.reviewed) void undo(item);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [items, cursor, drafts, source, status]);

  const reviewedPct = stats && stats.total ? Math.round((stats.reviewed / stats.total) * 100) : 0;
  const avgSeconds = session.count ? Math.round((Date.now() - session.start) / 1000 / session.count) : 0;
  const groups = React.useMemo(() => {
    const map = new Map<string, LabelItem[]>();
    items.filter((item) => !item.reviewed && item.rule_top1).forEach((item) => {
      const bucket = map.get(item.rule_top1) || [];
      bucket.push(item);
      map.set(item.rule_top1, bucket);
    });
    return Array.from(map.entries())
      .filter(([, bucket]) => bucket.length >= 2)
      .sort((a, b) => b[1].length - a[1].length)
      .slice(0, 3);
  }, [items]);

  // 部门候选项分两组：标准角色名（后端给定口径）+ 本批出现过的真实机构名。
  // 复核时要填的既有「角色」（如「科技部门」）也有「真实机关」（如「某市科学技术局」），
  // 混在一个下拉里会让人分不清该选哪个，所以显式分组并各自给提示。
  const departmentOptions = React.useMemo(() => {
    const roles = stats?.department_roles || [];
    const roleSet = new Set(roles);
    // 机构名判据与后端 `label_review.is_agency_name` 保持一致：机构后缀 + 长度 +
    // 无句读 + **无动词/虚词**。最后一条是关键——源数据里「要积极布局」「加强科技局」
    // 这类正文片段被误填进「正确部门」列，只看后缀和长度会误判为真机构名。
    const looksLikeAgency = (d: string) => {
      const s = d.trim();
      return s.length >= 4 && s.length <= 16
        && /(局|厅|委|办|部|处|中心|院|署|司|政府|管委会)$/.test(s)
        && !/[，。；、！？,.;!?]/.test(s)
        && !/[的得了在是为要加強强推建促搞抓实]/.test(s);
    };
    const real = new Set<string>();
    items.forEach((item) => {
      const d = (item.department || "").trim();
      if (d && !roleSet.has(d) && looksLikeAgency(d)) real.add(d);
    });
    return { roles, real: Array.from(real).sort() };
  }, [stats, items]);

  return (
    <section className="label-workspace">
      <div className="label-review">
        <div className="label-head">
          <span className="async-task-meta">
            规则建议仅供参考 · 确认后才进金标准 · 本次已复核 {session.count} 条
            {session.count > 0 ? ` · 平均 ${avgSeconds} 秒/条` : ""}
          </span>
          <button type="button" className="retry-btn" onClick={exportGold} disabled={loading !== ""}>
            <Download size={14} /> 导出金标准
          </button>
        </div>

        <div className="label-source-tabs">
          {(Object.keys(stats?.sources || { base: null, supplement: null }) as Array<"base" | "supplement">).map((key) => {
            const info = stats?.sources?.[key];
            return (
              <button
                key={key}
                type="button"
                className={source === key ? "active" : ""}
                onClick={() => { setSource(key); setOffset(0); }}
                disabled={info ? !info.available : false}
              >
                {info?.label || (key === "base" ? "基础样本（纠错）" : "补充候选（新增）")}
                {info ? ` · ${info.reviewed}/${info.total}` : ""}
                {info && !info.available ? "（未生成）" : ""}
              </button>
            );
          })}
        </div>

        {stats && (
          <div className="label-stats">
            <div className="label-stat"><strong>{stats.total}</strong><span>样本总数</span></div>
            <div className="label-stat"><strong>{stats.reviewed}</strong><span>已复核</span></div>
            <div className="label-stat"><strong>{stats.remaining}</strong><span>待复核</span></div>
            <div className="label-stat high"><strong>{stats.by_priority["高"] ?? 0}</strong><span>高优先级</span></div>
            <div className="label-stat mid"><strong>{stats.disagreement}</strong><span>规则分歧</span></div>
            <div className="label-stat"><strong>{stats.actions.correct ?? 0}</strong><span>改类</span></div>
          </div>
        )}
        <div className="label-progress-row">
          <span className="label-progress-caption">复核进度</span>
          <div className="label-progress" title={`已复核 ${reviewedPct}%`}>
            <div style={{ width: `${reviewedPct}%` }} />
          </div>
          <span className="label-progress-value">{reviewedPct}%</span>
        </div>

        {stats && stats.missing_categories.length > 0 && (
          <div className="label-coverage">
            仍缺 {stats.missing_categories.length} 类样本：{stats.missing_categories.join("、")}
            {source === "base" ? "；可切到「补充候选」补标" : ""}
          </div>
        )}

        <div className="assistant-controls label-filters">
          <select value={status} onChange={(e) => { setStatus(e.target.value as typeof status); setOffset(0); }}>
            <option value="pending">待复核</option>
            <option value="reviewed">已复核</option>
            <option value="all">全部</option>
          </select>
          <select value={priority} onChange={(e) => { setPriority(e.target.value); setOffset(0); }}>
            <option value="">全部优先级</option>
            <option value="高">高</option>
            <option value="中">中</option>
            <option value="低">低</option>
          </select>
          <select value={category} onChange={(e) => { setCategory(e.target.value); setOffset(0); }}>
            <option value="">全部类别</option>
            {(stats?.categories || []).map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <input
            className="assistant-task-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { setAppliedQuery(query); setOffset(0); } }}
            placeholder="搜索文件名 / 正文关键词"
          />
          <button type="button" className="retry-btn" onClick={() => { setAppliedQuery(query); setOffset(0); }} disabled={loading !== ""}>
            <Search size={14} /> 筛选
          </button>
          <div className="label-toggles">
            <button
              type="button"
              className={`retry-btn${disagreementOnly ? " is-on" : ""}`}
              onClick={() => { setDisagreementOnly((v) => !v); setOffset(0); }}
            >
              仅看分歧（{stats?.disagreement ?? 0}）
            </button>
            <button
              type="button"
              className={`retry-btn${samplePlan ? " is-on" : ""}`}
              onClick={() => { setSamplePlan((v) => !v); setOffset(0); }}
            >
              抽样计划（{stats?.sampling.plan_total ?? 0}）
            </button>
          </div>
        </div>
        {samplePlan && stats && (
          <div className="label-plan">
            计划：高 {stats.sampling.high.target} 全审 · 中 {stats.sampling.medium.target} · 低 {stats.sampling.low.target}
            ｜ 已完成 {stats.sampling.plan_reviewed}/{stats.sampling.plan_total}
          </div>
        )}

        {groups.length > 0 && (
          <div className="label-batch">
            <span>按规则建议分组（需先抽查正文）：</span>
            {groups.map(([groupCategory, bucket]) => (
              <button
                key={groupCategory}
                type="button"
                className="retry-btn"
                onClick={() => batchGroup(groupCategory, bucket)}
                disabled={loading !== ""}
              >
                批量 {bucket.length} 条 → {groupCategory.slice(0, 8)}
              </button>
            ))}
          </div>
        )}

        {error && <div className="assistant-warning">{error}</div>}
        {loading === "list" && <div className="assistant-warning">加载中…</div>}

        <div className="label-list">
          {items.map((item, index) => {
            const draft = draftOf(item);
            const busy = loading === item.sample_id;
            const changed = isChanged(item, draft);
            return (
              <article
                key={item.sample_id}
                ref={(node) => { cardRefs.current[item.sample_id] = node; }}
                className={`label-card${item.priority === "高" ? " high" : ""}${index === cursor ? " active" : ""}`}
                onClick={() => setCursor(index)}
              >
                <div className="label-card-head">
                  <span className={`label-priority p-${item.priority === "高" ? "high" : item.priority === "中" ? "mid" : "low"}`}>{item.priority}</span>
                  <strong>{item.sample_id}</strong>
                  <span className="async-task-meta">归属强度 {item.strength.toFixed(2)}</span>
                  {item.disagreement && <span className="label-disagree">规则分歧</span>}
                  {item.department_issue && <span className="label-dept-issue">部门待规范</span>}
                  {item.reviewed && <span className="label-reviewed">已复核 · {item.action}</span>}
                  <button
                    type="button"
                    className="retry-btn"
                    onClick={(e) => { e.stopPropagation(); setExpanded(expanded === item.sample_id ? null : item.sample_id); }}
                  >
                    {expanded === item.sample_id ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    正文
                  </button>
                </div>
                {item.advice && <div className="label-advice">{item.advice}</div>}

                <div className="label-suggestions">
                  {item.rule_top3.length === 0 && <span className="async-task-meta">规则无建议，请人工判断</span>}
                  {item.rule_top3.map((suggestion, idx) => (
                    <button
                      key={suggestion.category}
                      type="button"
                      className={`suggest-chip${draft.category === suggestion.category ? " selected" : ""}`}
                      onClick={(e) => { e.stopPropagation(); updateDraft(item, { category: suggestion.category }); }}
                      disabled={item.reviewed}
                      title={suggestion.keywords.join("、")}
                    >
                      <b>{idx + 1}</b> {suggestion.category}
                      <span className="suggest-score">{suggestion.score}</span>
                      <em>{suggestion.keywords.slice(0, 4).join(" / ")}</em>
                    </button>
                  ))}
                </div>

                {expanded === item.sample_id && (
                  <div className="label-text">
                    {highlightText(item.text, item.rule_top3.flatMap((x) => x.keywords))}
                  </div>
                )}

                <div className="label-fields">
                  <label>
                    <span>部门</span>
                    <div className="dept-combo">
                      <input
                        value={draft.department}
                        onChange={(e) => updateDraft(item, { department: e.target.value })}
                        onFocus={() => setDeptPicker(item.sample_id)}
                        onBlur={() => setTimeout(() => setDeptPicker(null), 150)}
                        placeholder="选角色名或输入具体机关"
                        disabled={item.reviewed}
                      />
                      {deptPicker === item.sample_id && (
                        <div className="dept-menu">
                          <div className="dept-menu-group">
                            <div className="dept-menu-label">
                              角色名
                              <em>正文无具体机关时用这些</em>
                            </div>
                            {departmentOptions.roles.map((role) => (
                              <button
                                type="button"
                                key={role}
                                className={`dept-option${draft.department === role ? " active" : ""}`}
                                onMouseDown={(e) => e.preventDefault()}
                                onClick={() => {
                                  updateDraft(item, { department: role });
                                  setDeptPicker(null);
                                }}
                              >{role}</button>
                            ))}
                          </div>
                          {departmentOptions.real.length > 0 && (
                            <div className="dept-menu-group">
                              <div className="dept-menu-label">
                                真实机关名
                                <em>正文有发文机关时填这些</em>
                              </div>
                              {departmentOptions.real.map((name) => (
                                <button
                                  type="button"
                                  key={name}
                                  className={`dept-option${draft.department === name ? " active" : ""}`}
                                  onMouseDown={(e) => e.preventDefault()}
                                  onClick={() => {
                                    updateDraft(item, { department: name });
                                    setDeptPicker(null);
                                  }}
                                >{name}</button>
                              ))}
                            </div>
                          )}
                          <div className="dept-menu-foot">
                            直接输入也可以（判断不出就填「未识别部门」）
                          </div>
                        </div>
                      )}
                    </div>
                  </label>
                  <label>
                    <span>类别</span>
                    <select
                      value={draft.category}
                      onChange={(e) => updateDraft(item, { category: e.target.value })}
                      disabled={item.reviewed}
                    >
                      <option value="">请选择类别</option>
                      {(stats?.categories || []).map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </label>
                  <label className="label-reason">
                    <span>理由（可选）</span>
                    <input
                      value={draft.reason}
                      onChange={(e) => updateDraft(item, { reason: e.target.value })}
                      placeholder="如：正文是高校人才培养，应归科教人才"
                      disabled={item.reviewed}
                    />
                  </label>
                </div>
                <div className="label-actions">
                  {item.reviewed ? (
                    <button type="button" className="retry-btn" onClick={() => undo(item)} disabled={busy}>
                      <RotateCw size={14} /> 撤销复核
                    </button>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="retry-btn primary"
                        onClick={() => decide(item, "confirm")}
                        disabled={busy || changed || !draft.category}
                      >
                        <CheckCircle2 size={14} /> 确认原标
                      </button>
                      <button type="button" className="retry-btn" onClick={() => decide(item, "correct")} disabled={busy || !changed}>
                        <Save size={14} /> 保存改类
                      </button>
                      <button type="button" className="retry-btn" onClick={() => decide(item, "skip")} disabled={busy}>
                        跳过
                      </button>
                    </>
                  )}
                  {item.decision?.reason && <span className="async-task-meta">理由：{item.decision.reason}</span>}
                </div>
              </article>
            );
          })}
          {items.length === 0 && loading !== "list" && (
            <div className="empty-note">
              {status === "pending" && stats && stats.remaining === 0 ? (
                <>
                  <span>本批 {stats.total} 条已全部复核，暂无待复核样本。</span>
                  <button type="button" className="retry-btn" onClick={() => { setStatus("reviewed"); setOffset(0); }}>
                    查看已复核
                  </button>
                </>
              ) : (
                <span>没有符合条件的样本。</span>
              )}
            </div>
          )}
        </div>

        {items.length > 0 && (
          <div className="label-pager">
            <span className="async-task-meta">共 {total} 条，当前 {offset + 1}–{Math.min(offset + pageSize, total)}</span>
            <button type="button" className="retry-btn" onClick={() => setOffset(Math.max(0, offset - pageSize))} disabled={offset === 0 || loading !== ""}>
              上一页
            </button>
            <button type="button" className="retry-btn" onClick={() => setOffset(offset + pageSize)} disabled={offset + pageSize >= total || loading !== ""}>
              下一页
            </button>
          </div>
        )}
      </div>

      <aside className="label-rail">
        <div className="rail-card">
          <div className="rail-card-head">
            <strong>本次复核</strong>
            <span>{session.count} 条</span>
          </div>
          <div className="rail-kv">
            <span>平均耗时</span>
            <b>{session.count > 0 ? `${avgSeconds} 秒/条` : "—"}</b>
          </div>
          <div className="rail-kv">
            <span>整体进度</span>
            <b>{reviewedPct}%</b>
          </div>
          <div className="rail-kv">
            <span>当前筛选剩余</span>
            <b>{stats ? stats.remaining : "—"}</b>
          </div>
        </div>

        <div className="rail-card">
          <div className="rail-card-head">
            <strong>快捷键</strong>
          </div>
          <ul className="rail-keys">
            <li><kbd>J</kbd><kbd>K</kbd><span>下一条 / 上一条</span></li>
            <li><kbd>1</kbd><kbd>2</kbd><kbd>3</kbd><span>采纳规则建议</span></li>
            <li><kbd>Enter</kbd><span>确认 / 保存</span></li>
            <li><kbd>S</kbd><span>跳过</span></li>
            <li><kbd>U</kbd><span>撤销复核</span></li>
          </ul>
        </div>

        <div className="rail-card">
          <div className="rail-card-head">
            <strong>复核说明</strong>
          </div>
          <p className="rail-note">规则建议仅供参考。确认原标或保存改类后，样本才会写入金标准；部门以规范化后的名称为准。</p>
        </div>
      </aside>
    </section>
  );
}

