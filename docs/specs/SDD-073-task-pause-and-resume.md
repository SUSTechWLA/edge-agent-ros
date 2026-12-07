# SDD-073 · 通用任务暂停与恢复（Universal Task Pause & Resume）

## 背景与价值

当前端侧运行时（`v1.1.1-live`，`agent/kernel/ledger.py`、`console/server/main.py`、`calibration/board_session.py`、`console/web/`）仅有「提交任务 `/agent/tasks`」与「受阻续办 `/agent/retry`」两个控制入口，缺少面向操作员的通用**主动暂停与随时恢复**机制。在真实机器人作业中（例如自主外参标定已采完 `1 / 5` 组姿态、导航巡检或等待人机交互回复期间），操作员临时离场或处理其他事务时会出现三类痛点：

1. **无法安全挂起正在执行或等待配合的任务**：操作员不能一键阻止 Agent 派发下一步动作，也不确定已保存样本和已完成步骤是否会丢失。
2. **待介入提醒持续打扰**：例如自主标定进入 `PAUSED_FOR_OPERATOR` 后，页面标题持续闪烁 `【待介入 (1)】`、顶部横幅和语音持续提醒，但操作员此时只是想暂时搁置任务而非立即处理或放弃。
3. **缺少跨视图统一控制**：在 `#sessions`、`#monitor`、`#review`、标定面板与 SDD-072 人机协同中心（HIL）均无统一的「暂停任务 / 恢复任务」入口。

**本次交付**：
- 在 Agent 任务账本中新增权威持久状态 `PAUSED`、因果事件 `agent.paused` / `agent.resumed`、以及幂等 HTTP 控制接口 `POST /agent/pause` 与 `POST /agent/resume`。
- 解决「操作员点击暂停时有工作线程正在执行规划或工具调用」的并发竞态：在途步骤完成后原子保留其证据与推进后的游标，同时保持任务处于 `PAUSED`，严禁派发任何后续步骤，恢复后不重复执行已完成步骤。
- 联动标定工位（`POST /pause` / `POST /resume` 与 `status(reconcile=True)`）在暂停时立即锁止底盘、退出阻塞等待循环并标记 `user_paused: true`；联动 SDD-072 人机协同中心在任务处于 `PAUSED` 时静默该任务的待介入横幅、角标与语音提醒，恢复后按最新状态无缝续办。
- 在控制台全工作区（HIL 横幅与抽屉、标定面板、`#sessions`、`#monitor`、`#review`）提供一致的一键「暂停任务 / 恢复任务」按钮，只读观测模式（`EDGE_CONSOLE_OBSERVE_ONLY=1`）和历史回放模式严格禁写。

