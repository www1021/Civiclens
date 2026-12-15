// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import type { LucideIcon } from "lucide-react";

export type SoftwareInfo = {
  full_name: string;
  short_name: string;
  version: string;
  tech_stack?: string;
};

export type Health = {
  status: string;
  model_backend: string;
  tokenizer: string;
  topic_count: number;
  diagnostics?: Record<string, number | string>;
  software?: SoftwareInfo;
};

export type SessionUser = {
  username: string;
  role: string;
  role_label: string;
  /** 首次登录（初始密码）时为 true，前端须先跳改密页；服务端同时有硬校验。 */
  must_change_password?: boolean;
};

/** 注册申请（管理员看到的结构，手机号只有掩码）。 */
export type RegistrationApplication = {
  id: number;
  request_no: string;
  username: string;
  real_name: string;
  employee_no: string;
  department: string;
  phone_masked: string;
  reason: string;
  status: "pending" | "approved" | "rejected" | "cancelled";
  status_label: string;
  submitted_at: string;
  decided_by: string;
  decided_at: string;
  decision_note: string;
  granted_role: string;
};

/**
 * 提交注册申请的返回。
 *
 * ``request_no`` 只是后端内部标识（审计、排查用），**界面不展示**——申请人查进度
 * 靠手机号、登录靠账号，不需要记住一串随机码。
 */
export type RegistrationSubmitResult = {
  request_no: string;
  status: string;
  status_label: string;
  submitted_at: string;
  message: string;
};

/** 按手机号查进度：只含状态相关字段，刻意不含姓名与申请理由。 */
export type RegistrationStatusResult = {
  request_no: string;
  status: string;
  status_label: string;
  submitted_at: string;
  decided_at: string;
  decision_note: string;
  /** 审批通过且尚未改密时返回的初始密码。 */
  initial_password?: string;
  /** false 表示没有可查看的密码（已改密 / 旧申请 / 密钥不可用）。 */
  password_available?: boolean;
  /** 给用户看的说明，几种情况文案不同。 */
  password_hint?: string;
};

/** 审批通过时返回的初始密码（同时以密文随申请记录保存，供申请人自助查看）。 */
export type ApproveResult = {
  username: string;
  role: string;
  role_label: string;
  request_no: string;
  initial_password: string;
  message: string;
};

export type ClassificationResult = {
  filename: string;
  title: string;
  file_type: string;
  classification_code: string;
  topic_name: string;
  department: string;
  department_confidence: number;
  department_raw_matches: string[];
  membership_strength: number;
  membership_margin: number;
  quality_score: number;
  priority_score: number;
  priority_level: string;
  model_source: string;
  predicted_label: string;
  confidence: number;
  top2_label: string;
  suggest_manual_review: number;
  review_reason: string;
  ocr_confidence: number | string;
  layout_type: string;
  page_count: number;
  has_table: number;
  has_stamp: number;
  extracted_amount: string;
  extracted_date: string;
  evidence_text: string;
  hit_keywords: string;
  risk_score: number;
  risk_level: string;
  risk_factors: string;
  action_suggestion: string;
  content_preview: string;
};

export type CompletenessResult = {
  profile_name: string;
  file_count: number;
  required_count: number;
  matched_count: number;
  missing_count: number;
  completeness_score: number;
  completeness_level: string;
  missing_items: { name: string; keywords: string[] }[];
  anomalies: { type: string; message: string }[];
  overall_suggestion: string;
};

export type LifecycleSummary = {
  project_name: string;
  file_count: number;
  department_count: number;
  topic_count: number;
  review_count: number;
  high_risk_count: number;
  departments: string[];
  topics: string[];
  amounts: string[];
  dates: string[];
  completeness_level: string;
};

export type JobResponse = {
  job_id: string;
  /** 展示用批次编号 YYYYMMDD-NNN；主键 job_id 仍是内部标识 */
  display_no?: string;
  download_url: string;
  file_count: number;
  results: ClassificationResult[];
  completeness?: CompletenessResult;
  lifecycle?: LifecycleSummary;
};

