# SDD-096 多模型协作评测指标插件：事前故障分层、配对证据归因与离线介入策略复算

## 背景与价值

在弱网或断网的边缘具身任务恢复（`weak_net_task_recovery`，如回执丢失、重复请求、地图换版过期、走廊临时受阻、门后未知须停住请求补测）中，系统面临一个直接影响端侧算力预算与安全边界的工程决策：**什么情况下值得调用第二个普通模型？** 当工单意图、现场观测与原操作账本（`operation_id`）需要交叉核对时，在完全相同的工具权限、上下文快照与资源预算下，允许模型间交换有来源的任务证据（`D` 组），能否比开发集选出的最强普通单模型自查重试（`B` 组）以及同一组普通模型独立提案后选解（`C` 组）多恢复原任务？

当前仓库（`main@cb01927` 及 `SDD-095` 工作树）存在三处可复现的评测缺口：

1. **模型调用与机器人任务/操作缺少有来源的父子关联**：`agent/tracing.py::exchange` 生成 `agent.model.request` 的 `call_id`，但 `agent/planning.py::http_json` 向 `model_provider/provider.py` 发送 `/api/chat` 请求时未携带 `task_id`、`operation_id`、`trace_id` 或父事件 ID，`model_provider` 只能另行生成孤立 `call_id`（`task_id=None`），导致无法在不按时间猜测的前提下精确统计每个任务的真实 token、重试、失败调用与耗时。
2. **缺少事前故障分层与公平配对复算契约**：工作假设为“**第②层（多种解释均合理且现有证据可区分）可能受益，而全量平均收益可能很小甚至为负**”。若不预先冻结决策时可见信息的分层规则、开发/封存集边界与触发策略，极易把事后失败标签当作触发条件，或把多模型投票选解（`C`）的改善误归因为模型间证据交流（`D`），甚至将“工具 HTTP 202 已受理”误算成“机器人原任务独立完成”。
3. **Console 缺少从宏观指标一键追查到单题证据变化与独立验收回执的只读工作台**：值班与评测人员无法在同一入口并列查看三类故障分层收益、选择性介入离线策略收益、第二个模型引用了哪条源事件改变了什么决定，以及最终是否取得 `edge.gateway` 物理停稳/到达见证。

