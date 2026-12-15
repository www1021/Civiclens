// 由 main.tsx 拆分而来。2026-11-13 改为聊天式布局：左侧问答记录 + 右侧欢迎/消息流 +
// 底部常驻输入框。后端 API、权限、SSE 契约、引用回跳与全部提示文案保持不变。
//
// 取舍：原来只留「最后一轮」答案，追问时上一轮会消失，聊天式布局下这是硬伤，
// 因此新增 messages 前端状态保存整轮（问题 + 答案 + 引用/轨迹）。turns 仍按原结构
// 送给服务端做追问改写，不引入会话数据库、不改审计表。
import React from "react";
import { ArrowRight, ArrowUp, Check, ChevronDown, FolderOpen, Loader2, Palette, Plus, ShieldCheck, Sparkles, Wrench } from "lucide-react";
import { API_BASE, AuthError, apiFetch } from "../../api/client";
import { readSse } from "../../api/sse";
import { OcrReview } from "../review/OcrReview";
import { agentToolLabel, citationKey, citationLabel, displayFilename, retrievalModeLabel } from "../../shared/format";
import type { AgentStatus, AskResult, AskTurn, AsyncTask, Citation, FieldAnswer, Health, LlmStatus, MaterialPack, MissingAnswer, OcrBlock, QaLog, SearchHit, SummaryItem, TableStructure } from "../../shared/types";

type BgKey = "sparkle" | "aurora" | "paper" | "plain";

const BG_KEY = "civiclens.assistant.background";
const MOTION_KEY = "civiclens.assistant.motion";
const BG_OPTIONS: { key: BgKey; label: string; desc: string; swatch: string }[] = [
  { key: "sparkle", label: "星辉", desc: "浅蓝白 · 黄色星芒动效", swatch: "linear-gradient(135deg,#eaf4ff,#fff3cf)" },
  { key: "aurora", label: "晨曦", desc: "浅蓝渐变 · 柔和光带", swatch: "linear-gradient(135deg,#e3f0ff,#f4f9ff)" },
  { key: "paper", label: "素纸", desc: "暖米白 · 无装饰", swatch: "linear-gradient(135deg,#faf6ed,#f3efe6)" },
  { key: "plain", label: "纯白", desc: "干净纯色 · 最省眼", swatch: "#ffffff" },
];

function readBg(): BgKey {
  try {
    const value = localStorage.getItem(BG_KEY) as BgKey | null;
    return value && BG_OPTIONS.some((option) => option.key === value) ? value : "sparkle";
  } catch {
    return "sparkle";
  }
}

function readMotion(): boolean {
  try {
    return localStorage.getItem(MOTION_KEY) !== "0";
  } catch {
    return true;
  }
}

