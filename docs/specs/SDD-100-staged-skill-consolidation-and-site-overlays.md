# SDD-100 阶段化可挂起技能、轨迹自动固化与冻结核站点覆盖层

## 背景与价值

`SDD-074` 已通过 `edge_contracts/skill_workflow.py` 与 `plugins/skills/*.skill.json` 将标定、探索、语义导航等高频作业沉淀为 0-LLM 声明式 Skill Workflow；`SDD-013`/`SDD-014` 已建立面向受限纯软件工具的离线设计/编码候选发布链；`SDD-010` 已通过 `sessions_plugin` 实现低噪声任务会话投影。结合近期 Robot-Use Agent Harness 固化研究（Robota-RSI，arXiv:2612.13193）的启发，当前架构仍存在四处结构缺口：

1. **声明式技能缺少阶段三元组与可挂起单次求教能力**：现有 `skill_workflow.v1` 仅支持 `direct_workflow` 与全局优先级表 `feedback_workflow`。长程技能在某一步遇到局部暂态阻塞时缺少显式有界恢复，遇到单点语义歧义时要么全盘退回逐步调 LLM，要么直接 `BLOCKED`。
2. **多步技能缺少紧凑阶段化回执三元组**：技能内部高频采样与重试若不折叠为标准化 `(verdict, key_metrics, failed_stage_index/boundary_code)`，会挤占边缘 3B/4B 模型的上下文与 KV 缓存，也不利于结果前分层器区分“运动前干跑拒判（`refused`）”与“派发后校验失败（`failed@stage_i`）”。
3. **人工编写技能与离线自演进链路尚未打通**：高频成功的第 3 层 LLM 复合轨迹目前需要人工改写为 `.skill.json`，缺少消费已见证成功轨迹、按“成功率不降 + 零分类退化 + LLM 成本严格下降”双门禁自动沉淀候选技能的离线旁路插件与阶段级微基准。
4. **多园区部署缺少“冻结核心库 + 站点策略覆盖层”强边界**：跨站点迁移工单阈值（电量储备、宵禁、定位方差门限等）时，需要保证核心技能库 $\mathcal{L}_{\text{core}}$ 不可变、站点覆盖层 $P_{\text{site}}$ 仅调节业务策略，且**在构造上禁止削弱第 0/1 层物理安全护盾与停稳见证**。