export type CategoryOption = {
  classification_code: string;
  topic_name: string;
};

export type CorrectionResponse = {
  correction_count: number;
  job_id: string;
  download_url: string;
  unrecognized_department_candidates: { candidate: string; count: number }[];
  labeled_sample_append_count?: number;
  completeness?: CompletenessResult;
  lifecycle?: LifecycleSummary;
};

export type JobSummary = {
  job_id: string;
  /** 展示用批次编号 YYYYMMDD-NNN；老数据可能为空，界面回退显示 job_id */
  display_no: string;
  created_at: string;
  uploader: string;
  file_count: number;
  pending_count: number;
  done_count: number;
  item_count: number;
  download_url: string;
};

export type JobItem = {
  filename: string;
  department: string;
  classification_code: string;
  topic_name: string;
  risk_level: string;
  suggest_manual_review: number;
  review_status: string;
  reviewer: string;
  reviewed_at: string;
};

export type JobDetail = {
  job: JobSummary;
  items: JobItem[];
};

export type UserRecord = {
  username: string;
  role: string;
  role_label: string;
  /** active | disabled：停用优先于删除，保留审计关联 */
  status: string;
  created_at: string;
  last_login_at: string;
  /** 手机号掩码（138****8000）；空串表示该账号只能用户名登录 */
  phone_masked?: string;
};

export type ScenarioInfo = {
  scenario: string;
  max_hours: number | null;
  max_review_count: number | null;
  candidate_count: number;
  selected_count: number;
  used_minutes: number;
  high_total: number;
  high_selected: number;
  high_coverage: number;
  avg_priority_score: number;
};

export type QueueItem = {
  rank: number;
  doc_id: string;
  topic_name: string;
  priority_level: string;
  priority_score: number;
  membership_strength: number;
  membership_margin: number;
  review_minutes: number;
  review_reason: string;
  content_preview: string;
};

export type ScheduleResponse = {
  total_materials: number;
  candidate_count: number;
  reduction_rate: number;
  avg_quality: number;
  high_priority_count: number;
  scenarios: ScenarioInfo[];
  queues: Record<string, QueueItem[]>;
  source: {
    history_rows: number;
    incremental_rows: number;
    model_backend: string;
    tokenizer: string;
  };
};

export type StatsResponse = {
  job_count: number;
  item_count: number;
  status_counts: Record<string, number>;
  risk_counts: Record<string, number>;
  reviewable_count: number;
  done_count: number;
  completion_rate: number;
};

export type QualityMetrics = {
  task_count: number;
  file_count: number;
  total_blocks: number;
  low_confidence_blocks: number;
  low_confidence_block_ratio: number;
  mean_confidence: number;
  low_confidence_files: number;
  avg_latency_seconds: number;
  review: StatsResponse;
};

export type UploadItem = {
  id: string;
  file: File;
  previewUrl: string | null;
  rotation: number;
};

export type PreprocessItem = {
  filename: string;
  is_image: boolean;
  cv2_available: boolean;
  quality: { blur_score: number | null; brightness_score: number | null; warnings: string[] };
  document_detected: boolean;
  operations: string[];
  corners: number[][] | null;
  rotation_applied_deg: number;
  original_image_url: string | null;
  processed_image_url: string | null;
  warnings: string[];
};

export type PreprocessResponse = {
  results: PreprocessItem[];
  file_count: number;
};

export type OcrBlock = {
  block_id: string;
  type: string;
  text: string;
  bbox: number[];
  confidence: number;
  low_confidence?: boolean;
  reading_order: number;
  source: string;
};

export type OcrFileLayout = {
  available?: boolean;
  model_name?: string;
  region_count?: number;
  type_counts?: Record<string, number>;
  assigned_blocks?: number;
  assigned_ratio?: number;
  error?: string;
};

export type TableCell = {
  index: number;
  text: string;
  bbox: number[];
};

export type TableStructure = {
  bbox: number[];
  rows: number;
  cols: number;
  html: string;
  cells: TableCell[];
  structure_score: number | null;
  consistent: boolean;
  rows_consistent: boolean;
};