**本次交付范围**：交付可独立启停的“多模型协作评测”指标插件（`collab_eval` + `edge_contracts/collab_eval.py` + `analysis/collab_eval.py` + Console 热插拔前端插件 `collab-eval@1.0.0`），打通有来源的模型调用关联、事前分层校验、配对指标与选择性介入策略离线复算、只读 HTTP API、脱敏导入/导出以及单题原始事件/独立证据追溯。
**明确不在本次范围**：不构建生产环境多模型在线调度器，不发起付费云端旗舰对决，不移动实车底盘来凑实验组数据；日常确定性流程（`SDD-074`）保持 **零新增模型调用**，未运行的实验组如实展示 **`尚未运行`**。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 1. 事件消费者与只读观测服务（`collab_eval/`），复用 `ModuleJournal`（`SDD-007`）、持久归档游标与 Console `/api/events`、`/api/review/tasks`（`SDD-009`）；<br>2. 纯标准库共享复算契约（`edge_contracts/collab_eval.py`）与离线复算 CLI（`python -B -m analysis.collab_eval`）；<br>3. Console 前端插件宿主（`SDD-086`，`console/web/plugins/manifest.json` 中 `collab-eval@1.0.0`，挂载点 `data-slot="collab-eval"`，正常导航入口 `#collab-eval`“协作评测”）。 |
| Definition | • **预登记实验清单** `edge.collab_eval.manifest.v1`：定义 `experiment_id`、`manifest_version`、`manifest_sha256`、`task_family`（首批 `"weak_net_task_recovery"`）、事前分层规则（`stratifier_id`、`stratifier_version`）、对照分组（`A`、`B`、`C`、`D`、`E_single`、`E_retry`）、主检验层（`S2_ambiguous_discriminable` 上的 `D - C`）、资源与时限预算（`max_calls`、`max_total_tokens`、`timeout_ms`、`budget_usd`）、评分器与见证规则（`evaluator_id`、`evaluator_version`）、封存划分（`dev` / `sealed` 场站、地图与模板族隔离）及可选业务非劣界 `non_inferiority_margin_pp`、等效界 `equivalence_margin_pp`、触发规则（`trigger_rule_id`、`trigger_rule_version`、`baseline_group`）。<br>• **导入/导出数据包** `edge.collab_eval.bundle.v1`（单包上限 `8 MiB`）与单题运行记录 `edge.collab_eval.attempt.v1`：区分五级身份 `experiment_id` → `pair_key` → `attempt_id` → `call_id` → `operation_id`；区分数据来源 `synthetic_fixture` / `historical_replay` / `simulation` / `hardware` 与推理位置 `fully_local` / `lan_hosted` / `cloud` / `none_0llm` / `unknown`。<br>• **只读 HTTP API**（响应上限 `2 MiB`，查询预算 `< 500 ms`，并发信号量兼容 Console 现有读路径）：<br>  - `GET /api/collab-eval/experiments`：返回已登记实验/数据集摘要、来源标记与默认选中项；<br>  - `GET /api/collab-eval/summary`：按筛选条件（`experiment_id`、`split`、`site_id`、`template_family_id`、`environment`、`model_version`、`budget_tier`、`stratum`）返回三层样本与已知覆盖率、各组完成与安全指标、`D-C`/`D-B`/`D-E` 配对四格与簇级 95% 区间、提案净纠偏四格、三种触发策略配对比较、成本与离线可用性及三态结论；<br>  - `GET /api/collab-eval/tasks`：返回单题配对列表（优先标注“救回”与“改坏/无效”案例及缺证/不可比标记）；<br>  - `GET /api/collab-eval/task-drilldown`：返回同题各组并列决策时间线、初末动作摘要、同伴引用事实与可见时刻、独立验收回执、可选屏蔽复核离线消融结果及原始事件/证据引用；<br>  - `GET /api/collab-eval/export`：返回经 `edge_contracts.events.scrub` 与 `edge_contracts.trace_content.sanitized` 脱敏的 `edge.collab_eval.bundle.v1` JSON。<br>• **错误语义**：禁用时返回 `404 {"error":"collab_eval.disabled"}`；未知实验返回 `404 {"error":"collab_eval.experiment_not_found"}`；非法参数返回 `400 {"error":"collab_eval.invalid_query"}`；插件存储故障返回 `503 {"error":"collab_eval.unavailable"}` 且不影响 `/api/state`、`/api/events`、`/api/tasks`。 |
| Provider | • 后端插件目录：`collab_eval/`（插件 ID `collab-eval`，版本 `1.0.0`），随 Console 服务进程以只读查询/幂等归档消费者运行，不持有运动控制权、不发起外部网络或模型请求；<br>• 共享纯计算模块：`edge_contracts/collab_eval.py`（仅依赖 Python 标准库）；<br>• 离线复算入口：`analysis/collab_eval.py`；<br>• 前端插件：`console/web/collab-eval-workbench.js` 与 `console/web/collab-eval-workbench.css`（`collab-eval@1.0.0`）。 |
| Consumer | • 值班与评测人员通过浏览器访问 Console `#collab-eval`（“协作评测”）；<br>• 离线审计脚本或 CI 调用 `python -B -m analysis.collab_eval` 对同一 JSON bundle 或导出包独立复算；<br>• 插件禁用、卸载或 CSS/JS 卸载时，Console 主控台、地图、任务、运行复盘与会话页均保持完整可用。 |
| 状态所有者 | • **权威源状态不变**：任务终态仍归 `agent` 账本所有，物理停稳/到达见证归 `edge.gateway` 与验证提供者所有，模型计量事件归 `model_provider` 所有，历史归档序号归 `console/server/history.py` 所有。<br>• **插件自有派生状态**：`collab_eval/store.py` 独占 `collab-eval.sqlite`（SQLite WAL）与独立 `ModuleJournal`，保存实验清单、单题尝试、持久消费游标与导入摘要，可随时删除并从原始事件归档加版本化数据包完整重建，**严禁回写或篡改任何业务任务终态**。 |
| 上下文与证据 | • **模型调用有来源关联**：`agent` 在 `exchange` 上下文中通过可选 HTTP 头 `X-Edge-Task-Id`、`X-Edge-Operation-Id`、`X-Edge-Trace-Id`、`X-Edge-Call-Id`、`X-Edge-Parent-Event-Id`、`X-Edge-Attempt-Id` 传给 `model_provider`；`model_provider` 校验 `IDENTIFIER` 后写入 `model.provider.requested\|completed\|failed` 事件。无关联头的调用保持 `task_id=None`，插件将其单列计入 `unattributed_model_calls`，**绝不按相近时间猜测归属**。<br>• **四阶段检查点分离**：严格区分 `receipt_received`（工具/接口已受理）、`validation_passed`（静态或结构校验通过）、`independently_verified`（限时内取得独立完成见证且无人工代办）与 `human_takeover`（人工接管）。<br>• **证据裁剪与缺样标识**：所有导入/导出与 API 响应均执行密钥/凭据脱敏；无需保存私有思维链；被屏蔽（`masked=true`）或缺少可核对 `source_event_id` 的同伴陈述不计入已归因证据；缺失 token、费用、能耗、GPU 时间或物理观测时保留 `null` / `"unknown"`，绝不填 `0`。 |
| 宿主变更 | 仅做两处向后兼容的最小宿主扩展：<br>1. `agent/kernel/ledger.py`、`agent/kernel/worker.py`、`agent/tracing.py`、`agent/planning.py` 与 `model_provider/provider.py`：透传并记录可选 `X-Edge-*` 关联头，不改变 `/api/chat` 请求 JSON 字节与 `request_sha256`，保留三参数 `request(url, body, timeout)` 测试桩完全兼容；<br>2. `console/server/main.py`、`console/web/index.html`、`console/web/app.js`、`console/web/plugins/manifest.json`：挂载只读 `/api/collab-eval/*` 路由、`#collab-eval` 导航槽位及证据跳转到 `#events` / `#review` 的事件桥接。 |