**本次明确不解决**：
- 不新建平行任务调度框架，不修改 ROS `edge_core` 底层 `SubmitMission`/`CancelMission` 协议；若传统 ROS 航点委托已在执行，暂停保证不派发新步骤并保留原 `operation_id` 供恢复对账，物理急停仍由既有安全护盾与底盘急停链路负责。
- 不修改 `/agent/task-index` 的既有 `counts` 分组键集合（`all`、`active`、`succeeded`、`issues`），避免破坏既有只读消费者契约。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用既有 Agent HTTP 控制面（新增 `POST /agent/pause`、`POST /agent/resume`）、Console 反向代理与 `/api/interactions/respond`（新增 `agent_pause` 路由）、以及标定工位 HTTP 通知端点（`POST /pause`、`POST /resume`），不引入平行调度器。 |
| Definition | `POST /agent/pause` 请求体 `{"id": "<task_id>", "reason"?: "<1..240 chars>"}` 返回 `202` 与最新任务对象（已暂停任务幂等返回 `202`；终态返回 `409`；不存在返回 `404`；非法格式返回 `400`）。`POST /agent/resume` 请求体 `{"id": "<task_id>"}` 返回 `202` 与恢复后任务对象（非 `PAUSED` 返回 `409`；不存在返回 `404`）。任务投影新增只读布尔与说明字段 `can_pause`、`can_resume`、`paused_from_state`、`pause_reason`、`resume_state`。 |
| Provider | 权威状态由 `agent/kernel/ledger.py`（`Journal.pause` / `Journal.resume` / `Journal.save` 竞态护盾）与 `agent/kernel/task_facts.py`（`read_task`）实现；`agent/service.py` 暴露端点；`calibration/board_session.py` 提供工位侧锁车与等待中断联动；`console/server/main.py` 代理并协同工位与 HIL；`sessions_plugin/projection.py` 与 `console/web/` 提供可读投影与交互。 |
| Consumer | `console/web/sessions.js`、`console/web/review.js`、`console/web/app.js`、`console/web/calibration.js`、`console/web/interaction-center.js`、`edge_contracts/human_interaction.py`、`sessions_plugin/projection.py`。标定工位或 `session` 插件离线时，Agent 暂停/恢复主流程仍可独立成功。 |
| 状态所有者 | Agent SQLite 账本（`tasks.db` 的 `tasks.state` 与 `events` 表）是暂停/恢复状态的唯一权威所有者；无需迁移 `tasks` 表列，暂停前状态与 `resume_state` 随 `paused` / 保留进度事件原子写入 `events.payload`；标定工位 `user_paused` 为从属缓存并在 `status(reconcile=True)` 时以 Agent 权威状态为准对账。 |
| 上下文与证据 | 每次暂停/恢复写入同一 `task_id`、`trace_id` 与父事件链（`parent_event_id`）下的 `agent.paused` / `agent.resumed` 因果事件，关联当前 `step` 与在途 `operation_id`（若有）；在途步骤于暂停期间完成时保留原始 `verified`/`planned`/`blocked` 事件并标注 `held_paused: true` 与更新后的 `resume_state`。 |
| 宿主变更 | 仅在 `agent/kernel/`（`ledger.py`、`task_facts.py`）与 `agent/service.py` 做最小增量扩展；`Journal.due()` 保持仅拉取 `('PLANNING','RUNNING','WAITING')`，因此 `PAUSED` 天然不进入规划/执行/核验队列；旧数据库缺少 `events.payload` 列时仍可只读投影并安全回退 `resume_state`。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 随 Agent 与 Console 进程启动立即生效，无需数据库迁移脚本。 | 既有历史任务记录无须改写即可正常读取；新投影字段为纯增量只读字段。 | `tasks.db` WAL 模式兼容旧只读快照与旧测试夹具。 |
| 依赖缺失 / 冲突 / 断连 | 只读观测模式（`EDGE_CONSOLE_OBSERVE_ONLY=1`）或跨源 `Origin` 请求返回 `403`；终态任务暂停或非暂停任务恢复返回 `409`。 | 标定工位暂不可达时，`POST /agent/pause` 仍在 Agent 权威落盘，工位恢复后经 `status(reconcile=True)` 自动对齐 `user_paused` 并锁车。 | 暂停不释放 `soft_pin` / `physical_pin` 预约，避免悬挂未知副作用。 |
| draining / 卸载 | 标定或物理插件 draining 期间，已暂停任务保持 `PAUSED` 不触发新派发。 | 恢复后按既有 binding 核对规则校验原提供者，缺失或换版时按旧契约进入重试或 `RECOVERY_REQUIRED`。 | 不绕过既有 `feedback_admission` 与 `verification` 绑定门控。 |
| 换版 / 旧 binding | 重复提交 `POST /agent/pause` 幂等返回当前 `PAUSED` 状态，不覆盖首次 `paused_from_state`。 | 暂停前处于 `RECOVERY_REQUIRED` 的任务恢复后仍回到 `RECOVERY_REQUIRED`（不跳过人工核对/对账）；暂停前处于可续办 `BLOCKED` 的任务恢复后重入规划/执行队列并保留已保存样本。 | 保持 `operation_id` 唯一与对账语义不变。 |
| 超时 / 崩溃 / 重启 | Agent 重启后 `PAUSED` 任务仍持久化在 `tasks.db` 中，不会自动恢复运行或驱动车辆。 | 若点击暂停瞬间工作线程正执行某一步，该步完成后 `Journal.save` 保留其步骤结果与推进后的 `cursor`，保持任务为 `PAUSED` 并更新 `resume_state`，恢复时从下一步继续，**不重复执行原步骤**。 | 因果事件完整落盘并归档至 Console `history.db`，可在 `#review` 与 `#sessions` 审计。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 对 `PLANNING` / `RUNNING` / `WAITING` / `BLOCKED` / `RECOVERY_REQUIRED` 任务调用 `POST /agent/pause` 与 `POST /agent/resume` | 状态原子切至 `PAUSED` 并写入 `agent.paused`；`Journal.due()` 返回 `None`；重复暂停幂等；重启后仍为 `PAUSED`；恢复后回到预期 `resume_state`（`RECOVERY_REQUIRED` 不跳过对账）并写入 `agent.resumed`；终态暂停返回 `409`。 | `tests/test_task_pause_resume.py` | 通过（`test_ac1_pause_resume_lifecycle_idempotency_persistence_and_guards`） |
| AC-2 | 在途工作线程竞态：任务在 `PLANNING` / `RUNNING` 时被暂停，随后工作线程调用 `Journal.save` 提交 `planned` / `verified` / `blocked` | `steps` 与 `cursor` 完整保留、原事件照常落盘，但 `tasks.state` 维持 `PAUSED` 且 `resume_state` 更新为下一步状态；恢复后直接从更新后的 `cursor` 继续，不重复执行已完成步骤；终态（`SUCCEEDED`/`RECOVERY_REQUIRED`）如实落盘。 | `tests/test_task_pause_resume.py` | 通过（`test_ac2_inflight_worker_completion_preserves_progress_without_leaving_paused`） |
| AC-3 | Console HTTP 代理、权限门控、标定工位联动与 SDD-072 HIL 静默 | Console 代理 `/agent/pause` 与 `/agent/resume`，`EDGE_CONSOLE_OBSERVE_ONLY=1` 与跨源请求返回 `403`；暂停标定任务同步通知工位锁车并标记 `user_paused=true`；HIL（Python + JS）在 `PAUSED` / `user_paused` 时静默待介入提醒，恢复后恢复正常投影；支持 HIL 路由 `agent_pause`。 | `tests/test_task_pause_resume.py`、`tests/test_human_interaction.py`、`tests/human_interaction.test.mjs` | 通过（Python 45/45、Node 28/28） |
| AC-4 | 原有消费者兼容（`test_run_review.py`、`test_console_facts.py`、`test_kernel.py`、`sessions_plugin`）及前端多视图交互 | `/api/review/tasks` 的 `counts` 结构不变；旧无 `payload` 数据库可读；`sessions_plugin` 正确映射 `PAUSED` 与 `agent.paused`/`agent.resumed`；前端在 `#sessions`、`#monitor`、`#review`、标定面板与 HIL 提供「暂停/恢复」按钮。 | `console/server/test_calibration_station.py`、`tests/test_kernel.py`、`sessions_plugin/test_provider.py`、`tests/human_interaction.test.mjs` | 通过（实机 ROS 容器内 `test_calibration_station.py` 5/5；`test_run_review.py` 因 Orin 容器 Python 3.10 缺 3.11 `enterContext` 未在板端运行，待 Python 3.11+ ROS 环境复跑） |
| AC-5 | 实机（`192.168.0.144`）热部署后对当前真实标定任务 `task-mx46ou8b-1rssagw` 执行前端暂停 | 当前实机标定任务安全进入 `PAUSED`，已保存 `1 / 5` 组板姿完整保留，底盘保持锁止，页面标题恢复无 `【待介入】` 静默状态，随时可一键恢复。 | 实机前端浏览器验证（`http://192.168.0.144:8765/`） | 通过（点击 `#hil-bar-pause` 后 `task-mx46ou8b-1rssagw` 进入 `PAUSED`，`user_paused=true`、`samples=1`、`chassis_locked=true`，标题恢复正常，JS 报错 0，实机截图核验通过） |