export type AsyncTask = {
  task_id: string;
  task_type: string;
  status: "queued" | "processing" | "succeeded" | "failed";
  progress_current: number;
  progress_total: number;
  /** 后端上报的当前阶段文案；收尾阶段据此把进度条切成不确定态 */
  stage: string;
  result: {
    files?: {
      filename: string;
      source_filename?: string;
      page_number?: number;
      page_count?: number;
      page_image?: string;
      source_type?: "image" | "text" | "scan";
      block_count?: number;
      full_text?: string;
      ocr_available?: boolean;
      blocks?: OcrBlock[];
      tables?: TableStructure[];
      table_error?: string;
      layout?: OcrFileLayout;
      preprocess?: {
        mode?: string;
        available?: boolean;
        applied?: boolean;
        operations?: string[];
        quality?: { blur_score?: number | null; brightness_score?: number | null; warnings?: string[] };
        warnings?: string[];
        document_detected?: boolean;
        rotation_applied_deg?: number;
        original_image?: string;
        processed_image?: string;
        used?: string;
        reason?: string;
      };
      error?: string;
    }[];
    total_pages?: number;
    total_blocks?: number;
  } | null;
  error: string;
  owner: string;
  created_at: string;
  started_at: string;
  finished_at: string;
};
export type OcrFileResult = NonNullable<NonNullable<AsyncTask["result"]>["files"]>[number];

export type RuleSuggestion = { category: string; score: number; keywords: string[] };
export type LabelItem = {
  sample_id: string;
  source: string;
  text: string;
  department: string;
  raw_department: string;
  department_issue: boolean;
  category: string;
  strength: number;
  priority: "高" | "中" | "低";
  advice: string;
  reviewed: boolean;
  action?: string;
  disagreement: boolean;
  rule_top1: string;
  rule_top3: RuleSuggestion[];
  decision?: { action: string; operator: string; updated_at: string; reason: string } | null;
};
export type LabelStats = {
  source: string;
  source_label: string;
  sources: Record<string, { label: string; total: number; reviewed: number; available: boolean }>;
  total: number;
  reviewed: number;
  remaining: number;
  actions: Record<string, number>;
  by_priority: Record<string, number>;
  by_category: Record<string, number>;
  coverage: Record<string, number>;
  missing_categories: string[];
  disagreement: number;
  department_issues: number;
  department_roles: string[];
  sampling: {
    high: { total: number; target: number };
    medium: { total: number; target: number };
    low: { total: number; target: number };
    plan_total: number;
    plan_reviewed: number;
  };
  next_sample_id: string;
  categories: string[];
};

export type TabKey = "workbench" | "history" | "schedule" | "assistant" | "labels" | "model";

export type NavItem = { key: TabKey; label: string; icon: LucideIcon; title: string; desc: string };
export type NavGroup = { label: string; items: NavItem[] };

