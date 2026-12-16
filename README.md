# Civiclens · 城市治理材料智能审查与复核平台

> **公开版说明**：本仓库由内部仓库脱敏重建，不含政务材料原件、内部真实数据与未公开标注；演示数据为脱敏子集，**不是评测集**，对外指标引用 `docs/评测协议.md`。代码仅供阅读与学习，限制见 [LICENSE](LICENSE)。


仓库：<https://github.com/www1021/Civiclens> · 名称取自 civic（城市公共事务）+ lens（透镜），即「看清材料再下结论」。

**版本：V1.0** · [5 分钟跑起来](#5-分钟跑起来) · [系统架构](#系统架构) · [AI 能力](#ai-能力) · [Agent](#agent) · [评测](#评测)

面向政务材料审查与复核的实用工具。解决真实场景里的问题：材料多、格式杂（Excel/PDF/扫描件/Word）、
人工审查慢、标准不一致、复核做不完。

系统把「上传混杂材料 → 自动解析/分类/风险识别 → 可疑项进复核队列 → AI 助手带原文引用问答」串成一条链路。
默认只连本机模型，材料不出本机。

**核心能力**

- **多格式接入与解析**：Excel/CSV/PDF/Word/TXT/图片；扫描页自动方向校正、透视校正、RapidOCR 识别、
  版面区域与阅读顺序、表格结构，导出 Markdown/JSON/XLSX/可搜索 PDF。
- **分类与风险**：6 类主题 + 部门识别 + 金额/日期抽取 + 审批要件缺项 + 风险评分。
- **复核闭环**：复核队列（S1/S2/S3 资源约束）、状态流转留痕、图文联动修正（改完重开会回填已保存的修正）。
- **AI 助手**：聊天式问答界面（历史记录栏 / 消息流 / 常驻输入框，背景可选），字段类问题确定性作答，
  开放问题走本地 RAG，答案带 block/bbox 引用并可点击回跳原图。
- **Agent 探索**：LangGraph 工具循环，多步取证，带工具轨迹与引用注册表护栏。
- **可解释**：模型说明页展示主题判定高频词、聚类质量指标与部门识别规则（管理员 / 复核员可见）；登录与账号操作全留痕，管理员可查。
- **可复现评测**：RAG 32 题、Agent 10 题、分类器内部 holdout + 真外部集，均有固定协议与报告。



## 5 分钟跑起来

**环境**：Python ≥ 3.10、Node.js ≥ 18。前端构建优先用 pnpm；Node 自带 corepack，未全局安装 pnpm 也能直接构建。
首次启动需联网安装依赖，约 2–5 分钟。

```bash
# 1) 在项目根目录一键启动（自动建虚拟环境、装依赖、构建前端）
bash start.sh
# 2) 浏览器打开 http://127.0.0.1:8000（macOS 会自动打开）
```

登录账号（首次使用请登录后由管理员修改密码）：

| 账号 | 初始密码 | 角色 |
| --- | --- | --- |
| admin | admin123 | 管理员（全部权限 + 用户管理 + 注册审批） |
| operator | operator123 | 业务人员（上传、查看自己的材料、修正） |
| reviewer | reviewer123 | 复核员（复核状态流转） |

**新用户怎么拿到账号（不开放自助注册）**：登录页点「申请账号」填写账号、姓名、部门、手机号 →
管理员在「用户管理 → 待审申请」里核实并批准 → 系统生成 12 位初始密码 →
本人回到「查询申请进度」页，**输入申请时的手机号**即可自助查看这串密码
（管理员在审批弹窗里也能看到，方便电话告知）→ 首次登录会被强制要求改密，**不用再输一遍初始密码**，
直接设自己的新密码，改完才能进入工作台。改密成功后初始密码立即作废，查询页不再显示。

**账号名可以直接用中文**（如「小雨」「阿依古丽·买买提」），规则：2-32 位，可用中文、字母、
数字、下划线，需以中文或字母开头，姓名间隔符「·」允许出现在中间。不放行空格与其余标点——
不是安全问题（写入全走参数化查询），而是避免「张 三」和「张三」变成两个看着一样的账号。

**登录时账号名和注册手机号都行**：登录框一个输入框通吃，填示例账号名或示例手机号都可以
（号码里的空格、连字符会被忽略）。判断依据是形态——账号名必须中文或字母开头，所以「11 位
纯数字」只可能是手机号，不用让用户先选类型。手机号在库里仍是 HMAC 哈希，登录时比对哈希，
明文不进数据库、不进审计日志（失败记录里只有 `138****8000`）。管理员在「用户管理」里能看到
每个账号绑定的掩码，没有掩码的内置账号（admin / operator / reviewer）只能用账号名登录。

这样设计的原因：**注册只创建申请单，不创建账号**。政务材料系统里「填完表单就能看材料」是
不可接受的边界；审批才是真正的门，手机号只作为人工核验依据（内网部署发不出短信，也不收集
多余的个人信息）。

权限边界：普通用户只能看到**自己上传**的任务与自己发起的 AI 问答；复核员与管理员可跨用户查看，
否则复核流程无法运转。

**界面按角色分流**：同一个单页应用、同一个后端，按登录角色显示不同入口。管理员 / 复核员
看到完整 6 个模块；业务人员只看到「上传分类 / 任务历史与复核 / AI 助手」三项，不显示
复核调度（队列来自演示数据集，不是本人材料，容易误认成待办）、模型说明（模型内部参数是
开发视角）、标签复核与用户管理。可见性规则集中在
[`frontend/src/shared/capabilities.ts`](frontend/src/shared/capabilities.ts)，组件不再各自判角色。
注意这只是界面呈现：**权限仍由后端逐接口强制**，隐藏入口不等于拒绝访问。

**工作台信息架构**：「上传分类」页左右两列等宽——左列是上传卡片，右列是结果区，
用「分类结果 / 解析结果」两个视图承载两条链路：直接分类归档，以及图片/PDF 的异步
OCR 解析（逐页文本、图文复核、把修正后文本接入分类、导出 ZIP / 可搜索 PDF / 金标准）。
10 列结果表在右列靠横向滚动查看，≤1080px 自动回单列。
原来那条「后台任务」通栏面板已并入解析结果视图，任务编号降为次要信息；进度收进上传卡片，
并带阶段文案——版面/表格整批分析期间没有逐页回调，界面显示「正在分析版面与表格结构」
与不确定态进度条，不再停在骗人的 98%。

**两套编号，别混**：任务历史主列表的「批次编号」是 `YYYYMMDD-NNN`（当天第几批），
能念出来、电话里能对；内部 `job_id` 仍是数据库主键 / 目录名 / 下载 URL 段，
只在明细页「复制内部 ID」暴露，供排查与日志比对；工作台「解析结果」里的
「任务编号（AI 助手查询用）」是另一套 `task_id`。展示编号与主键刻意分离，
所以历史数据、磁盘目录和旧链接全部保持可用，下载 ZIP 的文件名也用批次编号。

**第一次进来照着点这 5 步，就能看懂系统在做什么：**

1. **上传分类**：拖入仓库自带的
   [`docs/vision_baseline/synthetic/synthetic_gov_forms.pdf`](docs/vision_baseline/synthetic/synthetic_gov_forms.pdf)
   （合成申报表，无隐私数据）或任意 PDF/图片 → 「接入分类」。结果会给出部门、归档类别、风险等级、要件缺项。
2. **图文复核**：点某份材料旁的「图文复核」，左侧原图、右侧识别文本，可逐块修正并回写。
3. **任务历史与复核**：进入「任务历史」，点「查看明细」；工作台「解析结果」视图里可复制**任务编号**，下一步要用。
4. **AI 助手**：在底部输入框下方的「OCR 任务 ID」填入上一步复制的 ID（或点「工具箱」
   用「单任务工具」），再直接提问「这份材料的项目名称是什么？」；
   答案带 `[1]` 引用，点「查看原图」会打开对应页面并高亮证据区域。
   右上角「背景」可切换 4 种页面背景，默认「星辉」是带黄色星芒动效的浅蓝白底。
5. **Agent 探索**：切到 Agent 模式问「这份材料的申请金额是多少？」，
   下面会展开工具轨迹（调了哪个工具、耗时、注册了哪些引用）。

> **没有本地模型也能跑。** 不启动 Ollama 时，助手自动退化为关键词检索，
> 页面显示「本地模型未启动」，不会编造答案。启用本地模型见 [AI 能力](#ai-能力)。

手动安装、端口与常见问题见 [`docs/安装部署说明.md`](docs/安装部署说明.md)。

## 系统架构

```mermaid
flowchart LR
  U[浏览器<br/>React 19 + Vite] -->|登录令牌 / JSON| API[FastAPI 单服务]
  API --> AUTH[鉴权与角色<br/>管理员 / 业务 / 复核]
  API --> ING[材料接入<br/>Excel / CSV / PDF / Word / 图片]
  ING --> OCR[视觉解析链路<br/>预处理 → RapidOCR → 版面 / 表格]
  API --> CLS[分类与风险<br/>TF-IDF / 监督模型 + 规则]
  API --> RAG[AI 助手<br/>确定性路由 + 混合检索]
  API --> AG[Agent 探索<br/>LangGraph 工具循环]
  RAG --> EMB[bge-m3 向量<br/>本机]
  RAG --> LLM[qwen2.5:7b<br/>本机 Ollama]
  AG --> LLM
  LLM -. 可选：脱敏 + 审批后启用 .-> CLOUD[DeepSeek / 通义]
  CLS --> DB[(SQLite<br/>任务 / 复核 / 问答审计)]
  API --> DB
  OCR --> FS[(outputs/<br/>ZIP / Markdown / JSON / XLSX / 可搜索 PDF)]
```

一次请求怎么走：

1. **接入**：文件落到 `outputs/upload_jobs/<job>/`，解析文本/表格/图片页，OCR 任务异步排队。
2. **判断**：分类器给主题与置信度，规则叠加部门、金额、日期、风险与要件缺项。
3. **人工只看可疑项**：低置信、高风险、要件缺项进入复核队列，状态按「待复核 → 已复核 → 已归档」流转并留痕。
4. **问答**：字段/金额/缺项走确定性代码，开放问题走 RAG（BM25 + 向量 + RRF → 带编号证据 → LLM → 引用映射），
   Agent 模式则由模型自己选工具、多步取证。
5. **留痕**：每次问答、引用、工具轨迹与实际作答模型写入 `assistant_qa_logs`，可回查。

## 界面预览

以下截图均由 [`scripts/capture_public_preview.py`](scripts/capture_public_preview.py) 从运行中的公开脱敏演示版真实抓取：只使用 `data/gd_demo_public/` 的匿名演示数据与仓库自带的合成测试表单（虚构材料），不含真实机关名与内部任务历史。

![登录页](outputs/screenshots_public/01-login.jpg)

**上传分类工作台**：上传公开演示语料生成的 CSV，真实调用分类接口后的结果。

![上传分类工作台](outputs/screenshots_public/02-workbench.jpg)

| 标签复核（134 条匿名候选样本） | AI 助手（合成材料问答，带原文引用） |
| --- | --- |
| ![标签复核](outputs/screenshots_public/03-label-review.jpg) | ![AI 助手](outputs/screenshots_public/04-assistant.jpg) |
| **模型说明（分类后端、主题判定词与部门规则）** | **复核调度（S1/S2/S3 工时约束与优先级队列）** |
| ![模型说明](outputs/screenshots_public/05-model.jpg) | ![复核调度](outputs/screenshots_public/06-schedule.jpg) |

截图内容与重生成方式见 `outputs/screenshots_public/README.md`。

## AI 能力

AI 助手（`city_data_governance/rag.py`、`assistant.py`、`assistant_router.py`）建立在上传材料的
OCR/版面结果之上，默认只连本机 Ollama，材料不出本机。

**双通道问答**：`assistant_intent.py` 用纯规则先分流，模板题库（问候/致谢/平台用法）走固定回复，
其余与材料无关的问题交给本地 LLM（明确标注「通用回答 · 非材料依据」，不检索材料、不带引用）；
材料类问题仍走原有确定性路由 + RAG，答案带可回跳原图的引用。判不准一律按材料问题处理。
`answer_channel` 贯通返回结构、SSE 与 `assistant_qa_logs` 审计，两类回答在界面上分区渲染。
材料用 `/api/assistant/materials` 提供的「材料包」列表点选，普通用户只见自己的材料。
开关：`CITY_ASSISTANT_GENERAL=0` 一键回到纯材料问答，`CITY_ASSISTANT_GENERAL_LLM=0` 关闭通用 LLM。

> 使用与配置说明见 `docs/AI助手使用与配置说明.md`（内部资料，未随公开版发布）：
> 含「为什么输入『你好』不能用」的逐层排查、页面设置项、服务端环境变量全表、常见提示对照。
> 通用问答与易用性改造**已实施**：助手能回问候与简单问题（与带引用的材料回答分区显示，
> 通用回答明确标注「非材料依据」）；材料改用「材料包」下拉点选，不用再手输 OCR 任务 ID，
> 且材料类问题必须由使用者主动点选。
> `技术方案`（内部资料，未随公开版发布） ·
> `使用说明`（内部资料，未随公开版发布）。

### 一条回答是怎么生成的

1. **路由**：先判断问题类型。部门/文号/成文日期/金额/项目名、审批要件缺项、摘要、多文件对比
   走**确定性代码**，同样的输入永远得到同样的值；只有开放问题才交给 LLM。
2. **混合检索**：BM25 稀疏检索 + `bge-m3` 稠密向量，RRF 融合排序；向量模型不可用时自动退化为
   BM25，并在返回里标明实际模式（`hybrid / sparse / dense / none`）。
3. **带编号的证据**：命中块编号为 `[1] [2] …` 交给模型，模型只能引用本轮证据。
4. **引用映射**：解析 `[n]` 回填 `filename / block_id / bbox`，越界或编造的编号直接丢弃。
5. **拒答**：证据不足时明确回答「现有材料中没有…」，不补常识、不猜。
6. **多轮**：支持「那日期呢」「第二份呢」「它的金额是多少」，追问沿用同一任务的确定性改写。

字段类结论由代码算，不经过 LLM 改写，因此金额、日期、文号可逐条指回原图。
引用在界面上可点击，直接打开对应任务的原图/PDF 页面并高亮证据区域；弹窗内还能继续修正文案、
类型和表格单元格。

### 本地模型

```bash
# 1) 启动本地模型服务（保持终端运行）
ollama serve

# 2) 首次准备模型（约 4.7GB + 1.2GB）
ollama pull qwen2.5:7b
ollama pull bge-m3
```

服务端通过环境变量读取配置（均有默认值）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CITY_LLM_ENABLED` | `1` | 设为 `0` 关闭 LLM/向量能力，仅保留关键词检索 |
| `CITY_LLM_PROVIDER` | `ollama` | **一个变量切换模型**：`ollama` / `deepseek` / `dashscope`（通义，别名 `tongyi`） |
| `CITY_LLM_BASE_URL` | 跟随 provider | 覆盖端点；默认本机 `http://127.0.0.1:11434` |
| `CITY_LLM_MODEL` | 跟随 provider | 本机 `qwen2.5:7b` / DeepSeek `deepseek-chat` / 通义 `qwen-plus` |
| `CITY_LLM_API_KEY` | 空 | 云端通用密钥；也可用 `DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY` |
| `CITY_LLM_FALLBACK` | `1` | 云端失败自动回退本机 Qwen；`0` 关闭 |
| `CITY_LLM_FALLBACK_BASE_URL` | `http://127.0.0.1:11434` | 回退端点（本机 Ollama） |
| `CITY_LLM_FALLBACK_MODEL` | `qwen2.5:7b` | 回退模型 |
| `CITY_EMBED_MODEL` | `bge-m3` | 向量模型（1024 维，**始终本地**） |
| `CITY_RAG_PROMPT` | `v1` | RAG 提示词版本：`v1` / `v2`（实验版，32 题 A/B 未证明更优） |

### 云端模型（可选，默认关闭）

```bash
# DeepSeek
CITY_LLM_PROVIDER=deepseek CITY_LLM_API_KEY=sk-... ./start.sh

# 通义千问（DashScope 兼容模式）
CITY_LLM_PROVIDER=tongyi DASHSCOPE_API_KEY=sk-... ./start.sh

# 体检：打印生效配置 + 发一次 JSON 探针，报告实际模型与是否回退
CITY_LLM_PROVIDER=deepseek CITY_LLM_API_KEY=sk-... \
  .venv/bin/python scripts/check_llm_provider.py
```

云端调用失败（网络/鉴权/空回答/JSON 不合法）时自动回退本机 `qwen2.5:7b`，回答结果与审计里记录
**实际作答模型**和回退原因，不静默替换。向量模型始终走本机（`bge-m3`），云端只影响生成。

> **隐私边界**：启用云端后，检索到的材料原文会发送到外部服务，必须先脱敏并获审批；
> 默认配置不会出本机。仓库里的 `.env*` 已 gitignore，不要把密钥提交进来。

模型适配层同时提供 JSON 输出：`llm.chat_json(...)` 对 Ollama 用 `format=json`、对云端用
`response_format={"type":"json_object"}`，自动剥离 Markdown 代码块；解析失败同样触发回退，
不会把半截 JSON 交给调用方。

OCR 预处理策略由 `CITY_OCR_PREPROCESS` 控制：`auto`（默认，方向 + 纸张/透视 + 欠曝增强）、
`full`（另加去噪）、`off`（排障对比）。

### 提示词版本化

提示词注册在 `rag.PROMPT_VERSIONS`，回答结果里的 `prompt_version` 写入问答审计。
v1/v2 用同一套 32 题做过 A/B（见 [评测](#rag-评测)），v2 只改变措辞、没有可测提升，
因此默认仍是 v1，v2 保留为可选实验版本。

## Agent

助手页顶部的「Agent 探索」走一条独立链路：模型自己决定调哪个工具、调几次，多步取证后作答。
代码在 [`city_data_governance/material_agent.py`](city_data_governance/material_agent.py)，
图是 LangGraph `StateGraph` 的 `agent ⇄ tools` 双节点循环，工具结果回到模型后可以继续调用，
直到作答或触到步数上限。

**为什么产品主路径仍是确定性路由。** 字段、金额、要件这类结论由代码算：同样输入永远得到同一个值，
引用编号在固定证据集里映射，评审时能逐条指回原图。Agent 换来的是「没预设过的问题也能答」
（先检索 → 再抽字段 → 再查要件），代价是同一问题两次可能走不同路径、延迟高一个数量级、
答案正确率目前只有 7/9。所以两者并存、默认走确定性路由：`/api/assistant/ask` 不调对话模型也能出结论，
`/api/agent/ask` 只服务开放式探索。

### 工具

| 工具 | 作用 | 原文引用 |
| --- | --- | --- |
| `list_materials()` | 文件清单（文件名、页数、分类标签） | 无（`classify_` 前缀的是分类标签，不是正文） |
| `search_materials(query, limit)` | BM25 + 向量 + RRF 检索正文与表格 | 有，每条命中一个 `cN` |
| `extract_fields(filename)` | 部门/文号/成文日期/金额/项目名 | 带 `filename` 时有；只传空取概览 |
| `summarize_materials(filename)` | 文件级结构化摘要 | 有 |
| `compare_materials(filename)` | 多文件部门/主题/文号/金额差异 | 有 |
| `check_completeness()` | 审批要件缺项 | 无（规则比对，没有原文出处） |

工具统一返回 JSON，证据带 `id`。模型只能引用本轮工具真实返回过的编号，其余一律丢弃。

### 护栏

7B 模型在本机跑，三类模型翻车都实测过，外加一个上下文陷阱，各有一道确定性护栏兜住：

| 现象 | 护栏 |
| --- | --- |
| 自造 `[c1]` 编号 | 引用注册表只解析本轮注册过的 `id`，编造的编号直接删掉（本轮评测删了 3 个） |
| 写出工具里没有的文号/金额/日期 | `_unsupported_claims` 拿回答里的取值去工具原文里核，核不到就顶回去重答；预算用尽仍无依据的在界面标红 |
| 只说不做（「建议您调用…」「请提供关键词」）或工具调用格式损坏 | 顶回去重答，预算用完就如实降级；损坏的工具调用不会以乱码形式显示给用户 |
| 上下文超窗 | Ollama 的 OpenAI 兼容端点**忽略 `num_ctx`**，只能在客户端做预算：单条工具结果 ≤1800 字、只保留最近 2 条工具结果、步数上限 6 |

### 配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CITY_AGENT_ENABLED` | `1` | 设为 `0` 关闭 Agent 模式（助手页按钮置灰） |
| `CITY_AGENT_BASE_URL` | 跟随 `CITY_LLM_PROVIDER` | OpenAI 兼容端点，本机自动补 `/v1` |
| `CITY_AGENT_MODEL` | 跟随 provider | 需支持 function calling |
| `CITY_AGENT_API_KEY` | 跟随通用/厂商密钥 | 本机端点用占位 `ollama`；云端需脱敏与审批 |
| `CITY_AGENT_MAX_STEPS` | `6` | 模型调用轮数上限（1–12） |
| `CITY_AGENT_KEEP_TOOL_RESULTS` | `2` | 进模型上下文的最近工具结果条数（1–6） |
| `CITY_AGENT_MAX_NUDGES` | `2` | 顶回去重答的次数（0–3） |
| `CITY_AGENT_TIMEOUT` | `120` | 单次请求超时（秒） |

Agent 与 RAG 共用 `CITY_LLM_PROVIDER`：切到 DeepSeek/通义后 Agent 也走云端；云端首次调用失败即切本机
Qwen，本轮不再重试云端（避免每一步都等一次超时），结果里的 `fallback_used / fallback_reason / model`
记录真实作答模型。

### 接口与审计

- `GET /api/agent/status`：是否就绪、模型名、上限配置（不回传密钥与完整地址）；
- `POST /api/agent/ask`：`{question, task_id, scope, history}`；追问沿用主链路的确定性改写；
- 返回 `answer / citations / trace / steps / tool_calls / nudges / degraded / unsupported_claims`，
  `trace` 每步记录工具名、入参、耗时、返回字数、注册到的引用编号、错误；
- 整条 trace 与答案一起写入 `assistant_qa_logs.trace_json`，和可靠问答共用一张审计表；
- 前端「Agent 探索」开关 + 工具轨迹条 + 引用点回原图 + 无依据取值标红；
  模型没写 `[cN]` 时附带证据并标成「本轮取证（模型未逐句标注）」，不谎称逐句引用。

## 评测

所有数字都标注了**数据、协议、模型与日期**。完整口径、CI 门禁和新增材料流程见
[`docs/评测协议.md`](docs/评测协议.md)。原则只有一条：**不用脏标签自评，不把规划中能力算进指标。**

### RAG 评测

题目：32 题，来自 8 页真实材料（公开件扫描/拍照、公报表格、处罚决定书）+ 4 份合成申报表，
两部分各 16 题；构成 14 道字段、4 道金额、4 道表格、2 道多事实、8 道拒答。每题带期望值与
金标准 block/bbox，检索范围限定在来源页。答案正确率以 24 道应答题为分母（8 道拒答题单独统计
拒答正确率）。

```bash
.venv/bin/python scripts/build_assistant_eval.py
.venv/bin/python scripts/evaluate_assistant.py --scope page          # 线上口径
.venv/bin/python scripts/evaluate_assistant.py --no-route --scope page  # 全部走 RAG
```

**基线（2026-10-26，`qwen2.5:7b` + `bge-m3`，temperature=0，prompt v1）**：

| 指标 | 线上口径（结构化路由优先） | 纯 RAG（`--no-route`） |
| --- | --- | --- |
| 答案正确率 | **1.0（24/24）** | 0.9583（23/24） |
| 引用命中率 | 1.0（24/24） | 1.0（24/24） |
| 引用聚焦命中率（top-1） | 1.0 | 0.9167 |
| 拒答正确率 | 1.0（8/8） | 1.0（8/8） |
| 误拒率 | 0.0 | 0.0 |
| grounded 比例 | 1.0 | 1.0 |
| 结构化路由命中 | 18/32 | — |
| 降级次数 | 0 | 0 |
| 时延 P50 / P95 | 0.2ms / 4.78s | 1.73s / 2.35s |

线上 P50 低是因为 18/32 由结构化路由直接作答（不调模型）；P95 才是 RAG 的真实延迟。
报告：`artifacts/assistant_eval/baseline/latest.md`（内部资料，未随公开版发布）。

**为什么这 24/24 不能外推。** 题目来自固定页面、固定材料包，考的是「在同一份材料里找对证据并引用」，
不是开放域问答准确率；换一批材料要重跑，不能把 100% 当成通用能力。

**提示词 v1 / v2 对比**（同一套 32 题，唯一变量是 system prompt）：

| 指标 | 线上口径 v1 | 线上口径 v2 | 纯 RAG v1 | 纯 RAG v2 |
| --- | --- | --- | --- | --- |
| 答案正确率 | 1.0 | 1.0 | 0.9583 | 0.9583 |
| 引用命中率 | 1.0 | 1.0 | 1.0 | 1.0 |
| 引用聚焦命中率 | 1.0 | 1.0 | 0.9167 | 0.9167 |
| 拒答正确率 | 1.0 | 1.0 | 1.0 | 1.0 |

线上口径有 18/32 题由确定性路由作答，改 prompt 影响不到；纯 RAG 口径下 27 题措辞变化，
但判分结果完全持平。**v2 没有可测提升，默认保持 v1。**
对比脚本与报告：[`scripts/compare_prompt_versions.py`](scripts/compare_prompt_versions.py)、
`artifacts/assistant_eval/prompt_compare_latest.md`（内部资料，未随公开版发布）、
`prompt_compare_rag_latest.md`（内部资料，未随公开版发布）。

**跨材料检索**（6 题：关键词/表格/金额极值/部门/文号）：

```bash
.venv/bin/python scripts/evaluate_cross_materials.py
```

结果 6/6 完全正确、平均集合 F1 1.0。这是冒烟级验证（题量小），只说明检索链能跨任务工作，
不构成检索质量的强结论。报告见 `artifacts/assistant_eval/cross_latest.md`。

### Agent 评测

10 道固定题（5 个期望工具 + 1 道拒答，覆盖 54 页公文、合成申报表、跨材料检索）：

```bash
.venv/bin/python scripts/evaluate_material_agent.py              # 需 ollama serve
.venv/bin/python scripts/evaluate_material_agent.py --self-test # 判分逻辑自验，不连模型
.venv/bin/python -m unittest tests.test_material_agent          # 契约测试，不连模型
```

基线（`qwen2.5:7b`，本机，2026-10-26）：

| 指标 | 值 |
| --- | --- |
| 工具选择准确率（期望工具全命中） | 0.7（7/10） |
| 首选工具正确率 | 0.4（4/10） |
| 无冗余率 | 0.9（9/10） |
| 平均轮数 / 工具调用 | 2.7 轮 / 1.4 次 |
| 延迟 P50 / P95 | 4.7s / 8.9s |
| 答案正确率 | 7/9 |
| 拒答正确率 / 误拒 | 1/1 / 1 |
| 引用命中率 | 2/4（另 2 道有金标但本轮零引用，无从核对定位） |
| 自造引用（已删）/ 查无实据取值 | 3 / 0 |
| 降级 | 0/10 |

**已知短板（不藏）**：① 7B 偶尔一个问题都不查就直接拒答（a2 的「赛道有哪些」），
需要更强模型或更硬的工具选择约束；② 两跳问题只走了一步（c1 找到了项目名，没再取申请单位）；
③ 工具选择准确率 0.7 与主路径的确定性路由不在一个量级，所以 Agent 只做探索入口，不做默认入口。
报告见 `artifacts/agent_eval/`（内部资料，未随公开版发布）。

### 分类器评测

主题分类 6 类体系，指标均为**固定协议**下的结果；CI 门禁与回滚见
`docs/模型版本与回滚.md`（内部资料，未随公开版发布）。

| 评测 | 数据 | 准确率 | 宏 F1 | 说明 |
| --- | --- | --- | --- | --- |
| 监督分类器（只用匿名金标准） | 内部固定 holdout 76 条 | **0.750**（CI 0.645–0.842） | 0.735 | 回归基线；holdout 已参与过历史选型 |
| 混训（金标准 + 第一批公开件 3 段窗口） | 同上 | 0.737（CI 0.645–0.829） | 0.714 | 内部代价 **−1.3pp**，在 2pp 门禁内 |
| 只用匿名金标准 | **真外部** batch2 118 条公开件 | 0.604（CI 0.513–0.694） | 0.595 | 换语料即掉 21pp，是之前的真实短板 |
| 混训（3 段窗口） | 同上 | **0.766**（CI 0.685–0.838） | 0.775 | McNemar 精确 p=0.0003 |
| 线上注册表 active 模型（891 行混训） | 同上 | **0.757** | 0.761 | 真实服务口径，非复刻 |
| 线上 active 模型 | **v3.1 干净 holdout 200 条**（六类 195） | **0.692**（CI 0.621–0.759） | 0.698 | 未参与选型；七类 0.675 / 0.592 |
| TF-IDF 全文（953 条训练） | 同上 | **0.754**（CI 0.692–0.810） | 0.771 | 候选，未替换线上 |
| LoRA v3（Qwen2.5-0.5B） | 同上 | **0.759**（CI 0.697–0.815） | 0.780 | 与 TF-IDF 差异 CI 跨 0，不采纳 |

- 生产路由现在的取值是「监督 ≥0.20 → 关键词规则 ≥0.45 → 其他/综合材料」。2026-10-25 把监督阈值
  从 0.42 降到 0.20：旧路由在**长文档**上会把低置信样本交给关键词规则，而那部分在真外部集上只有
  **0.333** 准确率（模型自己采信的 69 条有 0.913），等于把错档伪装成高置信结论。
  改后内部 holdout 全体准确率 0.684 → 0.750、真外部 0.694 → 0.757，覆盖率都不降；
  代价是内部 holdout 覆盖内准确率 0.825 → 0.760（原先拒判的难样本现在会被回答）。
- 外部集是 118 份政府网站公开件（2016–2025，多种文种），由 agent 双遍独立标注
  （Cohen's κ=0.908，9 条分歧第三遍裁决，估计单遍标签噪声 3.8%），**从未进过任何训练**。
- holdout 每类只有 7–22 条、外部集每类 11–30 条，95% 选择性准确率无法达到；这些数字只用于
  回归对比与方向判断，不能当成“换单位、换文种也适用”的通行证。

复现命令：

内部评测脚本与原文数据不随公开版发布。指标口径、样本量、置信区间与边界见
`docs/评测协议.md`；本仓库的脱敏演示数据见 `data/gd_demo_public/`。

> 上表用的是**内部数据集**（金标准 378 条）。公开版用的是脱敏子集（金标准 300 条，
> 非公众人物姓名整行已丢弃、地名/高校/机构/公司名替换为占位），同一批规则跑出 521 条候选、压缩率 56.6%——**两个数字不可混用**，
> 公开场合只引用公开版那一组（`outputs/gd_city_governance_public/`）。

## 适用范围与边界

**可以怎么用**：把一批格式混杂的材料（Excel/CSV、PDF、Word、TXT、图片/扫描件）放进来，
系统逐份输出「主题类别（6 类之一或“其他/综合”）、部门、风险等级、要件缺项、复核建议」，
并把可疑项排进复核队列。主题分类不绑定“政务”二字，换成企业合同、科研材料、项目台账
同样按同一套流程处理；当前训练数据来自政务场景，因此跨行业的准确性尚未验证。

当前内部样例演示结果（内部数据，未随公开版发布）：1200 条增量样例中筛出 419 条复核候选，复核压缩率约 65.1%。
模型后端使用 jieba + scikit-learn，输出轮廓系数、CH 指数、DB 指数等诊断指标。

**明确不承诺**：

- 不是全自动归档。定位是“系统初筛 + 人工只看可疑项”，高风险/低置信/其他类必须复核。
- 外部验证只覆盖**第二批 118 份公开件**这一个批次：它证明“换语料不会崩”，不足以支撑
  “通用领域准确率 X”。公开件一旦拿去训练，就不再是外部集——第二批因此被协议锁死不得进训练。
- “其他/综合材料”没有金标准样本，外部集里 7 条其他类**一条都没被拒判命中**（0/7）；
  这一类必须靠真实标注补齐，不能靠阈值假装覆盖。
- LoRA 与 YOLO 已按门槛补齐的数据训练并评测，但**均未接入**：文本 LoRA 与 TF-IDF 在 200 条
  干净 holdout 上差异不显著（+0.5pp 准确率，95% CI −6.7~+6.7），且推理慢约 60 倍；
  版面 YOLO 在 25 页留出集 mAP50 0.923，但留出只有 2 份材料、其中 20 页与训练同模板，
  不能据此替换 PP-DocLayout。证据见 `artifacts/text_train_v3/report_v3_1.md`、
  `artifacts/yolo_layout/report_v2.md`。不用小样本硬上线。
- 图片/扫描件的 OCR 准确率受成像质量影响，低置信块会触发复核，但不会自动“修对”。

## 目录结构

```text
city_data_governance/                  通用化代码包
server/                                FastAPI 后端服务（含鉴权、任务历史、静态托管）
frontend/                              React 19 / Vite / TypeScript(strict) 前端；源码见 `frontend/src/`
frontend/public/auth-assets/           门面层（登录/申请/查进度/改密）本地影像素材，授权见 `docs/依赖与许可.md`
configs/                               运行配置（默认指向脱敏演示数据）
data/gd_demo_public/                   公开脱敏演示数据（非评测集；内部数据未发布）
outputs/gd_city_governance_public/     用公开演示数据跑出的管道结果与 dashboard
outputs/screenshots_public/            用脱敏数据与合成表单从运行界面真实抓取的 6 张截图
scripts/                               随公开版发布的前端构建与评测辅助脚本
docs/安装部署说明.md                    环境要求、安装、启停与常见问题
docs/评测协议.md                        指标定义、数据协议、CI 门禁与新增材料流程
docs/展示单页.md                        一页式项目说明（问题/架构/指标/演示脚本/失败复盘）
docs/依赖与许可.md                      第三方依赖与数据许可边界
docs/vision_baseline/synthetic/        合成测试表单（程序生成，不对应真实机构）
```

## 离线批处理流程

不需要 Web 界面、只跑数据管道时：

```bash
.venv/bin/python -m city_data_governance.pipeline --config configs/gd_city_governance_demo.json
```

运行后会更新：

- `outputs/gd_city_governance_public/历史数据治理_主题发现结果.csv`
- `outputs/gd_city_governance_public/增量数据归档_分类与风险结果.csv`
- `outputs/gd_city_governance_public/复核资源优化_候选队列.csv`
- `outputs/gd_city_governance_public/复核资源优化_场景汇总.csv`
- `outputs/gd_city_governance_public/模型诊断_主题质量.csv`
- `outputs/gd_city_governance_public/城市治理数据归档与复核优化_演示结果.xlsx`
- `outputs/gd_city_governance_public/dashboard.html`

## 上传分类平台与接口

通过浏览器上传未分类材料，系统自动抽取文本、识别发文部门、预测归档主题、判断是否需要人工复核，
并生成分类 ZIP。单服务部署：前端由后端统一托管，浏览器访问 `http://127.0.0.1:8000` 即可，完成
“登录 → 上传未分类文件 → 查看部门和分类结果 → 人工修正 → 下载 ZIP → 任务历史复核”。

前端结果表支持直接修正“识别部门”和“分类名称”。点击“保存修正并重打包”后，后端会生成新的 ZIP；
如存在实际修正，ZIP 会额外包含 `人工修正记录.xlsx`，并将修正结果追加沉淀为标注样本。

**只按格式整理（不走分类）**：如果只想把一批混杂文件按 PPT / Word / Excel / PDF / 图片分文件夹
打包，工作台的「仅按格式整理并下载」直接产出 ZIP，不跑 OCR、不跑分类模型；任务历史里每行也有
「按格式打包」。这条链路与分类链路**刻意分开**：文件格式是确定性事实（扩展名 + magic bytes +
容器内部结构），交给概率模型只会引入本来不存在的误差。因此它能接收解析链路暂不支持的
`.ppt/.pptx/.doc/.md/.gif`，而分类链路的扩展名白名单保持原样——能「整理」不等于能「识别」，
避免读不出内容的文件被静默判成「其他/综合材料」。

ZIP 内是按 `01_Word 文档` / `02_PPT 演示` / `03_Excel 表格` / `04_PDF 文件` / `05_图片` /
`06_文本文件` / `99_其他格式` 分组的目录，另附 `整理清单.csv`（UTF-8 BOM，Excel 直接打开不乱码），
逐文件记录归入文件夹、文件头真实类型、判定依据与包内路径；扩展名与内容冲突时按内容归档并在
备注里说明。历史任务的原始文件若已被清理策略删除，自动改用 `classified_files/` 下的归档副本，
并在包内 `整理说明.txt` 交代来源。源文件只允许来自上传目录，越界路径会跳过并记入清单。

主要接口（除 `/api/health` 与登录外均需携带登录令牌）：

- `GET /api/health`：服务状态、软件名称与版本、模型后端、分词方式。
- `POST /api/auth/login`、`GET /api/auth/me`：登录（账号名或注册手机号均可）与当前用户（含「是否必须改密」）。
- `POST /api/auth/change-password`：修改自己的密码，旧令牌立即失效。首次登录的强制改密
  不校验旧密码（豁免由服务端 `must_change_password` 判定，不接受前端传参）；已改过密的账号
  仍必须带原密码。
- `POST /api/auth/register`、`GET /api/auth/register-status?phone=`：提交注册申请、凭手机号匿名查询审批进度（含初始密码）。
- `GET /api/admin/registrations`、`POST /api/admin/registrations/{id}/approve|reject|phone`：注册审批（仅管理员）。
- `GET/POST/DELETE /api/users`、`PUT /api/users/{username}/status`：用户管理、启用/停用（仅管理员；停用优先于删除，保留审计关联）。
- `GET /api/admin/auth-events`：登录与账号事件审计（仅管理员，可按账号/事件过滤；记录只增不改，删号后仍保留）。
- `GET /api/model/summary`：主题列表、分类号、模型诊断指标（前端「模型说明」页展示）。
- `GET /api/departments/rules`、`GET /api/categories`：部门规则摘要与标准分类。
- `POST /api/classify` / `POST /api/export` / `POST /api/classify-and-export`：分类、直接导出、分类并登记任务。
- `POST /api/check-completeness`：审批要件完整性检查。
- `POST /api/jobs/{job_id}/corrections`：保存人工修正并重新生成修正后的 ZIP。
- `GET /api/jobs`、`GET /api/jobs/{job_id}`、`GET /api/jobs/stats`：任务历史、明细与复核统计（业务人员只统计本人上传的批次，管理员/复核员为全库）。
- `POST /api/jobs/{job_id}/review`：批量流转复核状态（复核员/管理员）。
- `GET /api/review-schedule`：复核优先级队列与 S1/S2/S3 资源场景。
- `GET /api/download/{job_id}`：下载分类任务 ZIP（按部门/类别归档）。
- `POST /api/package-by-format`：上传即按文件格式分目录打包 ZIP，不跑分类，支持 `.ppt/.pptx/.doc/.md/.gif`。
- `GET /api/jobs/{job_id}/package-by-format`：历史任务按格式重新打包，原件缺失时自动用归档副本。
- `GET /api/tasks/{task_id}/page-image/{index}`：解析页面图或图片原图（鉴权，供复核预览与证据回跳）。
- `GET /api/assistant/status`：本地模型（对话/向量）与向量缓存状态。
- `POST /api/assistant/summary|fields|missing`：结构化摘要 / 关键字段问答 / 审批要件缺项解释。
- `POST /api/assistant/search`：跨材料关键词检索（分词 AND）。
- `POST /api/assistant/semantic-search`：语义 + 关键词混合检索（向量模型不可用时自动退化）。
- `POST /api/assistant/ask`：自然语言问答，返回答案 + `filename/block_id/bbox` 引用；
  `stream=true` 时以 SSE 流式返回；请求可带 `history`（最近 6 轮）启用多轮追问。
- `GET /api/assistant/history`：问答审计（普通用户仅本人，管理员/复核员可看全部）。
- `GET /api/agent/status`、`POST /api/agent/ask`：Agent 状态与多步工具问答。
- `GET /api/label-review/stats|items|export`：标签复核进度/队列/导出金标准（仅管理员、复核员）。
- `POST /api/label-review/decision`：确认原标 / 改类 / 跳过；`POST /api/label-review/batch` 批量（最多 50 条）；
  `DELETE /api/label-review/decision/{sample_id}` 撤销。

分类结果新增字段：

- `ocr_confidence`、`layout_type`、`page_count`、`has_table`、`has_stamp`
- `extracted_amount`、`extracted_date`、`evidence_text`、`hit_keywords`
- `risk_score`、`risk_level`、`risk_factors`、`action_suggestion`

## 多人在线部署（团队版）

默认一键启动（`bash start.sh`）是**单机单进程**形态（进程内队列 / SQLite / 本地目录）。
面向「没有 GPU、几百人同时在线、公网访问」的部署，仓库提供了一套完整多实例方案，不改变本地体验：

- **Nginx 反代 + 多实例 + 限流**：`api-1` / `api-2` 两个 API 实例接入 Nginx（`least_conn`、keepalive、
  单实例故障自动切换、按 IP 限流 30r/s、SSE 不缓冲）；应用层限流改用 **Redis 有序集合 + Lua**
  按「账号 + 端点」分桶，多实例共享计数（Redis 不可用时短熔断降级到进程内限流）。
- **外置队列 Redis/RQ + 多 worker**：`CITY_TASK_QUEUE=rq` 时提交写库后投递到 Redis 队列（RQ），
  独立 `server.rq_worker` 进程多并发消费；保留幂等键、原子认领、失败重试（RQ Retry）、
  租约回收、每用户并发/每日配额与全局排队深度，队列不可用返回 503 不假装成功。
- **PostgreSQL + 连接池**：设置 `CITY_DATABASE_URL=postgresql://...` 即切换到 psycopg3 + ConnectionPool；
  业务 SQL 保持 SQLite 写法，适配层自动翻译占位符/冲突语句/DDL；未配置时仍用 SQLite 单机运行。
- **对象存储（S3 兼容）**：设置 `CITY_S3_ENDPOINT` 后，上传原件、页面图、导出 ZIP 全部镜像到对象存储（compose 用 SeaweedFS S3 网关）；
  API/worker 实例只挂独立本地缓存卷，缺失文件按 key 从对象存储拉回；未配置时为本地路径模式。
- **独立推理服务**：无 GPU 时生成走云端 OpenAI 兼容 API（DashScope / DeepSeek，重试 + 退避），
  向量化走 compose 内 Ollama（`bge-m3`，`OLLAMA_NUM_PARALLEL=4`）；有 GPU 时可用
  `--profile gpu` 起 vLLM 独立推理服务（连续批处理，`CITY_LLM_PROVIDER=vllm`）；
  进程内用 `CITY_LLM_MAX_CONCURRENCY` / `CITY_EMBED_MAX_CONCURRENCY` 信号量限制并发。
- **容器化**：`Dockerfile` + `docker-compose.yml`（postgres / redis / s3 / ollama / api-1 / api-2 /
  worker-1 / worker-2 / nginx，可选 inference），环境变量模板见 `.env.example`。
- **真实 OCR 并发实测**（Docker Desktop 10 vCPU，`scripts/benchmark_ocr_e2e.py`：8 用户 × 2 轮 × 3 并发 = 48 个真实 OCR 任务）：
  48/48 成功、全部 `attempts=1`；提交 p95 409 ms；端到端 p50 26 s / p95 50 s；持续吞吐 ≈ 0.50 任务/s
  （CPU 推理瓶颈，队列层非瓶颈）；并发压测还暴露并修复了 RQ worker `fork` 继承 PG 连接池导致的偶发协议错误。

快速开始：

```bash
cp .env.example .env    # 填 CITY_LLM_PROVIDER / CITY_LLM_API_KEY，改掉数据库/S3/手机号密钥
docker compose up -d --build
docker compose exec ollama ollama pull bge-m3
```

架构、环境变量、请求路径、测试与未验证边界（含「公网只用脱敏样例，真实材料走内网私有化部署」）见
[`docs/多人在线部署.md`](docs/多人在线部署.md)。

## 数据来源

当前内置**匿名样本数据集**（`data/gd_demo_public/`），用于演示与回归测试——
这些数据已脱敏，不含真实单位与个人信息。

接入真实业务数据只需改 `configs/gd_city_governance_demo.json` 中的输入源：

- `history_sources`：历史文件、历史表格或历史文件夹，用于主题发现和主题画像。
- `incremental_sources`：新流入文件、表格或文件夹，用于自动归档和复核建议。
- `resource_rules_path`：人工工时、复核能力上限等约束表，可为空。

当前默认 `model_backend=auto`：有 scikit-learn 时使用增强后端，没有时自动回退到轻量 TF-IDF 和 KMeans，
便于在受限环境运行。

## 后续完善计划

1. 真实业务数据接入：先跑通匿名数据集，再逐步接入真实材料验证各环节效果。
2. 模型继续增强：在有算力和网络条件时接入文本 embedding 或大模型向量，并与 sklearn 后端对比。
3. 应用验证：补充准确率、召回率、人工节省时间等实际指标。

内部开发文档（agent.md / todo.md / 视觉升级路线）与构建脚本未随公开版发布。
扫描/OCR、表格结构、视觉复核、导出和 AI 助手（本地 LLM + 混合检索）均已落地，
功能边界与未验证项以公开文档 `docs/评测协议.md`、`docs/简历素材.md` 为准。

部署与运维见 `docs/安装部署说明.md`，许可边界见 `docs/依赖与许可.md`。
[`docs/安装部署说明.md`](docs/安装部署说明.md)，依赖/模型/数据的许可情况见
[`docs/依赖与许可.md`](docs/依赖与许可.md)。

对外展示（简历、答辩、演示）用 [`docs/展示单页.md`](docs/展示单页.md)：一页讲清解决谁的什么问题、
架构、带 n 与边界的指标表、五分钟演示脚本和失败复盘；内部导出脚本（未随公开版发布）可导出
`docs/展示单页.html`（自包含，浏览器直接打印为 A4）。演示用脱敏数据在 `data/gd_demo_public/`
（300 条金标准），对外指标一律引用 `docs/评测协议.md`，不用公开子集重算；早期跨协议口径下
更高的那组数字已作废，公开材料不复述。最精简的三条见 [`docs/简历素材.md`](docs/简历素材.md)。
