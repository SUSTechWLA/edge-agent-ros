# SDD-072 通用人机协同交互与操作引导中心（Universal Human-in-the-Loop Interaction）

## 背景与价值

当前基线（`v1.1.1-live`，覆盖 SDD-068 至 SDD-071）已具备自主标定工位（`#calibration-panel`）、任务会话（`#sessions`）、实时三维监控（`#monitor`）与探索异常干预接口，但在机器人需要人类现场协助或决策时存在三类共性短板：

1. **交互入口割裂，难以第一时间感知**：标定时的“人员退出运动区域 / 调整标定板倾角 / 登记标定板尺寸”提示仅局限在 `#calibration-panel` 局部文字中；Agent 任务进入 `BLOCKED` / `RECOVERY_REQUIRED` 或主动需要用户提供回答/方案时，用户若停留在 `#monitor` 或 `#events` 页签，缺少跨页面的明显视觉与可选语音提醒。
2. **动作指令抽象，缺乏直观图文与分步引导**：在实车自主标定等现场场景中，用户往往站在距离屏幕 1～2 米外手持标定板，仅靠一段小字难以快速分辨“板上边缘向车头倾 15°”还是“板左侧向车头偏转”，也不容易直观确认车辆是否已停稳锁止。
3. **缺少跨模块通用契约**：标定、探索与后续任何 Agent / 工具 / ROS 节点若各自在前端新增弹窗或横幅，会造成 UI 互相遮挡、权限边界分散、历史事件缺失，并可能破坏既有监控台布局测试。

可复现输入与期望结果：
- 输入：自主标定进入 `PAUSED_FOR_OPERATOR`（例如 `operator_zone_clear_required` 或 `board_deficit.code = "pitch_toward_robot"`），或任意 Agent / ROS 节点向 `/api/interactions/request` 或 `/edge/human_interaction/request` 提交一条 `choice` / `text_answer` / `physical_action` 请求。
- 期望：当无待处理人机交互时，控制台页面布局保持零改动；当出现待介入请求时，全局顶栏徽章、顶栏下方高辨识度协同提醒条（含可选中文语音播报与温和提示音、标签页标题角标）以及右侧分步指引抽屉（含内置 SVG 动作示意图、底盘/系统状态徽章、编号操作步骤、预设选项按钮与自定义回答/方案输入框）自动出现；用户完成操作或回复后，响应按所属路由交回原责任方，同时归档 `human.interaction.requested` / `human.interaction.responded` 审计事件，提醒条自动收起。

本次解决：
- 在 `edge_contracts/human_interaction.py` 定义纯标准库通用人机交互契约与标定/Agent/探索投影适配器。
- 在 `console/server/interaction_hub.py` 与 `console/server/main.py`、`console/server/observer.py` 提供有界、线程安全、可审计的 `InteractionHub`、ROS 2 话题桥接与 HTTP 接口。
- 在 `console/web/interaction-center.{js,css}` 实现零侵入式三层全局提醒与分步引导抽屉，与既有 `#calibration-panel`、`#task-modal`、`#monitor`、`#sessions`、`#review`、`#events` 双向共存。

