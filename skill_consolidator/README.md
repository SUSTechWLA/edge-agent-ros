# `skill_consolidator`（SDD-100 离线轨迹固化与阶段微基准插件）

本目录是面向 `SDD-100` 的独立 0-Tool 离线/仿真旁路提供者：

- **职责**：消费经 `W(k)` 见证成功（`status == "SUCCEEDED"` 且 `witness_verified == true`）的第 3 层多步 LLM 执行轨迹，挖掘高频工具组合并参数化剥离硬编码站点实体字面量，合成 `schema_version: 2` 的 `staged_workflow` 声明式技能候选；通过**阶段级微基准 + 防退化双门禁**（总成功率不降、**零单类退化**、LLM 成本严格下降、第 0/1 层安全不可变）验收后，凭人工/策略 `approval_digest` 原子发布至 `plugins/skills/` 并支持一键回滚。
- **边界**：纯 Python 标准库 + `edge_contracts/skill_workflow.py` 单向依赖；公开 **0 个 Tool**，不持有物理运动权，不直接修改 `edge_core` / `edge_gateway` / `SafetyShieldCpp` 或任何在线账本。

## 从轨迹到批准

1. `extract_recurring_patterns` 至少需要两条成功轨迹。每条都有可追溯的 `task_id` 或 `trace_id`、正整数 `llm_calls` 和 2 至 32 个步骤。每步显式声明 `tool` 和 `effect`。同一任务或同一轨迹的重复投递只计一次。任一步畸形即排除整条轨迹。见证标志由可信归档提供，插件无法只靠 ID 证明物理试验相互独立。
2. `evaluate_consolidation_gate` 要求基线和候选有完全相同的非空分类，整体和各类通过率均不下降，平均 LLM 调用严格减少。可读旧汇总报告。提供分项计数时会核对数量，基线含逐例结果时还必须配对场景 ID 和分类。微基准场景使用非空字符串 `id`。上下文压缩只作辅助指标。
3. `publish_approved_skill` 复核清单内容、评测回执和批准摘要。调用方负责取得可信评测回执与独立批准，摘要匹配不能证明批准人身份。发布只更换清单文件，不授权机器人执行或自动建立线上路由。

## 撤回一次发布

离线单写者使用同一组 `target_dir` 和 `backup_dir` 调用 `rollback_published_skill(skill_id, ...)`。未指定备份目录时使用目标目录下的 `.rollback/`。保留最近一次变更的清单备份和 `*.skill.rollback.json` 记录。相同摘要重发不会覆盖撤回点。只有记录明确表明技能为新增且当前身份仍匹配时才可移除。升级回退还必须核对旧清单的技能 ID 和摘要。

各文件独立原子替换，不支持多写者并发与跨文件事务。缺失记录、旧格式备份或中断导致记录与当前清单不一致时，保留当前清单并由操作者核对可靠快照。

**复测**　[SDD-100](../docs/specs/SDD-100-staged-skill-consolidation-and-site-overlays.md) · [常规流程](../tests/test_sdd100_skill_consolidation.py) · [异常输入与回退](../tests/test_sdd100_publication.py)

```powershell
./scripts/project-python.ps1 -B -m unittest tests.test_sdd100_skill_consolidation tests.test_sdd100_publication -v
```
