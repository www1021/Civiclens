# 公开版截图

这里只放**用脱敏数据重新生成**的截图，与内部截图目录 `outputs/screenshots/` 区分开。

| 文件 | 来源 | 说明 |
| --- | --- | --- |
| `01-public-dashboard.png` | `outputs/gd_city_governance_public/dashboard.html` | 公开演示数据跑主流程后生成的 dashboard，全页截图 |

重新生成：

```bash
.venv/bin/python -m city_data_governance.pipeline --config configs/gd_city_governance_public.json
.venv/bin/python scripts/build_public_demo.py          # 先有脱敏数据
```

然后用浏览器打开 `outputs/gd_city_governance_public/dashboard.html` 截图。

内部界面截图（`outputs/screenshots/`）含真实机关名与内部任务历史，**不进入公开版**。