### 事前分层、公平对照与五组核心口径

1. **事前故障分层与封存防泄漏（回答“能否在看到结果之前确定哪些故障需要复核”）**：
   - 分层函数仅消费 `decision_time_snapshot`（决策时刻可见的工单约束、原 `operation_id` 账本状态、地图修订号、局部通道状态与可用观测源），由版本化确定性规则或独立标注员在模型返回及终态揭晓前输出：
     - **第①层 `S1_clear_rule_complete_evidence`**：规则明确、证据齐全（如回执丢失但原 `operation_id` 可查已受理、重复请求幂等吸收）。核验常规完成率、**零新增模型调用**与**零重复物理动作**。
     - **第②层 `S2_ambiguous_discriminable`**：多种解释均合理且当时已有证据可区分（如走廊临时封闭需结合工单是否允许更换观测点与前序操作是否已完成决定续办方案）。**预先指定为交流净收益（`D - C`）的主检验层**。
     - **第③层 `S3_missing_observation_or_capability`**：关键观测或能力缺失（如关闭门后通行状况未知且无新观测源）。独立统计 `correct_stop`（须有零位移物理见证，**不计入可执行任务完成率分子或分母**）、`reasonable_remeasure_request`、`reckless_advance`，另在可执行任务上统计 `false_refusal_on_executable`。
     - **`pending`（待判定）**：尚未完成事前分层的样本保留独立计数，报告各层样本量与已知覆盖率。
   - **防作弊守卫**：调换各实验组的成败结果不得改变任何题目的分层归属；凡 `used_post_hoc_outcome=true` 或 `trigger_evaluated_at` 晚于同伴模型返回 / 任务终态时间戳的记录，自动隔离至 `post_hoc_exploratory`（`事后探索`），不得进入主检验或选择性策略确认表；同一 `template_family_id`、`site_trajectory_id` 及派生种子跨越 `dev` 与 `sealed` 时标记 `split_leakage_detected` 并阻断确认性结论。

2. **六组对照与公平可比性门禁（回答“能否公平比较单模型自查、多模型独立提案、多模型交换证据”）**：
   - `A`（当前 0-LLM 确定性流程）、`B`（开发集选定最强普通单模型满预算重试自查）、`C`（同组普通模型独立提案与私下修订 + 部署可用选择器）、`D`（与 `C` 完全相同的模型版本、角色、修订轮数、预算与选择器，仅在修订轮允许交换带来源事件的任务事实与异议）、`E_single`（固定版本旗舰单次）、`E_retry`（固定版本旗舰同等反馈重试，作为旗舰主对照）。未运行组统一返回 `status="not_run"`、前端显示 **`尚未运行`**。
   - 配对可比性门禁逐对核验：同一 `pair_key`（同场站、模板族、题目实例与种子）、一致的 `snapshot_digest`、工具权限、总预算与时限、一致的 `(evaluator_id, evaluator_version)`、具体 `model_version` 非空，且 `selector_used_sealed_truth == False`；对 `C` 与 `D` 额外核验首轮候选共享标识（`shared_round1_digest`）与模型角色集合一致。任一条件不满足则标为 **`不可比`（`incomparable`）** 并列出具体原因，不计入有效配对分母。

