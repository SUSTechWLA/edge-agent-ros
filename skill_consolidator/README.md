# `skill_consolidator`（SDD-100 离线轨迹固化与阶段微基准插件）

本目录是面向 `SDD-100` 的独立 0-Tool 离线/仿真旁路提供者：

- **职责**：消费经 `W(k)` 见证成功（`status == "SUCCEEDED"` 且 `witness_verified == true`）的第 3 层多步 LLM 执行轨迹，挖掘高频工具组合并参数化剥离硬编码站点实体字面量，合成 `schema_version: 2` 的 `staged_workflow` 声明式技能候选；通过**阶段级微基准 + 防退化双门禁**（总成功率不降、**零单类退化**、LLM 成本严格下降、第 0/1 层安全不可变）验收后，凭人工/策略 `approval_digest` 原子发布至 `plugins/skills/` 并支持一键回滚。
- **边界**：纯 Python 标准库 + `edge_contracts/skill_workflow.py` 单向依赖；公开 **0 个 Tool**，不持有物理运动权，不直接修改 `edge_core` / `edge_gateway` / `SafetyShieldCpp` 或任何在线账本。
- **验证入口**：`python -m unittest tests.test_sdd100_skill_consolidation -v` 与 [SDD-100](../docs/specs/SDD-100-staged-skill-consolidation-and-site-overlays.md)。
