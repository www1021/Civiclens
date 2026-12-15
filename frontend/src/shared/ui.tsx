// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { Image as ImageIcon } from "lucide-react";
import { escapeRegExp, fileExtension, fileKind } from "./format";
import type { FileKind } from "./format";

/** 正文关键词高亮（规则建议命中词）。 */
export function highlightText(text: string, keywords: string[]) {
  const words = Array.from(new Set((keywords || []).filter((w) => w && w.length >= 2)))
    .sort((b, a) => a.length - b.length);
  if (!words.length) return text;
  const pattern = new RegExp(`(${words.map(escapeRegExp).join("|")})`, "g");
  return text.split(pattern).map((part, idx) =>
    words.includes(part) ? <mark key={idx}>{part}</mark> : <React.Fragment key={idx}>{part}</React.Fragment>
  );
}

export function useDialog(onClose: () => void) {
  const ref = React.useRef<HTMLDivElement>(null);
  const closeRef = React.useRef(onClose);
  closeRef.current = onClose;
  React.useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const node = ref.current;
    const focusables = () =>
      Array.from(
        node?.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        ) ?? []
      ).filter((el) => el.getClientRects().length > 0);
    focusables()[0]?.focus();
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const list = focusables();
      if (!list.length) return;
      const first = list[0];
      const last = list[list.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previous?.focus();
    };
  }, []);
  return ref;
}

export function Metric({ label, value, hint }: { label: string; value: string | number; hint: string }) {
  return (
    <article className="metric">
      <span>{label}</span>
      <b>{value}</b>
      <small>{hint}</small>
    </article>
  );
}

/** 主色对齐 Office 的视觉语义：蓝 Word、橙 PPT、绿 Excel、红 PDF；CSV 单独用青色区分。 */
const FILE_KIND_META: Record<FileKind, { title: string; glyph?: string; small?: boolean }> = {
  word: { title: "Word 文档", glyph: "W" },
  ppt: { title: "PowerPoint 演示", glyph: "P" },
  excel: { title: "Excel 表格", glyph: "E" },
  csv: { title: "CSV 表格（纯文本）", glyph: "CSV", small: true },
  pdf: { title: "PDF 文档", glyph: "PDF", small: true },
  image: { title: "图片" },
  text: { title: "文本文件", glyph: "TXT", small: true },
  other: { title: "其他文件", glyph: "FILE", small: true },
};

/**
 * 待分类文件的格式色块图标。根节点用 div 而不是 span：
 * `.file-row span` 是列表的通用排版规则（display:block / 灰色小字），
 * 用 span 会被它盖掉布局与白色字色。
 */
export function FileTypeIcon({ name }: { name: string }) {
  const kind = fileKind(name);
  const meta = FILE_KIND_META[kind];
  const ext = fileExtension(name);
  const glyph = kind === "text" && (ext === "md" || ext === "markdown") ? "MD" : meta.glyph;
  return (
    <div className={`file-type-icon file-type-${kind}`} role="img" aria-label={meta.title} title={meta.title}>
      {kind === "image" ? (
        <ImageIcon size={20} strokeWidth={2} aria-hidden="true" />
      ) : (
        <div className={`file-type-glyph${meta.small ? " is-small" : ""}`}>{glyph}</div>
      )}
    </div>
  );
}
