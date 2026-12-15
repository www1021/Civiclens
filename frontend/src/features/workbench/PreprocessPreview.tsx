// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import { X } from "lucide-react";
import { withToken } from "../../api/client";
import { warningLabel } from "../../shared/format";
import type { PreprocessResponse } from "../../shared/types";
import { useDialog } from "../../shared/ui";

export function PreprocessPreview({ result, token, onClose }: {
  result: PreprocessResponse;
  token: string;
  onClose: () => void;
}) {
  const dialogRef = useDialog(onClose);
  const cv2Ready = result.results.some((item) => item.cv2_available);
  return (
    <div className="modal-mask" onClick={onClose}>
      <div ref={dialogRef} className="modal-card preprocess-modal" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-label="预处理预览">
        <div className="modal-head">
          <strong>预处理预览（{result.results.length} 个文件）</strong>
          <button type="button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
        </div>
        {!cv2Ready && <div className="error">服务器未启用视觉预处理（cv2 不可用），仅展示原图。</div>}
        <div className="preprocess-list">
          {result.results.map((item) => (
            <div className="preprocess-card" key={item.filename}>
              <div className="preprocess-head">
                <strong>{item.filename}</strong>
                <span className="preprocess-badges">
                  {item.quality.warnings.map((w) => (
                    <span key={w} className={`badge badge-${w}`}>{warningLabel(w)}</span>
                  ))}
                  {item.document_detected && <span className="badge badge-ok">已检测纸张</span>}
                  {item.rotation_applied_deg !== 0 && <span className="badge badge-ok">已旋转 {item.rotation_applied_deg}°</span>}
                </span>
              </div>
              {item.is_image ? (
                <div className="preprocess-compare">
                  <figure>
                    <img src={withToken(item.original_image_url, token)} alt="原图" />
                    <figcaption>原图</figcaption>
                  </figure>
                  {item.processed_image_url ? (
                    <figure>
                      <img src={withToken(item.processed_image_url, token)} alt="处理图" />
                      <figcaption>处理图{item.operations.length ? `（${item.operations.join("、")}）` : ""}</figcaption>
                    </figure>
                  ) : (
                    <figure className="preprocess-none">
                      <figcaption>未做处理（无纸张边界或无需校正）</figcaption>
                    </figure>
                  )}
                </div>
              ) : (
                <div className="preprocess-none">该文件非图片，暂不支持预处理预览。</div>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

