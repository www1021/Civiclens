---
name: 城市治理材料智能审查平台
description: 浅色精密控制台——发丝线、等宽标识与单一工程蓝承载「材料 → 归档 → 风险 → 复核」工作流
colors:
  signal-blue: "#1f5ae0"
  signal-blue-deep: "#17439f"
  signal-blue-soft: "#eef3ff"
  signal-blue-line: "#c7d7fb"
  graphite-ink: "#0d1219"
  graphite-slate: "#2b3441"
  muted-steel: "#55606e"
  muted-steel-light: "#65707e"
  cool-paper: "#f6f7f9"
  rail-paper: "#f1f3f7"
  panel-white: "#ffffff"
  panel-wash: "#f8fafc"
  panel-sunken: "#eef1f5"
  hairline: "#e3e7ee"
  hairline-strong: "#ccd3dd"
  alert-crimson: "#b42318"
  caution-amber: "#8a5a00"
  verified-green: "#067647"
  night-graphite: "#0b0f16"
typography:
  display:
    fontFamily: "Inter, PingFang SC, Microsoft YaHei, sans-serif"
    fontSize: "clamp(29px, 2.5vw, 37px)"
    fontWeight: 650
    lineHeight: 1.32
    letterSpacing: "-0.03em"
  headline:
    fontFamily: "Inter, PingFang SC, Microsoft YaHei, sans-serif"
    fontSize: "21px"
    fontWeight: 650
    lineHeight: 1.3
    letterSpacing: "-0.02em"
  title:
    fontFamily: "Inter, PingFang SC, Microsoft YaHei, sans-serif"
    fontSize: "17px"
    fontWeight: 650
    lineHeight: 1.35
    letterSpacing: "-0.015em"
  body:
    fontFamily: "Inter, PingFang SC, Microsoft YaHei, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.55
    letterSpacing: "normal"
  label:
    fontFamily: "Inter, PingFang SC, Microsoft YaHei, sans-serif"
    fontSize: "11.5px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0.02em"
  data:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "11.5px"
    fontWeight: 500
    lineHeight: 1.5
    letterSpacing: "-0.02em"
rounded:
  xs: "5px"
  sm: "7px"
  md: "10px"
  lg: "14px"
  pill: "999px"
spacing:
  "2xs": "4px"
  xs: "8px"
  sm: "12px"
  md: "16px"
  lg: "20px"
  xl: "32px"
components:
  button-primary:
    backgroundColor: "{colors.graphite-ink}"
    textColor: "#ffffff"
    rounded: "{rounded.sm}"
    padding: "0 14px"
    height: "38px"
  button-primary-hover:
    backgroundColor: "#202a38"
    textColor: "#ffffff"
  button-secondary:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-slate}"
    rounded: "{rounded.sm}"
    padding: "0 14px"
    height: "38px"
  button-ghost:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-slate}"
    rounded: "{rounded.sm}"
    padding: "0 11px"
    height: "30px"
  input-field:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-ink}"
    rounded: "{rounded.sm}"
    padding: "6px 10px"
    height: "34px"
  nav-item:
    backgroundColor: transparent
    textColor: "{colors.graphite-slate}"
    rounded: "{rounded.sm}"
    padding: "0 9px"
    height: "34px"
  nav-item-active:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-ink}"
    rounded: "{rounded.sm}"
  status-pill:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-slate}"
    rounded: "{rounded.pill}"
    padding: "0 10px"
    height: "28px"
  data-panel:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-ink}"
    rounded: "{rounded.lg}"
    padding: "16px"
  metric-tile:
    backgroundColor: "{colors.panel-white}"
    textColor: "{colors.graphite-ink}"
    padding: "13px 15px 12px"
---

# Design System: 城市治理材料智能审查平台

## Overview

**Creative North Star: "精密工作台 (The Precision Workbench)"**

这不是数据大屏，而是一台内部工作台。画布是冷灰纸面，面板是纯白，所有分区靠 1px 发丝线和色调层次切开；颜色只有一种工程蓝，而且只出现在「当前所在位置」和「可交互的链接」上。界面不试图 impress，只试图让演示者在三秒内回答：现在在哪个任务、处理了什么、下一步该复核什么。

密度偏向紧凑但可读：正文 14px、表格 12.5px、标签 11.5px，行高保证投影时仍可辨认。等宽字体严格限制在任务 ID、版本号、时间戳和数值上，让「机器产出」与「人写的中文」在视觉上分开。控件沿用桌面软件的肌肉记忆——固定侧栏、粘性页头、可横向滚动的数据表——而不是营销页的卡片墙。

**工作台范围内**已被用户明确否决的方向：炫彩大屏、渐变色 SaaS 风、卡片堆叠、低对比浅灰文字、纯装饰动画。这些在下面的 Do's and Don'ts 中升级为长期约束。**唯一例外是「门面层」（登录 / 申请账号 / 查询进度 / 首次改密），见文末「门面层例外」**——那是一次性入口，不是工作台。

**Key Characteristics:**
- 冷灰画布 + 纯白面板 + 发丝线分隔，深度靠层次而不是阴影。
- 单一强调蓝（signal-blue）占据任一屏幕不超过约 10% 的面积；主按钮用墨色实心，不用彩色。
- 236px 固定侧栏 + 粘性页头 + 可滚动数据表，构成连续的工作视线。
- 小圆角（5–14px）；胶囊形只用于状态、计数和标签。
- 等宽字体只承担标识与数字；中文一律走平台 CJK 字体。

