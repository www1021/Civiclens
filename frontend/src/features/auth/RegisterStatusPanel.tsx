import React from "react";
import { ArrowLeft, Loader2, Search } from "lucide-react";
import { anonymousFetch } from "../../api/client";
import { formatTime } from "../../shared/format";
import type { RegistrationStatusResult } from "../../shared/types";

const PHONE_RE = /^1[3-9]\d{9}$/;

/** 状态 → 徽标语气。approved/rejected 用现有语义色，pending 保持中性。 */
function toneOf(status: string): string {
  if (status === "approved") return "is-ok";
  if (status === "rejected") return "is-bad";
  return "is-wait";
}

/**
 * 查询申请进度：只凭手机号。
 *
 * 用手机号而不是受理号，是因为受理号是一串随机码，用户抄不下也记不住，
 * 最后还是要打电话问；手机号本身就在脑子里。审批通过后这里直接给出初始
 * 密码——不用再输「后四位」，少一步就少一个卡住人的地方。
 */
export function RegisterStatusPanel({ onBack, initialPhone = "" }: { onBack: () => void; initialPhone?: string }) {
  const [phone, setPhone] = React.useState(initialPhone);
  const [result, setResult] = React.useState<RegistrationStatusResult | null>(null);
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [copyTip, setCopyTip] = React.useState("");

  async function runQuery(raw: string) {
    const value = raw.trim().replace(/[\s-]/g, "");
    setError("");
    setCopyTip("");
    setResult(null);
    if (!value) {
      setError("请输入申请时填写的手机号");
      return;
    }
    if (!PHONE_RE.test(value)) {
      setError("请输入 11 位中国大陆手机号");
      return;
    }
    setBusy(true);
    try {
      setResult(await anonymousFetch<RegistrationStatusResult>(`/api/auth/register-status?phone=${value}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : "查询失败");
    } finally {
      setBusy(false);
    }
  }

  async function copyPassword() {
    const value = result?.initial_password;
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      setCopyTip("已复制");
    } catch {
      // 内网 http 下 clipboard 可能被浏览器禁用，退回手抄
      setCopyTip("请手动选中复制");
    }
    window.setTimeout(() => setCopyTip(""), 2200);
  }

  return (
    <form
      className="login-card"
      onSubmit={(event) => {
        event.preventDefault();
        void runQuery(phone);
      }}
    >
      <div className="login-form-head">
        <span className="login-icon"><Search size={17} /></span>
        <div>
          <h2>查询申请进度</h2>
          <p>输入申请时填写的手机号</p>
        </div>
      </div>

      <label className="login-field">
        <span>手机号</span>
        <input
          value={phone}
          onChange={(event) => setPhone(event.target.value)}
          placeholder="11 位手机号"
          inputMode="numeric"
          autoComplete="tel"
          className="mono"
        />
      </label>

      {result && (
        <div className="reg-status">
          <div className="reg-status-head">
            <span className="reg-status-label">申请状态</span>
            <span className={`reg-badge ${toneOf(result.status)}`}>{result.status_label}</span>
          </div>
          <dl className="reg-status-meta">
            <dt>提交时间</dt>
            <dd>{formatTime(result.submitted_at)}</dd>
            {result.decided_at && (
              <>
                <dt>处理时间</dt>
                <dd>{formatTime(result.decided_at)}</dd>
              </>
            )}
            {result.status === "rejected" && result.decision_note && (
              <>
                <dt>驳回理由</dt>
                <dd className="reg-status-reason">{result.decision_note}</dd>
              </>
            )}
          </dl>
          {result.status === "pending" && (
            <p className="reg-status-hint">管理员尚未处理。审批通过后这里会显示你的初始密码。</p>
          )}
          {result.status === "approved" && (
            <div className="reg-password">
              {result.initial_password ? (
                <>
                  <span className="reg-password-label">初始密码</span>
                  <div className="reg-password-row">
                    <code className="reg-password-value">{result.initial_password}</code>
                    <button type="button" className="reg-password-copy" onClick={copyPassword}>
                      {copyTip || "复制"}
                    </button>
                  </div>
                  <p className="reg-password-hint">
                    用账号 + 这串密码登录，系统会立即要求你设置自己的新密码。
                    这串密码只用于首次登录，不要转发给其他人。
                  </p>
                </>
              ) : (
                <p className="reg-status-hint">{result.password_hint}</p>
              )}
            </div>
          )}
        </div>
      )}

      {error && <div className="error">{error}</div>}

      <button className="primary-action" type="submit" disabled={busy}>
        {busy ? <Loader2 className="spin" size={18} /> : <Search size={18} />}
        {busy ? "正在查询" : "查询"}
      </button>
      <button className="secondary-action" type="button" onClick={onBack}>
        <ArrowLeft size={16} />
        返回登录
      </button>

      <small className="login-hint">手机号只用于匹配你的申请记录，不会发送短信或对外展示。</small>
    </form>
  );
}