本次不解决：
- 不在前端绕过 `edge_core` / `ros_adapter` 直接下发任何底盘运动控制指令；所有运动授权仍由原有责任方持有。
- 不替换或删除既有 `#calibration-panel` 与 `#task-modal` 交互控件，也不要求既有外部工具立刻改造即可使用。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用已有三层扩展点：(1) `edge_contracts` 公共契约包；(2) Console ROS 2 观察者话题 `/edge/human_interaction/request` 与 `/edge/human_interaction/response`（`std_msgs/String` JSON）；(3) Console HTTP API `GET /api/interactions`、`POST /api/interactions/request`、`POST /api/interactions/respond` 及 `GET /api/state` 轻量 `interactions` 摘要字段。不新建平行插件框架。 |
| Definition | `edge_contracts/human_interaction.py` 定义 `SCHEMA_VERSION = 1` 的 `HumanInteractionRequest` 与 `HumanInteractionResponse`：支持 5 类通用交互（`physical_action`、`confirm`、`choice`、`text_answer`、`form_input`）与 4 级紧迫度（`blocking`、`safety`、`action_needed`、`info`），包含 `request_id`、`source`、`route`、`title`、`summary`、`why`、`robot_state_badge`、`hold_condition`、`visual_hint`、`voice_cue`、`steps`、`options`、`allow_free_text`、`text_placeholder`、`expires_at` 及上下文 ID；单请求 HTTP 负载上限 16 KiB，文本字段有界截断，队列上限 `max_pending = 32`、`max_history = 64`。 |
| Provider | 通用契约位于 `edge_contracts/human_interaction.py`（仅标准库）；聚合与状态托管由 `console/server/interaction_hub.py`（挂载在 `Observer.interactions`）提供；前端展示层位于 `console/web/interaction-center.js` 与 `console/web/interaction-center.css`（随 `console` 进程发布，资源版本 `v1.1.5`）。 |
| Consumer | Console 浏览器端全页签（`#sessions`、`#monitor`、`#review`、`#events`）、标定前端（`calibration.js`）、Agent 任务与未来任意通过 HTTP 或 ROS 2 请求人工介入的工具/插件。若 `InteractionCenter` 脚本未加载或 `observe_only=1`，旧界面功能不受影响；只读模式下可浏览待处理引导但所有写操作返回 `403` 且界面明确提示只读。 |
| 状态所有者 | 通用直接请求（`route = "interaction_hub"`）的待处理与最近已解决状态由 `Observer.interactions` 内存有界表持有，并写入 Console SQLite `history.db` 审计事件；标定状态（`calibration_zone_clear`、`calibration_resume`、`calibration_board_form`）、任务状态（`agent_retry`、`agent_followup`）与探索异常（`exploration_intervene`）仍由各自既有服务持有，Interaction Center 仅做无重复投影与按原协议转交。 |
| 上下文与证据 | 完整保留并透传 `task_id`、`operation_id`、`trace_id`、`parent_event_id` 与 `request_id`；每次新请求入队记录 `human.interaction.requested`，每次用户回复记录 `human.interaction.responded`（含 `option_id`、`text` 脱敏裁剪、`route` 与结果），可在 `#events` 与 `/api/export` 中按 `task_id` / `trace_id` / `operation_id` 追查。 |
| 宿主变更 | 仅对 Console 做最小增量扩展：`console/server/observer.py` 挂载 `InteractionHub`；`console/server/main.py` 在 `/api/state` 增加 3 字段 `interactions` 摘要并注册 3 个 `/api/interactions*` 路由；`console/web/index.html`、`app.js`、`calibration.js` 增加钩子。不修改 `src/edge_core`、`src/edge_gateway`、`agent/kernel/` 或既有响应字段语义。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | Console 启动时 `Observer.__init__` 同步初始化 `InteractionHub`，自动订阅 `/edge/human_interaction/request` 并发布 `/edge/human_interaction/response`；HTTP 端点随主服务就绪。 | 无待处理交互时 `interactions.pending_count == 0`，顶栏按钮与提醒条保持 `hidden`，零布局增量。 | 订阅与队列均在 `Observer` 生命周期内释放；无额外后台线程或持久锁。 |
| 依赖缺失 / 冲突 / 断连 | 标定服务、探索服务或 Agent 不可达时，`GET /api/interactions` 仍正常返回通用请求；若用户提交标定/任务回复时下游不可达，返回 502/503 并保留待处理提示以便重试。 | 重复提交相同 `request_id` 时幂等更新（不重复产生历史事件与多余队列项）；未知/已过期的 `request_id` 回复返回 `404` / `409`。 | 跨源写请求返回 `403`；`EDGE_CONSOLE_OBSERVE_ONLY=1` 时所有 `POST /api/interactions/*` 返回 `403`（`console.observe_only`）。 |
| draining / 卸载 | 回退旧版 `console` 镜像或移除 `interaction-center.*` 后，`/api/interactions` 返回 `404`，旧 UI 不依赖该脚本。 | 原标定按钮（`#cal-zone-clear`、`#cal-resume`、`#cal-geometry-form`）与任务弹窗（`#task-modal`）完全独立保留。 | 无外部守护进程残留；已归档 `human.interaction.*` 事件保留在 `history.db` 中可读。 |
| 换版 / 旧 binding | `schema_version = 1`；若收到缺少必填字段或不支持 `schema_version` 的请求，拒绝并返回 `400` 稳定错误码 `interaction.invalid_request`。 | 前端资源采用 `?v=1.1.5` 缓存破坏参数，容器禁用 `304` 缓存，避免旧脚本与新接口失配。 | 响应负载始终携带 `schema_version`、`request_id` 与 `resolved_at`。 |
| 超时 / 崩溃 / 重启 | 带 `expires_at` 的通用请求超时后自动移出 `pending` 并记为 `expired`；标定/任务投影请求随上游实时状态自动消失，不残留幽灵弹窗。 | Console 重启后通用内存待处理队列清空，但此前所有 `human.interaction.*` 事件已持久化于 `history.db`；标定与 Agent 的在途暂停状态在首次轮询后自动重新投影。 | 带副作用的转交（`agent_retry`、`calibration_zone_clear`）复用原 `task_id` / `operation_id`，前端按钮提交期间置灰防双击重投。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 纯标准库契约校验与投影：5 类交互校验、非法字段拒收、`calibration`（`board_geometry`、`operator_zone_clear_required`、`pitch_toward_robot`/`yaw_left_toward_robot`/`roll_left` 等）、`agent`（`BLOCKED`/`RECOVERY_REQUIRED`/结构化 `human_request`）、`exploration`（异常 `skip`/`retry`）投影与优先级排序 | 全部投影输出合法 `schema_version=1` 请求，含精确 `visual_hint`、`steps`、`options`、`voice_cue`、`robot_state_badge` 及透传上下文 ID；`edge_contracts` 零外部导入 | `tests/test_human_interaction.py`、`tests/test_package_boundaries.py` | 通过（6/6 `test_human_interaction.py` + 2/2 `test_package_boundaries.py`） |
| AC-2 | `InteractionHub` 生命周期与 HTTP/ROS 契约：`POST /api/interactions/request` 入队、`GET /api/interactions` 查询、`POST /api/interactions/respond` 解决与幂等冲突（409）、超时过期、`observe_only=1`（403）与跨源（403）拒收、ROS 回调入队与响应发布、`history.db` 记录 `human.interaction.*` 事件、`/api/state` 返回紧凑 `interactions` 摘要 | 全部状态码、JSON 结构、事件审计字段与 ROS 响应负载符合契约，且不产生重复副作用 | `tests/test_human_interaction.py` | 通过（含本地 HTTP 服务器 + 模拟 ROS 话题桥 + 桩上游 `/zone-clear`、`/agent/retry`、`/agent/tasks` 转交实测） |
| AC-3 | 全局前端无侵入交互测试（Node VM）：`pending=0` 时顶栏按钮与提醒条均 `hidden`；收到标定倾角、安全清场、Agent 选择题与开放问答请求后，顶栏徽章、全局提醒条、页面标题角标、右侧抽屉内置 SVG 示意图、编号步骤、选项按钮与自定义回答框正确渲染，提交回复后自动清除并写入历史列表 | `InteractionCenter` 全流程状态机、SVG 切换、草稿防覆盖、语音开关与去重合并逻辑通过断言 | `tests/human_interaction.test.mjs` | 通过（Node 全套前端单测 26/26 全部通过，含 3 个 SDD-072 用例） |
| AC-4 | 既有消费者零回归：本地仿真控制台（`127.0.0.1:8921/#monitor`）在无待处理交互时执行 `console_browser.mjs --monitor-desktop` 及全量前端/契约单测 | `1440×900` 与 `1920×1080` 首屏零滚动、全部 10 项仪表与 3D 地图在视口内完整显示，0 控制台/网络报错，既有测试全部通过 | `tests/system/console_browser.mjs --monitor-desktop`、既有 Python/Node 套件 | 通过（`passed: true`，`1440×900` 与 `1920×1080` 均 `scroll_y=0`、`in_view=true`、`readable_instruments=10`、`errors=[]`、`writeRequests=[]`） |
| AC-5 | 实机（`192.168.0.144:8765/#monitor`）部署与浏览器实测：部署更新后的 Console，注入两条非运动演示人机请求（标定倾角 `verify-cal-tilt-1` + Agent 方案问答 `verify-agent-qa-2`），浏览器核查全局提醒条、无裁切 SVG 示意图抽屉、草稿防覆盖与点击/文本提交，确认自动收起与审计留痕 | 实机画面清晰直观、响应提交成功、历史事件可查、0 控制台/网络错误、底盘全程 0 运动指令 | 浏览器实测 `http://192.168.0.144:8765/#monitor` + `GET /api/events?kind=human.interaction.responded` | 通过（实机 Orin NX `edge-agent-ros/hardware:v1.1.1-live`，抽屉 SVG `440×201 px` 完整无裁切，文本草稿跨 3 次 360ms 轮询不丢失，提交后生成事件 `#743`/`#744`，自动收起归零 `pending_count=0`，0 报错） |

