# 公开版界面截图

这里只放用**公开脱敏演示数据 + 仓库自带合成表单**从运行中的应用真实抓取的界面截图，与内部截图区分开。
全部 6 张宽 1600px、JPEG q90，由 `scripts/capture_public_preview.py` 生成。

| 文件 | 页面 | 截图内容与数据来源 |
| --- | --- | --- |
| `01-login.jpg` | 登录页 | 未登录状态的门面页（无预填账号） |
| `02-workbench.jpg` | 上传分类工作台 | 从 `data/gd_demo_public/` 取 12 行生成 `public_demo_materials.csv`，真实调用分类接口后的结果 |
| `03-label-review.jpg` | 标签复核 | 默认读取 `data/gd_demo_public/` 的 134 条匿名候选样本，展示两条完整复核卡 |
| `04-assistant.jpg` | AI 助手 | 用仓库自带合成测试表单 `docs/vision_baseline/synthetic/synthetic_gov_form_001.png` 做 OCR 解析后，提问「申请金额是多少？」得到带原文引用的结构化回答 |
| `05-model.jpg` | 模型说明 | 公开演示配置下的分类后端、主题判定词与部门规则 |
| `06-schedule.jpg` | 复核调度 | 临时环境 S1/S2/S3 工时约束与复核优先级队列 |

## 重新生成

先启动应用（见 `docs/安装部署说明.md`，默认 `http://127.0.0.1:8000`），再运行：

```bash
.venv/bin/python scripts/capture_public_preview.py --base-url http://127.0.0.1:8000
```

- 截图要求 1440 宽视口、2x 采样后缩到 1600px，写入 `outputs/screenshots_public/`。
- 默认使用演示账号；可用 `--username` / `--password` 或环境变量 `CITY_DEMO_USER` / `CITY_DEMO_PASSWORD` 覆盖。
- `04-assistant.jpg` 需要主环境 OCR 可用；OCR 不可用时脚本会给出警告，并退回助手问候页截图。
- 脚本会在运行中的实例里新建临时解析/分类任务与素材；如需完全干净的库，请使用隔离的数据目录。
- 截图中出现的日期、任务编号与统计均为本次临时环境产生；不含真实机关名、真实材料原文与内部任务历史。

内部界面截图（`outputs/screenshots/`）含真实机关名与内部任务历史，**未随公开版发布**。