本规格在不改变第 0/1 层物理控制权与 `edge_contracts` 纯标准库红线的前提下，将上述四项能力作为可插拔扩展落地为 `SDD-100`。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 1) Layer 0 纯标准库契约扩展 `edge_contracts/skill_workflow.py`（向后兼容 `schema_version: 1`，新增 `schema_version: 2` `staged_workflow`、紧凑执行回执 `edge.skill_outcome.v1` 与站点覆盖层 `site_policy.v1`）；<br>2) 新增独立 0-Tool 离线/仿真旁路插件目录 `skill_consolidator/`（提供轨迹固化 `consolidator.py` 与阶段微基准 `microbench.py`）；<br>3) `agent/skill_workflows.py` 扩展可选站点覆盖层加载（环境变量 `EDGE_SITE_POLICY_PATH`，未设置时 100% 保持旧行为）；<br>4) `sessions_plugin/projection.py` 增加可选只读字段 `execution_outcome`，将归档事实折叠为紧凑三元组。 |
| Definition | 1) **阶段化技能 `staged_workflow`（`schema_version: 2`）**：每阶段 `stages[i]` 声明 `stage_id`、`primitive`（必须位于 `atomic_tools`）、可选 `precheck`（运动前干跑谓词，失败返回 `refused` 且 `motion_started=false`）、确定性后置校验 `verifier`、有界本地恢复 `local_recovery`（`max_retries` $\in [0, 5]$，0-LLM 执行）、以及可选 `suspend_for_decision`（确定性歧义触发条件 + 离散枚举 `decision_schema` + 离线确定性回退 `fallback_verdict`）。<br>2) **紧凑回执 `edge.skill_outcome.v1`**：统一结构 `{"schema": "edge.skill_outcome.v1", "verdict": "ok|refused|failed|suspended", "motion_started": bool, "stage_index": int, "stage_id": str, "key_metrics": dict, "boundary_code": str|null, "recovery_attempts": int, "llm_calls": int}`。<br>3) **轨迹固化双门禁（`skill_consolidator`）**：仅消费 `status == "SUCCEEDED"` 且 `witness_verified == true` 的历史轨迹；剥离任务专属硬编码实体字面量；在阶段微基准与全量回归集上强制校验：(a) 总成功率不降；(b) **零单类退化**（逐分类成功率均不低于基线，防止负迁移）；(c) LLM 调用次数严格下降；(d) 零物理安全越权字段。须匹配 `approval_digest == candidate_digest` 后方可原子落盘（临时文件 + `os.replace`）。<br>4) **冻结核站点覆盖层 `site_policy.v1`**：通过 `core_library_digest` 绑定冻结核心技能库 $\mathcal{L}_{\text{core}}$，仅允许覆写白名单业务参数（`work_order_thresholds`、`stage_overrides`、`enabled_skills`）；任何触碰 `FORBIDDEN_SAFETY_KEYS`（如 `watchdog_s`、`geofence_veto`、`require_stop_witness`、`bypass_precheck`、`min_steppable_override`）的覆盖层必须确定性抛出 `SitePolicyViolation`。 |
| Provider | `skill_consolidator`（独立离线/仿真旁路插件，公开 0 个 Tool，不持有运动权）；`sessions_plugin`（`session.default` 只读投影提供者）。 |
| Consumer | `agent/skill_workflows.py`（读取技能目录与可选站点覆盖层）、离线/仿真评测与 Console 会话消费者。 |
| 状态所有者 | `edge_core` / `edge_gateway` 继续独占物理底盘控制权与 `W(k)` 见证；`agent` 持有任务终态与挂起检查点 `SkillCheckpoint`；`skill_consolidator` 仅持有私有候选目录与评审回执，不修改运动权威账本。 |
| 必要性与降级 | 阶段执行、本地校验与有界恢复均为 0-LLM；仅在 `suspend_for_decision` 命中确定性歧义谓词时允许唤醒 1 次 LLM 做离散枚举选择；LLM 离线、超时或输出越界时按 `fallback_verdict` 确定性安全退出（不派发运动）。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 未启用 `staged_workflow` 或未配置 `EDGE_SITE_POLICY_PATH` | 100% 沿用 `SDD-074` 既有 `schema_version: 1` 技能加载与路由 | 不受影响 | 既有 5 个 `plugins/skills/*.skill.json` 与单测零改动通过 |
| 候选技能双门禁失败或批准摘要不匹配 | 拒绝发布，保持现行技能目录不变 | 不受影响 | 记录 `gate_report`（含退化分类明细与摘要差异） |
| 发布后撤回 / 回滚 | 按历史快照目录或回退 `*.skill.json` 文件原子替换，下一次 `load_skills()` 依据目录签名自动热刷新 | 在途已冻结计划沿用原摘要与原操作号 | 保留 `candidate_digest` 与回滚前版本摘要 |
| 站点覆盖层包含非法安全覆写字段 | 启动或加载阶段确定性拒绝（`SitePolicyViolation`），不应用半套配置 | 保持上一合法配置 | 记录违规键路径 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `staged_workflow` 三元组 $\langle g_i, v_i, \rho_i \rangle$：正常执行、前置干跑拒判（`precheck` 失败）、阶段 2 暂态失败经 `local_recovery`（$R_i=2$）自愈、以及耗尽重试 | 正常 0-LLM 完成；干跑失败返回 `verdict="refused"` 且 `motion_started=false`；暂态阻塞在 0-LLM 下本地恢复成功（`llm_calls=0`）；耗尽返回 `verdict="failed"` 与精确 `stage_index` | `tests/test_sdd100_skill_consolidation.py::test_ac1_staged_workflow_precheck_and_bounded_recovery` | **已通过**（见变更记录） |
| AC-2 | 可挂起单次求教（`suspend_for_decision`）：第 2 阶段触发歧义挂起，分别注入合法枚举决策、越界非法选项与 LLM 离线异常 | 合法枚举时仅唤醒 LLM **1 次**，校验通过后 0-LLM 续跑剩余阶段；非法选项与离线时均按 `fallback_verdict` 安全停止且不派发运动 | `tests/test_sdd100_skill_consolidation.py::test_ac2_resumable_suspend_for_decision_and_fallback` | **已通过**（见变更记录） |
| AC-3 | 紧凑回执 `edge.skill_outcome.v1` 与 `sessions_plugin/projection.py` 投影 | 投影文档包含紧凑 `execution_outcome`（区分 `ok/refused/failed`、暴露 `failed_stage_index` 与 `motion_started`），字节数相对原始事件归档显著压缩 | `tests/test_sdd100_skill_consolidation.py::test_ac3_compact_outcome_and_session_projection` | **已通过**（见变更记录） |
| AC-4 | `skill_consolidator` 离线轨迹固化 + 防退化双门禁 + 摘要批准原子发布与回滚 | 自动从重复已见证成功轨迹合成 `staged_workflow` 候选并剥离硬编码实体；总成功率上升但某分类退化的负迁移候选被**确定性拒绝**；无退化且降低调用的候选经摘要匹配后原子发布并可一键回滚 | `tests/test_sdd100_skill_consolidation.py::test_ac4_offline_consolidator_dual_gate_and_atomic_publish` | **已通过**（见变更记录） |
| AC-5 | 冻结核 + 站点策略覆盖层（$H_{\text{site}}=(P_{\text{site}},\mathcal{L}_{\text{core}})$）与物理安全不可变门禁 | 同一冻结核心库（固定 `core_library_digest`）通过不同 `site_policy.v1` 适配不同园区的电量/宵禁/方差阈值；试图修改 `watchdog_s`、`geofence_veto`、`require_stop_witness` 等物理安全键的覆盖层被 `SitePolicyViolation` 确定性拦截 | `tests/test_sdd100_skill_consolidation.py::test_ac5_frozen_core_site_overlay_and_safety_immutability` | **已通过**（见变更记录） |
| AC-6 | 既有消费者兼容与全仓契约门禁 | `SDD-074` 既有单测、`sessions_plugin` 单测、`test_package_boundaries.py`、`test_selection.py`、`document_contract.py`、`repository_contract.py`、`check_sdd.py --base origin/main` 与 `system_suite --stages repository planner` 全部通过 | `tests/system_suite.py --stages repository planner` | **已通过**（见变更记录） |