export type SourceRef = { block_id: string; text: string; bbox: number[] };
export type SummaryItem = {
  filename: string;
  title: string;
  department: string;
  topic_name: string;
  risk_level: string;
  block_count: number;
  table_count: number;
  fields: { doc_number: string | null; dates: string[]; amounts: string[] };
  field_sources: Record<string, SourceRef[]>;
  key_blocks: SourceRef[];
};
export type FieldAnswer = {
  filename: string;
  department: { value: string; sources: SourceRef[] };
  doc_number: { value: string | null; sources: SourceRef[] };
  dates: { value: string; sources: SourceRef[] }[];
  amounts: { value: string; sources: SourceRef[] }[];
};
export type MissingAnswer = {
  available: boolean;
  profile?: string;
  matched?: number;
  required?: number;
  missing: { name: string; keywords: string[] }[];
  suggestion: string;
};
export type SearchHit = { task_id: string; filename: string; block_id: string; text: string; bbox: number[] };
export type LlmStatus = {
  enabled: boolean;
  available: boolean;
  chat_ready: boolean;
  embed_ready: boolean;
  chat_model: string;
  embed_model: string;
  error: string;
  provider?: string;
  provider_label?: string;
  fallback_enabled?: boolean;
  fallback_ready?: boolean;
  fallback_model?: string;
  local_only?: boolean;
  privacy?: string;
  embedding_cache?: { available: boolean; models: { model: string; count: number; dim: number }[] };
  ollama?: {
    managed?: boolean;
    started?: boolean;
    elapsed_s?: number;
    error?: string;
    service_up?: boolean;
    autostart_enabled?: boolean;
  };
};
export type Citation = {
  /** 确定性路由 / RAG 用的是 1..N 序号 */
  index?: number;
  /** Agent 版用的是工具返回的引用编号（c1/c2…） */
  id?: string;
  task_id: string;
  filename: string;
  block_id: string;
  block_ids: string[];
  bbox: number[] | null;
  page: number | null;
  text: string;
  kind: string;
};
export type AgentTraceStep = {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  elapsed_ms: number;
  result_chars: number;
  citation_ids: string[];
  error: string;
};
export type AgentStatus = {
  enabled: boolean;
  ready: boolean;
  reason: string;
  model: string;
  provider?: string;
  primary_model?: string;
  fallback_enabled?: boolean;
  fallback_model?: string;
  local_only: boolean;
  max_steps: number;
  tools: string[];
  privacy: string;
};
export type AskResult = {
  answer: string;
  citations: Citation[];
  evidence: Citation[];
  grounded: boolean;
  degraded: boolean;
  retrieval_mode: string;
  error: string;
  model: string;
  route?: string;
  data?: { files?: string[]; values?: string[] };
  followup?: boolean;
  original_question?: string;
  resolved_question?: string;
  followup_reason?: string;
  focus_filename?: string;
  trace?: AgentTraceStep[];
  steps?: number;
  tool_calls?: number;
  nudges?: number;
  invented_citations?: string[];
  unsupported_claims?: string[];
  auto_attached_citations?: boolean;
  elapsed_ms?: number;
  /** 通用回答 / 材料回答分流标记；老响应缺省即 material。 */
  answer_channel?: "material" | "general";
  general_kind?: string;
};
export type AskTurn = {
  question: string;
  answer: string;
  route?: string;
  field?: string;
  focus_filename?: string;
  files?: string[];
  citations?: { filename: string; block_id: string }[];
};
export type QaLog = {
  id: number;
  question: string;
  answer: string;
  route: string;
  retrieval_mode: string;
  grounded: boolean;
  created_at: string;
  answer_channel?: string;
};

/** 助手页可点选的材料包：只含已解析、确实能问答的任务。 */
export type MaterialPack = {
  task_id: string;
  display_name: string;
  file_names: string[];
  file_count: number;
  page_count: number;
  created_at: string;
  status: string;
  askable: boolean;
};

/** 认证/账号事件（auth_events，append-only）。at 为 UTC ISO 字符串。 */
export type AuthEvent = {
  at: string;
  event: string;
  username: string;
  actor: string;
  ip: string;
  detail: string;
};

export type ModelTopicInfo = {
  label: number;
  classification_code: string;
  topic_name: string;
  top_terms: string[];
};

export type SupervisedClassifierInfo = {
  ready: boolean;
  reason: string;
  backend: string;
  version: string;
  canary_version: string;
  canary_fraction: number;
  registry_dir: string;
  load_note: string;
  sample_count: number;
  label_count: number;
  labels: string[];
  labeled_samples_path: string;
};

export type ModelSummary = {
  topics: ModelTopicInfo[];
  diagnostics: Record<string, unknown>;
  backend: string;
  tokenizer: string;
  supervised_classifier: SupervisedClassifierInfo;
  category_code_map: Record<string, string>;
};

export type DepartmentRuleInfo = {
  name: string;
  alias_count: number;
  child_count: number;
  keyword_count: number;
  keywords_preview: string[];
};

export type DepartmentRules = {
  rules_path: string;
  default_department: string;
  departments: DepartmentRuleInfo[];
};