## 迁移与回退

- **本地与仓库验证命令**（工作目录 `d:\project\edge-agent-ros`）：
  - `python scripts/check_sdd.py --base HEAD`
  - `python -m unittest tests/test_human_interaction.py tests/test_package_boundaries.py tests/test_selection.py tests/repository_contract.py tests/document_contract.py -v`
  - `node --test tests/human_interaction.test.mjs tests/cockpit_semantics.test.mjs tests/map_console_scan.test.mjs tests/map_semantic_workbench.test.mjs`
  - `node tests/system/console_browser.mjs http://127.0.0.1:8921 <report.json> --monitor-desktop`
- **实机（`192.168.0.144`）发布与回退**：
  - 发布前将当前板端运行镜像打备份标签：`docker tag edge-agent-ros/hardware:v1.1.1-live edge-agent-ros/hardware:v1.1.1-hil-prev`。
  - 叠加更新 `edge_contracts/human_interaction.py`、`console/server/`、`console/web/` 到 `edge-agent-ros/hardware:v1.1.1-live`，仅重建 `console` 容器（不影响 C++ 感知引擎、底盘驱动、Agent 与模型服务）。
  - 回退命令（在板端 `/home/cas/edge-agent-ros` 执行）：
    ```bash
    docker tag edge-agent-ros/hardware:v1.1.1-hil-prev edge-agent-ros/hardware:v1.1.1-live
    docker compose --env-file /home/cas/edge-site/site.env -f compose.hardware.yaml -f compose/hardware-autonomy.yaml -f /home/cas/edge-site/compose.site.yaml up -d --no-deps --force-recreate console
    ```
  - 回退后核查：`GET /api/state` 正常返回 200、`#monitor` 三维点云正常渲染、既有标定与任务历史无损坏。

