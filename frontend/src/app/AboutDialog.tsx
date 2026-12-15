// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import { X } from "lucide-react";
import type { Health, SoftwareInfo } from "../shared/types";
import { useDialog } from "../shared/ui";

export function AboutDialog({ software, health, onClose }: {
  software: SoftwareInfo | null;
  health: Health | null;
  onClose: () => void;
}) {
  const dialogRef = useDialog(onClose);
  return (
    <div className="modal-mask" onClick={onClose}>
      <div ref={dialogRef} className="modal-card" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true" aria-label="关于本软件">
        <div className="modal-head">
          <strong>关于本软件</strong>
          <button type="button" onClick={onClose} aria-label="关闭"><X size={16} /></button>
        </div>
        <dl className="about-list">
          <dt>软件全称</dt>
          <dd>{software?.full_name ?? "-"}</dd>
          <dt>软件简称</dt>
          <dd>{software?.short_name ?? "-"}</dd>
          <dt>版本号</dt>
          <dd>V{software?.version ?? "-"}</dd>
          <dt>技术栈</dt>
          <dd>{software?.tech_stack ?? "-"}</dd>
          <dt>模型后端</dt>
          <dd>{health ? `${health.model_backend} / ${health.tokenizer}，主题数 ${health.topic_count}` : "-"}</dd>
        </dl>
        <p className="about-note">
          本平台面向城市治理场景，提供多源政务材料接入、智能文档解析、主题归档、风险识别、
          要件完整性检查、复核资源调度与人工修正闭环能力。
        </p>
      </div>
    </div>
  );
}