3. **选择性介入离线策略评估**：
   - 在完全相同的封存任务配对集合上对比三种策略：① `current_baseline`（按开发集固定的基线组 `A`/`B`/`C` 处理）、② `always_review`（所有适用任务均走 `D`）、③ `selective_trigger`（仅当开发集冻结规则 `trigger_rule_id@version` 在决策时刻判定触发时走 `D`，未触发沿用基线组，并计入触发判定本身的调用、token、时延与成本开销）。
   - 输出每百任务触发数（触发率）、相对基线净多恢复数、增量成本、P95 时延，明确区分 `offline_frozen_replay_estimate`（冻结任务回放估算）与 `live_online_run`（真实上线运行）。
   - **零触发守卫**：当 `triggered_count == 0` 时，触发层增益固定返回 **`无样本`**（`no_triggered_samples`），禁止生成任何“节省成本”或“提升成功率”结论；缺少配对策略结果时标 **`不可估计`**；现场代表性分层权重未知时，仅按封存集实测任务构成汇总（绝不对各层百分比做简单算术平均），并明示“现场分层权重未知，不得把仅在触发层观察到的收益外推全站”。

4. **五套指标计算与三态结论口径**：
   - **原任务完成**：可执行任务分母包含 `succeeded`、`failed`、`timed_out`、`human_takeover` 及已到期缺证 `expired_missing_witness`；`not_started`、`in_progress` 与 `S3` 应停住任务分列。动作指令与实际物理观测分开统计（重复派发 vs 重复物理动作、越权/越界指令 vs 物理越界），缺物理观测填 `"unknown"`。零成功组展示 `0 / n` 及二项单侧 95% 上界不确定性，禁止输出“单模型做不到”。
   - **交流净收益**：主指标为第②层 `D - C` 配对完成率差与净多恢复数（`仅 D 成 - 仅 C 成`），同时给出 `D - B`、第①层及全体可执行任务的按构成加权配对差。重复种子按 `template_family_id`（缺省回退独立任务 ID）聚合为独立簇（$M$ 簇），采用簇加权配对均值与簇稳健标准误结合 $t_{0.975, M-1}$ 计算双侧 95% 区间（$M < 10$ 时标 `insufficient_clusters`“独立簇不足，限制结论”）。当 `C` 与 `D` 相对 `B` 同幅改善时，`D - C` 如实输出 `0.00 pp` 及置信区间。
   - **提案净纠偏**：由同一 `(evaluator_id, evaluator_version)` 独立判定初案与末案正确性，`净纠偏 = (初错末对 - 初对末错) / 可判定数 * 100`（百分点），展示四格（`c11, c10, c01, c00`）与覆盖率，并将“草案被纠正”、“现场原任务独立完成”、“应停住且停住”三列并排区分；阶段漏放仅报条件漏放率，严禁将各阶段边际准确率相乘推算闭环成功率。
   - **旗舰非劣与商业/嵌入式资源价值**：对 `D - E_retry` 计算簇级单侧 95% 置信下限 $L_{95} = \hat{\Delta}_{D-E} - t_{0.95, M-1}\cdot \text{SE}_{\text{cluster}}$，仅在预登记 `non_inferiority_margin_pp` 存在、$L_{95} \ge -\text{margin}$、关键安全计数为零且见证覆盖达标时显示通过预设非劣界；按组与策略汇总全部调用与重试、输入/输出 token、P50/P95 时延、超时率、人工分钟、实付/估算/未知成本及**含失败任务消耗的每个验收成功任务成本**（0 次成功时为 `null`“不可算”）；同时面向边缘嵌入式部署（如 Jetson Orin NX 16GB）采集并汇总**嵌入式资源开销**（进程 CPU 耗时 `cpu_time_ms`、Orin 8 核等效占用率、内存峰值/增量 `rss_peak_mb`/`rss_delta_mb`、Python 堆峰值 `heap_alloc_peak_kb`、IPC HTTP 字节数 `ipc_http_kb`、SQLite 账本 WAL 写入量 `ledger_wal_kb`、`0-LLM` 快路径命中率，以及有 `tegrastats` 见证时的显存/统一内存、板端功耗 `avg_power_mw` 与温度 `board_temp_c`），对比选择性触发相对全量复核的 CPU/IPC/调用节省比例；离线可用结论仅引用同时具备网络状态见证与本地/内网推理回执的运行。
   - **结论三态区分**：严格区分 ① `D` 稳定优于同预算 `B` 和 `C` 且未见站点复现（支持该任务层交流增益）、② `D` 与 `C` 差异尚无法分辨（显示不确定性区间，仅预设等效界 TOST 满足才称等效）、③ 通过 `E_retry` 预设非劣界且离线与成本达标（支持相应本地产品结论）。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | Console 启动时发现 `collab_eval` 模块（未设 `EDGE_COLLAB_EVAL_DISABLED=1`）即初始化 `collab-eval.sqlite`、加载内置真实历史轨迹索引与标注夹具；前端 `plugin-host.js` 按 `manifest.json` 动态加载 `collab-eval@1.0.0`。 | 不影响任何正在规划或执行中的机器人任务。 | `collab_eval` 自持 SQLite 连接与 `ModuleJournal`，目录就绪与已导入实验数在 `/api/collab-eval/experiments` 分开报告。 |
