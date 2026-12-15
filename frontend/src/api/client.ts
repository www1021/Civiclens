// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。

export const API_BASE = import.meta.env.VITE_API_BASE ?? "";
export const TOKEN_KEY = "civiclens_token";

export class AuthError extends Error {
  constructor() {
    super("登录状态失效");
  }
}

/** FastAPI 的 detail 可能是字符串，也可能是 422 的校验错误数组，统一取一句人话。 */
function detailOf(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: string } | undefined;
    if (first?.msg) return String(first.msg);
  }
  return fallback;
}

export async function apiFetch<T>(path: string, token: string | null, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { ...((init?.headers as Record<string, string>) ?? {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (response.status === 401) throw new AuthError();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(detailOf(body, `请求失败：${response.status}`));
  }
  return response.json();
}

/**
 * 匿名请求（登录、注册、查进度）。
 *
 * 与 ``apiFetch`` 的区别只有一个：**401 不当作「登录态失效」**——登录失败
 * 本来就该把「账号或密码错误」显示出来，而不是触发登出逻辑。
 */
export async function anonymousFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string>) ?? {}),
  };
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(detailOf(body, fallbackFor(response.status)));
  return body as T;
}

function fallbackFor(status: number): string {
  if (status === 429) return "操作太频繁，请稍后再试";
  if (status === 403) return "当前状态不允许该操作";
  if (status === 404) return "没有找到对应记录";
  if (status === 409) return "该记录已存在或已被处理";
  return `请求失败：${status}`;
}

export function withToken(url: string | null, token: string): string {
  if (!url) return "";
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(token)}`;
}

/**
 * 下载二进制响应（ZIP / xlsx / 图片）：带 token、解析 content-disposition 里的
 * 文件名并触发浏览器下载。返回实际使用的文件名，便于界面给出提示。
 *
 * 中文文件名在 Starlette 里会走 filename*=UTF-8''... 形式，需要 decodeURIComponent；
 * 英文文件名走普通的 filename="..."，两种都要认。
 */
export async function downloadFile(
  path: string,
  token: string | null,
  init?: RequestInit,
  fallbackName = "下载文件"
): Promise<string> {
  const headers: Record<string, string> = { ...((init?.headers as Record<string, string>) ?? {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (response.status === 401) throw new AuthError();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(detailOf(body, `下载失败：${response.status}`));
  }
  const blob = await response.blob();
  const disposition = response.headers.get("content-disposition") || "";
  const match = /filename\*=(?:UTF-8''|")?([^";]+)|filename="?([^";]+)"?/i.exec(disposition);
  const raw = match ? (match[1] || match[2] || "") : "";
  let filename = fallbackName;
  if (raw) {
    try { filename = decodeURIComponent(raw); } catch { filename = raw; }
  }
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
  return filename;
}

