// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import type { Citation, ClassificationResult, CompletenessResult, JobSummary } from "./types";

/**
 * 展示层的文件格式分类：**只用于待分类列表的图标**，不是格式真值。
 *
 * 真正的格式判定在服务端 `server/file_packager.py`（magic bytes + zip 内部条目 +
 * OLE UTF-16LE 标记），两者刻意不共用一份映射：UI 要「选中文件立刻有反馈」，
 * 归档/解析要「改了扩展名也判得对」。若把这里按扩展名的结果当格式真值，
 * 一个改名成 .docx 的 PDF 就会被归错档。
 */
export type FileKind = "word" | "ppt" | "excel" | "csv" | "pdf" | "image" | "text" | "other";

const FILE_KIND_BY_EXT: Record<string, FileKind> = {
  doc: "word", docx: "word",
  ppt: "ppt", pptx: "ppt",
  xls: "excel", xlsx: "excel", xlsm: "excel",
  // CSV 是纯文本表格，不是 Excel 工作簿（无多 sheet / 公式 / 格式），
  // 解析与归档时的行为都不同，图标也分开，避免用户以为两者等价。
  csv: "csv",
  pdf: "pdf",
  png: "image", jpg: "image", jpeg: "image", bmp: "image",
  tif: "image", tiff: "image", webp: "image", gif: "image",
  txt: "text", md: "text", markdown: "text",
};

export function fileExtension(filename: string): string {
  const dot = filename.lastIndexOf(".");
  return dot < 0 || dot === filename.length - 1 ? "" : filename.slice(dot + 1).toLowerCase();
}

export function fileKind(filename: string): FileKind {
  return FILE_KIND_BY_EXT[fileExtension(filename)] ?? "other";
}

export function isImageFile(file: File): boolean {
  return file.type.startsWith("image/") || /\.(png|jpe?g|bmp|tiff?|webp)$/i.test(file.name);
}

export function isPdfFile(file: File): boolean {
  return file.type === "application/pdf" || /\.pdf$/i.test(file.name);
}

export function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("图片加载失败"));
    image.src = src;
  });
}

export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function warningLabel(warning: string): string {
  return ({ blurry: "模糊", underexposed: "欠曝", overexposed: "过曝" } as Record<string, string>)[warning] ?? warning;
}

export function preprocessLabel(operations?: string[], rotation?: number): string {
  const names: Record<string, string> = {
    exif_orient: `方向校正${rotation ? ` ${rotation}°` : ""}`,
    perspective: "透视校正",
    denoise: "去噪",
    enhance: "增强",
  };
  const labels = (operations || []).map((op) => names[op] ?? op);
  return labels.length ? labels.join(" + ") : "无改动";
}

export function retrievalModeLabel(mode: string): string {
  if (mode === "hybrid") return "混合检索";
  if (mode === "structured") return "结构化抽取";
  if (mode === "agent_tools") return "Agent 工具链";
  return "关键词检索";
}

export const AGENT_TOOL_LABELS: Record<string, string> = {
  list_materials: "列出材料",
  search_materials: "检索内容",
  extract_fields: "抽取字段",
  summarize_materials: "生成摘要",
  compare_materials: "对比差异",
  check_completeness: "要件核对",
};

export function agentToolLabel(name: string): string {
  return AGENT_TOOL_LABELS[name] ?? name;
}

/** 认证/账号事件中文名。事件名由 server/audit.py 与调用方约定。 */
export const AUTH_EVENT_LABELS: Record<string, string> = {
  login_ok: "登录成功",
  login_fail: "登录失败",
  register: "提交注册",
  approve: "审批通过",
  reject: "驳回申请",
  phone_reveal: "查看手机号",
  password_change: "本人改密",
  password_reset: "管理员重置密码",
  create_user: "创建账号",
  delete_user: "删除账号",
  enable: "启用账号",
  disable: "停用账号",
};

export function authEventLabel(event: string): string {
  return AUTH_EVENT_LABELS[event] ?? event;
}

/** 事件语气：ok=正常操作，warn=需留意，bad=失败或降权操作。 */
export function authEventTone(event: string): "ok" | "warn" | "bad" {
  if (event === "login_fail" || event === "disable" || event === "delete_user" || event === "reject") return "bad";
  if (event === "phone_reveal") return "warn";
  return "ok";
}

export function taskLabel(taskType: string): string {
  return ({ pdf_render: "PDF 逐页渲染" } as Record<string, string>)[taskType] ?? taskType;
}

export function statusLabel(status: string): string {
  return ({ queued: "排队中", processing: "处理中", succeeded: "成功", failed: "失败" } as Record<string, string>)[status] ?? status;
}

