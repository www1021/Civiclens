import React from "react";
import { Check, Copy, Loader2, Phone, RefreshCw, UserCheck, X } from "lucide-react";
import { apiFetch } from "../../api/client";
import { formatTime } from "../../shared/format";
import type { ApproveResult, RegistrationApplication } from "../../shared/types";

function toneOf(status: string): string {
  if (status === "approved") return "is-ok";
  if (status === "rejected") return "is-bad";
  return "is-wait";
}

/**
 * 注册审批队列（仅管理员）。
 *
 * 「注册」与「授权」分离：这里批准才真正建号。初始密码在本页展示给管理员，
 * 同时以密文随申请记录保存，申请人可在「查询申请进度」页输入手机号自助查看——
 * 不依赖管理员转达，管理员手机里也不必留一串密码。
 */
export function RegistrationQueue({
  token,
  onPendingChange,
}: {
  token: string;
  onPendingChange?: (count: number) => void;
}) {
  const [scope, setScope] = React.useState<"pending" | "all">("pending");
  const [rows, setRows] = React.useState<RegistrationApplication[]>([]);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  // 行内操作：哪一行正在批准 / 驳回
  const [approvingId, setApprovingId] = React.useState<number | null>(null);
  const [role, setRole] = React.useState("operator");
  const [note, setNote] = React.useState("");
  const [rejectingId, setRejectingId] = React.useState<number | null>(null);
  const [rejectNote, setRejectNote] = React.useState("");

  const [secret, setSecret] = React.useState<ApproveResult | null>(null);
  const [copied, setCopied] = React.useState(false);
  const [revealed, setRevealed] = React.useState<Record<number, string>>({});

  const load = React.useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const query = scope === "pending" ? "?status=pending" : "";
      const data = await apiFetch<{ registrations: RegistrationApplication[] }>(
        `/api/admin/registrations${query}`,
        token
      );
      setRows(data.registrations);
      onPendingChange?.(data.registrations.filter((row) => row.status === "pending").length);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载失败");
    } finally {
      setLoading(false);
    }
  }, [token, scope, onPendingChange]);

  React.useEffect(() => {
    load();
  }, [load]);

  async function approve(id: number) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await apiFetch<ApproveResult>(`/api/admin/registrations/${id}/approve`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role, note }),
      });
      setSecret(result);
      setApprovingId(null);
      setNote("");
      setRole("operator");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "审批失败");
    } finally {
      setBusy(false);
    }
  }

  async function reject(id: number) {
    if (rejectNote.trim().length < 2) {
      setError("请填写驳回理由（至少 2 个字），申请人会看到它");
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await apiFetch(`/api/admin/registrations/${id}/reject`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ note: rejectNote.trim() }),
      });
      setMessage("已驳回，申请人凭手机号查询即可看到理由");
      setRejectingId(null);
      setRejectNote("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "驳回失败");
    } finally {
      setBusy(false);
    }
  }

  async function revealPhone(id: number) {
    setError("");
    try {
      const data = await apiFetch<{ phone: string }>(`/api/admin/registrations/${id}/phone`, token, {
        method: "POST",
      });
      setRevealed((prev) => ({ ...prev, [id]: data.phone }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法查看手机号");
    }
  }

  async function copySecret() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret.initial_password);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setError("当前浏览器不允许自动复制，请手动选中初始密码复制");
    }
  }

  return (
    <div className="reg-panel">
      <div className="reg-toolbar">
        <div className="reg-scope" role="group" aria-label="筛选">
          <button type="button" className={scope === "pending" ? "active" : ""} onClick={() => setScope("pending")}>
            待审批
          </button>
          <button type="button" className={scope === "all" ? "active" : ""} onClick={() => setScope("all")}>
            全部申请
          </button>
        </div>
        <button type="button" className="reg-refresh" onClick={load} disabled={loading}>
          {loading ? <Loader2 className="spin" size={13} /> : <RefreshCw size={13} />}
          刷新
        </button>
      </div>

      {secret && (
        <div className="reg-secret">
          <div className="reg-secret-head">
            <UserCheck size={15} />
            <strong>已开通 {secret.username}（{secret.role_label}）</strong>
          </div>
          <p className="reg-secret-note">
            对方可在「查询申请进度」页输入申请时的手机号自行查看这串密码，不必打电话告知；
            首次登录必须修改。
          </p>
          <div className="reg-secret-value">
            <code>{secret.initial_password}</code>
            <button type="button" onClick={copySecret}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
              {copied ? "已复制" : "复制"}
            </button>
          </div>
          <button type="button" className="reg-secret-close" onClick={() => setSecret(null)}>
            我已记录，关闭
          </button>
        </div>
      )}

      {message && <div className="save-tip">{message}</div>}
      {error && <div className="error">{error}</div>}

      {rows.length === 0 && !loading ? (
        <p className="reg-empty">{scope === "pending" ? "没有待审批的申请。" : "还没有人提交申请。"}</p>
      ) : (
        <>
          <p className="table-scroll-hint user-table-hint">左右滑动查看完整表格</p>
          <div className="table-wrap user-table reg-table">
            <table>
              <thead>
                <tr>
                  <th>受理号</th>
                  <th>申请人</th>
                  <th>部门 / 工号</th>
                  <th>手机号</th>
                  <th>提交时间</th>
                  <th>操作 / 处理结果</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <React.Fragment key={row.id}>
                    <tr>
                      <td>
                        <code className="code">{row.request_no}</code>
                        {row.status !== "pending" && (
                          <span className={`reg-badge ${toneOf(row.status)}`}>{row.status_label}</span>
                        )}
                      </td>
                      <td>
                        <strong>{row.real_name}</strong>
                        <small className="reg-sub">{row.username}</small>
                        {row.reason && <small className="reg-sub reg-reason" title={row.reason}>{row.reason}</small>}
                      </td>
                      <td>
                        {row.department || "-"}
                        {row.employee_no && <small className="reg-sub">工号 {row.employee_no}</small>}
                      </td>
                      <td>
                        <span className="mono">{revealed[row.id] ?? row.phone_masked ?? "-"}</span>
                        {row.status === "pending" && !revealed[row.id] && (
                          <button type="button" className="reg-link" onClick={() => revealPhone(row.id)}>
                            <Phone size={12} />
                            核验
                          </button>
                        )}
                      </td>
                      <td className="cell-time">
                        {formatTime(row.submitted_at)}
                        {row.decided_by && <small className="reg-sub">{row.decided_by} 处理</small>}
                      </td>
                      <td className="user-ops">
                        {row.status === "pending" ? (
                          <>
                            <button
                              type="button"
                              onClick={() => {
                                setApprovingId(row.id);
                                setRejectingId(null);
                                setError("");
                              }}
                            >
                              批准
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setRejectingId(row.id);
                                setApprovingId(null);
                                setError("");
                              }}
                            >
                              驳回
                            </button>
                          </>
                        ) : (
                          <span className="reg-sub">{row.decision_note || "-"}</span>
                        )}
                      </td>
                    </tr>

                    {approvingId === row.id && (
                      <tr className="reg-inline-row">
                        <td colSpan={6}>
                          <div className="reg-inline">
                            <span className="reg-inline-label">批准 {row.real_name}，角色</span>
                            <select value={role} onChange={(event) => setRole(event.target.value)} aria-label="授予角色">
                              <option value="operator">业务人员</option>
                              <option value="reviewer">复核员</option>
                              <option value="admin">管理员</option>
                            </select>
                            <input
                              value={note}
                              onChange={(event) => setNote(event.target.value)}
                              placeholder="备注（选填，仅内部可见）"
                              aria-label="审批备注"
                            />
                            <button type="button" className="reg-confirm" onClick={() => approve(row.id)} disabled={busy}>
                              {busy ? <Loader2 className="spin" size={13} /> : <Check size={13} />}
                              确认开通
                            </button>
                            <button type="button" onClick={() => setApprovingId(null)} disabled={busy}>
                              <X size={13} />
                              取消
                            </button>
                          </div>
                        </td>
                      </tr>
                    )}

                    {rejectingId === row.id && (
                      <tr className="reg-inline-row">
                        <td colSpan={6}>
                          <div className="reg-inline">
                            <span className="reg-inline-label">驳回理由（申请人可见）</span>
                            <input
                              value={rejectNote}
                              onChange={(event) => setRejectNote(event.target.value)}
                              placeholder="如：工号与部门无法核对"
                              aria-label="驳回理由"
                              autoFocus
                            />
                            <button type="button" className="reg-confirm" onClick={() => reject(row.id)} disabled={busy}>
                              {busy ? <Loader2 className="spin" size={13} /> : <Check size={13} />}
                              确认驳回
                            </button>
                            <button type="button" onClick={() => setRejectingId(null)} disabled={busy}>
                              <X size={13} />
                              取消
                            </button>
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