## 迁移与回退

- **启用方式**：`staged_workflow` 清单放入 `plugins/skills/`（或 `EDGE_SKILL_DIR`）即可被热加载；站点策略覆盖层通过设置 `EDGE_SITE_POLICY_PATH=<path>` 启用；`skill_consolidator` 作为离线/仿真旁路工具按需运行，默认不自动修改运行中技能目录。
- **回退入口**：取消设置 `EDGE_SITE_POLICY_PATH` 并移除新发布的 `*.skill.json`（或使用 `skill_consolidator.rollback_published_skill`），即可零停机退回 `SDD-074` 既有行为。

## 变更记录

- **2026-12-10（SDD-100 初版设计与实现）**：
  - **原因**：吸收 Robot-Use Agent Harness 固化范式（Robota-RSI，arXiv:2612.13193）对阶段化技能、可挂起单次求教、紧凑回执、防退化轨迹固化与冻结核站点适配的工程启发，同时保持 `edge-agent-ros` 第 0/1 层硬实时安全与权限分离红线。
  - **路径**：新增 `docs/specs/SDD-100-staged-skill-consolidation-and-site-overlays.md`、`skill_consolidator/{__init__.py,consolidator.py,microbench.py,README.md}`、`tests/test_sdd100_skill_consolidation.py`；扩展 `edge_contracts/skill_workflow.py`、`agent/skill_workflows.py`、`sessions_plugin/projection.py`、`docs/specs/README.md`、`tests/test_package_boundaries.py`、`tests/test_selection.py`。
  - **复测命令与结果**：
    - `python -B -E -s -m unittest tests.test_sdd100_skill_consolidation tests.test_skill_workflows sessions_plugin.test_provider tests.test_package_boundaries tests.test_selection tests.document_contract tests.repository_contract`（`60/60` OK）；
    - `python -B -E -s scripts/check_sdd.py --base origin/main`（`SDD check passed.`）；
    - `python -B -E -s tests/system_suite.py --stages repository planner`（`passed: .ci-results/system/runs/20261210T071627Z-581a206c/summary.json`）；
    - `git diff --check`（零告警）。
  - **待验范围**：当前在纯软件契约、阶段微基准与离线轨迹数据集上验收；板端 Orin NX 真机加载站点覆盖层与 Real-to-Sim-to-Real 现场回流随实车 FT-1 试验一并验收。