## Colors

冷灰纸面配一种工程蓝，辅以三档状态色；墨色承担最高优先级操作，蓝色只做「当前位置」的信号。

### Primary
- **Signal Blue** (#1f5ae0): 当前导航项的图标、输入聚焦边框、链接式操作、进度指示。始终是信号，不是装饰。
- **Signal Blue Deep** (#17439f): 蓝色软底上的文字与图标，保证对比度达标。
- **Signal Blue Soft** (#eef3ff) / **Signal Blue Line** (#c7d7fb): 蓝色系选中态、悬停态与胶囊底色，仅作大面积白底上的轻量标记。

### Neutral
- **Graphite Ink** (#0d1219): 主文字、标题、主按钮底色、品牌标记底色。
- **Graphite Slate** (#2b3441): 次级正文、表格单元格、次级按钮文字。
- **Muted Steel** (#55606e): 说明文字、辅助信息。
- **Muted Steel Light** (#65707e): 占位符、极次要标注；在 14px 以下不用于正文句子。
- **Cool Paper** (#f6f7f9): 应用画布。
- **Night Graphite** (#0b0f16): 侧栏背景，与门面层深色底共用的暗色锚点；原 Rail Paper (#f1f3f7) 与画布仅差 RGB (5,4,2)，已废弃。
- **Panel White** (#ffffff): 所有内容面板、表格、输入框。
- **Panel Wash** (#f8fafc) / **Panel Sunken** (#eef1f5): 表头、代码片段底、禁用态、内嵌区块。
- **Hairline** (#e3e7ee) / **Hairline Strong** (#ccd3dd): 1px 分隔线与控件描边；Hairline Strong 专用于需要被看见的边界（按钮、输入框、表格外框）。
- **Rail Line** (rgba(180, 208, 255, .12)): 深色侧栏内的 1px 分隔线，替代浅色 Hairline。

### Tertiary
- **Alert Crimson** (#b42318): 高风险、失败、不可恢复的错误。
- **Caution Amber** (#8a5a00): 需人工确认的警告，如模糊、欠曝。
- **Verified Green** (#067647): 已完成、通过、模型就绪。

### Named Rules
**The One Signal Rule.** 强调蓝在任一屏幕上的覆盖不超过约 10%。主操作永远是墨色实心按钮；把蓝色留给「你在哪里」和「可以点」。

**The Status-Only Color Rule.** 红、黄、绿只表达真实的业务状态，不用于装饰、分类或强调数量。没有对应状态时，一律回到中性灰。

## Typography

**Display Font:** Inter（自托管拉丁子集，`frontend/src/assets/inter-latin-wght-normal.woff2`）
**Body Font:** Inter + 平台 CJK 栈（PingFang SC / Microsoft YaHei / Noto Sans CJK SC）
**Label/Mono Font:** 系统等宽栈（ui-monospace / SF Mono / Menlo / Consolas）

**Character:** 中性无衬线承担全部阅读任务，字重靠 400 / 500 / 600 / 650 四档区分层级，不靠字号跳跃。数字使用 `tabular-nums`，让表格与指标列对齐。等宽只出现在「系统说的话」里——ID、版本、时间、阈值。

### Hierarchy
- **Display** (650, `clamp(29px, 2.5vw, 37px)`, 1.32, -0.03em): 登录页主张句，全站唯一的大字号。
- **Headline** (650, 21px, 1.3, -0.02em): 粘性页头中的页面标题。
- **Title** (650, 17px, 1.35): 登录卡片标题、模态标题、大型区块标题。
- **Body** (400, 14px, 1.55): 应用正文；表格降到 12.5px，表单 13px。
- **Label** (600, 11.5px, 1.4, 0.02em): 指标名、侧栏分组名、状态胶囊。
- **Data** (500, 11.5px, 1.5, -0.02em): 任务 ID、文件名哈希、版本、时间戳；指标数字用 Inter 等宽数字而非等宽字体。

### Named Rules
**The Machines-Only Mono Rule.** 等宽字体只在机器生成或机器消费的字符串上出现。中文说明、按钮、标题一律不用等宽。

**The Four-Weights Rule.** 只使用 400 / 500 / 600 / 650。再往上加粗会破坏投影下的字怀清晰度；靠颜色与留白建立层级。

## Layout

应用外壳是两列网格：236px 固定侧栏 + 自适应主列。侧栏 `position: sticky` 占满视口高度，分为「工作流 / 智能 / 管理」三组，底部固定用户卡。主列顶部是粘性页头（页面标题 + 状态胶囊，背景 `color-mix(canvas 88%, transparent)` + 10px 背景模糊），下面是页面内容，水平内边距 32px，垂直 18/16px。

工作台页使用 `minmax(320px, 372px) minmax(0, 1fr)` 两列：左列是上传与后台任务，右列是结果数据；列距 20px。左列内部再分层为「上传面板」与独立的「后台任务」卡片，后台任务默认只展示每个 OCR 任务的前 3 页，避免长任务把页面撑到上万像素。

响应式断点与行为：
- **1240px**：指标条与详情网格收窄，仍保持两列。
- **1180px**：工作台左列降到 320px。
- **1080px**：工作台改为单列；左列用 `display: contents` 展开，排序为「上传 → 结果 → 后台任务」，让结果先于日志出现。
- **900px**：侧栏变为顶部两行导航，页头标题隐藏，按钮换行。
- **680px**：移动端紧凑模式；表格设 660–760px 最小宽度并提示「左右滑动查看完整表格」，队列标题独占一行、S1/S2/S3 三等分。

### Named Rules
**The Fixed Frame Rule.** 侧栏宽度是常量（236px），不做折叠动画。工作台的判断依赖稳定的左列位置，宽度变化会打断肌肉记忆。

**The Results-Before-Logs Rule.** 任何屏幕尺寸下，业务结果必须排在过程日志之前。日志是证据，不是主任务。

## Elevation & Depth

系统默认平面：深度由「画布灰 → 面板白 → 发丝线」的层次和 1px 边框表达，而非阴影。只有两种阴影，都极轻，并且只在元素需要从画布上「浮起」时才使用：普通面板的 1px 接触阴影，和模态/浮层的扩散阴影。没有渐变、没有光晕、没有彩色投影。**唯一例外是侧栏 30px 品牌盾标**：复用门面层的渐变与轻光晕，作为两层共享的品牌印记，不得外扩到任何其他元素。

### Shadow Vocabulary
- **Contact** (`box-shadow: 0 1px 2px rgba(13, 18, 25, 0.05)`): 面板、主按钮。
- **Overlay** (`box-shadow: 0 12px 32px -12px rgba(13, 18, 25, 0.22), 0 2px 8px rgba(13, 18, 25, 0.06)`): 模态对话框、登录卡片等真正悬浮于内容之上的界面。

### Named Rules
**The Two-Shadows Rule.** 全站只有 Contact 与 Overlay 两种阴影。需要更多层次时，加发丝线或换底色，不要发明第三种阴影。此规则约束的是「表达浮起」的外阴影；侧栏激活项的 `inset 2px 0 0` 蓝色指示条是位置信号，不属此类。

**The Flat-At-Rest Rule.** 悬停与聚焦不通过抬高元素表达；用边框颜色、底色或 3px 聚焦环回应。

## Shapes

形态语言是小半径的工程控件：5px 用于徽章、代码片段、小按钮；7px 用于按钮、输入框、导航项；10px 用于表格容器与内嵌区块；14px 用于页面级面板与模态。胶囊（999px）只用于状态与计数，不用于按钮。

边框是形态的一部分：1px 发丝线始终存在，外框用 Hairline Strong 确保可见；不使用零圆角的粗野风格，也不使用 16px 以上的大圆角卡片。

### Named Rules
**The Small-Radius Rule.** 圆角不超过 14px。圆角是「精密仪器」的倒角，不是消费级 App 的柔软语言。

**The Pill-Is-A-Status Rule.** 胶囊形只表示状态、计数或标签。任何可点击的主操作都保持 7px 圆角矩形。

## Components

### Buttons
- **Shape:** 7px 圆角（`var(--r-sm)`），高度 38px（主/次）或 30px（ghost），内边距 0 14px。
- **Primary:** 墨色实心（`graphite-ink`）+ 白字 600 字重；悬停变为 `#202a38`；宽度默认撑满容器，用于「开始分类」「确认复核」等唯一主动作。
- **Secondary:** 白底 + Hairline Strong 描边 + Graphite Slate 文字；悬停底色变为 Panel Wash。
- **Ghost / Small:** 30px 高、12.5px 文字，用于筛选、翻页、展开等次级操作；选中态（`is-on`）用 Panel Sunken 底 + 墨色文字，而不是蓝色填充。
- **Focus:** 2px Signal Blue 外描边，偏移 2px；禁用态整体 45% 不透明度并去掉阴影。

### Chips
- **Style:** 状态胶囊高 28px、白底、1px 发丝线、12px 文字；徽章（badge）用 5px 圆角 + Panel Wash 底，表示 OCR 质量、任务状态等机器结论。
- **State:** 成功用 Verified Green 软底，警告用 Caution Amber 软底，失败用 Alert Crimson 软底，处理中用 Signal Blue 软底；排队/中性用 Panel Wash + Muted Steel。

### Cards / Containers
- **Corner Style:** 14px（页面级面板）或 10px（表格容器）。
- **Background:** Panel White；内嵌区块用 Panel Wash 或 Panel Sunken。
- **Shadow Strategy:** 仅 Contact；见 Elevation & Depth。
- **Border:** 1px Hairline；需要强调的边界用 Hairline Strong。
- **Internal Padding:** 16px（面板）、12–15px（指标/表格单元格）。

### Inputs / Fields
- **Style:** 白底、1px Hairline Strong 描边、7px 圆角、34px 高、13px 文字；下拉框使用自绘 5px 三角箭头。
- **Focus:** 边框转为 Signal Blue，并叠加 `0 0 0 3px rgba(31, 90, 224, 0.16)` 聚焦环；不使用发光效果。
- **Error / Disabled:** 错误文字用 Alert Crimson 并附具体原因；禁用态改 Panel Sunken 底 + Muted Steel 文字。

### Navigation
- **Style:** 236px 侧栏，Night Graphite (#0b0f16) 底；分组名为 10.5px / 600 / 0.09em 的亮灰小标签（对比度须 ≥4.5:1）；导航项 34px 高、13px / 500、7px 圆角，文字为亮灰。
- **States:** 悬停底色 `rgba(255,255,255,.065)`；激活项为 `rgba(255,255,255,.11)` 底 + 1px 冷蓝描边 + 600 字重 + 左侧 2px Signal Blue 指示条，图标转亮蓝 `#7fb0ff`。移动端（≤900px）变为顶部两行横排（半透明夜墨 + 背景模糊），图标在 ≤680px 隐藏，文字保留。
- **品牌标:** 侧栏 30px 盾标复用门面层的渐变与轻光晕，是工作台唯一允许的渐变元素。

### Data Table (signature)
所有结果、历史、复核队列共用同一种表格：外框 10px 圆角 + 1px Hairline，表头粘性且用 Panel Wash 底，单元格 10px 12px 内边距、12.5px 文字、行间只用 1px 底边。时间列 `white-space: nowrap` + 等宽数字；ID 使用等宽代码片段。移动端保留表格语义，设置 660–760px 最小宽度并显示滚动提示，绝不把表格改成卡片堆。

### Metric Strip (signature)
指标条是一组相邻的白底单元，靠发丝线切分而不是各自浮动成卡片。指标名 11.5px / 600 / Muted Steel，数值 23px / 620 / 等宽数字 / -0.03em，脚注 11px / Muted Steel Light。数值不配彩色、不配图标、不配趋势箭头，除非后端提供真实对比数据。

## Do's and Don'ts

### Do:
- **Do** 用 1px Hairline 和画布/面板的底色差分隔区域；新层级优先加线，而不是加阴影。
- **Do** 保持主按钮墨色实心，蓝色只用来标记当前位置与可点击链接。
- **Do** 用等宽 + `tabular-nums` 呈现 ID、时间、阈值，让列能对齐。
- **Do** 让结果先于日志、数据先于装饰；每个页面首屏必须能回答「现在处理什么」。
- **Do** 移动端保留可横向滚动的表格并给出提示，而不是把数据改写成卡片。
- **Do** 所有交互元素提供 `:focus-visible` 的 2px 蓝色描边；模态必须支持 Escape、Tab 环与焦点归还。

### Don't:
- **Don't**（工作台）使用渐变、彩色光晕、玻璃拟态或装饰性背景纹理。例外仅两处：门面层（见文末）与侧栏 30px 品牌盾标。
- **Don't** 把页面做成卡片墙；同一屏的卡片不超过两个层级，指标用条带而非独立卡片。
- **Don't** 用低于 Muted Steel（#55606e）的颜色承载正文句子或关键值；投影环境下必须达到 WCAG AA。
- **Don't** 在主操作上使用彩色填充、渐变或图标堆叠。
- **Don't** 在中文文案里加入 emoji。工作台不使用装饰性/循环动画，动效只用于状态反馈，并尊重 `prefers-reduced-motion`（门面层例外见文末）。
- **Don't** 用大于 14px 的圆角或胶囊形承载按钮。
- **Don't** 引入没有真实后端数据支撑的指标、图表或「智能评分」。

---

## 门面层例外（2026-11-10，用户确认推广）

**适用范围：仅 `AuthShell` 承载的四个入口界面**——登录、申请账号、查询申请进度、首次登录强制改密。
工作台（登录后的全部页面）继续完整沿用上文所有约束，不受本节影响。

### 为什么分两层

入口是「第一次见到系统」，工作台是「每天盯几小时的工具」。冲击力放在一次性入口，
克制留给高频操作区：标签复核是 J/K/Enter 连续键盘流，任何循环动画都会变成时间税。
把两者写成分层决策、而不是全站统一风格，是为了两头都不牺牲。

### 门面层允许（工作台仍禁止）

- 深墨底 + **雪夜**（飘落的雪 + 极弱冷光 + 底雾）、玻璃拟态卡片、渐变标题、衬线大字号。
- 一次性分层入场动画（标题遮罩揭示、卡片 blur 入场、能力条 stagger）。
- 慢速循环氛围动画：雪片飘落、冷光呼吸、背景推拉、网格漂移、文字渐变流光、状态点脉冲。
  **明确不做任何滚动驱动 / 滚动叙事动画**。

> **2026-11-11 背景调整（用户反馈「光太亮了」）**：原先的主视觉是蓝色光流视频 + 三层光晕
> + 两条扫光 + 一条青色引导线（`auth-access::before/::after`）+ 上飘尘埃，亮部集中在画面中部
> 偏左，顶上还有一个近白的亮心。现改为安静的雪夜：
> 素材压到 `brightness(.18~.2)` 只留暗部纹理，扫光与青色引导线删除，光晕透明度降到原来的
> 1/3 左右，上飘尘埃改成下落雪片（近处 5 片大而虚、远处约 200 片细小，`pow` 分布保证
> 「中等偏小占多数」），底部加冷雾做「雪落地」的交代。雪用预渲染柔边 sprite 做 `drawImage`，
> 不逐帧建渐变。

### 边界条件（不可放宽）

1. **可访问性**：全部动效在 `prefers-reduced-motion: reduce` 下降级为静态；
   表单语义、`autocomplete`、`:focus-visible` 与键盘可达性保持不变。
2. **性能**：只动 `transform` / `opacity` / `background-position`，雪用 canvas rAF；
   背景视频是本地 4.1MB 文件，≤760px 与减少动效时不加载；雪粒子 rAF 在页面隐藏时暂停，
   组件卸载时清理。雪花数量上限 240（按面积估算）+ 5 片近景。
3. **真实数据**：品牌简称来自 `/api/health` 的 `software`，不写死假数据；
   登录仍走真实 `/api/auth/login`，不做演示态假登录。全称与版本号仍在 `/api/health`，
   但 2026-11-10 按用户要求精简文案后不再上屏。
4. **功能完整**：三模式（登录 / 申请 / 查进度）与强制改密的业务逻辑保持原样，
   换肤只通过 `.auth-shell` 作用域覆盖实现，不重写表单 JSX。
5. **素材授权**：见 `docs/依赖与许可.md`「第三方影像素材」；禁止单独转售或再分发原素材。

### 实现位置

`frontend/src/features/auth/AuthShell.tsx`（外壳 + 动效，不含鉴权逻辑）、
`frontend/src/features/auth/auth-shell.css`（门面层样式与作用域覆盖）、
`frontend/public/auth-assets/`（本地影像素材）。
`frontend/public/showcase.html` 保留为独立视觉对照页，不参与正式路由。

### 文案精简（2026-11-10，用户要求）

用户反馈门面层文字太多，删除三处：**顶部授权胶囊**、**左侧两行说明段**、**整条页脚**
（版权 / 标语 / 素材署名）。正式页与演示对照页同步处理，避免两层又出现差异。

- **保留**：品牌名与英文小标、眉标、两行大标题、英文副句、能力条、卡片内全部功能文案。
  功能文案（「申请账号」「查询申请进度」「使用分配的账号进入系统」等）不删，删了会影响可用性。
- 素材授权改由 `docs/依赖与许可.md` 与 `showcase.html` 的 HTML 注释记录，不再上屏——
  Mixkit / Pexels 均无需署名，没有合规损失。
- 删掉说明段后能力条上移（margin 48→40px，stagger 提前 0.1s），避免入场时出现空等。

### 排版收拢（2026-11-10，方案一）

诊断：1600px 下左右两块的视觉空隙 **237px** = grid gap 96px + 卡片 `margin-left:auto`
在 591px 右列内又推远的 141px；删掉说明段后左块 459px / 右卡 436px 近乎等重，
形成「两个孤岛」。参考 Radii《Split Screen》（专业分栏间距是 0 或 1–2px，靠底色或细线分区）、
TrueSight《跨越栅格》（横跨两栏的视觉锚点 / 用线条模糊栏目缝隙）、城池设计「空间共享式」
与 Nicepage《Overlap Block》，确定**不填空、只搭桥**。

- 去掉 `margin-left:auto`；`--auth-gap` 由 `clamp(36px,6vw,108px)` 收到 `clamp(28px,3.2vw,52px)`；
  能力条拉满左列宽度，让左块有明确右边界。
- `.auth-access::before/::after` 加一条跨 gap 的 1px 发丝引导线 + 青色发光端点，
  把视线从左侧文字带到登录卡；**≤900px 单列时隐藏**，避免留下无意义横线。
- `.auth-wash` 在 55% 处加一个较亮 stop，让蓝色光流在两栏之间连续可见；
  0–34% 与 66–100% 的遮罩深度不变，标题与卡片内对比度不受影响。
- 实测空隙：1600px **237→51px**、1280px **100→41px**、1024px **40→33px**。
- **未做**：方案二（卡片负 margin 叠压）与方案三（中轴叙事 / 跨栏大字）。

### 微调（同日，用户反馈）

- **引导线加强**：由 1px 淡线（51px）改为 2px 发光线并向左延长 44px（总长约 95px），
  渐变 `.28→.95` 全程可见并加 `0 0 12px` 外发光；左端加起点小点，端点 5px→8px、光晕加大。
  目标是成为明确的「视觉桥」，而不是一颗孤立的星。
- **整体抬高**：双列（≥901px）下 `.auth-hero` 的 `padding-bottom` 由 28px 改为
  `clamp(96px, 16.8vh, 200px)`，仍保持 `align-items:center`，两块一起上移
  （1600×1000 实测 70px，1280×900 实测 62px）。原因是底部光流偏亮把视觉重心往下拽。
  **≤900px 单列不套用**：窄屏内容已贴顶栏，没有上移空间。
- 正式页与 `showcase.html` 同步；单列下引导线仍 `display:none`。

> 2026-11-11 换雪夜主题时，上面这条**引导线已整体移除**（它带 12–16px 青色发光，
> 换成雪夜后成了全画面最亮处，与"安静"直接冲突）；留白收紧与整体抬高的结论保持不变。

---

## 深色侧栏与统一动效语言（2026-11-10，方案 A）

> 状态：**侧栏外观已于 2026-11-12 被「工作台浅蓝白主题 + 顶部胶囊导航」替代**，见文末新章节。
> 本节保留作设计沿革；其中缓动曲线、盾形品牌标记、等宽数字、发丝线、Two-Shadows Rule
> 等共享语言仍然有效，只有「深色侧栏」这一条不再适用。

### 为什么只改侧栏

两个问题其实是一个：从门面层（深墨光流）进工作台会整屏闪白、像换了产品；
而原侧栏 `#f1f3f7` 与画布 `#f6f7f9` 只差 RGB (5,4,2)，整页像一张白纸，没有骨架。

把侧栏改成与门面层同族的 **Night Graphite (#0b0f16)**，一次性解决两件事：
暗色在左侧连续承接入口，内容区仍保持浅色高对比，12.5px 表格与长时间复核完全不受影响。
**工作台不做整体暗色化**，也不引入玻璃 / 背景视频 / 循环氛围动画。

### 两层共享的设计语言

- 同一个信号蓝 `#1f5ae0`：仍只标记「当前位置」与可交互；激活项左侧 2px 指示条是位置信号，不是装饰。
- 同一个盾形品牌标记：工作台唯一允许的渐变 + 轻光晕，限侧栏 30px。
- 同一组小圆角、等宽数字与发丝线语言（深色侧栏内改用 Rail Line 半透明冷线）。
- **同一条缓动曲线** `cubic-bezier(.16, 1, .3, 1)`：工作台 `--ease`（状态反馈 `--t-fast` .18s、
  展开 `--t-mid` .24s），门面层 `--auth-ease` 通过 `var(--ease, ...)` 引用同一变量。
  全站 49 处状态过渡统一；两条数据驱动的进度条保留原时长（宽度绑定真实进度）。

### 边界条件

- 对比度实测（深色侧栏上）：主文字 16.47:1、次级 6.61:1、分组名 5.44:1、
  激活图标 8.73:1，全部过 WCAG AA；内容区表格文字 12.57:1 **未变**。
- 侧栏在 ≤900px 变顶部两行横排（92% 夜墨半透明 + 背景模糊），不加外阴影；≤680px 隐藏图标保留文字。
- Two-Shadows Rule 只约束「表达浮起」的外阴影；激活项 `inset 2px` 蓝条是位置信号，不属此类。
- 改动集中在 `styles.css` 的 `:root` 变量与侧栏规则，**不动任何组件 JSX**；单文件回滚即可撤销。
- **本轮未做**：页头层次、指标条、空态设计（属方案 B）；标签复核页下半屏留白是空态问题，不是配色问题。

---

## 工作台浅蓝白主题与顶部胶囊导航（2026-11-12，用户确认方案 B 换浅蓝）

**门面层（登录 / 申请 / 查进度 / 首次改密）与 `auth-shell.css` 一行未改。** 用户要求：
工作台采用「单一蓝白色相 + 顶部胶囊导航 + 大图首屏」，同时明确点出要盯住
「好看了多少、操作路径多了几步」，因此把「操作路径 0 增加」当作硬约束，而不是事后评估。

### 实现边界（可回滚）

- 新变量**只挂在 `.app-shell`**：登录链路不渲染该节点，所以门面层完全不受影响。
  刻意不改 `:root` —— `--ease`、`--font-sans` 等被 `auth-shell.css` 引用，改全局会串味。
- 覆盖 `--canvas / --surface / --ink / --line / --accent / --r-*` 等既有变量，
  组件 JSX 一律不动；**语义色 `--danger / --warning / --success` 刻意不覆盖**：
  风险等级、待复核、已归档必须一眼可辨，不能为了单一色相牺牲可读性。
- 新增规则统一放在 `styles.css` 末尾，靠同特异性后来居上覆盖旧的两列外壳。
  旧 `.side-nav` 规则成为无主规则（DOM 不再渲染），暂不删除，便于单文件回滚。
- 大图首屏复用门面层已有的 `poster.jpg`，靠 `brightness / saturate` + 浅蓝渐变洗成雾面，
  不引入新素材；文字用 `--ink` 深蓝，保证浅底可读。

### 信息架构：操作路径 0 增加

- 顶部胶囊导航仍是**一级入口**：`setTab()` 一次点击直达，与旧侧栏点击次数完全相同，
  没有「首页 → 再进入」的新层级。原分组名收进 `title` 提示，不丢信息。
- 大图首屏是 `page-body` 内的横幅，不是新页面；**只在默认工作台 tab 渲染**，
  切到任务历史 / 复核调度等页面不占纵向空间。可一键收起，
  `localStorage`（`civiclens.hero.collapsed`）记住选择，不写任何任务数据。
- 首屏按钮是真实跳转，右侧运行环境取自 `/api/health`。管理员 / 复核员为
  「复核调度（主） + 任务历史（次）」；业务人员按能力清单收起复核调度后只剩
  「查看任务历史」并升为主按钮，不保留跳不到页面的假按钮。
  不放假按钮、不放假指标 —— 借鉴对象的论文统计页数字自相矛盾，是明确的反面参照。
- ≤900px：旧响应式会隐藏页头标题。现按 `data-tab` 区分 —— 工作台已有 hero 大标题可隐藏，
  **其余页面必须显示标题**，否则换成顶部导航后会「不知道自己在哪一页」。

### 工作台定稿：左右两列等宽 + 结果区两视图（2026-11-14）

演进三次：① 最早 `320–372px` 窄左栏 + `1fr` 右区，无结果时约 2/3 屏空白；
② 2026-11-13 改成上传卡片居中 820px、结果区全宽；③ 用户 11-14 定稿为
**左右两列、大小差不多**。两视图与解析结果壳沿用 ②，只重排列宽。

- `.workbench-workspace` 用 `minmax(0,1fr) minmax(0,1fr)`，1440px 实测左右各 678px。
  左列上传卡片跨两行；右列第 1 行视图切换、第 2 行结果内容，两个视图互斥渲染，
  共用同一格不会重叠。
- 结果区仍用「分类结果 / 解析结果」承载两条链路。原「后台任务」通栏面板并入解析视图：
  去掉运维感的标题与折叠，任务编号标注「AI 助手查询用」，逐页文本、图文复核、
  接入分类、导出这些**唯一入口全部保留**。
- **半宽回归**：右列变窄后 `.metrics` 会从 auto-fit 排成 5+1，第六张「完整度」
  后面空出一大片浅蓝。工作台内固定 3 列（6 张卡整齐 2 行）；10 列结果表靠
  `.table-wrap` 横向滚动，不压缩列宽。≤1080px 自动回单列，不硬撑两列。
- 进度不再停在 98%：版面/表格整批子进程期间显示阶段文案与不确定态进度条，
  完成即 100%。`displayFilename()` 兜底还原历史任务里被截断的编码文件名。
- 新 CSS 只挂 `.workbench-workspace`（0,2,0），不动通用 `.workspace` / `.result-panel`，
  避免把共用 `.result-panel` 的任务历史 / 复核调度 / 模型说明带歪。

### 任务历史：随机编号退到幕后（2026-11-15，方案 B）

主列表第一列从「任务编号」改为**批次编号** `YYYYMMDD-NNN`（当天第几批），
能念、能在电话里对；随机 hex 的 `job_id` 仍是主键 / 目录名 / URL 段，
只在明细页以「复制内部 ID」暴露，hover 也能看到。下载 ZIP 文件名同样用批次编号，
但磁盘路径不变。这个判断与早前「撤掉注册受理号、AI 助手改材料下拉」一致：
**不给用户看记不住的随机串**，而不是把随机串做得更好看。

### 验证

- 现行布局以 `scripts/verify_workbench_view.py` 的 1440px 实测为准：左右各 678px
  （宽比 1.00、不重叠），两视图可切换，窄屏 900px grid 为 `864px` 单列，
  单列页 grid 仍为 `1376px`，0 `pageerror`；另用真实截图确认 6 张指标卡排成 3×2、
  右列解析结果未溢出。
- `tsc -b` + `vite build` 通过（1725 modules）。
- 用构建产物 CSS + 工作台 DOM 做 1440 / 800 宽无头渲染检查：两列未错位、
  胶囊导航宽屏居中 / 窄屏换行、单列页无空白列、hero 文字对比度足够。
  截图留档 `docs/浅蓝主题-样式渲染检查.png`（示意 DOM + 真实 CSS，不是运行时截图）。
- 单列页 `.workspace.history-panel` 与 `.history-panel .result-panel { grid-column: 1 }`
  两条高特异性规则**未改动**（历史遗留坑，勿删）。

## AI 助手聊天式布局（2026-11-13）

用户要求「借鉴 DeepSeek 的页面，但保留现有文字提示、保持自己的风格，并且背景可自选、
默认是有黄色 ✨ 动效的感觉」。借鉴的是**信息架构**，不是配色：DeepSeek 是深色 + 常驻左栏，
本平台是浅蓝白 + 顶部胶囊导航，照搬深色会和工作台、门面层割裂。

### 布局与交互

- 助手页根节点 `.chat-shell` 是「左侧记录栏 + 右侧主区」两列，**只在该 tab 渲染**。
  顶部胶囊导航保留；状态页头只在**助手 tab** 收起，其它 tab 的页头原样保留。
  登录 / 工作台 / 其它 tab 一行未动。
- **满屏（2026-11-14）**：助手页最终只剩顶部胶囊导航一条横条，聊天区从导航下沿直接铺到
  屏幕底部、左右贴边，去掉卡片圆角 / 边框 / 阴影 / 外边距，黄色星芒背景随之铺满内容区。
  原状态页头的「AI 助手 / 本地模型问答，答案附带原文引用」与三枚 health 徽标
  （模型就绪、model_backend / tokenizer、版本）**全部并入 `.chat-topbar`**：
  标题与副标题在左，health 徽标与背景按钮在右，信息不丢但不再多占一条横条。
  `MainScreen` 只多传一个已有 `health` prop，后端零改动。
  实现用 flex 链（`.app-shell` → `.app-main` → `.page-body` → `.chat-shell` 全部 `min-height:0`），
  而**不是**写死 `calc(100vh - N)`：顶部导航在窄屏会换行，硬编码高度会算错；
  页面本身 `overflow:hidden`，滚动交给消息流与左栏各自负责。
  窄屏降级：≤1000px 收起顶栏副标题、≤760px 收起版本/分词器徽标，保留「模型就绪」与助手模型徽标。
- 左栏：`开启新对话`（真实清空本会话）、最近问答（按月份分组，来自 `/api/assistant/history`
  审计记录，点击回填**原问题**）、使用提示 3 条、只读与本地模型说明。
  刻意不叫「会话列表」：后端没有会话表，只有问答审计，冒充会话历史属于造假。
- 右栏空状态：欢迎语 + 原有「从一句话开始」说明 + 3 个示例问题 + 输入框**作为一组居中**，
  贴近参考页首屏；一旦有消息，输入框回到底部常驻，消息流独立滚动。
- 消息流：用户气泡（蓝）+ 回答卡（半透明白），完整保留引用回跳、Agent 工具轨迹、
  拒答 / 未证实警示、 degraded 检索证据。输入框工具行放「可靠问答 / Agent 探索」、
  「工具箱」（摘要 / 字段问答 / 缺项解释 / 跨材料检索）、检索范围与任务 ID，全都是真实入口。

### 为什么改了前端状态

原页面只保存「最后一轮」答案，追问时上一轮会消失。聊天式布局下这会让多轮追问看起来
只剩一问一答，因此新增 `messages` 数组保存整轮（问题 + 答案 + 引用 / 轨迹）。
`turns` 仍按原结构送服务端做追问改写、仍是最近 6 轮，**不引入会话数据库、不改任何 API 与审计表**。
失败或 SSE 中途断开时把原问题回填输入框，半截流式答案不会冒充完整回答。

### 背景层

- 纯 CSS：渐变 + 14 个 `✦` 字符星芒 + 两团柔光，无图片素材、无外链请求、无新增依赖。
  默认 `sparkle`（浅蓝白底 + 暖黄光晕 + 黄色星芒漂动），另有 `aurora / paper / plain` 三种。
- 右上角「背景」下拉可切换并可单独关掉动效；偏好存 `localStorage`
  （`civiclens.assistant.background` / `civiclens.assistant.motion`），只影响本机浏览器，不写账号、不入库。
  尊重系统 `prefers-reduced-motion`，减少动态效果时星芒保留为静态装饰。
- 目前只有 4 个内置预设，**没有自定义上传图片**：政务材料不外发，把本地图片存进
  localStorage 还有配额与隐私风险，需要的话应走显式上传 + 鉴权存储的独立设计。

### 验证与边界

- `cd frontend && npm run build`（`tsc -b` + `vite build`）通过，1726 modules；
  `node scripts/verify_capabilities.mjs` 与 `.venv/bin/python scripts/verify_role_views.py`
  三角色全 PASS、0 `pageerror`（后端一行未动）。
- 真实浏览器 + 真实后端实跑：默认 `data-bg=sparkle`、14 个星芒、示例 3 条、使用提示 3 条、
  工具箱 4 个按钮、背景切换与刷新后持久化、动效开关、菜单点外关闭 / Esc 关闭；
  用拦截的模拟 SSE（**不写审计表**）验证两轮消息都可见、新对话清空、失败回填、
  流中断提示、成功后输入框清空；1440 / 1280 / 800 / 720 宽截图检查无重叠与横向溢出。
  满屏后实测（1440×900）：导航 0–57、聊天区 57–900（高度 843）、
  `document.scrollHeight` = 900 即无页面级滚动；1280 / 1024 / 800 / 720 / 560 各断点同样贴边到底。
  收起状态页头后另验：助手 tab 页头不可见、其它 tab 页头仍可见，顶栏六项信息齐全、
  背景菜单开关正常、三角色验收与能力清单仍 PASS。
- 边界：前端仍无组件单测；`is-welcome` 空状态 >760px 才与参考页一致，≤760px 左栏压成顶部横条
  且隐藏使用提示卡（响应式降级，文案仍在 DOM 结构定义中）；`history?limit` 由 8 提到 20，
  只影响左栏展示条数，不改变权限过滤。

## AI 助手通用问答与材料包（2026-11-14，已实施）

用户拍板 5 项后落地。**核心仍是通道分离**：纯规则意图分流在装配检索文档之前执行，
题库（问候/致谢/告别/平台用法）走固定模板，其余与材料无关的问题走受控本地 LLM，
两者都返回 `answer_channel="general"`、不检索材料、不带引用；材料问题保持原链路。
返回结构、SSE `done`、界面卡片、审计列四处同步标记——通用回答用中性卡片 +
「通用回答 · 非材料依据」标签，不进引用区，也不显示「带引用/未带引用」。

**与最初设计稿的偏差**（以用户决策为准）：默认检索范围从「所有材料」改为
`scope="none"`（未选择）——材料列表可见，但发材料类问题**必须自己点选**；
非题库通用 LLM 从「默认关」改为**默认开**。问候/简单问题不受材料选择限制。
未解析批次不显示，通用问答写审计，不做可见模式开关。

**易用性**：`GET /api/assistant/materials` 只列 `succeeded` 且有可检索文本、当前用户可见的任务；
「OCR 任务 ID」主界面消失，改为「材料」下拉 + 左栏「我的材料」，标签是「日期 · 文件数」，
手输编号收进工具箱高级。未选材料问材料内容时，后端返回人话「请先选一份要查的材料」
并自动展开选择器，不再给技术报错。

**验收**：21 个新测试 + 后端全量回归、前端构建、三角色浏览器实跑（admin/reviewer 5 批、
operator 2 批，0 `pageerror`）、32 题端到端评测答案 1.0（24/24）/ 拒答 1.0（8/8）/ 误拒 0
与基线一致零退化、32 题分流误判 0。
一个实测修掉的坑：首版规则把「有没有提到施工许可证编号？」这类拒答题判成通用问题，
已补查证式短语并加永久回归测试。

**边界**：含材料关键词的简单问题按 fail-safe 走材料通道；点选材料会开启新对话；
通用 LLM 的事实正确性没有系统评测集，只保证不检索材料、不带引用、界面标注「请自行核实」；
`CITY_ASSISTANT_GENERAL=0` 可一键回滚。详见
`docs/AI助手通用问答与易用性-技术方案.md`（内部资料，未随公开版发布） 与
`使用说明`（内部资料，未随公开版发布）。
