import React from "react";
import { ArrowLeft, Check, Loader2, Send, ShieldCheck } from "lucide-react";
import { anonymousFetch } from "../../api/client";
import type { RegistrationSubmitResult } from "../../shared/types";

const PHONE_RE = /^1[3-9]\d{9}$/;

/**
 * 注册申请：只提交申请单，不创建账号，因此这里没有密码字段。
 *
 * 提交成功后**不显示任何编号**——申请人不需要它：查进度靠手机号，登录靠账号，
 * 多给一串随机码只会让人怀疑「是不是得抄下来、丢了怎么办」。
 */
export function RegisterPanel({
  onBack,
  onQuery,
}: {
  onBack: () => void;
  onQuery: (phone: string) => void;
}) {
  const [form, setForm] = React.useState({
    username: "",
    real_name: "",
    department: "",
    employee_no: "",
    phone: "",
    reason: "",
  });
  const [result, setResult] = React.useState<RegistrationSubmitResult | null>(null);
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);

  function update(key: keyof typeof form, value: string) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    if (!form.username || !form.real_name || !form.department || !form.phone) {
      setError("请填写账号、姓名、部门与手机号");
      return;
    }
    if (!PHONE_RE.test(form.phone.trim())) {
      setError("请输入 11 位中国大陆手机号");
      return;
    }
    setBusy(true);
    try {
      const body = await anonymousFetch<RegistrationSubmitResult>("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          username: form.username.trim(),
          real_name: form.real_name.trim(),
          employee_no: form.employee_no.trim(),
          department: form.department.trim(),
          phone: form.phone.trim(),
          reason: form.reason.trim(),
        }),
      });
      setResult(body);
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交失败");
    } finally {
      setBusy(false);
    }
  }

  if (result) {
    return (
      <div className="login-card login-card-wide">
        <div className="login-form-head">
          <span className="login-icon login-icon-ok"><Check size={18} /></span>
          <div>
            <h2>申请已提交</h2>
            <p>等待管理员审批，审批通过后才能登录</p>
          </div>
        </div>

        <p className="submit-note">
          记住申请时填写的手机号就够了——审批结果和初始密码都在「查询申请进度」里，
          输入手机号就能看到。
          <br />
          审批通过后，用账号 + 这串初始密码登录，系统会要求你立即设置自己的新密码。
        </p>

        <button className="primary-action" type="button" onClick={() => onQuery(form.phone.trim())}>
          <ShieldCheck size={18} />
          查询申请进度
        </button>
        <button className="secondary-action" type="button" onClick={onBack}>
          <ArrowLeft size={16} />
          返回登录
        </button>
      </div>
    );
  }

  return (
    <form className="login-card login-card-wide" onSubmit={submit}>
      <div className="login-form-head">
        <span className="login-icon"><Send size={17} /></span>
        <div>
          <h2>申请账号</h2>
          <p>提交后由管理员核实身份并开通</p>
        </div>
      </div>

      <div className="login-field-grid">
        <label className="login-field">
          <span>账号</span>
          <input
            value={form.username}
            onChange={(event) => update("username", event.target.value)}
            placeholder="中文或字母开头"
            autoComplete="username"
            maxLength={32}
          />
        </label>
        <label className="login-field">
          <span>姓名</span>
          <input value={form.real_name} onChange={(event) => update("real_name", event.target.value)} placeholder="真实姓名" />
        </label>
      </div>

      <div className="login-field-grid">
        <label className="login-field">
          <span>所属部门</span>
          <input value={form.department} onChange={(event) => update("department", event.target.value)} placeholder="如：科技局" />
        </label>
        <label className="login-field">
          <span>工号（选填）</span>
          <input value={form.employee_no} onChange={(event) => update("employee_no", event.target.value)} placeholder="用于核验" />
        </label>
      </div>

      <label className="login-field">
        <span>手机号</span>
        <input
          value={form.phone}
          onChange={(event) => update("phone", event.target.value)}
          placeholder="11 位手机号"
          inputMode="numeric"
          autoComplete="tel"
        />
      </label>

      <label className="login-field">
        <span>申请理由（选填）</span>
        <textarea
          value={form.reason}
          onChange={(event) => update("reason", event.target.value)}
          placeholder="说明使用场景，便于管理员核对"
          rows={2}
        />
      </label>

      {error && <div className="error">{error}</div>}

      <button className="primary-action" type="submit" disabled={busy}>
        {busy ? <Loader2 className="spin" size={18} /> : <Send size={18} />}
        {busy ? "正在提交" : "提交申请"}
      </button>

      <button className="secondary-action" type="button" onClick={onBack} disabled={busy}>
        <ArrowLeft size={16} />
        返回登录
      </button>

      <small className="login-hint">
        手机号仅用于管理员核验身份，不发送短信；本系统为内网部署，开通由管理员人工审批。
      </small>
    </form>
  );
}