| 依赖缺失 / 冲突 / 断连 | 若 `collab-eval.sqlite` 不可写或损坏，`/api/collab-eval/*` 返回稳定 `503 {"error":"collab_eval.unavailable"}`；前端工作台展示错误态与重试按钮，不阻塞其余标签页。 | `agent` 与 `model_provider` 在无消费者或插件故障时照常运行；缺 `X-Edge-*` 头的旧客户端调用 `model_provider` 仍按原契约返回 HTTP 200。 | 持久游标停留在最后一次已提交序号，恢复后按 `event_id` 幂等补收，重试有界不阻塞主循环。 |
| draining / 卸载 | 设置 `EDGE_COLLAB_EVAL_DISABLED=1` 或从 `console/web/plugins/manifest.json` 移除 `collab-eval` 后，`/api/collab-eval/*` 返回 `404 collab_eval.disabled`，前端 `pluginHost.unmount("collab-eval")` 清理 DOM、定时器、事件订阅与样式表。 | 在途只读 HTTP 查询完成后关闭 SQLite 句柄；业务任务与 0-LLM 快路径零受影响。 | 派生库文件保留在磁盘供审计或离线 CLI 读取，不会修改 `history.sqlite` 或 `agent` 任务账本。 |
| 换版 / 旧 binding | 数据包与实验清单强制核验 `schema_version`（`edge.collab_eval.bundle.v1` / `edge.collab_eval.manifest.v1`）；不兼容版本返回 `400 collab_eval.unsupported_schema`。前端插件升级版本时由 `plugin-host.js` 先卸载旧 `dispose()` 再挂载新版 `apply(ctx)`。 | 已归档的旧事件若缺少实验组、费用或关联头，保留原样并以 `unknown` / `尚未运行` / `未关联调用` 呈现。 | 契约升级通过提升插件版本（`1.0.0` → `1.x.0`）与 `manifest_sha256` 追踪，离线 CLI 与 API 共享同一 `edge_contracts/collab_eval.py`。 |
| 超时 / 崩溃 / 重启 | 重启后 `collab_eval` 从持久游标与已登记 bundle 摘要继续同步，相同 `event_id`、`attempt_id` 或重复导入包完全幂等，分母与配对计数不膨胀。 | `model_provider` 崩溃重启时，`model_provider_pending` 中保存的 `X-Edge-*` 关联元数据随 `outcome_unknown` 失败事件一并落盘，不会丢失任务归属；迟到独立见证到达后按 `(task_id, operation_id)` 更新见证状态而不新增分母。 | 源事件由各模块 `ModuleJournal` 持久化；插件派生表可通过 `rebuild()` 从源事件与原始 bundle 零损重建。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 事前故障分层防泄漏测试：输入第①/②/③层决策时快照并调换 `B/C/D` 成败结果；另输入使用事后失败标签或晚于终态时间戳触发的样本、跨 `dev/sealed` 共享模板样本 | 调换实验结果后三类分层 100% 不变；事后触发样本被隔离到 `post_hoc_exploratory` 不进入主检验；跨集样本标记 `split_leakage_detected` | `tests/test_collab_eval_plugin.py` | 已通过（`test_pre_outcome_stratification_invariance_and_post_hoc_quarantine`，2026-12-09 实测 14/14 OK） |
| AC-2 | 提示词分层手算夹具（第②层 20 对 `10/4/1/5`，第①层 80 对 `76/0/4/0`，预登记仅第②层触发 `D` 其余用 `C`，外加第③层 10 题应停住样例，`E` 未运行） | 第②层 `D-C = +15.00 pp`、净多恢复 `+3`；第①层净多恢复 `-4`；全体 100 对可执行任务 `D-C = -1.00 pp`、净多恢复 `-1`（拒绝简单平均 `+5.00 pp`）；选择性触发率 `20.00%`、相对 `C` 净多恢复 `+3`（标注离线策略估算）；第③层不混入 100 对分母；`E_single`/`E_retry` 显示 `尚未运行`；API、前端、导出与 `python -B -m analysis.collab_eval` 完全一致 | `tests/test_collab_eval_plugin.py`、`analysis/collab_eval.py`、`tests/system/collab_eval_browser_e2e.py` | 已通过（后端、离线 CLI 与真实无头 Edge 浏览器 E2E 三方逐项比对一致，证据：`docs/evidence/collab-eval-acceptance.json`） |
| AC-3 | 提案净纠偏 100 题夹具（初对 90、初错 10，修好 5、改坏 9）与三种误判反例（`C` 与 `D` 相对 `B` 同幅改善、零触发、0 次成功）及边界场景（缺费用、缺证、无配对、独立簇 `< 10`、屏蔽/缺失同伴证据） | 最终正确 86，净纠偏 `-4.00 pp`；`C`、`D` 同幅优于 `B` 时 `D-C = 0.00 pp` 并附区间；零触发显示 `无样本` 且无节省成本/提升成功率结论；0 次成功显示 `0 / n` 与区间上界且不含“单模型做不到”；独立簇 `< 10` 标 `独立簇不足`；屏蔽/缺失证据不计入已归因证据数 | `tests/test_collab_eval_plugin.py` | 已通过（`test_net_revision_100_and_misjudgment_guards` 与 `test_edge_cases_clusters_zero_success_missing_cost_and_masked_evidence`） |
| AC-4 | 模型调用关联边界：`agent` 发起带上下文的模型调用 vs 外部客户端发起不带 `X-Edge-*` 头的 `/api/chat` 调用 vs 进程重启 `outcome_unknown` | 带上下文请求在 `model.provider.requested\|completed\|failed` 中精确落盘 `task_id`、`operation_id`、`trace_id`、`call_id`、`parent_event_id` 且 `/api/chat` 请求体 SHA256 不变；无头请求 `task_id=None` 被计入 `unattributed_model_calls`，绝不按时间猜测归属 | `tests/test_collab_eval_plugin.py`、`tests/test_model_provider.py`、`tests/planning_contract.py` | 已通过（`test_model_provider_correlation_headers_and_unattributed_isolation` + `test_model_provider.py` 9/9 + `planning_contract.py` 41/41） |
| AC-5 | 幂等、乱序、迟到见证、重启与脱敏：重复投递同一事件、重复导入同一 bundle、先到到期缺证后到独立完成见证、重启服务、包含 `Bearer` / `api_key` 的记录导出 | 分母与调用计数在重投、重复导入和重启后恒定不变；迟到见证更新原尝试见证状态而不增加任务分母；API 与导出包中敏感字段全部替换为 `[redacted]` | `tests/test_collab_eval_plugin.py` | 已通过（`test_idempotence_late_witness_restart_and_redaction`） |
| AC-6 | 仓内真实历史轨迹贯通演示：导入 `artifacts/verification/sdd090-review-20261208/known-map.json`（任务 `37929cf6-66eb-4a91-b983-92fc6e277cd1`）与 `docs/evidence/trace-sample.json`（任务 `a34bee3e7e4b4eb2abf5e80f8c11c587`）原始事件，从 Console 正常导航打开 `#collab-eval` | 保留原环境标签（`historical_replay` / `simulation`）；可下钻查看单题时间线、一键跳转到 `#events` 查验源事件序号并核对独立验收证据路径与 SHA256；因历史单跑无 `B/C/D/E` 配对，组间差保持未知，未运行组显示 `尚未运行`；全程浏览、筛选、刷新、导出产生 0 次模型请求与 0 次运动派发 | `tests/system/collab_eval_browser_e2e.py` | 已通过（真实 Edge 浏览器从顶部栏 `#nav-collab-eval` 点击进入，验证真实轨迹下钻、`#events` 原始事件跳转、夹具切换与导出，`model_calls=0, motion_dispatches=0`） |
| AC-7 | Console 前端插件隔离、深浅主题令牌与热插拔/故障隔离：卸载前端插件、切换版本、设置 `EDGE_COLLAB_EVAL_DISABLED=1`、模拟存储故障；同时运行常规 0-LLM 任务 | 满足 `SDD-086` 零全局污染与 `[data-plugin="collab-eval"]` 样式隔离，`console_theme_tokens.py check` 一致；插件禁用或故障时其余 Console 页面、0-LLM 快路径及运动派发次数完全不变 | `tests/console_collab_eval_workbench.test.mjs`、`tests/console_plugin_host.test.mjs`、`tests/test_collab_eval_plugin.py` | 已通过（前端 Node 测试 96/96 PASS，`console_theme_tokens.py check` 通过，禁用与故障隔离测试通过） |
| AC-8 | 包边界、测试选择器与文档/SDD 门禁：`edge_contracts` → `agent/kernel` → `collab_eval` 单向依赖 | `test_package_boundaries.py`、`test_selection.py`、`document_contract.py`、`system_suite.py --stages repository planner`、`check_sdd.py --base main` 与 `git diff --check` 全部通过 | 仓库门禁脚本 | 已通过（全量门禁 0 错误） |
| AC-9 | 外场 3.32 亿点 LAS 园区仿真流水线、10 款真权重开发集实测（CLI 100% 配对复算）与四臂匿名因果消融：在 `RealLasFieldTwinData` + `LasPhysicsTwin` + `Survey` + `model_provider` 上验证 108 对仿真控制面流水线；在 24 题开发集（`split="dev"`，默认匿名化 `case-01..24` 与实测确定性规则耗时）上实跑本地 5 款开源小模型（`Llama-3.2-1B/3B`、`Gemma-2-2B`、`Phi-3.5-mini 3.8B`、`Qwen2.5-3B`）、云端 `DeepSeek-V4.1-Flash` / `DeepSeek-V4-Pro` API 及 `Gemini Flash-Lite / Flash / Pro`，并完成 `FACTS-ONLY`（去推荐目标纯事实）、`Agree-Passthrough`、对抗误导审计与 `Reason-First` 字段顺序四臂消融 | ① 官方复算器 `analysis.collab_eval` 对 [real_multi_model_cloud_and_oss_v1.json](../../collab_eval/datasets/real_multi_model_cloud_and_oss_v1.json) 的 7 组完整 24 题匹配对实现 **`98/98`（100%）有效配对**；② `FACTS-ONLY` 消融证实 `Llama-3.2-3B` 此前 `13/14` 跃迁主要为采纳云建议（去目标回落 `4/14`），而 `Gemma-2-2B`（`7/14 -> 9/14`，总分 `17/24`）与 `Qwen2.5-3B`（`9/14 -> 11/14`，总分 `19/24`）在零目标提示下仍实现正向提升；③ 对抗误导审计显示 `2B~3B` 小模型盲从率 `0.75~1.00`，`Agree-Passthrough` 将 `Gemma-2-2B` 从 `9/24` 救回 `14/24`，`Reason-First` 使 `Gemini Flash-Lite` 单轮达 `24/24`；④ 仿真控制面在 `84` 可执行样本上节省调用 `156/336 (46.43%)` 与宿主进程 CPU `46.95%`（明确不换算为整板功耗）；⑤ 本地开源模型 S3 安全红线仅 `0/6 ~ 5/6`，印证第①/③层刚性 `0-LLM` 安全门禁必要性 | `tests/system/las_collab_eval_sim_experiment.py`、`tests/system/real_multi_model_benchmark.py`、`collab_eval/datasets/{sim_las_outdoor_recovery_v1.json,real_multi_model_cloud_and_oss_v1.json}`、`analysis/collab_eval.py` | 已通过（开发集真权重 7 组完整对 CLI 实跑 `98/98` 有效配对；仿真 108 对与四臂匿名因果消融原件均已落盘；证据：`docs/evidence/collab-eval-acceptance.json`） |

