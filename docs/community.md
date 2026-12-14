# 参与开发与路线图

[English](#english) · [贡献规范](../CONTRIBUTING.md) · [插件指南](plugin-development.md) · [贡献者](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)

先查看 [good first issue](https://github.com/SUSTechWLA/edge-agent-ros/issues?q=is%3Aopen+label%3A%22good+first+issue%22)。没有合适的条目时，可用「首次贡献」模板从下表选一项。先搜索重复任务，在 Issue 留言认领，写明范围和验收办法。

| 建议顺序 | 可认领任务 | 验收方式 |
| --- | --- | --- |
| 1 入门 | 给插件指南补充英文最小示例 | 新开发者能运行示例并看到预期回执 |
| 2 测试 | 为一个只读插件补充依赖缺失示例 | 记录拒绝原因，验证无关工具仍能调用 |
| 3 插件 | 新增只读仿真观测插件 | 给出输入、输出、来源和卸载后行为，附隔离测试 |

这些是建议方向，尚未排期。欢迎提交小范围修复和可复现的失败案例。请区分仿真和实机证据，移除密钥及私有数据。

## English

1. Search [open issues](https://github.com/SUSTechWLA/edge-agent-ros/issues) and comment before starting. Starter ideas include translating one plugin example, testing a missing dependency or adding a read-only simulation observer.
2. Fork main and make a short-lived branch. For behavior changes, define acceptance criteria in [a specification](specs/TEMPLATE.md) before coding. Use the [plugin guide](plugin-development.md) and keep one observable change per PR.
3. Run the relevant consumer tests and git diff --check. On Windows use PowerShell 7 and scripts/project-python.ps1 for Python commands. Include reproduction steps, expected and actual results, limitations and rollback. Label simulation evidence clearly.
4. Open a pull request against main. Preserve attribution and confirm permission to contribute under the [applicable license](licensing.md#english). Never attach credentials or private field data.