## 迁移与回退

- **部署方式**：增量更新 `agent/kernel/ledger.py`、`agent/kernel/task_facts.py`、`agent/service.py`、`calibration/board_session.py`、`edge_contracts/human_interaction.py`、`sessions_plugin/projection.py`、`console/server/main.py` 与 `console/web/*`，重建并重启实机 `agent`、`console`、`calibration-session`（及 `session`）容器；不改动现有 SQLite 表结构，旧任务账本零迁移直接兼容。
- **回退入口**：回退前先将所有 `PAUSED` 任务经 `POST /agent/resume` 恢复或记录任务 ID；实机可通过已保留镜像标签（`edge-agent-ros/hardware:v1.1.1-pause-prev`）与既有 `compose.site.yaml` / `compose.calibration.yaml` 一键回退重启，仓库侧通过 `git revert` 还原对应提交。

## 变更记录

- 2026-12-01：实现并验收 SDD-073 通用任务暂停与恢复能力（AC-1～AC-5）。改动涉及 `agent/kernel/ledger.py`、`agent/kernel/task_facts.py`、`agent/service.py`、`calibration/board_session.py`、`edge_contracts/human_interaction.py`、`sessions_plugin/projection.py`、`console/server/main.py`、`console/web/*`（`app.css`、`index.html`、`app.js`、`sessions.js`、`review.js`、`calibration.js`、`interaction-center.js`）、`tests/test_task_pause_resume.py`、`tests/human_interaction.test.mjs`、`tests/test_selection.py`。
  - 本地回归：`python -E -s -m unittest tests.test_task_pause_resume tests.test_kernel tests.test_human_interaction tests.test_package_boundaries tests.test_selection sessions_plugin.test_provider -v`（45/45 通过）、全部 6 个前端 `tests/*.test.mjs` 套件（28/28 通过）、`scripts/check_sdd.py --base HEAD` 与 `git diff --check` 通过；`tests/system_suite.py --changed-since HEAD --plan` 已核对。
  - 实机验收（`192.168.0.144`，镜像 `edge-agent-ros/hardware:v1.1.1-live`，回退标签 `v1.1.1-pause-prev`）：容器内 `test_calibration_station.py` 5/5 通过；实机前端点击 `#hil-bar-pause` 将当前标定任务 `task-mx46ou8b-1rssagw` 置为 `PAUSED`（`user_paused=true`、`samples=1`、`chassis_locked=true`），顶部待介入横幅与标题前缀成功静默，页面提供「恢复任务 / 恢复标定任务」一键入口。
  - 待验项：待操作员后续返回时实机点击「恢复标定任务」继续采完剩余 4/5 姿态；`console/server/test_run_review.py` 与 `tests/test_console_facts.py` 需在具备 `rclpy` 且 Python >= 3.11 的容器/CI 环境复跑。