/** 审计记录按月份分组，仅用于左栏展示；点击回填的是原问题，不是伪造的「会话」。 */
function groupHistory(logs: QaLog[]): { label: string; items: QaLog[] }[] {
  const groups: { label: string; items: QaLog[] }[] = [];
  for (const log of logs) {
    const date = new Date(log.created_at);
    const label = Number.isNaN(date.getTime())
      ? "更早"
      : `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
    const group = groups.find((item) => item.label === label);
    if (group) group.items.push(log);
    else groups.push({ label, items: [log] });
  }
  return groups;
}

/** 材料包的人话标签：普通使用者不需要看到 task_id，也不该看到编码文件名。 */
function materialLabel(pack: MaterialPack): string {
  const date = new Date(pack.created_at);
  const when = Number.isNaN(date.getTime())
    ? "历史材料"
    : `${date.getMonth() + 1}月${date.getDate()}日 ${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  return `${when} · ${pack.file_count} 个文件`;
}

type ChatMessage = {
  id: number;
  question: string;
  resolved: string;
  answer: string;
  result: AskResult;
};

type AnswerCardProps = {
  result: AskResult | null;
  answer: string;
  streaming: boolean;
  mode: "route" | "agent";
  evidenceLoading: string | null;
  onOpenEvidence: (citation: Citation) => void;
};

/** 回答卡：正文 / 警示 / Agent 工具轨迹 / 引用回跳，逐项沿用旧页面的展示与文案。 */
function AnswerCard({ result, answer, streaming, mode, evidenceLoading, onOpenEvidence }: AnswerCardProps) {
  // 通用回答与带引用的材料答案分区渲染：不显示「带引用/未带引用」，不进引用区，
  // 让使用者一眼分清哪句能作为复核依据。
  const isGeneral = result?.answer_channel === "general";
  return (
    <div className={`assistant-answer chat-answer-card${isGeneral ? " general" : ""}`}>
      {isGeneral && (
        <div className="chat-channel-tag">
          通用回答 · 非材料依据
          <span>{result?.general_kind === "simple" ? "由模型生成，请自行核实" : "固定回复"}</span>
        </div>
      )}
      <div className="assistant-answer-head">
        <span className="async-task-meta">
          {streaming
            ? (mode === "agent" ? "Agent 正在逐步调用工具…" : "正在检索并生成…")
            : isGeneral
              ? "没有引用任何材料 · 不能作为复核依据"
              : result
                ? `${retrievalModeLabel(result.retrieval_mode)} · ${
                    result.grounded ? "带引用" : "未带引用"
                  }${result.followup ? " · 已按追问理解" : ""}${
                    result.trace ? ` · ${result.tool_calls ?? 0} 次工具调用 / ${result.steps ?? 0} 轮` : ""
                  }${result.elapsed_ms ? ` · ${(Math.round(result.elapsed_ms / 100) / 10).toFixed(1)}s` : ""}`
                : ""}
        </span>
      </div>
      {result?.followup && result.resolved_question && (
        <div className="assistant-followup-resolved" title="系统把你的追问改写成了完整问题">
          追问改写：{result.resolved_question}
        </div>
      )}
      <div className="assistant-answer-text">{answer || (streaming ? "…" : "")}</div>
      {result?.degraded && (
        <div className="assistant-warning">
          {result.error || "本地模型不可用，以下为检索证据。"}
        </div>
      )}
      {!!result?.invented_citations?.length && (
        <div className="assistant-warning">
          已删除 {result.invented_citations.length} 个材料里不存在的引用编号（{result.invented_citations.join("、")}），
          这些编号是模型自造的，对应结论请以下方引用或工具结果为准。
        </div>
      )}
      {!!result?.unsupported_claims?.length && (
        <div className="assistant-warning danger">
          这些文号/金额/日期在工具返回的原文里查不到依据，已按未证实处理：
          {result.unsupported_claims.join("、")}。
        </div>
      )}
      {!!result?.trace?.length && (
        <div className="assistant-trace">
          <div className="assistant-result-title">工具轨迹</div>
          {result.trace.map((item) => (
            <div key={item.step} className={`assistant-trace-step${item.error ? " failed" : ""}`}>
              <span className="assistant-source">#{item.step}</span>
              <strong>{agentToolLabel(item.tool)}</strong>
              <code>{JSON.stringify(item.args)}</code>
              <span className="async-task-meta">
                {item.elapsed_ms}ms · {item.result_chars} 字
              </span>
              {!!item.citation_ids.length && (
                <span className="assistant-trace-cites">
                  {item.citation_ids.map((id) => `[${id}]`).join(" ")}
                </span>
              )}
              {!!item.error && <span className="assistant-trace-error">{item.error}</span>}
            </div>
          ))}
          {!!result.nudges && (
            <div className="async-task-meta">
              纠正 {result.nudges} 次：模型把下一步动作写成了给用户的建议，已顶回重答
            </div>
          )}
        </div>
      )}
      {result && result.citations.length > 0 && (
        <div className="assistant-citations">
          <div
            className="assistant-result-title"
            title={result.auto_attached_citations
              ? "模型没有逐句标注引用，这里是本轮工具取证到的原文，不等同于答案每句话的出处"
              : undefined}
          >
            {result.auto_attached_citations ? "本轮取证（模型未逐句标注）" : "引用来源"}
          </div>
          {result.citations.map((c) => {
            const key = citationKey(c);
            return (
              <div
                key={key}
                className="assistant-citation clickable"
                role="button"
                tabIndex={0}
                title="点击查看原图并高亮引用位置"
                onClick={() => onOpenEvidence(c)}
                onKeyDown={(event) => { if (event.key === "Enter") onOpenEvidence(c); }}
              >
                <span className="assistant-source">{citationLabel(c)}</span>
                <strong>{c.filename}</strong>
                {c.page ? <span className="async-task-meta"> 第{c.page}页</span> : null}
                <span className="assistant-source"> [{c.block_id}]</span>
                <span className="assistant-evidence-link">
                  {evidenceLoading === key ? "打开中…" : "查看原图"}
                </span>
                <div className="assistant-keyblock">{c.text}</div>
              </div>
            );
          })}
        </div>
      )}
      {result?.degraded && (result.evidence?.length ?? 0) > 0 && (
        <div className="assistant-citations">
          <div className="assistant-result-title">检索证据</div>
          {result.evidence.map((c) => {
            const key = citationKey(c);
            return (
              <div
                key={key}
                className="assistant-citation clickable"
                role="button"
                tabIndex={0}
                title="点击查看原图并高亮引用位置"
                onClick={() => onOpenEvidence(c)}
                onKeyDown={(event) => { if (event.key === "Enter") onOpenEvidence(c); }}
              >
                <span className="assistant-source">[{c.index}]</span>
                <strong>{c.filename}</strong>
                {c.page ? <span className="async-task-meta"> 第{c.page}页</span> : null}
                <span className="assistant-evidence-link">
                  {evidenceLoading === key ? "打开中…" : "查看原图"}
                </span>
                <div className="assistant-keyblock">{c.text}</div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export function AssistantPanel({ token, onAuthError, health, onGoWorkbench }: {
  token: string;
  onAuthError: () => void;
  health: Health | null;
  onGoWorkbench: () => void;
}) {
  // 状态页头在助手 tab 收起，运行环境信息挪到聊天顶栏，避免丢掉 health 徽标。
  const software = health?.software ?? null;
  const [taskId, setTaskId] = React.useState("");
  const [summary, setSummary] = React.useState<SummaryItem[] | null>(null);
  const [fields, setFields] = React.useState<FieldAnswer[] | null>(null);
  const [missing, setMissing] = React.useState<MissingAnswer | null>(null);
  const [query, setQuery] = React.useState("");
  const [hits, setHits] = React.useState<SearchHit[] | null>(null);
  const [searchMode, setSearchMode] = React.useState("");
  const [loading, setLoading] = React.useState<string | null>(null);
  const [error, setError] = React.useState("");
  const [status, setStatus] = React.useState<LlmStatus | null>(null);
  const [agentStatus, setAgentStatus] = React.useState<AgentStatus | null>(null);
  const [mode, setMode] = React.useState<"route" | "agent">("route");
  const [question, setQuestion] = React.useState("");
  // none = 使用者还没点选材料。问候/通用问题不受限制（服务端分流），
  // 材料类问题由后端返回人话引导，前端不再自己判意图，避免两套规则。
  const [scope, setScope] = React.useState<"none" | "task" | "all">("none");
  const [materials, setMaterials] = React.useState<MaterialPack[]>([]);
  const [materialPickerOpen, setMaterialPickerOpen] = React.useState(false);
  const [errorGuide, setErrorGuide] = React.useState(false);
  const [turns, setTurns] = React.useState<AskTurn[]>([]);
  const [answer, setAnswer] = React.useState("");
  const [asking, setAsking] = React.useState(false);
  const [evidence, setEvidence] = React.useState<{
    taskId: string;
    filename: string;
    imageUrl: string;
    blocks: OcrBlock[];
    tables?: TableStructure[];
    initialBlockId?: string;
    initialBbox?: number[] | null;
  } | null>(null);
  const [evidenceLoading, setEvidenceLoading] = React.useState<string | null>(null);
  const [history, setHistory] = React.useState<QaLog[]>([]);

  // 聊天式布局新增的视图状态：整轮消息、背景偏好、工具箱展开与自动滚动。
  const [messages, setMessages] = React.useState<ChatMessage[]>([]);
  const [pendingQuestion, setPendingQuestion] = React.useState("");
  const [bg, setBg] = React.useState<BgKey>(readBg);
  const [motionOn, setMotionOn] = React.useState<boolean>(readMotion);
  const [bgOpen, setBgOpen] = React.useState(false);
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const pendingRef = React.useRef("");
  const messageId = React.useRef(0);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const composerRef = React.useRef<HTMLTextAreaElement>(null);
  const bgPickerRef = React.useRef<HTMLDivElement>(null);
  const materialPickerRef = React.useRef<HTMLDivElement>(null);

  const loadHistory = React.useCallback(async () => {
    try {
      // 左栏要按月份分组展示，20 条足够铺满又不把审计表整张拉到前端。
      const data = await apiFetch<{ logs: QaLog[] }>("/api/assistant/history?limit=20", token);
      setHistory(data.logs);
    } catch {
      // 审计接口失败不影响问答
    }
  }, [token]);

  React.useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  const loadMaterials = React.useCallback(async () => {
    try {
      const data = await apiFetch<{ materials: MaterialPack[] }>("/api/assistant/materials", token);
      setMaterials(data.materials);
    } catch {
      // 材料列表失败只影响选择，不阻断问候与通用问答
      setMaterials([]);
    }
  }, [token]);

  React.useEffect(() => {
    void loadMaterials();
  }, [loadMaterials]);

  function chooseMaterial(pack: MaterialPack | "all") {
    setMaterialPickerOpen(false);
    setError("");
    setErrorGuide(false);
    clearConversation();
    if (pack === "all") {
      setScope("all");
      setTaskId("");
    } else {
      setScope("task");
      setTaskId(pack.task_id);
    }
  }

  // Agent 就绪与否取决于本机是否装了 langgraph、模型端点是否可用——一次性查清就够
  React.useEffect(() => {
    apiFetch<AgentStatus>("/api/agent/status", token)
      .then(setAgentStatus)
      .catch(() => setAgentStatus(null));
  }, [token]);

  // 平台启动时会自动拉起本地模型服务（可能十几秒才就绪），所以轮询几次状态，
  // 让徽标从「准备中」过渡到「就绪」，而不是停留在首次拿到的 offline。
  React.useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = (attempt: number) => {
      apiFetch<LlmStatus>("/api/assistant/status", token)
        .then((data) => {
          if (cancelled) return;
          setStatus(data);
          const ready = data.chat_ready;
          if (!ready && attempt < 10) {
            timer = setTimeout(() => load(attempt + 1), 2000);
          }
        })
        .catch(() => {
          if (!cancelled && attempt < 3) timer = setTimeout(() => load(attempt + 1), 3000);
        });
    };
    load(0);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [token]);

  // 刻意不监听 taskId 每次键入：工具箱的高级手输会逐字符改 taskId，
  // 用它清空消息会让用户每打一个字就丢一次对话。清空只在「点选材料 / 新对话」时发生。
  function clearConversation() {
    setTurns([]);
    setMessages([]);
    setAnswer("");
    setPendingQuestion("");
  }

  // 消息流始终停在最新一轮；流式输出时跟随每个 delta 滚动。
  React.useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, answer, asking, toolsOpen]);

  React.useEffect(() => {
    if (!bgOpen && !materialPickerOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setBgOpen(false);
        setMaterialPickerOpen(false);
      }
    };
    const onPointer = (event: PointerEvent) => {
      const target = event.target as Node;
      if (bgOpen && !bgPickerRef.current?.contains(target)) setBgOpen(false);
      if (materialPickerOpen && !materialPickerRef.current?.contains(target)) setMaterialPickerOpen(false);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onPointer);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onPointer);
    };
  }, [bgOpen, materialPickerOpen]);

  function chooseBg(key: BgKey) {
    setBg(key);
    try { localStorage.setItem(BG_KEY, key); } catch { /* 隐私模式下只影响本次会话 */ }
    setBgOpen(false);
  }

  function toggleMotion() {
    setMotionOn((prev) => {
      const next = !prev;
      try { localStorage.setItem(MOTION_KEY, next ? "1" : "0"); } catch { /* 同上 */ }
      return next;
    });
  }

  function resetConversation() {
    clearConversation();
    setQuestion("");
    setError("");
    setErrorGuide(false);
    composerRef.current?.focus();
  }

  async function run(action: string) {
    if (!taskId.trim()) {
      setError("请先选一份材料，或在「工具箱 → 单任务工具」里手动填材料编号");
      return;
    }
    setLoading(action);
    setError("");
    try {
      const data = await apiFetch<Record<string, unknown>>(`/api/assistant/${action}`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task_id: taskId.trim() }),
      });
      if (action === "summary") setSummary(data.summaries as SummaryItem[]);
      if (action === "fields") setFields(data.fields as FieldAnswer[]);
      if (action === "missing") setMissing(data as MissingAnswer);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "查询失败");
    } finally {
      setLoading(null);
    }
  }

  async function search() {
    if (!query.trim()) return;
    setLoading("search");
    setError("");
    try {
      const data = await apiFetch<{ hits: SearchHit[]; retrieval_mode: string }>(
        "/api/assistant/semantic-search",
        token,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query: query.trim(), task_id: taskId.trim(), limit: 12 }),
        }
      );
      setHits(data.hits);
      setSearchMode(data.retrieval_mode);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "检索失败");
    } finally {
      setLoading(null);
    }
  }

  /** 两种问答方式共用：把一轮结果写进消息流、答案与追问历史。 */
  function applyResult(result: AskResult, streamed: string) {
    const finalAnswer = result.answer || streamed;
    setAnswer("");
    setPendingQuestion("");
    setMessages((prev) => [
      ...prev,
      {
        id: ++messageId.current,
        question: pendingRef.current || question.trim(),
        resolved: result.resolved_question || "",
        answer: finalAnswer,
        result,
      },
    ]);
    const route = result.route || "";
    const field = route.startsWith("field:") ? route.split(":")[1] : "";
    const citations = result.citations || [];
    const files = result.data?.files?.length
      ? result.data.files
      : Array.from(new Set(citations.map((c) => c.filename).filter(Boolean)));
    const focus =
      result.focus_filename
      || (citations.length === 1 ? citations[0].filename : "");
    setTurns((prev) =>
      [
        ...prev,
        {
          // 存改写后的问题，链式追问（「那文号呢」→「第二份呢」）才有主语
          question: result.resolved_question || question.trim(),
          answer: finalAnswer,
          route,
          field,
          focus_filename: focus,
          files,
          citations: citations.map((c) => ({ filename: c.filename, block_id: c.block_id })),
        },
      ].slice(-6)
    );
  }

  function historyPayload() {
    return turns.slice(-6).map((turn) => ({
      question: turn.question,
      answer: turn.answer,
      route: turn.route || "",
      field: turn.field || "",
      focus_filename: turn.focus_filename || "",
      files: turn.files || [],
      citations: turn.citations || [],
    }));
  }

  async function ask() {
    const text = question.trim();
    if (!text) return;
    setAsking(true);
    setError("");
    setErrorGuide(false);
    setAnswer("");
    pendingRef.current = text;
    setPendingQuestion(text);
    setQuestion("");
    let completed = false;
    try {
      if (mode === "agent") {
        // Agent 是多步工具调用，整轮跑完才有答案，走一次性 JSON（无流式）
        const result = await apiFetch<AskResult>("/api/agent/ask", token, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            question: text,
            task_id: scope === "task" ? taskId.trim() : "",
            scope,
            history: historyPayload(),
          }),
        });
        applyResult(result, "");
        completed = true;
      } else {
        const response = await fetch(`${API_BASE}/api/assistant/ask`, {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({
            question: text,
            task_id: scope === "task" ? taskId.trim() : "",
            scope,
            stream: true,
            history: historyPayload(),
          }),
        });
        if (response.status === 401) return onAuthError();
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          throw new Error(body?.detail ?? `提问失败：${response.status}`);
        }
        let streamed = "";
        let finished = false;
        let streamError = "";
        await readSse(response, (event) => {
          if (event.type === "delta") {
            streamed += String(event.text ?? "");
            setAnswer(streamed);
          } else if (event.type === "done") {
            finished = true;
            completed = true;
            applyResult(event as unknown as AskResult, streamed);
          } else if (event.type === "error") {
            streamError = String(event.error ?? "生成失败");
            setError(streamError);
          }
        });
        // 流断在半途时不要把半截答案当成一轮完整回答展示，明确提示重试。
        if (!finished && !streamError) setError("生成中断：未收到完整结果，请重试");
      }
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "提问失败");
      // 后端判定的「这是材料问题，但你还没选材料」用引导样式呈现，并直接展开选择器。
      if (scope === "none") {
        setErrorGuide(true);
        setMaterialPickerOpen(true);
      }
    } finally {
      // 失败或流中断时把原问题放回输入框，不让用户重打一遍；
      // 半截流式答案也不留着冒充完整回答。
      if (!completed) {
        setQuestion(text);
        setPendingQuestion("");
        setAnswer("");
      }
      setAsking(false);
      void loadHistory();
    }
  }

  async function openEvidence(citation: Citation) {
    const key = citationKey(citation);
    setEvidenceLoading(key);
    setError("");
    try {
      const task = await apiFetch<AsyncTask>(`/api/tasks/${citation.task_id}`, token);
      const files = task.result?.files || [];
      const index = files.findIndex((file) => file.filename === citation.filename);
      if (index < 0) throw new Error("未找到引用所在文件（可能任务已被清理）");
      const file = files[index];
      setEvidence({
        taskId: citation.task_id,
        filename: citation.filename,
        imageUrl: `${API_BASE}/api/tasks/${citation.task_id}/page-image/${index}?token=${encodeURIComponent(token)}`,
        blocks: file.blocks || [],
        tables: file.tables,
        initialBlockId: citation.block_id,
        initialBbox: citation.bbox,
      });
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "打开证据失败");
    } finally {
      setEvidenceLoading(null);
    }
  }

  const answerCardProps = { mode, evidenceLoading, onOpenEvidence: openEvidence };
  const examples = mode === "agent"
    ? [
        "金额最高的那份材料，它的发文单位和缺项分别是什么？",
        "对比这批材料的正文和附件，有哪些不一致的地方？",
        "哪份材料最早提到专项资金？给出它的文号。",
      ]
    : ["这批材料的预算金额是多少？", "哪些材料涉及低空经济？", "这份通知的报名截止时间是什么时候？", "你能做什么？"];
  const grouped = groupHistory(history);
  const selectedPack = scope === "task" ? materials.find((pack) => pack.task_id === taskId) : null;
  const materialSummary = scope === "none"
    ? "选择材料"
    : scope === "all"
      ? "所有材料"
      : selectedPack ? materialLabel(selectedPack) : "这份材料";

  return (
    <section
      className={`assistant-workspace chat-shell${motionOn ? "" : " no-motion"}`}
      data-bg={bg}
    >
      {/* 背景层：纯 CSS 渐变 + 星芒，无图片素材、无外部请求；只在助手页渲染 */}
      <div className="chat-backdrop" aria-hidden="true">
        <span className="chat-glow glow-a" />
        <span className="chat-glow glow-b" />
        {Array.from({ length: 14 }, (_, i) => (
          <span key={i} className={`chat-spark spark-${i + 1}`}>✦</span>
        ))}
      </div>

      <aside className="chat-sidebar">
        <button className="chat-new" type="button" onClick={resetConversation}>
          <Plus size={15} /> 开启新对话
        </button>

        <div className="chat-side-scroll">
          <div className="chat-side-head chat-materials-head">
            <strong>我的材料</strong>
            <span>{materials.length ? `${materials.length} 批` : "暂无"}</span>
          </div>
          {materials.length === 0 ? (
            <p className="rail-empty">还没有可问答的材料。先到「上传分类」上传并解析，再回来选它。</p>
          ) : (
            <div className="chat-material-list">
              <button
                type="button"
                className={`chat-material-item${scope === "all" ? " on" : ""}`}
                onClick={() => chooseMaterial("all")}
              >
                <span className="chat-material-name">所有材料</span>
                <span className="async-task-meta">跨材料检索与对比</span>
              </button>
              {materials.map((pack) => (
                <button
                  key={pack.task_id}
                  type="button"
                  className={`chat-material-item${scope === "task" && taskId === pack.task_id ? " on" : ""}`}
                  onClick={() => chooseMaterial(pack)}
                  title={pack.file_names.map((name) => displayFilename(name)).join("、")}
                >
                  <span className="chat-material-name">{materialLabel(pack)}</span>
                  <span className="async-task-meta">
                    {pack.file_names.slice(0, 2).map((name) => displayFilename(name)).join("、")}
                  </span>
                </button>
              ))}
            </div>
          )}
          <p className="chat-side-note chat-materials-note">
            点一下就把提问限定到这批材料；打招呼和简单问题不用选。
          </p>

          <div className="chat-side-head">
            <strong>最近问答</strong>
            <span>{history.length ? `${history.length} 条` : "尚无记录"}</span>
          </div>
          {history.length === 0 ? (
            <p className="rail-empty">提问后会在这里留下记录，点击可回填到提问框。</p>
          ) : (
            <div className="assistant-history chat-history">
              {grouped.map((group) => (
                <React.Fragment key={group.label}>
                  <div className="chat-history-date">{group.label}</div>
                  {group.items.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className="assistant-history-item"
                      onClick={() => {
                        setQuestion(item.question);
                        composerRef.current?.focus();
                      }}
                      title="点击填入提问框"
                    >
                      <span className="assistant-history-question">{item.question}</span>
                      <span className="async-task-meta">
                        {item.answer_channel === "general" ? "通用回答" : retrievalModeLabel(item.retrieval_mode)} · {new Date(item.created_at).toLocaleString()}
                      </span>
                    </button>
                  ))}
                </React.Fragment>
              ))}
            </div>
          )}
          <p className="chat-side-note">来自问答审计记录，点击回填原问题；不会恢复历史答案。</p>
        </div>

        <div className="chat-side-foot">
          <div className="rail-card">
            <div className="rail-card-head"><strong>使用提示</strong></div>
            <ul className="rail-notes">
              <li>材料回答只依据你选中的材料生成，引用可点击回跳原图。</li>
              <li>通用回答会明确标注，没有材料依据，不能当作复核结论。</li>
              <li>追问支持「那日期呢」「第二份呢」，切换材料会开启新对话。</li>
            </ul>
          </div>
          <div className="chat-side-meta">本地模型 · 只读 · 答案带来源引用</div>
        </div>
      </aside>

      <div className={`chat-main${messages.length === 0 && !asking ? " is-welcome" : ""}`}>
        <header className="chat-topbar">
          <div className="chat-topbar-left">
            <strong>AI 助手</strong>
            <span className="chat-topbar-sub">本地模型问答，答案附带原文引用</span>
            {status && (
              <span
                className={`assistant-model-badge ${status.chat_ready ? "ready" : status.available ? "loading" : "offline"}`}
                title={status.error || status.privacy || "仅连接本机模型服务"}
              >
                {status.chat_ready
                  ? `${status.provider && status.provider !== "ollama" ? `${status.provider_label ?? status.provider} · ` : ""}${status.chat_model}${status.embed_ready ? ` + ${status.embed_model}` : "（无向量模型）"}`
                  : status.fallback_ready
                    ? `${status.provider_label ?? "云端"} 未就绪 · 回退 ${status.fallback_model}`
                    : status.available
                      ? "本地模型准备中…"
                      : status.ollama?.autostart_enabled === false
                        ? "本地模型未启动 · 已关闭自动拉起，请手动运行 ollama serve"
                        : "本地模型未启动 · 可手动运行 ollama serve"}
              </span>
            )}
          </div>
          <div className="chat-topbar-right">
            {/* 原状态页头整条收起后，运行环境徽标并入这里，信息不丢 */}
            <div className="chat-env" aria-label="运行环境">
              <span className="chat-env-status">
                <ShieldCheck size={13} /> {health ? "模型就绪" : "等待后端"}
              </span>
              <span className="chat-env-meta mono">
                {health?.model_backend ?? "unknown"} / {health?.tokenizer ?? "unknown"}
              </span>
              {software && <span className="chat-env-meta mono">V{software.version}</span>}
            </div>
            <div className="chat-bg-picker" ref={bgPickerRef}>
              <button
                type="button"
                className="chat-top-btn"
                onClick={() => setBgOpen((prev) => !prev)}
                aria-expanded={bgOpen}
                title="更换助手页面背景"
              >
                <Palette size={14} /> 背景
              </button>
              {bgOpen && (
                <div className="chat-bg-menu" role="menu" aria-label="背景选择">
                  <div className="chat-bg-menu-title">页面背景</div>
                  {BG_OPTIONS.map((option) => (
                    <button
                      key={option.key}
                      type="button"
                      role="menuitemradio"
                      aria-checked={bg === option.key}
                      className={`chat-bg-option${bg === option.key ? " on" : ""}`}
                      onClick={() => chooseBg(option.key)}
                    >
                      <i className="chat-bg-swatch" style={{ background: option.swatch }} aria-hidden="true" />
                      <span className="chat-bg-copy">
                        <strong>{option.label}</strong>
                        <small>{option.desc}</small>
                      </span>
                      {bg === option.key && <Check size={14} aria-hidden="true" />}
                    </button>
                  ))}
                  <button className="chat-motion-toggle" type="button" onClick={toggleMotion} aria-pressed={motionOn}>
                    背景动效 <span>{motionOn ? "开" : "关"}</span>
                  </button>
                  <p className="chat-bg-note">选择只保存在本机浏览器，不影响其他页面与账号。</p>
                </div>
              )}
            </div>
          </div>
        </header>

        <div className="chat-scroll" ref={scrollRef}>
          {messages.length === 0 && !asking && (
            <div className="chat-welcome">
              <div className="chat-welcome-mark" aria-hidden="true"><Sparkles size={22} /></div>
              <h2>你好，有什么可以帮你的吗？</h2>
              <p className="assistant-empty-title">从一句话开始</p>
              <p className="assistant-empty-text">
                {mode === "agent"
                  ? "Agent 会自己决定调用哪几个工具（列清单 / 检索 / 抽字段 / 对比 / 要件核对），多步取证后作答，并附上完整工具轨迹。"
                  : "想问材料里的内容，先选一份材料，答案会附原文引用；也可以直接打招呼、问这个平台怎么用。"}
              </p>
              <div className="assistant-examples">
                {examples.map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    className="assistant-example"
                    onClick={() => {
                      setQuestion(sample);
                      composerRef.current?.focus();
                    }}
                  >
                    {sample}
                  </button>
                ))}
              </div>
              {materials.length === 0 && (
                <div className="chat-welcome-guide">
                  <FolderOpen size={17} aria-hidden="true" />
                  <span>还没有可问答的材料。材料类问题需要先上传并解析一份。</span>
                  <button type="button" onClick={onGoWorkbench}>
                    去上传材料 <ArrowRight size={13} />
                  </button>
                </div>
              )}
            </div>
          )}

          {messages.length > 0 && (
            <div className="assistant-followup-hint">
              可以继续追问 · 支持「那日期呢」「第二份呢」「它的金额是多少」；切换材料会开启新对话
            </div>
          )}

          {messages.map((item) => (
            <div className="chat-turn" key={item.id}>
              <div className="chat-question-row">
                <div className="chat-question">{item.question}</div>
              </div>
              <div className="chat-answer-row">
                <span className="chat-avatar" aria-hidden="true"><Sparkles size={14} /></span>
                <AnswerCard result={item.result} answer={item.answer} streaming={false} {...answerCardProps} />
              </div>
            </div>
          ))}

          {asking && (
            <div className="chat-turn">
              <div className="chat-question-row">
                <div className="chat-question">{pendingQuestion}</div>
              </div>
              <div className="chat-answer-row">
                <span className="chat-avatar" aria-hidden="true"><Sparkles size={14} /></span>
                <AnswerCard result={null} answer={answer} streaming {...answerCardProps} />
              </div>
            </div>
          )}
        </div>

        <div className="chat-composer-wrap">
          {toolsOpen && (
            <div className="chat-toolbox">
              <div className="assistant-tool-label">单任务工具（高级）</div>
              <div className="assistant-controls">
                <input
                  className="assistant-task-input"
                  value={taskId}
                  onChange={(event) => {
                    const value = event.target.value;
                    setTaskId(value);
                    setScope(value.trim() ? "task" : "none");
                  }}
                  placeholder="高级：手动输入材料编号（ocr_xxx）"
                  title="普通使用请在输入框下方或左栏点选材料；这里保留给历史任务与调试"
                />
                <button type="button" className="retry-btn" onClick={() => run("summary")} disabled={loading !== null}>
                  {loading === "summary" ? "…" : "摘要"}
                </button>
                <button type="button" className="retry-btn" onClick={() => run("fields")} disabled={loading !== null}>
                  {loading === "fields" ? "…" : "字段问答"}
                </button>
                <button type="button" className="retry-btn" onClick={() => run("missing")} disabled={loading !== null}>
                  {loading === "missing" ? "…" : "缺项解释"}
                </button>
              </div>

              <div className="assistant-tool-label">跨材料检索</div>
              <div className="assistant-controls">
                <input
                  className="assistant-task-input"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="跨材料检索：输入关键词（如「低空经济」）"
                />
                <button type="button" className="retry-btn" onClick={search} disabled={loading !== null}>
                  {loading === "search" ? "…" : "检索"}
                </button>
                {searchMode && <span className="async-task-meta">{searchMode === "hybrid" ? "语义+关键词" : "关键词"}</span>}
              </div>

              {summary && (
                <div className="assistant-result">
                  <div className="assistant-result-title">摘要（{summary.length} 个文件）</div>
                  {summary.map((s) => (
                    <div key={s.filename} className="assistant-summary">
                      <div className="assistant-summary-head">
                        <strong>{s.filename}</strong>
                        <span className="async-task-meta">{s.department} · {s.topic_name} · {s.risk_level}风险 · {s.block_count}块{s.table_count ? ` · ${s.table_count}表` : ""}</span>
                      </div>
                      {s.fields.doc_number && <div className="assistant-field">文号：{s.fields.doc_number}</div>}
                      {s.fields.dates.length > 0 && <div className="assistant-field">日期：{s.fields.dates.join("、")}</div>}
                      {s.fields.amounts.length > 0 && <div className="assistant-field">金额：{s.fields.amounts.join("、")}</div>}
                      <div className="assistant-keyblocks">
                        {s.key_blocks.map((b) => (
                          <div key={b.block_id} className="assistant-keyblock">
                            <span className="assistant-source">[{b.block_id}]</span> {b.text}
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {fields && (
                <div className="assistant-result">
                  <div className="assistant-result-title">字段问答</div>
                  {fields.map((f) => (
                    <div key={f.filename} className="assistant-summary">
                      <strong>{f.filename}</strong>
                      <div className="assistant-field">部门：{f.department.value || "未识别"}
                        {f.department.sources[0] && <span className="assistant-source">[{f.department.sources[0].block_id}]</span>}
                      </div>
                      <div className="assistant-field">文号：{f.doc_number.value || "未识别"}</div>
                      {f.dates.map((d) => <div key={d.value} className="assistant-field">日期：{d.value}</div>)}
                      {f.amounts.map((a) => <div key={a.value} className="assistant-field">金额：{a.value}</div>)}
                    </div>
                  ))}
                </div>
              )}

              {missing && (
                <div className="assistant-result">
                  <div className="assistant-result-title">审批要件缺项解释</div>
                  {!missing.available ? (
                    <div className="async-task-meta">{missing.suggestion}</div>
                  ) : (
                    <>
                      <div className="async-task-meta">已匹配 {missing.matched}/{missing.required}</div>
                      {missing.missing.length ? (
                        <ul className="missing-items">
                          {missing.missing.map((m) => <li key={m.name}>缺 {m.name}</li>)}
                        </ul>
                      ) : (
                        <div className="async-task-meta">要件齐全</div>
                      )}
                      {missing.suggestion && <div className="assistant-field">{missing.suggestion}</div>}
                    </>
                  )}
                </div>
              )}

              {hits && (
                <div className="assistant-result">
                  <div className="assistant-result-title">检索结果（{hits.length} 条命中）</div>
                  {hits.length === 0 && <div className="async-task-meta">未找到匹配内容。</div>}
                  {hits.map((h, i) => (
                    <div key={`${h.task_id}-${h.block_id}-${i}`} className="assistant-summary">
                      <div className="assistant-summary-head">
                        <strong>{h.filename}</strong>
                        <span className="assistant-source">任务 {h.task_id} · [{h.block_id}]</span>
                      </div>
                      <div className="assistant-keyblock">{h.text}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {error && (
            <div className={`error chat-error${errorGuide ? " guide" : ""}`}>
              {errorGuide && <FolderOpen size={14} aria-hidden="true" />}
              {error}
            </div>
          )}

          <div className="chat-composer">
            <textarea
              ref={composerRef}
              className="chat-input"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && !asking) {
                  event.preventDefault();
                  void ask();
                }
              }}
              placeholder={
                mode === "agent"
                  ? "开放式问题，如：金额最高的那份材料，它的发文单位和缺项分别是什么？"
                  : "用自然语言提问，如：这份材料的预算是多少？"
              }
              disabled={asking}
              rows={2}
              aria-label="向 AI 助手提问"
            />
            <div className="chat-composer-bar">
              <div className="chat-chips">
                <div className="assistant-mode-toggle" role="group" aria-label="问答方式">
                  <button
                    type="button"
                    className={mode === "route" ? "on" : ""}
                    onClick={() => setMode("route")}
                    disabled={asking}
                    title="确定性路由 + RAG：字段与算术由代码算，引用编号在固定证据集里映射"
                  >
                    可靠问答
                  </button>
                  <button
                    type="button"
                    className={mode === "agent" ? "on" : ""}
                    onClick={() => setMode("agent")}
                    disabled={asking || agentStatus?.ready === false}
                    title={
                      agentStatus?.ready === false
                        ? agentStatus.reason
                        : "LangGraph Agent：模型自选工具、多步取证后作答，附完整工具轨迹"
                    }
                  >
                    Agent 探索
                  </button>
                </div>
                <button
                  type="button"
                  className={`chat-chip${toolsOpen ? " on" : ""}`}
                  onClick={() => setToolsOpen((prev) => !prev)}
                  aria-expanded={toolsOpen}
                  title="摘要 / 字段问答 / 缺项解释 / 跨材料检索"
                >
                  <Wrench size={13} /> 工具箱
                </button>
                <div className="chat-material-picker" ref={materialPickerRef}>
                  <button
                    type="button"
                    className={`chat-chip chat-material-trigger${scope !== "none" ? " chosen" : ""}${materialPickerOpen ? " open" : ""}`}
                    onClick={() => setMaterialPickerOpen((prev) => !prev)}
                    aria-expanded={materialPickerOpen}
                    title="选择这次要查的材料"
                  >
                    <FolderOpen size={13} /> {materialSummary} <ChevronDown size={12} />
                  </button>
                  {materialPickerOpen && (
                    <div className="chat-material-menu">
                      <div className="chat-bg-menu-title">选择要查的材料</div>
                      <button
                        type="button"
                        className={`chat-material-option${scope === "all" ? " on" : ""}`}
                        onClick={() => chooseMaterial("all")}
                      >
                        <strong>所有材料</strong>
                        <small>跨材料检索与对比</small>
                      </button>
                      {materials.map((pack) => (
                        <button
                          key={pack.task_id}
                          type="button"
                          className={`chat-material-option${scope === "task" && taskId === pack.task_id ? " on" : ""}`}
                          onClick={() => chooseMaterial(pack)}
                        >
                          <strong>{materialLabel(pack)}</strong>
                          <small>{pack.file_names.slice(0, 2).map((name) => displayFilename(name)).join("、")}</small>
                        </button>
                      ))}
                      {materials.length === 0 && (
                        <p className="chat-bg-note">还没有可问答的材料，先到「上传分类」上传并解析一份。</p>
                      )}
                    </div>
                  )}
                </div>
              </div>
              <button
                type="button"
                className="chat-send"
                onClick={ask}
                disabled={asking || !question.trim()}
                title={asking ? (mode === "agent" ? "工具调用中" : "生成中") : "提问（Enter 发送，Shift+Enter 换行）"}
                aria-label="提问"
              >
                {asking ? <Loader2 size={17} className="spin" /> : <ArrowUp size={18} />}
              </button>
            </div>
          </div>
          <p className="chat-composer-hint">
            材料回答只依据你选中的材料，引用可点击回跳原图；通用回答会明确标注，不作复核依据。
            本地模型，只读。{turns.length > 0 && ` 当前会话 ${turns.length} 轮追问。`}
          </p>
        </div>
      </div>

      {evidence && (
        <OcrReview
          taskId={evidence.taskId}
          filename={evidence.filename}
          imageUrl={evidence.imageUrl}
          blocks={evidence.blocks}
          tables={evidence.tables}
          token={token}
          initialBlockId={evidence.initialBlockId}
          initialBbox={evidence.initialBbox}
          onClose={() => setEvidence(null)}
          onSaved={() => undefined}
        />
      )}
    </section>
  );
}
