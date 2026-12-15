import React from "react";
import { KeyRound, Loader2, LogOut, ShieldCheck } from "lucide-react";
import { apiFetch } from "../../api/client";
import type { SessionUser, SoftwareInfo } from "../../shared/types";
import { AuthShell } from "./AuthShell";

type ChangeResponse = { token: string; username: string; must_change_password: boolean; message: string };

/**
 * 首次登录强制改密。
 *
 * 服务端对「未改密」状态有硬校验（只放行 me / change-password / logout），
 * 这里只是把它呈现出来——不是靠前端跳转来当门禁。
 *
 * 不再要求输入初始密码：用户刚刚用它登录过，而且那串 12 位随机码是系统生成的
 * （多数人靠复制粘贴，还常带空格），再抄一遍只会制造「原密码不正确」的挫败。
 * 免校验的条件由服务端 `must_change_password` 判定，前端不参与决策。
 */
export function ChangePasswordScreen({
  token,
  user,
  software,
  onDone,
  onLogout,
}: {
  token: string;
  user: SessionUser;
  software: SoftwareInfo | null;
  onDone: (token: string) => void;
  onLogout: () => void;
}) {
  const [newPassword, setNewPassword] = React.useState("");
  const [confirmPassword, setConfirmPassword] = React.useState("");
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    if (!newPassword) {
      setError("请输入新密码");
      return;
    }
    if (newPassword.length < 6) {
      setError("新密码至少 6 位");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致");
      return;
    }
    setBusy(true);
    try {
      const body = await apiFetch<ChangeResponse>("/api/auth/change-password", token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ new_password: newPassword }),
      });
      onDone(body.token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell
      software={software}
      eyebrow="首次登录 · 安全校验"
      title={
        <>
          <span className="auth-line"><span>先换掉初始密码</span></span>
          <span className="auth-line"><span>再<em>进入工作台</em></span></span>
        </>
      }
      enSub="Set your own password before you continue."
      caps={[
        { index: "01 / ROTATE", label: "改密后其他设备的登录状态立即失效" },
        { index: "02 / PRIVATE", label: "新密码不出现在日志或界面" },
        { index: "03 / OFFLINE", label: "忘记密码由管理员重置，不发短信" },
      ]}
      cardKicker="FIRST LOGIN · PASSWORD REQUIRED"
    >
      <form className="login-card" onSubmit={submit}>
        <div className="login-form-head">
          <span className="login-icon"><ShieldCheck size={18} /></span>
          <div>
            <h2>设置新密码</h2>
            <p>{user.username} · 首次登录必须修改</p>
          </div>
        </div>
        <p className="login-note">
          你已用初始密码登录，这里直接设置自己的新密码即可。
        </p>
        <label className="login-field">
          <span>新密码</span>
          <input
            type="password"
            value={newPassword}
            onChange={(event) => setNewPassword(event.target.value)}
            autoComplete="new-password"
            placeholder="至少 6 位"
          />
        </label>
        <label className="login-field">
          <span>确认新密码</span>
          <input
            type="password"
            value={confirmPassword}
            onChange={(event) => setConfirmPassword(event.target.value)}
            autoComplete="new-password"
            placeholder="再输入一次"
          />
        </label>
        {error && <div className="error">{error}</div>}
        <button className="primary-action" type="submit" disabled={busy}>
          {busy ? <Loader2 className="spin" size={18} /> : <KeyRound size={18} />}
          {busy ? "正在保存" : "保存并进入工作台"}
        </button>
        <div className="login-switch">
          <button type="button" onClick={onLogout}>
            <LogOut size={14} />
            退出登录
          </button>
        </div>
        <small className="login-hint">建议使用不易被猜到的组合，不要与其他系统共用同一密码。</small>
      </form>
    </AuthShell>
  );
}
