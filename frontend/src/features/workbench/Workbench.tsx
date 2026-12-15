// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { AlertTriangle, Archive, Camera, CheckCircle2, ChevronDown, ChevronUp, ClipboardCheck, Download, FileStack, FileText, FolderOpen, FolderTree, Loader2, Network, RotateCw, Save, Search, UploadCloud, X } from "lucide-react";
import { API_BASE, AuthError, apiFetch, downloadFile } from "../../api/client";
import { OcrReview } from "../review/OcrReview";
import { CameraCapture } from "./CameraCapture";
import { PreprocessPreview } from "./PreprocessPreview";
import { displayFilename, formatBytes, formatMissing, formatParseMeta, formatSource, isImageFile, isPdfFile, loadImage, preprocessLabel, statusLabel, taskLabel, taskProgressView, unique } from "../../shared/format";
import type { AsyncTask, CategoryOption, ClassificationResult, CompletenessResult, CorrectionResponse, JobResponse, LifecycleSummary, OcrBlock, OcrFileLayout, OcrFileResult, PreprocessResponse, TableStructure, UploadItem } from "../../shared/types";
import { FileTypeIcon, Metric } from "../../shared/ui";

export function Workbench({ token, onAuthError }: { token: string; onAuthError: () => void }) {
  const [items, setItems] = React.useState<UploadItem[]>([]);
  const [cameraOpen, setCameraOpen] = React.useState(false);
  const [preprocessResult, setPreprocessResult] = React.useState<PreprocessResponse | null>(null);
  const [preprocessLoading, setPreprocessLoading] = React.useState(false);
  const [asyncTasks, setAsyncTasks] = React.useState<AsyncTask[]>([]);
  const [expandedOcr, setExpandedOcr] = React.useState<Record<string, boolean>>({});
  const [copiedTaskId, setCopiedTaskId] = React.useState("");
  const [reviewTarget, setReviewTarget] = React.useState<{ taskId: string; filename: string; imageUrl: string; file?: File; blocks: OcrBlock[]; tables?: TableStructure[]; layout?: OcrFileLayout } | null>(null);
  const [classifyResults, setClassifyResults] = React.useState<Record<string, Array<Record<string, unknown>>>>({});
  const [classifyCompleteness, setClassifyCompleteness] = React.useState<Record<string, CompletenessResult>>({});
  const [classifyLoading, setClassifyLoading] = React.useState<string | null>(null);
  const [editingClassify, setEditingClassify] = React.useState<{ taskId: string; filename: string; department: string; topic: string } | null>(null);
  // 结果区两个视图：分类归档 / OCR 解析。上传区始终居中在上方，不随视图移动。
  const [resultView, setResultView] = React.useState<"classification" | "parsing">("classification");
  const [results, setResults] = React.useState<ClassificationResult[]>([]);
  const [categories, setCategories] = React.useState<CategoryOption[]>([]);
  const [job, setJob] = React.useState<JobResponse | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [packaging, setPackaging] = React.useState(false);
  const [error, setError] = React.useState("");
  const [saveMessage, setSaveMessage] = React.useState("");
  const [departmentCandidates, setDepartmentCandidates] = React.useState<CorrectionResponse["unrecognized_department_candidates"]>([]);
  const [completeness, setCompleteness] = React.useState<CompletenessResult | null>(null);
  const [lifecycle, setLifecycle] = React.useState<LifecycleSummary | null>(null);
  const [query, setQuery] = React.useState("");
  const [department, setDepartment] = React.useState("");
  const [topic, setTopic] = React.useState("");
  const [risk, setRisk] = React.useState("");
  const [reviewOnly, setReviewOnly] = React.useState(false);
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const idRef = React.useRef(0);

  React.useEffect(() => {
    apiFetch<{ categories: CategoryOption[] }>("/api/categories", token)
      .then((data) => setCategories(data.categories ?? []))
      .catch((err) => {
        if (err instanceof AuthError) onAuthError();
      });
  }, [token, onAuthError]);

  const departments = unique(results.map((item) => item.department));
  const topics = unique(results.map((item) => `${item.classification_code} ${item.topic_name}`));
  const filtered = results.filter((item) => {
    const haystack = [
      item.filename,
      item.department,
      item.topic_name,
      item.classification_code,
      item.review_reason,
      item.risk_factors,
      item.hit_keywords,
      item.evidence_text,
      item.content_preview
    ].join(" ").toLowerCase();
    return (!query || haystack.includes(query.toLowerCase()))
      && (!department || item.department === department)
      && (!topic || `${item.classification_code} ${item.topic_name}` === topic)
      && (!risk || item.risk_level === risk)
      && (!reviewOnly || Number(item.suggest_manual_review) === 1);
  });

  const reviewCount = results.filter((item) => Number(item.suggest_manual_review) === 1).length;
  const highRiskCount = results.filter((item) => item.risk_level === "高").length;
  const departmentCount = departments.length;
  const topicCount = unique(results.map((item) => item.classification_code)).length;

  function addFiles(nextFiles: FileList | File[]) {
    setItems((current) => {
      const byKey = new Map(current.map((item) => [`${item.file.name}-${item.file.size}`, item]));
      Array.from(nextFiles).forEach((file) => {
        const key = `${file.name}-${file.size}`;
        if (byKey.has(key)) return;
        byKey.set(key, {
          id: `f${idRef.current++}`,
          file,
          previewUrl: isImageFile(file) ? URL.createObjectURL(file) : null,
          rotation: 0,
        });
      });
      return Array.from(byKey.values());
    });
    setError("");
  }

  function removeItem(id: string) {
    setItems((current) => {
      const target = current.find((item) => item.id === id);
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return current.filter((item) => item.id !== id);
    });
  }

  function moveItem(id: string, direction: -1 | 1) {
    setItems((current) => {
      const index = current.findIndex((item) => item.id === id);
      const nextIndex = index + direction;
      if (index < 0 || nextIndex < 0 || nextIndex >= current.length) return current;
      const next = [...current];
      [next[index], next[nextIndex]] = [next[nextIndex], next[index]];
      return next;
    });
  }

  async function rotateItem(id: string) {
    const target = items.find((item) => item.id === id);
    if (!target || !isImageFile(target.file) || !target.previewUrl) return;
    try {
      const image = await loadImage(target.previewUrl);
      const rotated = (target.rotation + 90) % 360;
      const canvas = document.createElement("canvas");
      if (rotated % 180 === 0) {
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
      } else {
        canvas.width = image.naturalHeight;
        canvas.height = image.naturalWidth;
      }
      const context = canvas.getContext("2d");
      if (!context) return;
      context.translate(canvas.width / 2, canvas.height / 2);
      context.rotate((rotated * Math.PI) / 180);
      context.drawImage(image, -image.naturalWidth / 2, -image.naturalHeight / 2);
      const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, target.file.type || "image/png"));
      if (!blob) return;
      const nextFile = new File([blob], target.file.name, { type: target.file.type || "image/png" });
      const nextUrl = URL.createObjectURL(nextFile);
      URL.revokeObjectURL(target.previewUrl);
      setItems((current) => current.map((item) => (
        item.id === id ? { ...item, file: nextFile, previewUrl: nextUrl, rotation: rotated } : item
      )));
    } catch {
      setError("图片旋转失败");
    }
  }

  async function previewPreprocess() {
    const imageItems = items.filter((item) => isImageFile(item.file));
    if (!imageItems.length) return;
    setPreprocessLoading(true);
    setError("");
    const formData = new FormData();
    imageItems.forEach((item) => formData.append("files", item.file));
    try {
      const data = await apiFetch<PreprocessResponse>("/api/preprocess/preview", token, {
        method: "POST",
        body: formData,
      });
      setPreprocessResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "预处理失败");
    } finally {
      setPreprocessLoading(false);
    }
  }

  const refreshAsyncTasks = React.useCallback(async () => {
    try {
      const data = await apiFetch<{ tasks: AsyncTask[] }>("/api/tasks", token);
      setAsyncTasks(data.tasks);
    } catch {
      // 轮询失败静默忽略
    }
  }, [token]);

  React.useEffect(() => {
    refreshAsyncTasks();
  }, [refreshAsyncTasks]);

  React.useEffect(() => {
    const hasActive = asyncTasks.some((t) => t.status === "queued" || t.status === "processing");
    if (!hasActive) return;
    const timer = window.setInterval(() => { refreshAsyncTasks(); }, 1500);
    return () => window.clearInterval(timer);
  }, [asyncTasks, refreshAsyncTasks]);

  async function submitOcrParseTask() {
    const parseItems = items.filter((item) => isImageFile(item.file) || isPdfFile(item.file));
    if (!parseItems.length) return;
    const formData = new FormData();
    parseItems.forEach((item) => formData.append("files", item.file));
    try {
      await apiFetch<{ task_id: string }>("/api/tasks/ocr_parse", token, {
        method: "POST",
        body: formData,
      });
      setError("");
      // 提交后直接把结果区切到解析视图，用户不用再猜「结果去哪了」。
      setResultView("parsing");
      await refreshAsyncTasks();
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交 OCR 解析失败");
    }
  }

  async function retryAsyncTask(taskId: string) {
    try {
      await apiFetch<{ task_id: string }>(`/api/tasks/${taskId}/retry`, token, { method: "POST" });
      await refreshAsyncTasks();
    } catch (err) {
      setError(err instanceof Error ? err.message : "重试失败");
    }
  }

  async function copyTaskId(taskId: string) {
    try {
      await navigator.clipboard.writeText(taskId);
      setCopiedTaskId(taskId);
      setTimeout(() => setCopiedTaskId(""), 1500);
    } catch {
      setError("复制失败，请手动选中任务 ID");
    }
  }

  function openReview(
    taskId: string,
    file: OcrFileResult,
    fileIndex: number,
    blocks: OcrBlock[],
    tables?: TableStructure[],
    layout?: OcrFileLayout
  ) {
    const sourceName = file.source_filename || file.filename;
    // 只有图片才有浏览器本地预览；PDF 必须用后端页面图，避免拿缩略图冒充当前页。
    // 预处理生效时 OCR bbox 属于处理图坐标系，必须显示处理图，否则高亮错位。
    const item = items.find((it) => it.file.name === sourceName && isImageFile(it.file));
    const useBackendImage = Boolean(file.preprocess?.applied) || !item?.previewUrl;
    const imageUrl = useBackendImage
      ? `${API_BASE}/api/tasks/${taskId}/page-image/${fileIndex}?token=${encodeURIComponent(token)}`
      : (item?.previewUrl as string);
    setReviewTarget({
      taskId,
      filename: file.filename,
      imageUrl,
      file: item?.file,
      blocks,
      tables,
      layout,
    });
  }

  async function classifyOcrResult(taskId: string) {
    setClassifyLoading(taskId);
    try {
      const data = await apiFetch<{ results: Array<Record<string, unknown>>; completeness?: CompletenessResult }>(`/api/tasks/${taskId}/classify`, token, { method: "POST" });
      setClassifyResults((current) => ({ ...current, [taskId]: data.results }));
      if (data.completeness) {
        setClassifyCompleteness((current) => ({ ...current, [taskId]: data.completeness! }));
      }
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "分类失败");
    } finally {
      setClassifyLoading(null);
    }
  }

  async function saveClassificationCorrection(taskId: string, filename: string, originalDepartment: string, originalTopic: string, correctedDepartment: string, correctedTopic: string) {
    try {
      await apiFetch(`/api/tasks/${taskId}/classify-corrections`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          corrections: [{
            filename,
            original_department: originalDepartment,
            corrected_department: correctedDepartment,
            original_topic_name: originalTopic,
            corrected_topic_name: correctedTopic,
          }],
        }),
      });
      setClassifyResults((current) => {
        const list = current[taskId];
        if (!list) return current;
        return {
          ...current,
          [taskId]: list.map((r) => (
            String(r.filename) === filename
              ? {
                  ...r,
                  department: correctedDepartment,
                  topic_name: correctedTopic,
                  classification_code: categories.find((c) => c.topic_name === correctedTopic)?.classification_code
                    ?? r.classification_code,
                  // 人工改判后后端会把该明细移出复核池，卡片状态同步，避免继续显示「待复核」
                  suggest_manual_review: 0,
                  review_reason: "",
                  _corrected: true,
                }
              : r
          )),
        };
      });
      setEditingClassify(null);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "保存分类修正失败");
    }
  }

  async function exportOcrResult(taskId: string, format: string) {
    try {
      await downloadFile(
        `/api/tasks/${taskId}/export?format=${format}`,
        token,
        {},
        `${taskId}_导出`
      );
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "导出失败");
    }
  }

  /** 只按文件格式分目录打包：不跑 OCR/分类，上传完点一下就能下载。 */
  async function packageByFormat() {
    if (!items.length) {
      setError("请先上传至少一个文件");
      return;
    }
    setPackaging(true);
    setError("");
    try {
      const formData = new FormData();
      items.forEach((item) => formData.append("files", item.file));
      await downloadFile("/api/package-by-format", token, { method: "POST", body: formData }, "按格式整理.zip");
      setSaveMessage("已按文件格式分目录打包，压缩包内含整理清单。");
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "按格式整理失败");
    } finally {
      setPackaging(false);
    }
  }

  async function exportGroundTruth(taskId: string) {
    try {
      const data = await apiFetch<Record<string, unknown>>(`/api/tasks/${taskId}/annotations/export`, token);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `ground_truth_${taskId}.json`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "导出金标准失败");
    }
  }

  async function classifyAndExport() {
    if (!items.length) {
      setError("请先上传至少一个文件");
      return;
    }
    setLoading(true);
    setError("");
    setJob(null);
    const formData = new FormData();
    items.forEach((item) => formData.append("files", item.file));
    try {
      const data = await apiFetch<JobResponse>("/api/classify-and-export", token, {
        method: "POST",
        body: formData
      });
      setResults(data.results);
      setJob(data);
      setCompleteness(data.completeness ?? null);
      setLifecycle(data.lifecycle ?? null);
      setSaveMessage("");
      setDepartmentCandidates([]);
      setResultView("classification");
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "分类失败");
    } finally {
      setLoading(false);
    }
  }

  function updateResult(filename: string, patch: Partial<ClassificationResult>) {
    setResults((current) => current.map((item) => (
      item.filename === filename ? { ...item, ...patch } : item
    )));
    setSaveMessage("");
  }

  function updateTopic(filename: string, value: string) {
    const selected = categories.find((item) => `${item.classification_code} ${item.topic_name}` === value);
    if (!selected) return;
    updateResult(filename, {
      classification_code: selected.classification_code,
      topic_name: selected.topic_name,
      predicted_label: selected.topic_name,
    } as Partial<ClassificationResult>);
  }

  async function saveCorrections() {
    if (!job || !results.length) return;
    setSaving(true);
    setError("");
    try {
      const data = await apiFetch<CorrectionResponse>(`/api/jobs/${job.job_id}/corrections`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          results: results.map((item) => ({
            filename: item.filename,
            department: item.department,
            classification_code: item.classification_code,
            topic_name: item.topic_name,
            suggest_manual_review: Number(item.suggest_manual_review),
            review_reason: item.review_reason,
          }))
        })
      });
      setJob((current) => current ? { ...current, job_id: data.job_id, download_url: data.download_url } : current);
      setDepartmentCandidates(data.unrecognized_department_candidates ?? []);
      setCompleteness(data.completeness ?? completeness);
      setLifecycle(data.lifecycle ?? lifecycle);
      setSaveMessage(`已保存 ${data.correction_count} 条修正，沉淀 ${data.labeled_sample_append_count ?? 0} 条训练样本，并生成新的分类 ZIP。`);
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "保存修正失败");
    } finally {
      setSaving(false);
    }
  }

  function downloadZip() {
    if (!job) return;
    window.location.href = `${API_BASE}${job.download_url}?token=${encodeURIComponent(token)}`;
  }

  async function refreshCompleteness() {
    if (!results.length) return;
    setSaving(true);
    setError("");
    try {
      const data = await apiFetch<{ completeness: CompletenessResult; lifecycle: LifecycleSummary }>("/api/check-completeness", token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ results })
      });
      setCompleteness(data.completeness ?? null);
      setLifecycle(data.lifecycle ?? null);
      setSaveMessage("已重新生成完整性检查和生命周期摘要。");
    } catch (err) {
      if (err instanceof AuthError) return onAuthError();
      setError(err instanceof Error ? err.message : "完整性检查失败");
    } finally {
      setSaving(false);
    }
  }

  const activeTask = asyncTasks.find((t) => t.status === "queued" || t.status === "processing");
  const activeView = activeTask ? taskProgressView(activeTask) : null;
  const succeededCount = asyncTasks.filter((t) => t.status === "succeeded").length;
  // 旧文案把「列表任务总数」写成「已完成 N 个任务」，与卡片上的处理中状态自相矛盾。
  const activeSummary = activeTask && activeView
    ? `${activeView.label}${activeView.percent != null ? ` ${activeView.percent}%` : ""}`
    : succeededCount
      ? `已完成 ${succeededCount} 个解析任务`
      : "";

  return (
    <section className="workspace workbench-workspace">
      <div className="left-rail">
        <aside className="upload-panel">
          <div
            className="dropzone"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              addFiles(event.dataTransfer.files);
            }}
            onClick={() => inputRef.current?.click()}
            role="button"
            tabIndex={0}
          >
            <UploadCloud size={34} />
            <strong>拖拽或选择文件</strong>
            <span>支持 PDF、Word、Excel、CSV、TXT 和图片 OCR 扩展</span>
            <div className="dropzone-actions">
              <button
                type="button"
                className="choose-file-button"
                onClick={(event) => {
                  event.stopPropagation();
                  inputRef.current?.click();
                }}
              >
                <FolderOpen size={16} /> 选择文件
              </button>
              <button
                type="button"
                className="camera-button"
                onClick={(event) => {
                  event.stopPropagation();
                  setCameraOpen(true);
                }}
              >
                <Camera size={16} /> 拍摄照片
              </button>
            </div>
            <input
              ref={inputRef}
              type="file"
              multiple
              hidden
              onChange={(event) => event.target.files && addFiles(event.target.files)}
            />
          </div>

          <div className="file-list">
            <div className="section-title">
              <FileStack size={16} />
              <span>待分类文件</span>
              <b>{items.length}</b>
            </div>
            {items.length ? items.map((item, index) => (
              <div className="file-row-wrap" key={item.id}>
                <div className="file-row scan-row">
                  {item.previewUrl ? (
                    <img
                      className="file-thumb"
                      src={item.previewUrl}
                      alt={item.file.name}
                      style={{ transform: `rotate(${item.rotation}deg)` }}
                    />
                  ) : (
                    <FileTypeIcon name={item.file.name} />
                  )}
                  <div className="file-meta">
                    <strong>{item.file.name}</strong>
                    <span>{formatBytes(item.file.size)}{item.rotation ? ` · 已旋转 ${item.rotation}°` : ""}</span>
                  </div>
                  <div className="file-ops">
                    <button type="button" onClick={() => moveItem(item.id, -1)} disabled={index === 0} aria-label="上移"><ChevronUp size={14} /></button>
                    <button type="button" onClick={() => moveItem(item.id, 1)} disabled={index === items.length - 1} aria-label="下移"><ChevronDown size={14} /></button>
                    {isImageFile(item.file) && (
                      <button type="button" onClick={() => rotateItem(item.id)} aria-label="旋转 90°"><RotateCw size={14} /></button>
                    )}
                    <button type="button" onClick={() => removeItem(item.id)} aria-label={`移除 ${item.file.name}`}><X size={14} /></button>
                  </div>
                </div>
              </div>
            )) : <p className="empty">还没有选择文件。</p>}
          </div>

          {/* 「后台渲染 PDF」与 PDF 逐页预览均已移除：前者只产出无消费方的缩略图，
              后者的页序/旋转不回传后端。PDF 按页解析走 vision/pdf_parse.py。 */}
          {items.some((item) => isImageFile(item.file) || isPdfFile(item.file)) && (
            <button type="button" className="secondary-action" onClick={submitOcrParseTask}>
              <FileText size={18} /> OCR 识别解析（图片/PDF）
            </button>
          )}

          {error && <div className="error">{error}</div>}
          {items.some((item) => isImageFile(item.file)) && (
            <button
              type="button"
              className="secondary-action"
              onClick={previewPreprocess}
              disabled={preprocessLoading}
            >
              {preprocessLoading ? <Loader2 className="spin" size={18} /> : <Search size={18} />}
              {preprocessLoading ? "预处理中…" : "预处理预览（质量检查 + 纸张校正）"}
            </button>
          )}
          <button className="secondary-action" type="button" onClick={packageByFormat} disabled={packaging || !items.length}>
            {packaging ? <Loader2 className="spin" size={18} /> : <FolderTree size={18} />}
            {packaging ? "正在打包" : "仅按格式整理并下载（不分类，更快）"}
          </button>
          <button className="primary-action" type="button" onClick={classifyAndExport} disabled={loading || !items.length}>
            {loading ? <Loader2 className="spin" size={18} /> : <Archive size={18} />}
            {loading ? "正在识别分类" : "开始分类并生成 ZIP"}
          </button>
          <button className="secondary-action" type="button" onClick={downloadZip} disabled={!job}>
            <Download size={18} />
            下载分类文件夹 ZIP
          </button>
          <button className="secondary-action" type="button" onClick={saveCorrections} disabled={!job || saving || !results.length}>
            {saving ? <Loader2 className="spin" size={18} /> : <Save size={18} />}
            {saving ? "正在保存修正" : "保存修正并重打包"}
          </button>
          <button className="secondary-action" type="button" onClick={refreshCompleteness} disabled={!results.length || saving}>
            <ClipboardCheck size={18} />
            重新检查完整性
          </button>
            {activeTask && activeView && (
              <div className="inline-task-status" title="解析任务进行中">
                <Loader2 size={14} className="spin" />
                <span className="inline-task-label">
                  {activeView.label}{activeView.percent != null ? ` ${activeView.percent}%` : ""}
                </span>
                <div className={`inline-progress${activeView.indeterminate ? " progress-indeterminate" : ""}`}>
                  <div
                    className="inline-progress-fill"
                    style={activeView.percent != null ? { width: `${activeView.percent}%` } : undefined}
                  />
                </div>
              </div>
            )}
        </aside>
      </div>

      {/* 两条链路的结果共用一个区域：分类归档 / OCR 解析，不再各占一块割裂的位置。 */}
      <div className="result-tabs" role="tablist" aria-label="结果视图">
        <button
          type="button"
          role="tab"
          aria-selected={resultView === "classification"}
          className={resultView === "classification" ? "active" : ""}
          onClick={() => setResultView("classification")}
        >
          分类结果{results.length ? ` · ${results.length}` : ""}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={resultView === "parsing"}
          className={resultView === "parsing" ? "active" : ""}
          onClick={() => setResultView("parsing")}
        >
          解析结果{asyncTasks.length ? ` · ${asyncTasks.length}` : ""}
        </button>
        {activeSummary && <span className="result-tabs-state">{activeSummary}</span>}
      </div>

      {resultView === "parsing" && asyncTasks.length > 0 && (
          <section className="task-dock" aria-label="解析结果">
            <div className="task-dock-head parse-head">
              <FileText size={16} />
              <span>解析结果</span>
              <b>{asyncTasks.length}</b>
              {activeSummary && <span className="task-dock-summary">{activeSummary}</span>}
            </div>
            <div className="async-tasks">
              {asyncTasks.map((task) => (
                <div className="async-task" key={task.task_id}>
                  <div className="async-task-head">
                    <span className="async-task-type">{taskLabel(task.task_type)}</span>
                    <span className={`badge badge-${task.status}`}>{statusLabel(task.status)}</span>
                  </div>
                  {task.task_type === "ocr_parse" && (
                    <div className="async-task-id parse-task-id">
                      <span>任务编号（AI 助手查询用）</span>
                      <code>{task.task_id}</code>
                      <button type="button" onClick={() => copyTaskId(task.task_id)}>
                        {copiedTaskId === task.task_id ? "已复制" : "复制"}
                      </button>
                    </div>
                  )}
                  {(task.status === "processing" || task.status === "queued") && (() => {
                    const view = taskProgressView(task);
                    return (
                      <div className="task-stage">
                        <span className="task-stage-label">{view.label}{view.percent != null ? ` ${view.percent}%` : ""}</span>
                        <div className={`progress-bar${view.indeterminate ? " progress-indeterminate" : ""}`}>
                          <div className="progress-fill" style={view.percent != null ? { width: `${view.percent}%` } : undefined} />
                        </div>
                      </div>
                    );
                  })()}
                  {task.status === "succeeded" && task.result?.total_pages != null && (
                    <span className="async-task-meta">已渲染 {task.result.total_pages} 页</span>
                  )}
                  {task.status === "succeeded" && task.task_type === "ocr_parse" && task.result?.files && (
                    <div className="async-task-ocr">
                      {(expandedOcr[task.task_id] ? task.result.files : task.result.files.slice(0, 3)).map((f, fileIndex) => (
                        <div key={f.filename} className="ocr-file-result">
                          <div className="ocr-file-head">
                            <span className="async-task-meta">
                              {displayFilename(f.source_filename || f.filename)}
                              {f.page_number ? ` · 第 ${f.page_number}${f.page_count ? `/${f.page_count}` : ""} 页` : ""}
                              {" · "}识别 {f.block_count ?? 0} 块
                              {f.source_type === "text" ? "（文本层提取）" : ""}
                              {f.ocr_available === false ? "（OCR 不可用）" : ""}
                              {f.preprocess?.applied
                                ? `（已预处理：${preprocessLabel(f.preprocess.operations, f.preprocess.rotation_applied_deg)}）`
                                : ""}
                              {f.error ? `（${f.error}）` : ""}
                            </span>
                            {f.blocks && f.blocks.length > 0 && (
                              <button
                                type="button"
                                className="retry-btn"
                                onClick={() => openReview(task.task_id, f, fileIndex, f.blocks!, f.tables, f.layout)}
                              >
                                图文复核
                              </button>
                            )}
                          </div>
                          {f.full_text && <div className="ocr-text">{f.full_text.slice(0, 200)}</div>}
                        </div>
                      ))}
                      {task.result.files.length > 3 && (
                        <div className="ocr-more">
                          <span>共 {task.result.files.length} 页 · 已显示 {expandedOcr[task.task_id] ? task.result.files.length : 3} 页</span>
                          <button
                            type="button"
                            className="retry-btn"
                            onClick={() => setExpandedOcr((prev) => ({ ...prev, [task.task_id]: !prev[task.task_id] }))}
                          >
                            {expandedOcr[task.task_id] ? "收起" : `展开其余 ${task.result.files.length - 3} 页`}
                          </button>
                        </div>
                      )}
                      <div className="ocr-classify-row">
                        <button type="button" className="retry-btn" onClick={() => classifyOcrResult(task.task_id)} disabled={classifyLoading === task.task_id}>
                          {classifyLoading === task.task_id ? "分类中…" : "接入分类"}
                        </button>
                        <button type="button" className="retry-btn" onClick={() => exportOcrResult(task.task_id, "all")}>
                          导出结果（ZIP）
                        </button>
                        <button type="button" className="retry-btn" onClick={() => exportOcrResult(task.task_id, "pdf")}>
                          可搜索 PDF
                        </button>
                        <button type="button" className="retry-btn" onClick={() => exportGroundTruth(task.task_id)}>
                          导出金标准
                        </button>
                      </div>
                      {classifyCompleteness[task.task_id] && (
                        <div className="classify-completeness">
                          <span className="async-task-meta">
                            审批要件：已匹配 {classifyCompleteness[task.task_id].matched_count}/{classifyCompleteness[task.task_id].required_count}
                          </span>
                          {classifyCompleteness[task.task_id].missing_items.length > 0 ? (
                            <ul className="missing-items">
                              {classifyCompleteness[task.task_id].missing_items.map((m) => (
                                <li key={m.name}>缺 {m.name}</li>
                              ))}
                            </ul>
                          ) : (
                            <span className="async-task-meta">要件齐全</span>
                          )}
                        </div>
                      )}
                      {classifyResults[task.task_id] && (
                        <div className="classify-results">
                          {classifyResults[task.task_id].map((r) => {
                            const isEditing = editingClassify?.taskId === task.task_id && editingClassify?.filename === String(r.filename);
                            return (
                              <div key={String(r.filename)} className="classify-result">
                                {isEditing && editingClassify ? (
                                  <div className="classify-edit">
                                    <input
                                      className="inline-input"
                                      value={editingClassify.department}
                                      onChange={(event) => setEditingClassify({ ...editingClassify, department: event.target.value })}
                                      aria-label={`修正 ${String(r.filename)} 的部门`}
                                    />
                                    <select
                                      className="inline-select"
                                      value={editingClassify.topic}
                                      onChange={(event) => setEditingClassify({ ...editingClassify, topic: event.target.value })}
                                      aria-label={`修正 ${String(r.filename)} 的类别`}
                                    >
                                      {categories.map((c) => (
                                        <option key={`${c.classification_code}-${c.topic_name}`} value={c.topic_name}>
                                          {c.classification_code} {c.topic_name}
                                        </option>
                                      ))}
                                    </select>
                                    <button
                                      type="button"
                                      className="retry-btn"
                                      onClick={() => saveClassificationCorrection(
                                        task.task_id, String(r.filename),
                                        String(r.department ?? ""), String(r.topic_name ?? ""),
                                        editingClassify.department, editingClassify.topic,
                                      )}
                                    >
                                      保存
                                    </button>
                                    <button type="button" className="retry-btn" onClick={() => setEditingClassify(null)}>取消</button>
                                  </div>
                                ) : (
                                  <>
                                    <span className="badge badge-succeeded">{String(r.topic_name ?? "")}</span>
                                    <span className="async-task-meta">{String(r.department ?? "")} · {String(r.risk_level ?? "")}风险</span>
                                    {Number(r.suggest_manual_review) === 1 && (
                                      <span className="review-status status-待复核">待复核</span>
                                    )}
                                    {Number(r.suggest_manual_review) === 1 && Boolean(r.review_reason) && (
                                      <span className="async-task-meta">复核原因：{String(r.review_reason)}</span>
                                    )}
                                    {Boolean(r._corrected) && <span className="async-task-meta">已修正</span>}
                                    <button
                                      type="button"
                                      className="retry-btn"
                                      onClick={() => setEditingClassify({ taskId: task.task_id, filename: String(r.filename), department: String(r.department ?? ""), topic: String(r.topic_name ?? "") })}
                                    >
                                      修正分类
                                    </button>
                                  </>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                  {task.status === "failed" && (
                    <div className="async-task-fail">
                      <span className="async-task-error">{task.error}</span>
                      <button type="button" className="retry-btn" onClick={() => retryAsyncTask(task.task_id)}>重试</button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </section>
        )}

      {resultView === "parsing" && asyncTasks.length === 0 && (
        <section className="task-dock parse-empty">
          还没有解析结果。上传图片或 PDF 后，点上方「OCR 识别解析」即可逐页查看文本、做图文复核并导出。
        </section>
      )}

      {resultView === "classification" && (
      <section className="result-panel">
        <div className="metrics">
          <Metric label="处理文件" value={results.length || items.length} hint={results.length ? "已完成分类" : "待上传"} />
          <Metric label="识别部门" value={departmentCount} hint="按规则归并" />
          <Metric label="分类数" value={topicCount} hint="分类号 C01 起" />
          <Metric label="复核候选" value={reviewCount} hint="低置信或敏感材料" />
          <Metric label="高风险" value={highRiskCount} hint="优先人工复核" />
          <Metric label="完整度" value={completeness ? `${Math.round(completeness.completeness_score * 100)}%` : "-"} hint={completeness?.completeness_level ?? "待检查"} />
        </div>

        {(completeness || lifecycle) && (
          <div className="insight-grid">
            {completeness && (
              <section className="insight-block">
                <div className="insight-title">
                  <ClipboardCheck size={17} />
                  <strong>审批材料完整性</strong>
                  <span>{completeness.completeness_level}</span>
                </div>
                <p>{completeness.overall_suggestion}</p>
                <div className="mini-facts">
                  <span>已匹配 {completeness.matched_count}/{completeness.required_count}</span>
                  <span>缺项 {completeness.missing_count}</span>
                  <span>异常 {completeness.anomalies.length}</span>
                </div>
                <small>{formatMissing(completeness)}</small>
              </section>
            )}
            {lifecycle && (
              <section className="insight-block">
                <div className="insight-title">
                  <Network size={17} />
                  <strong>项目生命周期关系</strong>
                  <span>{lifecycle.project_name}</span>
                </div>
                <p>{lifecycle.department_count} 个部门、{lifecycle.topic_count} 类材料、{lifecycle.review_count} 条复核建议已形成关系摘要。</p>
                <div className="mini-facts">
                  <span>金额 {lifecycle.amounts.length}</span>
                  <span>日期 {lifecycle.dates.length}</span>
                  <span>高风险 {lifecycle.high_risk_count}</span>
                </div>
                <small>{[...lifecycle.departments, ...lifecycle.topics].slice(0, 5).join("、")}</small>
              </section>
            )}
          </div>
        )}

        <div className="filters">
          <label className="search-field">
            <Search size={16} />
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索文件名、部门、类别、风险或证据" />
          </label>
          <select value={department} onChange={(event) => setDepartment(event.target.value)}>
            <option value="">全部部门</option>
            {departments.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
          <select value={topic} onChange={(event) => setTopic(event.target.value)}>
            <option value="">全部类别</option>
            {topics.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
          <select value={risk} onChange={(event) => setRisk(event.target.value)}>
            <option value="">全部风险</option>
            {["高", "中", "低"].map((item) => <option key={item} value={item}>{item}风险</option>)}
          </select>
          <label className="check-filter">
            <input type="checkbox" checked={reviewOnly} onChange={(event) => setReviewOnly(event.target.checked)} />
            仅复核候选
          </label>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>文件</th>
                <th>识别部门</th>
                <th>分类号</th>
                <th>分类名称</th>
                <th>置信</th>
                <th>风险</th>
                <th>解析</th>
                <th>来源</th>
                <th>复核</th>
                <th>证据与原因</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length ? filtered.map((item) => (
                <tr key={`${item.filename}-${item.classification_code}`}>
                  <td>
                    <strong>{item.filename}</strong>
                    <span>{item.file_type || "file"}</span>
                  </td>
                  <td>
                    <input
                      className="inline-input"
                      value={item.department}
                      onChange={(event) => updateResult(item.filename, { department: event.target.value })}
                      aria-label={`修正 ${item.filename} 的部门`}
                    />
                    <small>{Math.round(Number(item.department_confidence) * 100)}%</small>
                  </td>
                  <td><span className="code">{item.classification_code}</span></td>
                  <td>
                    <select
                      className="inline-select"
                      value={`${item.classification_code} ${item.topic_name}`}
                      onChange={(event) => updateTopic(item.filename, event.target.value)}
                      aria-label={`修正 ${item.filename} 的类别`}
                    >
                      {categories.length ? categories.map((category) => (
                        <option key={`${category.classification_code}-${category.topic_name}`} value={`${category.classification_code} ${category.topic_name}`}>
                          {category.classification_code} {category.topic_name}
                        </option>
                      )) : <option value={`${item.classification_code} ${item.topic_name}`}>{item.topic_name}</option>}
                    </select>
                  </td>
                  <td>{Number(item.confidence ?? item.membership_strength).toFixed(3)}<small>边际 {Number(item.membership_margin).toFixed(3)}</small></td>
                  <td>
                    <span className={`risk risk-${item.risk_level || "低"}`}>
                      <AlertTriangle size={13} />
                      {item.risk_level || "低"}
                    </span>
                    <small>{Number(item.risk_score || 0).toFixed(3)}</small>
                  </td>
                  <td>
                    {item.layout_type || "-"}
                    <small>{formatParseMeta(item)}</small>
                  </td>
                  <td>{formatSource(item.model_source)}<small>Top2 {item.top2_label || "-"}</small></td>
                  <td>{Number(item.suggest_manual_review) ? <span className="review">建议复核</span> : <span className="normal">常规归档</span>}</td>
                  <td className="reason">
                    {item.risk_factors || item.review_reason}
                    <small>{item.hit_keywords ? `命中：${item.hit_keywords}` : item.review_reason}</small>
                    <small>{item.evidence_text || item.content_preview}</small>
                    <small>{item.action_suggestion}</small>
                  </td>
                </tr>
              )) : (
                <tr>
                  <td className="empty-table" colSpan={10}>
                    <FolderTree size={28} />
                    <strong>{results.length ? "没有匹配的结果" : "上传文件后，这里会显示分类结果"}</strong>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {job && (
          <div className="download-ready">
            <CheckCircle2 size={18} />
            <span>{saveMessage || `批次 ${job.display_no || job.job_id} 的归档 ZIP 已生成`}</span>
            <button type="button" onClick={downloadZip}>立即下载</button>
          </div>
        )}
        {departmentCandidates.length > 0 && (
          <div className="candidate-bar">
            <strong>待补充部门候选</strong>
            <span>{departmentCandidates.map((item) => `${item.candidate}(${item.count})`).join("、")}</span>
          </div>
        )}
      </section>
      )}
      {cameraOpen && (
        <CameraCapture
          onCapture={(file) => addFiles([file])}
          onClose={() => setCameraOpen(false)}
        />
      )}
      {preprocessResult && (
        <PreprocessPreview
          result={preprocessResult}
          token={token}
          onClose={() => setPreprocessResult(null)}
        />
      )}
      {reviewTarget && (
        <OcrReview
          taskId={reviewTarget.taskId}
          filename={reviewTarget.filename}
          imageUrl={reviewTarget.imageUrl}
          file={reviewTarget.file}
          blocks={reviewTarget.blocks}
          tables={reviewTarget.tables}
          layout={reviewTarget.layout}
          token={token}
          onClose={() => setReviewTarget(null)}
          onSaved={() => refreshAsyncTasks()}
        />
      )}
    </section>
  );
}

