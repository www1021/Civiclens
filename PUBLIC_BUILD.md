# 公开版构建说明

- 构建时间：2026-12-15T16:24:55+00:00
- 来源：内部仓库脱敏重建，独立 git 历史（单一提交），不含受限路径。
- 演示数据：`data/gd_demo_public/`（脱敏子集，非评测集）。
- 测试：`python -m unittest discover -s tests -p "test_*.py"`，核心测试用脱敏数据可跑绿；依赖 XFUND / YOLO / 内部金标准的评测测试未随公开版发布，口径见 `docs/评测协议.md`。
- 审计结论：`scripts/audit_public_release.py` 为 PASS（BLOCK=0，地名/机关名/公司名均未检出）。`tests/test_accounts.py` 里 4 个合成手机号按精确值白名单豁免（非真实个人信息）；审计中的人名告警均为「项目名」等停用词误报。
- 使用限制见 `LICENSE`，第三方许可边界见 `docs/依赖与许可.md`。
- 构建与审计脚本含内部路径规则，不随公开版发布。
