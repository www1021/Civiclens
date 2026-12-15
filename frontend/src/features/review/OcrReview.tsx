// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { X } from "lucide-react";
import { AuthError, apiFetch, withToken } from "../../api/client";
import { BLOCK_TYPE_OPTIONS, FIELD_OPTIONS } from "../../shared/constants";
import { bboxStyle, displayFilename } from "../../shared/format";
import type { OcrBlock, OcrFileLayout, PreprocessResponse, TableCell, TableStructure } from "../../shared/types";
import { useDialog } from "../../shared/ui";

/** GET /api/tasks/{id}/corrections 与 /annotations 的行结构（只取前端要用的字段） */
type CorrectionRow = { filename: string; block_id: string; corrected_text: string };
type CellCorrectionRow = {
  filename: string;
  table_index: number;
  cell_index: number;
  corrected_text: string;
};
type BlockTypeRow = { filename: string; block_id: string; corrected_type: string };
type FieldRow = { filename: string; field_name: string; field_value: string };

export function OcrReview({ taskId, filename, imageUrl, file, blocks, tables, layout, token, initialBlockId, initialBbox, onClose, onSaved }: {
  taskId: string;
  filename: string;
  imageUrl: string;
  file?: File;
  blocks: OcrBlock[];
  tables?: TableStructure[];
  layout?: OcrFileLayout;
  token: string;
  initialBlockId?: string;
  initialBbox?: number[] | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const dialogRef = useDialog(onClose);
  const [imgSize, setImgSize] = React.useState<{ w: number; h: number } | null>(null);
  const [active, setActive] = React.useState<number | null>(null);
  const [corrected, setCorrected] = React.useState<Record<string, string>>({});
  const [editing, setEditing] = React.useState<number | null>(null);
  const [editText, setEditText] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [saveError, setSaveError] = React.useState("");
  const [blockTypes, setBlockTypes] = React.useState<Record<string, string>>({});
  const [fields, setFields] = React.useState<Record<string, string>>({ department: "", project_name: "", date: "", amount: "" });
  const [fieldsSaving, setFieldsSaving] = React.useState(false);
  const [processedUrl, setProcessedUrl] = React.useState<string | null>(null);
  const [processing, setProcessing] = React.useState(false);
  const [cellCorrected, setCellCorrected] = React.useState<Record<string, string>>({});
  const [editingCell, setEditingCell] = React.useState<string | null>(null);
  const [cellEditText, setCellEditText] = React.useState("");

  // 打开弹窗时回读已保存的修正与标注。
  // 不回读的话，改完关掉再打开会退回原始 OCR 文本——数据其实在库里，但人会以为没保存。
  React.useEffect(() => {
    let cancelled = false;
    Promise.all([
      apiFetch<{ corrections: CorrectionRow[]; table_cells: CellCorrectionRow[] }>(
        `/api/tasks/${taskId}/corrections`, token
      ),
      apiFetch<{ block_types: BlockTypeRow[]; fields: FieldRow[] }>(
        `/api/tasks/${taskId}/annotations`, token
      ),
    ])
      .then(([corr, ann]) => {
        if (cancelled) return;

        const correctedMap: Record<string, string> = {};
        for (const row of corr.corrections ?? []) {
          if (row.filename === filename && row.block_id) correctedMap[row.block_id] = row.corrected_text;
        }
        setCorrected(correctedMap);

        const cellMap: Record<string, string> = {};
        for (const row of corr.table_cells ?? []) {
          if (row.filename === filename) cellMap[`t${row.table_index}_c${row.cell_index}`] = row.corrected_text;
        }
        setCellCorrected(cellMap);

        const typeMap: Record<string, string> = {};
        for (const row of ann.block_types ?? []) {
          if (row.filename === filename && row.block_id) typeMap[row.block_id] = row.corrected_type;
        }
        setBlockTypes(typeMap);

        const fieldMap: Record<string, string> = {};
        for (const opt of FIELD_OPTIONS) fieldMap[opt.value] = "";
        for (const row of ann.fields ?? []) {
          if (row.filename === filename) fieldMap[row.field_name] = row.field_value;
        }
        setFields(fieldMap);
      })
      .catch((err) => {
        if (cancelled || err instanceof AuthError) return;
        // 回读失败不阻断修正本身，只提示；避免用户误以为没有历史修正
        setSaveError(err instanceof Error ? err.message : "读取已保存的修正失败");
      });
    return () => {
      cancelled = true;
    };
  }, [taskId, filename, token]);

  // 从助手引用跳转过来时，直接高亮并滚动到对应 block
  React.useEffect(() => {
    if (!initialBlockId) return;
    const index = blocks.findIndex((block) => block.block_id === initialBlockId);
    if (index < 0) return;
    setActive(index);
    const el = document.getElementById(`ocr-block-${taskId}-${initialBlockId}`);
    el?.scrollIntoView({ block: "center" });
  }, [initialBlockId, blocks, taskId]);

  async function loadProcessed() {
    if (!file) return;
    setProcessing(true);
    setSaveError("");
    try {
      const formData = new FormData();
      formData.append("files", file);
      const data = await apiFetch<PreprocessResponse>("/api/preprocess/preview", token, {
        method: "POST",
        body: formData,
      });
      const item = data.results.find((r) => r.filename === filename || r.filename === file.name);
      setProcessedUrl(item?.processed_image_url ?? null);
      if (item && !item.processed_image_url) {
        setSaveError("该图未生成处理图（可能无需预处理或非图片）");
      }
    } catch (err) {
      if (err instanceof AuthError) {
        onClose();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "生成处理图失败");
    } finally {
      setProcessing(false);
    }
  }

  function startEdit(index: number) {
    setActive(index);
    setEditing(index);
    setEditText(corrected[blocks[index].block_id] ?? blocks[index].text);
  }

  async function saveEdit(index: number) {
    const block = blocks[index];
    const finalText = editText.trim();
    if (!finalText) {
      setEditing(null);
      return;
    }
    setSaving(true);
    setSaveError("");
    try {
      await apiFetch(`/api/tasks/${taskId}/corrections`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          corrections: [{
            filename,
            block_id: block.block_id,
            original_text: block.text,
            corrected_text: finalText,
          }],
        }),
      });
      setCorrected((current) => ({ ...current, [block.block_id]: finalText }));
      setEditing(null);
      onSaved();
    } catch (err) {
      if (err instanceof AuthError) {
        onClose();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "保存修正失败");
    } finally {
      setSaving(false);
    }
  }

  async function saveType(block: OcrBlock, type: string) {
    try {
      await apiFetch(`/api/tasks/${taskId}/annotations/types`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ annotations: [{ filename, block_id: block.block_id, corrected_type: type }] }),
      });
      setBlockTypes((current) => ({ ...current, [block.block_id]: type }));
      setSaveError("");
    } catch (err) {
      if (err instanceof AuthError) {
        onClose();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "保存类型标注失败");
    }
  }

  async function saveFields() {
    setFieldsSaving(true);
    try {
      const payload = FIELD_OPTIONS
        .filter((f) => fields[f.value].trim())
        .map((f) => ({ filename, field_name: f.value, field_value: fields[f.value].trim() }));
      if (payload.length) {
        await apiFetch(`/api/tasks/${taskId}/annotations/fields`, token, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ annotations: payload }),
        });
      }
      setSaveError("");
    } catch (err) {
      if (err instanceof AuthError) {
        onClose();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "保存字段标注失败");
    } finally {
      setFieldsSaving(false);
    }
  }

  async function saveCell(tableIndex: number, cell: TableCell) {
    const finalText = cellEditText.trim();
    const key = `t${tableIndex}_c${cell.index}`;
    setSaving(true);
    setSaveError("");
    try {
      await apiFetch(`/api/tasks/${taskId}/table-cell-corrections`, token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          corrections: [{
            filename,
            table_index: tableIndex,
            cell_index: cell.index,
            original_text: cell.text,
            corrected_text: finalText,
          }],
        }),
      });
      setCellCorrected((current) => ({ ...current, [key]: finalText }));
      setEditingCell(null);
      onSaved();
    } catch (err) {
      if (err instanceof AuthError) {
        onClose();
        return;
      }
      setSaveError(err instanceof Error ? err.message : "保存单元格修正失败");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-mask" onClick={onClose}>
      <div ref={dialogRef} className="modal-card review-modal" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-label="图文复核">
        <div className="modal-head">
          <strong>图文复核 · {displayFilename(filename)}</strong>
          <button type="button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
        </div>
        <div className="review-body">
          <div className="review-images">
            <div className="review-image">
              <div className="review-image-label">原图</div>
              <img
                src={imageUrl}
                alt={filename}
                onLoad={(event) => {
                  const img = event.currentTarget;
                  setImgSize({ w: img.naturalWidth, h: img.naturalHeight });
                }}
              />
              {imgSize && active !== null && blocks[active] ? (
                <div className="bbox-highlight" style={bboxStyle(blocks[active].bbox, imgSize)} />
              ) : imgSize && initialBbox ? (
                <div className="bbox-highlight" style={bboxStyle(initialBbox, imgSize)} />
              ) : null}
            </div>
            {processedUrl ? (
              <div className="review-image">
                <div className="review-image-label">处理图（预处理后）</div>
                <img src={withToken(processedUrl, token)} alt="处理图" />
              </div>
            ) : file ? (
              <button type="button" className="retry-btn review-process-btn" onClick={loadProcessed} disabled={processing}>
                {processing ? "生成中…" : "生成处理图对比"}
              </button>
            ) : null}
          </div>
          <div className="review-blocks">
            <div className="review-blocks-hint">共 {blocks.length} 块 · 悬停高亮原图 · 点击修正文本</div>
            {layout && (
              <div className="layout-summary">
                {layout.available ? (
                  <>
                    版面 {layout.model_name || "已启用"} · 区域 {layout.region_count ?? 0} · 归属率{" "}
                    {Math.round((layout.assigned_ratio ?? 0) * 100)}%
                    {layout.type_counts && Object.keys(layout.type_counts).length > 0 && (
                      <span className="layout-types">
                        {" "}
                        · {Object.entries(layout.type_counts).map(([k, v]) => `${k} ${v}`).join(" / ")}
                      </span>
                    )}
                  </>
                ) : (
                  <>版面分析未启用（{layout.error || "视觉环境不可用"}）· 区域类型与阅读顺序按几何排序</>
                )}
              </div>
            )}
            {tables && tables.length > 0 && (
              <div className="table-structures">
                <div className="review-blocks-hint">表格结构（{tables.length} 个）· 点击单元格修正</div>
                {tables.map((table, ti) => (
                  <div key={ti} className="table-structure">
                    <div className="table-structure-head">
                      {table.rows}×{table.cols}
                      {!table.consistent && <em className="low-conf-tag">列数存疑</em>}
                      {!table.rows_consistent && <em className="low-conf-tag">行数存疑</em>}
                    </div>
                    <table className="ocr-table">
                      <tbody>
                        {Array.from({ length: table.rows }, (_, r) => (
                          <tr key={r}>
                            {Array.from({ length: table.cols }, (_, c) => {
                              const cell = table.cells[r * table.cols + c];
                              if (!cell) return <td key={c} />;
                              const key = `t${ti}_c${cell.index}`;
                              const display = cellCorrected[key] ?? cell.text;
                              const isEditing = editingCell === key;
                              return (
                                <td key={c} onClick={() => { setEditingCell(key); setCellEditText(display); }}>
                                  {isEditing ? (
                                    <div className="review-edit">
                                      <textarea
                                        value={cellEditText}
                                        onChange={(event) => setCellEditText(event.target.value)}
                                        rows={2}
                                        autoFocus
                                        onClick={(event) => event.stopPropagation()}
                                      />
                                      <div className="review-edit-ops">
                                        <button type="button" className="retry-btn" onClick={(event) => { event.stopPropagation(); saveCell(ti, cell); }} disabled={saving}>保存</button>
                                        <button type="button" className="retry-btn" onClick={(event) => { event.stopPropagation(); setEditingCell(null); }}>取消</button>
                                      </div>
                                    </div>
                                  ) : (
                                    <span className="cell-text">{display || <em className="cell-empty">（空）</em>}</span>
                                  )}
                                </td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}
              </div>
            )}
            <div className="field-annotations">
              <div className="review-blocks-hint">文件级字段标注（用于金标准）</div>
              <div className="field-grid">
                {FIELD_OPTIONS.map((f) => (
                  <label key={f.value} className="field-row">
                    <span>{f.label}</span>
                    <input
                      value={fields[f.value]}
                      onChange={(event) => setFields((current) => ({ ...current, [f.value]: event.target.value }))}
                      placeholder={`填写${f.label}`}
                    />
                  </label>
                ))}
              </div>
              <button type="button" className="retry-btn" onClick={saveFields} disabled={fieldsSaving}>
                {fieldsSaving ? "保存中…" : "保存字段标注"}
              </button>
            </div>
            {saveError && <div className="error">{saveError}</div>}
            {blocks.map((block, index) => {
              const isEditing = editing === index;
              const displayText = corrected[block.block_id] ?? block.text;
              const isCorrected = block.block_id in corrected && corrected[block.block_id] !== block.text;
              return (
                <div
                  key={block.block_id}
                  id={`ocr-block-${taskId}-${block.block_id}`}
                  className={`review-block${active === index ? " active" : ""}${isCorrected ? " corrected" : ""}`}
                  onMouseEnter={() => setActive(index)}
                  onClick={() => { if (!isEditing) startEdit(index); }}
                >
                  {isEditing ? (
                    <div className="review-edit">
                      <textarea
                        value={editText}
                        onChange={(event) => setEditText(event.target.value)}
                        rows={2}
                        autoFocus
                        onClick={(event) => event.stopPropagation()}
                      />
                      <div className="review-edit-ops">
                        <button type="button" className="retry-btn" onClick={(event) => { event.stopPropagation(); saveEdit(index); }} disabled={saving}>
                          {saving ? "保存中…" : "保存"}
                        </button>
                        <button type="button" className="retry-btn" onClick={(event) => { event.stopPropagation(); setEditing(null); }}>取消</button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <span className="review-block-text">{displayText}</span>
                      <span className="review-block-conf">
                        {isCorrected ? "已修正" : `${Math.round(block.confidence * 100)}%`}
                        {block.low_confidence && <em className="low-conf-tag">低置信</em>}
                      </span>
                      <select
                        className="block-type-select"
                        value={blockTypes[block.block_id] ?? block.type}
                        onChange={(event) => saveType(block, event.target.value)}
                        onClick={(event) => event.stopPropagation()}
                        aria-label="标注块类型"
                      >
                        {BLOCK_TYPE_OPTIONS.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                      </select>
                    </>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

