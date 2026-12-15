// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { AlertTriangle, ClipboardList, Inbox, Loader2, RotateCw } from "lucide-react";
import { AuthError, apiFetch } from "../../api/client";
import type { QualityMetrics, ScheduleResponse, StatsResponse } from "../../shared/types";
import { Metric } from "../../shared/ui";

export function ReviewScheduling({ token, platformWideStats, onAuthError }: {
  token: string;
  // 由 shared/capabilities.ts 注入。统计口径与正文片段的真实隔离在后端，
  // 这里只决定提示文案与表头，不在页内重复判角色。
  platformWideStats: boolean;
  onAuthError: () => void;
}) {
  // 管理员/复核员看全库；其余角色只看自己上传的批次，且拿不到调度队列里的材料正文。
  // 业务端目前已收起本页入口（见 capabilities.ts），下面这个分支为将来接真实任务库、
  // 重新向业务人员开放调度视图而保留，不是死代码误留。
  const isAuditor = platformWideStats;
  const [schedule, setSchedule] = React.useState<ScheduleResponse | null>(null);
  const [stats, setStats] = React.useState<StatsResponse | null>(null);
  const [quality, setQuality] = React.useState<QualityMetrics | null>(null);
  const [activeScenario, setActiveScenario] = React.useState("");
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState("");
  const [reloadKey, setReloadKey] = React.useState(0);

  React.useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      apiFetch<ScheduleResponse>("/api/review-schedule", token),
      apiFetch<StatsResponse>("/api/jobs/stats", token),
      apiFetch<QualityMetrics>("/api/quality/metrics", token)
    ])
      .then(([scheduleData, statsData, qualityData]) => {
        if (cancelled) return;
        setSchedule(scheduleData);
        setStats(statsData);
        setQuality(qualityData);
        setActiveScenario(scheduleData.scenarios[0]?.scenario ?? "");
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof AuthError) onAuthError();
        else setError(err instanceof Error ? err.message : "加载复核调度失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, onAuthError, reloadKey]);

  const queue = schedule ? schedule.queues[activeScenario] ?? [] : [];
  const [queueLimit, setQueueLimit] = React.useState(25);
  React.useEffect(() => {
    setQueueLimit(25);
  }, [activeScenario]);
  const visibleQueue = queue.slice(0, queueLimit);
  const activeInfo = schedule?.scenarios.find((item) => item.scenario === activeScenario) ?? null;
  const riskTotal = stats ? stats.risk_counts["高"] + stats.risk_counts["中"] + stats.risk_counts["低"] : 0;

  return (
    <section className="workspace history-panel">
      <div className="result-panel">
        {loading && (
          <div className="schedule-loading">
            <Loader2 className="spin" size={22} />
            <span>正在计算复核优先级与资源场景…</span>
          </div>
        )}
        {error && !loading && (
          <div className="state-panel" role="alert">
            <AlertTriangle size={18} />
            <div className="state-panel-body">
              <strong>复核调度暂时不可用</strong>
              <p>{error}</p>
              <p className="state-panel-hint">可稍后重新加载；若持续失败，请联系系统管理员。</p>
            </div>
            <button type="button" className="retry-btn" onClick={() => setReloadKey((key) => key + 1)}>
              <RotateCw size={14} /> 重新加载
            </button>
          </div>
        )}

        {!loading && schedule && (
          <>
            <div className="metrics metrics-wide">
              <Metric label="增量材料" value={schedule.total_materials} hint="本轮自动归档样例数" />
              <Metric label="复核候选" value={schedule.candidate_count} hint="进入人工复核池" />
              <Metric label="复核压缩率" value={`${(schedule.reduction_rate * 100).toFixed(1)}%`} hint="相对全量人工复核" />
              <Metric label="平均质量" value={schedule.avg_quality.toFixed(3)} hint="文本质量评分均值" />
              <Metric
                label="复核完成率"
                value={stats && stats.reviewable_count ? `${(stats.completion_rate * 100).toFixed(1)}%` : "-"}
                hint={stats ? `已完成 ${stats.done_count}/${stats.reviewable_count}` : "实时统计"}
              />
              <Metric
                label="待复核"
                value={stats ? stats.status_counts["待复核"] : "-"}
                hint={isAuditor ? "全平台实时数据" : "仅统计本人上传"}
              />
              {quality && quality.file_count > 0 && (
                <>
                  <Metric label="OCR 平均置信度" value={quality.mean_confidence.toFixed(3)} hint="识别文本平均置信度" />
                  <Metric
                    label="低置信块占比"
                    value={`${(quality.low_confidence_block_ratio * 100).toFixed(1)}%`}
                    hint={`${quality.low_confidence_blocks}/${quality.total_blocks} 块`}
                  />
                  <Metric label="识别不准材料" value={quality.low_confidence_files} hint="低置信块占比≥30%" />
                  <Metric label="平均处理时延" value={`${quality.avg_latency_seconds.toFixed(1)}s`} hint="OCR 任务平均耗时" />
                </>
              )}
            </div>

            <div className="schedule-note">
              <strong>调度依据</strong>
              <span>
                队列基于演示数据集计算（历史 {schedule.source.history_rows} 条 / 增量 {schedule.source.incremental_rows} 条，
                {schedule.source.model_backend} / {schedule.source.tokenizer}）；
                {isAuditor
                  ? "完成率与风险分布来自平台任务历史实时数据。"
                  : "完成率与风险分布仅统计本人上传的批次，队列不展示材料正文。"}
              </span>
            </div>

            <div className="schedule-grid">
              {schedule.scenarios.map((item) => (
                <article
                  key={item.scenario}
                  className={`scenario-card${item.scenario === activeScenario ? " active" : ""}`}
                >
                  <button
                    type="button"
                    className="scenario-card-select"
                    onClick={() => setActiveScenario(item.scenario)}
                    aria-pressed={item.scenario === activeScenario}
                    aria-label={`复核场景 ${item.scenario}`}
                  >
                    <strong>{item.scenario}</strong>
                  </button>
                  <dl>
                    <dt>每日人工工时</dt><dd>{item.max_hours ?? "-"} 小时</dd>
                    <dt>复核能力上限</dt><dd>{item.max_review_count ?? "-"} 份</dd>
                    <dt>选中 / 候选</dt><dd>{item.selected_count} / {item.candidate_count}</dd>
                    <dt>使用人工分钟</dt><dd>{item.used_minutes.toFixed(0)}</dd>
                    <dt>高优先级覆盖</dt><dd>{item.high_selected}/{item.high_total}（{(item.high_coverage * 100).toFixed(0)}%）</dd>
                    <dt>平均优先级得分</dt><dd>{item.avg_priority_score.toFixed(3)}</dd>
                  </dl>
                </article>
              ))}

              <article className="scenario-card live-card">
                <strong>实时复核进度</strong>
                {stats && (
                  <>
                    <div className="progress-bar live-progress">
                      <i style={{ width: stats.reviewable_count ? `${Math.round(stats.completion_rate * 100)}%` : "0%" }} />
                    </div>
                    <dl>
                      <dt>任务 / 文件</dt><dd>{stats.job_count} / {stats.item_count}</dd>
                      <dt>待复核</dt><dd>{stats.status_counts["待复核"]}</dd>
                      <dt>已复核 / 已归档</dt><dd>{stats.status_counts["已复核"]} / {stats.status_counts["已归档"]}</dd>
                    </dl>
                    <div className="risk-dist">
                      {(["高", "中", "低"] as const).map((level) => (
                        <div className="dist-row" key={level}>
                          <span className="dist-label">{level}风险</span>
                          <div className="dist-bar">
                            <i
                              className={`risk-fill risk-fill-${level}`}
                              style={{ width: riskTotal ? `${Math.round((stats.risk_counts[level] / riskTotal) * 100)}%` : "0%" }}
                            />
                          </div>
                          <span className="dist-count">{stats.risk_counts[level]}</span>
                        </div>
                      ))}
                    </div>
                  </>
                )}
              </article>
            </div>

            <div className="history-head">
              <div className="section-title">
                <ClipboardList size={16} />
                <span>复核优先级队列 · {activeScenario}</span>
                <b>{queue.length} 条（按优先级排序）</b>
              </div>
              <label className="queue-scenario">
                <span>场景</span>
                <select value={activeScenario} onChange={(event) => setActiveScenario(event.target.value)} aria-label="复核场景">
                  {schedule.scenarios.map((item) => (
                    <option key={item.scenario} value={item.scenario}>{item.scenario}</option>
                  ))}
                </select>
              </label>
            </div>

            {activeInfo && (
              <div className="scenario-summary-bar">
                <span>候选 {activeInfo.candidate_count} 份</span>
                <span>选中 {activeInfo.selected_count} 份</span>
                <span>人工 {activeInfo.used_minutes.toFixed(0)} 分钟（上限 {activeInfo.max_hours ?? "-"} 小时）</span>
                <span>高优先级覆盖 {(activeInfo.high_coverage * 100).toFixed(0)}%</span>
              </div>
            )}

            <p className="table-scroll-hint">左右滑动查看完整表格</p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>排名</th>
                    <th>编号</th>
                    <th>主题</th>
                    <th>优先级</th>
                    <th>得分</th>
                    <th>预计分钟</th>
                    <th>{isAuditor ? "复核原因与片段" : "复核原因"}</th>
                  </tr>
                </thead>
                <tbody>
                  {queue.length ? visibleQueue.map((item) => (
                    <tr key={`${activeScenario}-${item.doc_id}`}>
                      <td>{item.rank}</td>
                      <td><span className="code">{item.doc_id}</span></td>
                      <td>{item.topic_name}</td>
                      <td>
                        <span className={`risk risk-${item.priority_level === "高" ? "高" : item.priority_level === "中" ? "中" : "低"}`}>
                          <AlertTriangle size={13} />
                          {item.priority_level}
                        </span>
                      </td>
                      <td>{item.priority_score.toFixed(3)}<small>强度 {item.membership_strength.toFixed(3)} / 边际 {item.membership_margin.toFixed(3)}</small></td>
                      <td>{item.review_minutes.toFixed(0)}</td>
                      <td className="reason">
                        {item.review_reason}
                        {item.content_preview && <small>{item.content_preview}</small>}
                      </td>
                    </tr>
                  )) : (
                    <tr>
                      <td className="empty-table" colSpan={7}>
                        <Inbox size={28} />
                        <strong>该场景暂无复核队列</strong>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            {queue.length > queueLimit && (
              <div className="queue-more">
                <span>已显示 {visibleQueue.length} / {queue.length} 条</span>
                <button type="button" className="retry-btn" onClick={() => setQueueLimit((limit) => limit + 25)}>
                  再显示 25 条
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}

