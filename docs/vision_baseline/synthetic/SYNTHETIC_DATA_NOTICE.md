# 合成测试样本说明

本目录中的 PNG/PDF 由仓库脚本 `scripts/generate_synthetic_gov_docs.py` 生成。内容为虚构机构、项目、日期、金额和表格，不代表任何真实行政机关或个人；质量变化由程序化旋转、调暗和轻度模糊模拟。

这些文件只用于端到端开发冒烟测试。它们没有经过独立人工真值核验，不构成 OCR/版面模型基准集，不用于训练模型，不应用于对外性能宣传。公开托管或再分发前，应检查生成字体和仓库政策。

重建：

```bash
.venv/bin/python scripts/generate_synthetic_gov_docs.py --count 4
```