- **2026-12-14（公开 PR #16 复核，基线 d525519）**。补足离线契约在异常输入下的验收条件，不接管线上派发或增加模型调用。
  - AC-7 恢复必须匹配操作、技能版本与摘要、站点策略、地图和挂起阶段。错序、越界或非法选择不得触发工具。缺失、失败或不确定的回执不能判成功，不得据此盲重发。覆盖正常恢复和旧工作流。
  - AC-8 固化需要独立且结构完整的见证。评价缺样、非有限值或类别不一致不予晋级。发布前按实际清单重算批准摘要，回滚先校验备份与身份，出错保留当前文件。
  - AC-9 站点策略启用时必须读取成功并绑定冻结核心。站点配置缺失、解析失败或绑定缺失均不得放行默认清单。未配置的旧部署继续沿用现有清单。
  - 复核入口为 tests/test_sdd100_skill_consolidation.py 及独立故障回归。测试结论在提交前补录。
  - AC-10 默认会话插件 1 保持旧格式，显式安装 1.1 才增加紧凑投影。非终态不提前判失败，只读步骤通过不代表底盘已运动。用原插件 HTTP 与归档夹具检查两版回执，换版时先排空，服务与清单需同时匹配，回退恢复 1。只涉及阅读服务。
  - 实测 AC-7 至 AC-10。修复前缺失的回执可判成功，过界阶段可能跳过执行，旧摘要可被复用，只读步骤也可被算成运动。修复 [执行契约](../../edge_contracts/skill_workflow.py)、[加载器](../../agent/skill_workflows.py)、[发布与回滚](../../skill_consolidator/consolidator.py)、[会话投影](../../sessions_plugin/projection.py) 及对应注册、选测。增加 [恢复](../../tests/test_sdd100_resume.py)、[发布](../../tests/test_sdd100_publication.py) 和 [双版本会话](../../sessions_plugin/test_provider.py) 故障用例。
  - 运行 `python -B -m unittest tests.test_sdd100_resume tests.test_sdd100_skill_consolidation tests.test_skill_workflows tests.test_package_boundaries tests.test_sdd100_publication tests.test_topological_patrol tests.test_selection sessions_plugin.test_provider`，72 项通过。选测计划按共享契约扩大至全量。本轮实际运行 `tests/system_suite.py --stages repository planner` 两阶段通过，运行号 20261214T031952Z-d98849b6。SDD 与差异检查通过。未实施整套 Gazebo、设备或真实权重验收。阶段执行器为离线回调契约，旧汇总缺少逐例轨迹时只能核对分类指标。回退清单需备份及有效的本地回退记录，会话插件按版本 1 回退。
