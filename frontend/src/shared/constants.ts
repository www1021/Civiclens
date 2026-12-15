// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。

export const BLOCK_TYPE_OPTIONS = [
  { value: "title", label: "标题" },
  { value: "paragraph", label: "段落" },
  { value: "table", label: "表格" },
  { value: "header", label: "页眉" },
  { value: "footer", label: "页脚" },
  { value: "stamp_candidate", label: "疑似印章" },
  { value: "signature_candidate", label: "疑似签名" },
  { value: "image", label: "图片" },
  { value: "unknown", label: "未知" },
];

export const FIELD_OPTIONS = [
  { value: "department", label: "部门" },
  { value: "project_name", label: "项目名称" },
  { value: "date", label: "日期" },
  { value: "amount", label: "金额" },
];

