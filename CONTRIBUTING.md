# 贡献指南

欢迎通过 Issue 和 Pull Request 参与 DXA 的改进。

## 贡献流程

1. 通过 Issue 说明问题或讨论拟增加的功能。
2. Fork 本仓库并创建独立分支（无需申请仓库写入权限）。
3. 完成修改及必要测试；提交前可在本地运行 `python -m pytest tests -q`。
4. 提交 Pull Request，说明修改内容、影响范围和测试结果。
5. 自动测试（pytest）必须通过；`main` 分支受保护，所有改动只能经 Pull Request 合并。
6. 经项目维护者审核后合并。

## 分支保护与自动测试

- `main` 为主分支，禁止直接推送、强制推送和删除。
- 合并请求必须通过 `pytest` 检查（GitHub Actions 自动运行），且分支需与最新 `main` 保持同步。
- 普通贡献者无需仓库写入权限：Fork → 修改 → Pull Request 即可参与。

## 贡献许可

提交 Pull Request 即表示：

1. 你有权提交相关代码、文档或其他内容；
2. 你同意所提交内容按照本仓库 LICENSE 中的 PolyForm Noncommercial License 1.0.0 提供；
3. 提交内容不包含密码、密钥、个人数据或无权再授权的材料。