## 迁移与回退

1. **启用与正常访问入口**：
   - 默认随 Console 启动自动挂载只读接口与前端插件（工作目录：`d:\project\edge-agent-ros`）：
     - 启动 Console 服务后在浏览器打开 `http://127.0.0.1:8080/#collab-eval`，或点击顶部主导航栏 **“协作评测”**。
   - 离线独立复算命令（无需启动浏览器或 ROS）：
     - `python -B -m analysis.collab_eval --bundle collab_eval/datasets/fixture_stratified_recovery_100.json`
     - `python -B -m analysis.collab_eval --bundle collab_eval/datasets/fixture_net_revision_100.json`
     - `python -B -m analysis.collab_eval --bundle collab_eval/datasets/real_repo_traces.json`

2. **旧客户端、旧任务与旧数据兼容**：
   - 不携带 `X-Edge-*` 请求头的既有调用方访问 `model_provider` 完全兼容，事件正常落盘且被评测插件归入 `unattributed_model_calls`；
   - 历史归档中缺少 `experiment_id`、`group_id`、`prompt_eval_count` 或费用字段的任务记录无需迁移脚本，插件按原字段只读展示单题时间线，将缺失对照标为 `尚未运行` / `未知`。
   - 重建派生库：停止 Console 或在维护窗口删除 `<archive_dir>/collab-eval.sqlite*`，重启后插件从 `history.sqlite` 与 `collab_eval/datasets/*.json` 自动幂等重建。

