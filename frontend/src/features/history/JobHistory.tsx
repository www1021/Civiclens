// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { AlertTriangle, ArrowLeft, Copy, History, Inbox } from "lucide-react";
import { API_BASE, AuthError, apiFetch, downloadFile } from "../../api/client";
import { formatTime, progressPercent, relativeTime } from "../../shared/format";
import type { JobDetail, JobItem, JobSummary, SessionUser } from "../../shared/types";
import { Metric } from "../../shared/ui";

export function JobHistory({ token, user, canReview, onAuthError }: {
  token: string;
  user: SessionUser;
  // 由 shared/capabilities.ts 注入，不在页内重复判角色；后端仍对流转接口强制鉴权。
  canReview: boolean;
  onAuthError: () => void;
}) {
  const [jobs, setJobs] = React.useState<JobSummary[]>([]);
  const [detail, setDetail] = React.useState<JobDetail | null>(null);
  const [selected, setSelected] = React.useState<string[]>([]);
  const [statusFilter, setStatusFilter] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const [packaging, setPackaging] = React.useState("");
  const [copiedJobId, setCopiedJobId] = React.useState("");

  const loadJobs = React.useCallback(() => {
    apiFetch<{ jobs: JobSummary[] }>("/api/jobs", token)
      .then((data) => setJobs(data.jobs))
      .catch((err) => {
        if (err instanceof AuthError) onAuthError();
        else setError(err instanceof Error ? err.message : "加载任务失败");
      });
  }, [token, onAuthError]);

  React.useEffect(() => {
    loadJobs();
  }, [loadJobs]);

  async function openJob(jobId: string) {
    setLoading(true);
    setError("");
    setMessage("");
    setSelected([]);
    setStatusFilter("");
    try {
      const data = await apiFetch<JobDetail>(`/api/jobs/${jobId}`, token);
      setDetail(data);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "打开任务失败");
    } finally {
      setLoading(false);
    }
  }

  function closeJob() {
    setDetail(null);
    setSelected([]);
    loadJobs();
  }

  function toggleSelect(filename: string) {
    setSelected((current) => current.includes(filename)
      ? current.filter((item) => item !== filename)
      : [...current, filename]);
  }

  function toggleSelectAll(items: JobItem[]) {
    const selectable = items.map((item) => item.filename);
    setSelected((current) => current.length === selectable.length ? [] : selectable);
  }

  async function applyReview(targetStatus: string) {
    if (!detail || !selected.length) return;
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const data = await apiFetch<{ updated_count: number }>(`/api/jobs/${detail.job.job_id}/review`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filenames: selected, target_status: targetStatus })
      });
      setSelected([]);
      await openJob(detail.job.job_id);
      setMessage(data.updated_count
        ? `已将 ${data.updated_count} 个文件更新为「${targetStatus}」`
        : "所选文件当前状态不允许该流转，未做变更");
      loadJobs();
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "更新复核状态失败");
    } finally {
      setLoading(false);
    }
  }

  function downloadJob(job: JobSummary) {
    if (!job.download_url) return;
    window.location.href = `${API_BASE}${job.download_url}?token=${encodeURIComponent(token)}`;
  }

  /** 排查时需要内部 job_id（AI 助手 / 日志），主列表只展示批次编号。 */
  async function copyJobId(jobId: string) {
    try {
      await navigator.clipboard.writeText(jobId);
      setCopiedJobId(jobId);
      window.setTimeout(() => setCopiedJobId(""), 1500);
    } catch {
      setError("复制失败，请手动选中任务 ID");
    }
  }

  /** 历史任务换个整理口径：不重跑分类，直接把已有文件按格式分目录打包。 */
  async function packageJobByFormat(jobId: string, displayNo: string) {
    setPackaging(jobId);
    setError("");
    setMessage("");
    const label = displayNo || jobId;
    try {
      await downloadFile(
        `/api/jobs/${encodeURIComponent(jobId)}/package-by-format`,
        token,
        {},
        `任务${label}_按格式整理.zip`
      );
      setMessage("已按文件格式分目录打包，压缩包内含整理清单。");
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "按格式整理失败");
    } finally {
      setPackaging("");
    }
  }

  const totalFiles = jobs.reduce((sum, item) => sum + item.file_count, 0);
  const totalPending = jobs.reduce((sum, item) => sum + item.pending_count, 0);
  const totalDone = jobs.reduce((sum, item) => sum + item.done_count, 0);

  const filteredItems = detail
    ? detail.items.filter((item) => !statusFilter || item.review_status === statusFilter)
    : [];

  return (
    <section className="workspace history-panel">
      <div className="result-panel">
        <div className="metrics">
          <Metric label="任务总数" value={jobs.length} hint="累计分类任务" />
          <Metric label="文件总数" value={totalFiles} hint="已归档材料" />
          <Metric label="待复核" value={totalPending} hint="建议人工处理" />
          <Metric label="已完成" value={totalDone} hint="已复核或已归档" />
          <Metric label="当前角色" value={user.role_label} hint={user.username} />
          <Metric label="复核权限" value={canReview ? "可操作" : "仅查看"} hint="复核员与管理员可流转状态" />
        </div>

        {!detail && (
          <>
            <div className="history-head">
              <div className="section-title">
                <History size={16} />
                <span>任务历史</span>
                <b>{jobs.length}</b>
              </div>
              <button className="ghost-action" type="button" onClick={loadJobs}>刷新</button>
            </div>
            <p className="table-scroll-hint">左右滑动查看完整表格</p>
            <div className="table-wrap">
              <table className="history-table">
                <thead>
                  <tr>
                    <th>批次编号</th>
                    <th>创建时间</th>
                    <th>上传人</th>
                    <th>文件数</th>
                    <th>复核进度</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.length ? jobs.map((item) => (
                    <tr key={item.job_id}>
                      <td>
                        <span className="code" title={`内部 ID：${item.job_id}`}>
                          {item.display_no || item.job_id}
                        </span>
                      </td>
                      <td className="cell-time">{formatTime(item.created_at)}<small>{relativeTime(item.created_at)}</small></td>
                      <td>{item.uploader}</td>
                      <td>{item.file_count}</td>
                      <td className="progress-cell">
                        <div className="progress-bar">
                          <i style={{ width: progressPercent(item) }} />
                        </div>
                        <small>待复核 {item.pending_count} · 已完成 {item.done_count}</small>
                      </td>
                      <td className="user-ops">
                        <button type="button" onClick={() => openJob(item.job_id)}>查看明细</button>
                        <button type="button" onClick={() => downloadJob(item)} disabled={!item.download_url}>下载 ZIP</button>
                        <button type="button" onClick={() => packageJobByFormat(item.job_id, item.display_no)} disabled={packaging === item.job_id}>
                          {packaging === item.job_id ? "打包中…" : "按格式打包"}
                        </button>
                      </td>
                    </tr>
                  )) : (
                    <tr>
                      <td className="empty-table" colSpan={6}>
                        <Inbox size={28} />
                        <strong>暂无任务，先在「上传分类」页完成一次分类</strong>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}

        {detail && (
          <>
            <div className="history-head">
              <button className="ghost-action" type="button" onClick={closeJob}>
                <ArrowLeft size={15} /> 返回任务列表
              </button>
              <div className="section-title">
                <span>批次 {detail.job.display_no || detail.job.job_id}</span>
                <b>{detail.items.length} 个文件 · {formatTime(detail.job.created_at)} · {detail.job.uploader}</b>
              </div>
              <button className="ghost-action job-id-copy" type="button" onClick={() => copyJobId(detail.job.job_id)} title="复制内部任务 ID（排查 / AI 助手用）">
                <Copy size={14} />
                {copiedJobId === detail.job.job_id ? "已复制" : "复制内部 ID"}
              </button>
              <button className="ghost-action" type="button" onClick={() => packageJobByFormat(detail.job.job_id, detail.job.display_no)} disabled={packaging === detail.job.job_id}>
                {packaging === detail.job.job_id ? "打包中…" : "按格式打包"}
              </button>
              {canReview && (
                <div className="review-actions">
                  <button className="ghost-action" type="button" onClick={() => applyReview("已复核")} disabled={!selected.length || loading}>
                    标为已复核（{selected.length}）
                  </button>
                  <button className="ghost-action" type="button" onClick={() => applyReview("已归档")} disabled={!selected.length || loading}>
                    标为已归档（{selected.length}）
                  </button>
                </div>
              )}
            </div>

            <div className="filters history-filters">
              <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
                <option value="">全部状态</option>
                {["无需复核", "待复核", "已复核", "已归档"].map((item) => <option key={item} value={item}>{item}</option>)}
              </select>
              <label className="check-filter">
                <input
                  type="checkbox"
                  checked={selected.length === filteredItems.length && filteredItems.length > 0}
                  onChange={() => toggleSelectAll(filteredItems)}
                />
                全选当前列表
              </label>
            </div>

            <p className="table-scroll-hint">左右滑动查看完整表格</p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th> </th>
                    <th>文件名</th>
                    <th>部门</th>
                    <th>分类号</th>
                    <th>类别</th>
                    <th>风险</th>
                    <th>复核状态</th>
                    <th>复核人 / 时间</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.length ? filteredItems.map((item) => (
                    <tr key={item.filename}>
                      <td>
                        <input
                          type="checkbox"
                          checked={selected.includes(item.filename)}
                          onChange={() => toggleSelect(item.filename)}
                          aria-label={`选择 ${item.filename}`}
                        />
                      </td>
                      <td><strong>{item.filename}</strong></td>
                      <td>{item.department || "-"}</td>
                      <td><span className="code">{item.classification_code}</span></td>
                      <td>{item.topic_name || "-"}</td>
                      <td>
                        <span className={`risk risk-${item.risk_level || "低"}`}>
                          <AlertTriangle size={13} />
                          {item.risk_level || "低"}
                        </span>
                      </td>
                      <td><span className={`review-status status-${item.review_status}`}>{item.review_status}</span></td>
                      <td>
                        {item.reviewer || "-"}
                        <small>{item.reviewed_at ? formatTime(item.reviewed_at) : ""}</small>
                      </td>
                    </tr>
                  )) : (
                    <tr>
                      <td className="empty-table" colSpan={8}>
                        <Inbox size={28} />
                        <strong>该状态下暂无文件</strong>
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}

        {message && <div className="save-tip">{message}</div>}
        {error && <div className="error">{error}</div>}
      </div>
    </section>
  );
}

