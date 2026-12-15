// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { X } from "lucide-react";
import { apiFetch } from "../../api/client";
import { formatTime } from "../../shared/format";
import type { RegistrationApplication, UserRecord } from "../../shared/types";
import { useDialog } from "../../shared/ui";
import { AuditLogPanel } from "./AuditLogPanel";
import { RegistrationQueue } from "./RegistrationQueue";

type Tab = "accounts" | "registrations" | "audit";

export function UserDialog({ token, currentUsername, onAuthError, onClose }: {
  token: string;
  /** 当前登录的管理员：不允许停用自己，否则会把自己锁在系统外 */
  currentUsername: string;
  onAuthError: () => void;
  onClose: () => void;
}) {
  const dialogRef = useDialog(onClose);
  const [tab, setTab] = React.useState<Tab>("accounts");
  const [users, setUsers] = React.useState<UserRecord[]>([]);
  const [pending, setPending] = React.useState(0);
  const [username, setUsername] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [role, setRole] = React.useState("operator");
  const [message, setMessage] = React.useState("");
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);

  const reload = React.useCallback(() => {
    apiFetch<{ users: UserRecord[] }>("/api/users", token)
      .then((data) => setUsers(data.users))
      .catch(() => setUsers([]));
  }, [token]);

  React.useEffect(() => {
    reload();
  }, [reload]);

  // 打开弹窗就把待审数量拿到，让「待审申请」这个入口自带徽标，不用点进去才发现
  React.useEffect(() => {
    apiFetch<{ registrations: RegistrationApplication[] }>("/api/admin/registrations?status=pending", token)
      .then((data) => setPending(data.registrations.length))
      .catch(() => setPending(0));
  }, [token]);

  async function createUser() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const created = await apiFetch<UserRecord>("/api/users", token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, role })
      });
      setMessage(`已创建用户 ${created.username}（${created.role_label}）`);
      setUsername("");
      setPassword("");
      reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建失败");
    } finally {
      setBusy(false);
    }
  }

  async function resetPassword(target: string) {
    const next = window.prompt(`为用户 ${target} 设置新密码（至少 6 位）：`);
    if (!next) return;
    try {
      await apiFetch(`/api/users/${encodeURIComponent(target)}/password`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: next })
      });
      setMessage(`已重置 ${target} 的密码`);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "重置失败");
    }
  }

  async function toggleStatus(target: UserRecord) {
    const next = target.status === "active" ? "disabled" : "active";
    if (
      next === "disabled" &&
      !window.confirm(
        `确认停用 ${target.username}？\n停用后该账号立即退出登录且无法再登录；任务记录与审计留痕保留，可随时重新启用。`
      )
    ) {
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await apiFetch(`/api/users/${encodeURIComponent(target.username)}/status`, token, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: next })
      });
      setMessage(next === "active" ? `已启用 ${target.username}` : `已停用 ${target.username}`);
      reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }

  async function removeUser(target: string) {
    if (!window.confirm(`确认删除用户 ${target}？`)) return;
    try {
      await apiFetch(`/api/users/${encodeURIComponent(target)}`, token, { method: "DELETE" });
      setMessage(`已删除用户 ${target}`);
      setError("");
      reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败");
    }
  }

  return (
    <div className="modal-mask" onClick={onClose}>
      <div ref={dialogRef} className="modal-card modal-wide" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-label="用户管理">
        <div className="modal-head">
          <strong>用户管理</strong>
          <button type="button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
        </div>

        <div className="modal-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "accounts"}
            className={tab === "accounts" ? "active" : ""}
            onClick={() => setTab("accounts")}
          >
            账号管理
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "registrations"}
            className={tab === "registrations" ? "active" : ""}
            onClick={() => setTab("registrations")}
          >
            待审申请
            {pending > 0 && <span className="count-badge">{pending}</span>}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "audit"}
            className={tab === "audit" ? "active" : ""}
            onClick={() => setTab("audit")}
          >
            登录记录
          </button>
        </div>

        <div className="modal-body">
        {tab === "accounts" ? (
          <div className="user-panel">
            <div className="user-create">
              <input value={username} onChange={(event) => setUsername(event.target.value)} placeholder="账号（中文或字母）" aria-label="新用户名" maxLength={32} />
              <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} placeholder="初始密码（至少6位）" aria-label="初始密码" />
              <select value={role} onChange={(event) => setRole(event.target.value)} aria-label="角色">
                <option value="operator">业务人员</option>
                <option value="reviewer">复核员</option>
                <option value="admin">管理员</option>
              </select>
              <button type="button" onClick={createUser} disabled={busy || !username || !password}>创建用户</button>
            </div>

            {message && <div className="save-tip">{message}</div>}
            {error && <div className="error">{error}</div>}

            <p className="table-scroll-hint user-table-hint">左右滑动查看完整表格</p>
            <div className="table-wrap user-table">
              <table>
                <thead>
                  <tr>
                    <th>用户名</th>
                    <th>状态</th>
                    <th>角色</th>
                    <th>最后登录</th>
                    <th>创建时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((item) => (
                    <tr key={item.username} className={item.status === "disabled" ? "is-disabled" : ""}>
                      <td>
                        <strong>{item.username}</strong>
                        {/* 掩码放第二行而不是加一列：表格已经很宽，
                            这一行只用来判断「该账号能否用手机号登录」 */}
                        <span className="user-phone">
                          {item.phone_masked || "未绑手机号"}
                        </span>
                      </td>
                      <td>
                        <span className={`reg-badge${item.status === "active" ? " is-ok" : ""}`}>
                          {item.status === "active" ? "启用" : "已停用"}
                        </span>
                      </td>
                      <td><span className="code">{item.role_label}</span></td>
                      <td className="cell-time">
                        {item.last_login_at ? formatTime(item.last_login_at) : <span className="never-login">从未登录</span>}
                      </td>
                      <td>{formatTime(item.created_at)}</td>
                      <td className="user-ops">
                        <button type="button" onClick={() => resetPassword(item.username)}>重置密码</button>
                        {item.username === currentUsername ? (
                          <button type="button" disabled title="不能停用当前登录的账号">停用</button>
                        ) : (
                          <button type="button" onClick={() => toggleStatus(item)} disabled={busy}>
                            {item.status === "active" ? "停用" : "启用"}
                          </button>
                        )}
                        <button type="button" onClick={() => removeUser(item.username)}>删除</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : tab === "registrations" ? (
          <RegistrationQueue token={token} onPendingChange={setPending} />
        ) : (
          <AuditLogPanel token={token} onAuthError={onAuthError} />
        )}
        </div>
      </div>
    </div>
  );
}