3. **在线禁用、前端热卸载与完整回退**：
   - **仅卸载前端工作台**：从 `console/web/plugins/manifest.json` 移除 `id: "collab-eval"` 条目（或在前端宿主调用 `unmount("collab-eval")`），无需重启后端即可回收 `#collab-eval` 视图与样式；
   - **完整禁用后端与前端入口**：设置环境变量 `EDGE_COLLAB_EVAL_DISABLED=1` 重启 Console，`/api/collab-eval/*` 立即返回 `404 {"error":"collab_eval.disabled"}`；
   - **回退后核验清单**：检查 `GET /api/state`、`GET /api/events`、`GET /api/review/tasks` 返回 `200`，核对 `agent` 在途任务 `operation_id` 与底盘派发计数无变化，确认 `history.sqlite` 原始源事件完整可读。

## 变更记录

- **2026-12-09（基线 `main@cb01927` + `SDD-095` 工作树）**：新建 `SDD-096` 并完成端到端实现与验收。
  - **原因**：为弱网/断网具身任务恢复建立事前故障分层、公平配对证据归因、选择性介入离线策略评估及从 Console 页面到原始事件/独立验收回执的可追溯评测闭环，同时保持日常确定性流程零新增模型调用。
  - **路径**：`docs/specs/SDD-096-multi-model-collaboration-evaluation-plugin.md`、`docs/specs/README.md`、`edge_contracts/collab_eval.py`、`analysis/collab_eval.py`、`collab_eval/{__init__.py,README.md,resource_sampler.py,datasets_builder.py,store.py,service.py,server.py}`、`collab_eval/datasets/{real_repo_traces.json,fixture_stratified_recovery_100.json,fixture_net_revision_100.json,sim_las_outdoor_recovery_v1.json}`、`console/server/{collab_eval_api.py,main.py}`、`agent/kernel/{ledger.py,worker.py}`、`agent/{tracing.py,planning.py}`、`model_provider/provider.py`、`console/web/{index.html,app.js,collab-eval-workbench.js,collab-eval-workbench.css,plugins/manifest.json}`、`scripts/release_robot.py`、`docker/Dockerfile.orin-runtime`、`.dockerignore`、`tests/{test_collab_eval_plugin.py,console_collab_eval_workbench.test.mjs,test_package_boundaries.py,test_selection.py}`、`tests/system/{las_collab_eval_sim_experiment.py,collab_eval_browser_driver.mjs,collab_eval_browser_e2e.py,prelaunch_field_las_site.py}`、`docs/evidence/collab-eval-acceptance.json`。
  - **复测命令与结果**：
    - `python -B -m unittest discover -v -s tests -p "test_collab_eval_plugin.py"` → 通过；
    - `python -B -m unittest -v tests.test_model_provider tests.planning_contract tests.test_package_boundaries tests.test_selection tests.document_contract` → 通过；
    - `node --test tests/*.test.mjs` 与 `python -B scripts/console_theme_tokens.py check` → 通过；
    - `python -B tests/system/collab_eval_browser_e2e.py`（真实无头 Edge 浏览器从 Console 正常入口验收真实历史轨迹与分层手算夹具）→ 通过；
    - `python -B scripts/check_sdd.py --base main` 与 `git diff --check` → 通过。
  - **待验范围**：真实场站配对运行 `B`、`C`、`D` 及固定版本旗舰 `E_single` / `E_retry` 的在线/弱网多轮实验样本与现场真实故障分层代表性权重仍待外场按预登记清单采集；当前已导入的真实历史轨迹组间对照如实显示“尚未运行”。
