import React from "react";
import { Inbox, RefreshCw, ShieldCheck } from "lucide-react";
import { AuthError, apiFetch } from "../../api/client";
import { authEventLabel, authEventTone, formatTime, relativeTime } from "../../shared/format";
import type { AuthEvent } from "../../shared/types";

/**
 * 登录与账号审计（仅管理员）。
 *
 * 数据来自 `auth_events`：只增不改，删账号也不删事件。因此这里能看到已删账号的
 * 历史行为——这正是「停用优先于删除」之外单独留审计线的意义。
 */
const EVENT_OPTIONS = [
  "login_ok",
  "login_fail",
  "register",
  "approve",
  "reject",
  "phone_reveal",
  "password_change",
  "password_reset",
  "create_user",
  "delete_user",
  "enable",
  "disable",
];

export function AuditLogPanel({ token, onAuthError }: {
  token: string;
  onAuthError: () => void;
}) {
  const [rows, setRows] = React.useState<AuthEvent[]>([]);
  const [event, setEvent] = React.useState("");
  const [usernameInput, setUsernameInput] = React.useState("");
  /** 已提交的用户名条件：输入框改动不立即请求，点「查询」才生效 */
  const [usernameQuery, setUsernameQuery] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState("");
  const [reloadKey, setReloadKey] = React.useState(0);

  React.useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    const params = new URLSearchParams({ limit: "200" });
    if (event) params.set("event", event);
    if (usernameQuery) params.set("username", usernameQuery);
    apiFetch<{ events: AuthEvent[]; count: number }>(`/api/admin/auth-events?${params.toString()}`, token)
      .then((data) => {
        if (!cancelled) setRows(data.events);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof AuthError) onAuthError();
        else setError(err instanceof Error ? err.message : "加载审计记录失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, event, usernameQuery, reloadKey, onAuthError]);

  const failCount = rows.filter((row) => row.event === "login_fail").length;

  return (
    // 必须是单一根节点：弹窗按 flex 子项排布，fragment 会让四个块各自被压缩、
    // 各自溢出滚动，筛选栏就被压成半行、表头再贴上去，看起来像重叠。
    <div className="audit-panel">
      <div className="audit-note">
        <ShieldCheck size={14} />
        <span>
          认证与账号操作全程留痕，记录只增不改；删除账号也不会删除其历史事件。
          当前显示最近 {rows.length} 条，其中登录失败 {failCount} 条。
        </span>
      </div>

      <div className="filters history-filters audit-filters">
        <label className="audit-filter">
          <span>事件</span>
          <select
            value={event}
            onChange={(e) => setEvent(e.target.value)}
            aria-label="按事件类型筛选"
          >
            <option value="">全部事件</option>
            {EVENT_OPTIONS.map((item) => (
              <option key={item} value={item}>{authEventLabel(item)}</option>
            ))}
          </select>
        </label>
        <input
          value={usernameInput}
          onChange={(e) => setUsernameInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") setUsernameQuery(usernameInput.trim());
          }}
          placeholder="按账号筛选（回车查询）"
          aria-label="按账号筛选"
        />
        <button
          type="button"
          className="ghost-action"
          onClick={() => setUsernameQuery(usernameInput.trim())}
        >
          查询
        </button>
        <button
          type="button"
          className="ghost-action"
          onClick={() => setReloadKey((key) => key + 1)}
          disabled={loading}
        >
          <RefreshCw size={14} className={loading ? "spin" : undefined} /> 刷新
        </button>
      </div>

      {error && <div className="error">{error}</div>}

      <p className="table-scroll-hint">左右滑动查看完整表格</p>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>事件</th>
              <th>账号</th>
              <th>操作者</th>
              <th>来源 IP</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            {rows.length ? rows.map((row, index) => (
              <tr key={`${row.at}-${row.event}-${row.username}-${index}`}>
                <td className="cell-time">
                  {formatTime(row.at)}
                  <small>{relativeTime(row.at)}</small>
                </td>
                <td>
                  <span className={`reg-badge is-${authEventTone(row.event) === "bad" ? "bad" : authEventTone(row.event) === "warn" ? "wait" : "ok"}`}>
                    {authEventLabel(row.event)}
                  </span>
                </td>
                <td><strong>{row.username || "-"}</strong></td>
                <td>{row.actor && row.actor !== row.username ? row.actor : "-"}</td>
                <td><span className="code">{row.ip || "-"}</span></td>
                <td className="audit-detail">{row.detail || "-"}</td>
              </tr>
            )) : (
              <tr>
                <td className="empty-table" colSpan={6}>
                  <Inbox size={28} />
                  <strong>{loading ? "正在加载审计记录…" : "暂无符合条件的记录"}</strong>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