/**
 * 还原被 percent-encode 的文件名，给历史任务兜底。
 *
 * 旧版落盘直接截断到 80 字符，会切在半个 UTF-8 编码中间（如 ``%E5%86%``），
 * 这种字符串永远解不开。策略：先整体解码；失败就从尾部逐个去掉残缺的 ``%``
 * 再试，直到能解出可读前缀；全失败才回退原名。新上传的文件已由服务端解码，
 * 这里主要救已经存在的任务记录。
 */
export function displayFilename(name: string): string {
  if (!name || !name.includes("%")) return name;
  try {
    return decodeURIComponent(name) || name;
  } catch {
    let candidate = name;
    while (candidate.includes("%")) {
      candidate = candidate.slice(0, candidate.lastIndexOf("%"));
      try {
        return decodeURIComponent(candidate) || name;
      } catch {
        // 尾部仍不完整，继续往前退一格
      }
    }
    return name;
  }
}

export type TaskProgressLike = {
  status: string;
  progress_current: number;
  progress_total: number;
  stage?: string;
};

/**
 * 把后端进度换算成「能不能显示百分比」。
 *
 * 版面/表格整批子进程期间没有任何逐页回调，进度会一直停在 total-1
 * （49 页即 98%）。与其显示一个骗人的数字，不如切成不确定态并说明在做什么。
 * 成功态由后端强制写满，这里不再自作主张补 100。
 */
export function taskProgressView(task: TaskProgressLike): {
  percent: number | null;
  label: string;
  indeterminate: boolean;
} {
  const stage = (task.stage || "").trim();
  const total = Number(task.progress_total) || 0;
  const current = Number(task.progress_current) || 0;
  const finalizing = stage.includes("版面") || stage.includes("表格结构");
  const indeterminate = finalizing || (task.status === "processing" && total === 0);
  return {
    percent: !indeterminate && total > 0
      ? Math.min(100, Math.max(0, Math.round((current / total) * 100)))
      : null,
    label: stage || (task.status === "queued" ? "排队中" : "处理中"),
    indeterminate,
  };
}

export function bboxStyle(bbox: number[], size: { w: number; h: number }) {
  const [x1, y1, x2, y2] = bbox;
  return {
    left: `${(x1 / size.w) * 100}%`,
    top: `${(y1 / size.h) * 100}%`,
    width: `${((x2 - x1) / size.w) * 100}%`,
    height: `${((y2 - y1) / size.h) * 100}%`,
  };
}

export function unique(values: string[]) {
  return Array.from(new Set(values.filter(Boolean)));
}

export function formatBytes(value: number) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

export function formatTime(value: string) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function relativeTime(value: string) {
  const date = new Date(value).getTime();
  if (Number.isNaN(date)) return "";
  const diff = Date.now() - date;
  const hours = Math.floor(diff / 3600000);
  if (hours < 1) return "刚刚";
  if (hours < 24) return `${hours} 小时前`;
  return `${Math.floor(hours / 24)} 天前`;
}

export function progressPercent(job: JobSummary) {
  const reviewable = job.pending_count + job.done_count;
  if (!reviewable) return "0%";
  return `${Math.round((job.done_count / reviewable) * 100)}%`;
}

export function formatSource(value: string) {
  if (value === "supervised_logistic_regression") return "监督分类";
  if (value === "profile_rule") return "规则命中";
  if (value === "kmeans_fallback") return "主题回退";
  if (value === "embedding_tfidf_svd") return "语义增强";
  if (value === "hybrid_tfidf_svd") return "混合增强";
  return value || "-";
}

export function formatParseMeta(item: ClassificationResult) {
  const parts = [`${item.page_count || 1}页`];
  if (Number(item.has_table)) parts.push("含表格");
  if (Number(item.has_stamp)) parts.push("疑似印章");
  if (item.ocr_confidence !== "" && item.ocr_confidence !== undefined) parts.push(`OCR ${Number(item.ocr_confidence).toFixed(2)}`);
  if (item.extracted_amount) parts.push(`金额 ${item.extracted_amount.split("；")[0]}`);
  if (item.extracted_date) parts.push(`日期 ${item.extracted_date.split("；")[0]}`);
  return parts.join(" / ");
}

export function formatMissing(completeness: CompletenessResult) {
  const missing = completeness.missing_items.map((item) => item.name).slice(0, 4);
  const anomalies = completeness.anomalies.map((item) => item.type).slice(0, 3);
  return [...missing.map((item) => `缺 ${item}`), ...anomalies].join("、") || "暂无缺项或异常。";
}

export function citationKey(c: Citation): string {
  return `${c.task_id}-${c.block_id}-${c.id ?? c.index}`;
}
export function citationLabel(c: Citation): string {
  return c.id ? `[${c.id}]` : `[${c.index}]`;
}