## 变更记录

- **2026-12-01（基线与设计立项）**：基于 `v1.1.1-live` 实机部署基线立项 SDD-072，计划新增 `edge_contracts/human_interaction.py`、`console/server/interaction_hub.py`、`console/web/interaction-center.{js,css}`，接入 `console/server/{observer.py,main.py}` 与 `console/web/{index.html,app.js,calibration.js}`，补齐 `tests/test_human_interaction.py`、`tests/human_interaction.test.mjs` 与 `tests/test_selection.py`。
- **2026-12-01（实现、CSS 示意图容器修复与实机验收）**：完成全部模块实现并部署至实机 `192.168.0.144`（镜像 `edge-agent-ros/hardware:v1.1.1-live`，回退备份 `edge-agent-ros/hardware:v1.1.1-hil-prev`）。首次实机浏览器目视检查发现 `.hil-drawer-body` 使用 CSS grid 导致 `.hil-diagram-card` 纵向压缩裁切 SVG，已改为 `flex` 列布局 + `flex-shrink: 0` + `aspect-ratio: 420/192`（资源版本 `interaction-center.css?v=1.1.6`）并复验通过。
  - 变更路径：`edge_contracts/human_interaction.py`、`console/server/{interaction_hub.py,observer.py,main.py}`、`console/web/{interaction-center.css,interaction-center.js,index.html,app.js,calibration.js}`、`tests/{test_human_interaction.py,human_interaction.test.mjs,test_selection.py}`、`docs/specs/SDD-072-universal-human-in-the-loop-interaction.md`。
  - 复测结果：Python 契约/边界/选择器/控制台套件全部通过；Node 前端单测 26/26 通过；本地仿真 `console_browser.mjs --monitor-desktop` 零回归通过；实机 `192.168.0.144:8765/#monitor` 完成标定倾角 SVG 抽屉 + Agent 自由文本方案端到端闭环（事件 `#743`/`#744`、`pending_count=0`、0 报错）。
  - 待验范围：实车移至空旷场地启动物理标定工位后的真板自主标定全流程实测（本次因车辆位于狭小工位未触发底盘移动）。
