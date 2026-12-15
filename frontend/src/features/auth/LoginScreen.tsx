import React from "react";
import { Loader2, ShieldCheck, UserCheck, UserPlus } from "lucide-react";
import { anonymousFetch } from "../../api/client";
import type { SessionUser, SoftwareInfo } from "../../shared/types";
import { AuthShell } from "./AuthShell";
import { RegisterPanel } from "./RegisterPanel";
import { RegisterStatusPanel } from "./RegisterStatusPanel";

type Mode = "login" | "register" | "status";

type LoginResponse = {
  token: string;
  username: string;
  role: string;
  role_label: string;
  must_change_password?: boolean;
};

export function LoginScreen({ software, onLogin }: {
  software: SoftwareInfo | null;
  onLogin: (token: string, user: SessionUser) => void;
}) {
  const [mode, setMode] = React.useState<Mode>("login");
  // 账号输入框同时接受「账号名」与「注册手机号」——后端按形态自动识别，
  // 前端不做类型切换，少一个选择就少一道卡住人的坎。
  const [identifier, setIdentifier] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [error, setError] = React.useState("");
  const [loading, setLoading] = React.useState(false);
  // 从「申请账号」提交成功后跳到查询页时带上的手机号
  const [queryPhone, setQueryPhone] = React.useState("");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!identifier.trim() || !password) {
      setError("请输入账号（或手机号）和密码");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const body = await anonymousFetch<LoginResponse>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: identifier.trim(), password }),
      });
      onLogin(body.token, {
        username: body.username,
        role: body.role,
        role_label: body.role_label,
        must_change_password: Boolean(body.must_change_password),
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  }

  const kicker = mode === "login"
    ? "SECURE ACCESS"
    : mode === "register"
      ? "ACCOUNT REQUEST"
      : "REQUEST STATUS";

  return (
    <AuthShell
      software={software}
      eyebrow="可解释的自动化边界"
      title={
        <>
          <span className="auth-line"><span>让每一份材料</span></span>
          <span className="auth-line"><span>都<em>有迹可循</em></span></span>
        </>
      }
      enSub="Every conclusion, backed by evidence."
      caps={[
        { index: "01 / INGEST", label: "多格式统一接入" },
        { index: "02 / EXPLAIN", label: "结论可解释" },
        { index: "03 / REVIEW", label: "复核可追溯" },
        { index: "04 / ASK", label: "本地模型问答" },
      ]}
      cardKicker={kicker}
    >
      {mode === "login" && (
        <form className="login-card" onSubmit={submit}>
          <div className="login-form-head">
            <span className="login-icon"><ShieldCheck size={18} /></span>
            <div>
              <h2>登录工作台</h2>
              <p>账号名或注册手机号均可登录</p>
            </div>
          </div>
          <label className="login-field">
            <span>账号 / 手机号</span>
            <input
              value={identifier}
              onChange={(event) => setIdentifier(event.target.value)}
              autoComplete="username"
              placeholder="账号名或注册手机号"
              spellCheck={false}
            />
          </label>
          <label className="login-field">
            <span>密码</span>
            <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" placeholder="请输入密码" />
          </label>
          {error && <div className="error">{error}</div>}
          <button className="primary-action" type="submit" disabled={loading}>
            {loading ? <Loader2 className="spin" size={18} /> : <UserCheck size={18} />}
            {loading ? "正在登录" : "登录"}
          </button>
          <div className="login-switch">
            <button type="button" onClick={() => { setMode("register"); setError(""); }}>
              <UserPlus size={14} />
              申请账号
            </button>
            <span aria-hidden="true">·</span>
            <button type="button" onClick={() => { setMode("status"); setError(""); }}>
              查询申请进度
            </button>
          </div>
          <small className="login-hint">
            账号由管理员人工审批开通；材料仅本人可见，请勿共用账号。
          </small>
        </form>
      )}
      {mode === "register" && (
        <RegisterPanel
          onBack={() => setMode("login")}
          // 把刚填的手机号带过去，申请人不必再输一遍
          onQuery={(phone) => { setQueryPhone(phone); setMode("status"); }}
        />
      )}
      {mode === "status" && <RegisterStatusPanel initialPhone={queryPhone} onBack={() => setMode("login")} />}
    </AuthShell>
  );
}
