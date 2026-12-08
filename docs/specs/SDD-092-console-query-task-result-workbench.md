# SDD-092 Console 声明式任务响应展示协议（`edge.task_presentation.v1`）与可热插拔交互工作台

> **合并说明**：本规格已合并原 `SDD-093`（声明式任务响应展示协议 `edge.task_presentation.v1` 与 `task-result-workbench@2.0.0` 动态块渲染引擎），作为 `#monitor` 任务过程/结果展示与 3D/2D 试算路线叠图的单一权威规格。

## 背景与价值

用户在 `#monitor` 下发移动类任务时可以通过 3D 地图中的车辆行驶与规划走廊直观感知过程；但在下发只读状态查询（`"我在哪？"`、`"现在速度多少？"`、`"车停稳了吗？"`）、WGS84 经纬度查询（`"查一下当前经纬度"`）、只读路线试算（`"东侧大门怎么走？"`、`"去最近的消防栓有多远？"`）、多目标歧义与安全拒绝（`"去消防栓"`、`"请不要去东侧大门"`），以及未来接入的任意新插件/巡检/诊断问答时，单行 `#monitor-task-banner` 交互感弱，且硬编码展示分支难以随新能力扩展。

本次基于既有 Console 插件宿主（[SDD-086](SDD-086-console-plugin-host.md)）落地可热插拔 ES 模块插件 `task-result-workbench@2.0.0` 及版本化声明式 JSON 协议 **`edge.task_presentation.v1`**：

1. **后端零前端改动扩展**：任意工具、Skill、Agent 规划器或未来 AI 编写插件（[SDD-014](SDD-014-authored-software-provider.md)）可在 `step.evidence.presentation` 返回 `edge.task_presentation.v1` JSON，前端动态组合渲染出统一美学的专业 HUD 卡片；未提供 `presentation` 的未知新工具也会自动内省 `evidence` 生成指标/量表/表格/键值块。
2. **3D / 2D 琥珀金色只读试算路线叠图**：路线试算结果在 `#map3d-canvas` 与 2D `#map` 上实时绘制琥珀金色虚线轨迹与终点信标（与运行中青色路径严格区分，零运动派发）。
3. **前端自定义块可扩展**：`ui.task-result-workbench` 暴露 `registerBlockRenderer(type, renderFn)`，支持其他热插拔前端插件注册专属可视化组件并隔离故障。

本规格不改变后端任务账本与运动控制权所有者，也不在确定性路径引入额外 LLM 调用（遵守 [SDD-074](SDD-074-deterministic-skill-workflows.md)）。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 协议定义（Definition） | [edge_contracts/task_presentation.py](../../edge_contracts/task_presentation.py)（仅 Python 标准库）定义 `SCHEMA_VERSION = "edge.task_presentation.v1"`，支持 10 种安全块类型：`stepper`、`callout`、`metrics`（支持内联 `compass` 罗盘）、`gauge_list`（量表进度条）、`table`（带语义徽章数据表）、`kv_list`、`choice_chips`（可点选消歧/推荐芯片）、`media`（受限同源/DataURL 图像）、`text`、`json_fallback`，以及可选 `map_overlay`（`route_preview`）与安全 `actions`（`prefill`/`copy`/`open_sensor`/`switch_view`/`clear_preview`/`pause`/`resume`/`link`）。 |
| 后端提供者（Provider） | `edge_contracts/task_presentation.py` 提供 `validate_presentation()`、`introspect_evidence_blocks()` 与 `build_task_presentation(task)`；[agent/service.py](../../agent/service.py) 在 HTTP 响应边界为任务视图附加 `presentation` 字段（不修改 SQLite 账本）。 |
| 前端提供者（Provider） | [console/web/task-result-workbench.js](../../console/web/task-result-workbench.js) & [console/web/task-result-workbench.css](../../console/web/task-result-workbench.css)（`version: "2.0.0"`，全部选择器以 `[data-plugin="task-result-workbench"]` 开头且仅用 `theme.css` 语义令牌），挂载至 `data-slot="task-result"`，提供 `ui.task-result-workbench`（`update`、`clear`、`registerBlockRenderer`、`normalizePresentation`、`summarizeTaskResult`）与右上角 `JSON` 实时协议视图切换。 |
| 消费者（Consumer） | [console/web/app.js](../../console/web/app.js) 在 `syncMonitorTaskBanner()` 可选调用 `svc('ui.task-result-workbench')?.update(...)`；[console/web/cockpit.js](../../console/web/cockpit.js) 与 [console/web/map.js](../../console/web/map.js) 通过 `setPreviewRoute(route)` 消费同帧只读试算路线叠图（优先级低于实时 ROS/标定/运行任务路径）。 |
| 安全与真实性红线 | 严禁 `innerHTML`；`media.src` 仅允许同源相对路径（`/` 开头且非 `//`）或 `data:image/(png\|jpeg\|webp);base64,`；单响应最多 12 块、单表最多 40 行/8 列；缺失字段保持 `—`/未知不编造；`prefill`/`pause`/`resume` 或 `requires_write: true` 动作在只读/回放模式自动禁用，且 `prefill` 仅预填 `#task-modal` 交由人工确认。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 升版（`1.0.0 → 2.0.0`） | 宿主加载 `task-result-workbench@2.0.0` 并注册 `ui.task-result-workbench` | 立即按 `edge.task_presentation.v1` 重绘当前 `taskRecord`，不中断在途任务 | 0 宿主错误，兼容未附带 `presentation` 的旧版后端 |
| 只读模式 / 回放模式 | 禁用所有写操作按钮，仅保留查看、复制与视角切换 | 不影响查询展示 | 双端只读守卫兜底 |
| draining / 卸载 | 宿主调用 `onDispose` 清空插槽 DOM、注销服务并清除试算路线叠图 | 自动回退至原有 `#monitor-task-banner` 单行提示 | 无残留监听、定时器或样式 |
| 自定义前端块扩展 / 异常 | `registerBlockRenderer(type, fn)` 渲染自定义块，抛错时隔离降级为告警条 | 不影响其他块或插件 | 返回 `dispose()` 清理句柄 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | WGS84 经纬度、状态/速度/停稳、只读路线试算、歧义消歧、安全拒绝、插件自定义 `edge.task_presentation.v1`、未知工具自动内省及恶意载荷（`javascript:` URL、超限列表） | 后端全部输出合法 `edge.task_presentation.v1` JSON；恶意 URL 拦截、超限裁剪、未知工具自动生成指标/量表/表格块、缺失字段不编造；路线试算在 3D/2D 渲染琥珀金虚线轨迹且零运动 | `tests/test_task_presentation.py`、`tests/console_task_result_workbench.test.mjs`、`tests/system/prelaunch_field_browser.mjs` | **PASS**（`test_task_presentation.py` 5/5 PASS + `test_package_boundaries.py` 2/2 PASS；Edge 158 外场 LAS 实测 `NL01` 状态卡、`NL02` WGS84 卡与真实 API `task.presentation`、`NL03` 3D/2D 琥珀金试算路线、`NL18` 3 候选消歧卡与 8 类无法完成边界卡全通过；原件见 `artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/006-nl01-status-card.png`、`020-nl02-gnss-card.png`、`025-nl03-route-preview-3d.png`、`027-nl03-route-preview-2d.png`、`488-nl18-ambiguous-card.png`） |
| AC-2 | 前端 `task-result-workbench@2.0.0` 动态渲染 10 类块、`registerBlockRenderer` 扩展与故障隔离、`JSON` 协议视图、只读禁用与热卸载 | 符合 `console_plugin_host.test.mjs` 边界与 `console_theme_tokens.py check`；卸载清空插槽与预览叠图；浅色/深色双主题视觉清晰 | `tests/console_plugin_host.test.mjs`、`tests/console_task_result_workbench.test.mjs`、`scripts/console_theme_tokens.py check` | **PASS**（`console theme tokens consistent`，`console_task_result_workbench.test.mjs` 7/7 PASS，全量 `node --test tests/*.test.mjs` **83 / 83 PASS**，浅/深双主题多块截图见 [sdd093-dynamic-blocks-light.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/sdd093-dynamic-blocks-light.png) 与 [sdd093-dynamic-blocks-dark.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/sdd093-dynamic-blocks-dark.png)，实时协议视图见 [500-ui-dynamic-presentation-json.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/500-ui-dynamic-presentation-json.png)） |
| AC-3 | 原有 `#monitor-task-banner` 消费者、全部既有前端测试与真实外场 LAS 32 项端到端验收 | 旧契约 100% 兼容，17/17 插件挂载、`0` 宿主错误、`0` JS/Console 错误 | `node --test tests/*.test.mjs`、`tests/system/prelaunch_field_las_site.py` | **PASS**（Edge 158 真实外场 LAS **32 / 32 PASS**：19/19 NL + 13/13 UI，交付视频 [prelaunch-field-console-acceptance.mp4](../../artifacts/verification/prelaunch-field-20261207/prelaunch-field-console-acceptance.mp4) `100.21 s` / `547` 帧） |

## 迁移与回退

### 外场复核验收（2.2.0）

| 条款 | 输入及预期 |
|---|---|
| AC-4 运动证据 | 已发意图、未取得网关收据、或部分成功的多步任务发生异常时保留原 operation 并提示核对。缺证据的步骤不能产生零运动结论，提供者自定义卡片不能覆盖账本恢复状态。状态卡仅使用该步骤同一份回执的速度，历史查询不从当前样本补值。物理步骤具有与本任务、工具和运动段一致的独立网关见证方可显示该段已核验。当前停稳还要求新鲜的双分量低速读数、控制权心跳明确空闲且无冲突。旧读取晚于新读取完成，或任务切换阶段后才返回时，不得覆盖当前回执。 |
| AC-5 实体与路线 | 同名候选保留地图、修订、规范实体 ID 和标签。未经确认、信息缺失、不同源的候选仅显示。试算路线带地图 ID、修订和帧，经当前发布图核对后才能绘制；地图换版、发布查询不可用、同任务撤回或替换路线时，2D 与 3D 同步撤线或更新。历史卡保留回执；旧选择交由 Survey 按原版本核验。 |
| AC-6 更新与能力 | 另一个控制台恢复同一暂停任务时，监控重新读取任务账本。能力示例显式取自站点工具目录，地图建议仅取已发布且已确认的实体；目录或地图不可用时不提供相关操作。插件卸载清除叠图、保留原任务。 |

- 前端：从 `console/web/plugins/manifest.json` 移除 `task-result-workbench` 条目即可热卸载并无损回退至原 `#monitor-task-banner` 单行提示。
- 后端：`task.presentation` 为 HTTP 视图层纯派生字段，不改变 SQLite 任务账本结构，可直接移除且零迁移成本。

## 变更记录

- 2026-12-07 立项与 v1.0.0 落地：实现 `task-result-workbench@1.0.0` 热插拔工作台与 3D/2D 琥珀金试算路线叠图；修复首轮真机视口核验发现的 `map.js` 标牌宽度引用（`w`）、`#monitor` 网格跨列全宽 4 列横排排版与主按钮 `--on-brand` 高对比度白字。
- 2026-12-07 升级至 v2.0.0（合并原 SDD-093）：新增标准库契约 `edge_contracts/task_presentation.py`（`edge.task_presentation.v1`）并接入 `agent/service.py` HTTP 响应边界；将工作台升级为 10 类声明式动态块渲染引擎，支持插件直出协议 JSON、未知工具自动证据内省、前端 `registerBlockRenderer` 扩展与故障隔离及 `JSON` 协议视图。
- 2026-12-07 无法完成任务的优雅前端呈现与仿真全链路实测：完善 `edge_contracts/task_presentation.py` 与 `console/web/task-result-workbench.js` 的 `boundary` 结构化卡片（2 步安全护栏流水线 + 3 列诊断网格 + 本机已就绪能力示例芯片 + 「修改指令重试」/「下发全新任务」，移除规划期拒绝任务的误导性「暂停任务」按钮）；在 `console/web/interaction-center.js` 抑制规划期零运动拒绝的冗余顶部 HIL 告警条并修复 `console/web/interaction-center.css` 顶栏告警徽章同色不可读缺陷。在 Edge 158 真实外场 LAS 仿真中新增 8 类无法完成任务实测（`去东侧大门录音并识别车牌号`、`把1号消防栓的阀门拧开喷水`、`帮我买一杯咖啡送到工位`、`今天杭州天气怎么样？` 等），**32 / 32 PASS**（`0` 运动误派发、`0` JS/Console 错误），关键帧原件见 [496-nl18-uncompletable-missing-cap.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/496-nl18-uncompletable-missing-cap.png)、[504-nl18-uncompletable-out-of-scope.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/504-nl18-uncompletable-out-of-scope.png) 与 [514-ui-dynamic-presentation-blocks.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/514-ui-dynamic-presentation-blocks.png)。
- 2026-12-08 升级至 `task-result-workbench@2.1.0` 并收紧展示层事实归属（修复 4 项复审缺陷）：
  1. **已派发/回执超时绝不展示为零运动（P1）**：`edge_contracts/task_presentation.py` 与 `console/web/task-result-workbench.js` 新增 `_motion_dispatch_status` / `motionDispatchStatus`，仅在明确证明未派发运动时才渲染 `boundary` / `zero_motion=True`；`edge_contracts/errors.py`（`remote_failure`）与 `agent/kernel/worker.py` 在提供者返回 `BLOCKED` 时保留其 `evidence`（含 `motion_dispatched`、`map_ref`、`destination.candidates`）并写 `step.status="BLOCKED"`；`RECOVERY_REQUIRED` 或已派发但回执超时的运动任务渲染 `recovery_required` / `motion_fault`（`zero_motion=False`）并引导核对原操作 ID 与原运动面板；
  2. **禁止跨时刻拼接速度合成停稳（P1）**：移除前端与后端将状态回执线速与另一时刻 `snapshot.sources.odom` 角速拼接的逻辑；`agent/service.py` 在同帧 `Odometry` 补充 `yaw_rate`；单帧采样明确标注「单帧静止读数（仅本次采样）」或「角速未上报（未判定停稳）」，将「控制器见证停稳」严格留给控制器 `stop_witness`；
  3. **同名候选按钮保留服务端实体绑定（P2）**：`edge_contracts/task_presentation.py`、`console/web/task-result-workbench.js` 与 `console/web/app.js` 完整透传并预填 `{entity_id, label, map_id, map_revision}` 实体绑定；
  4. **消除契约层硬编码能力与地点**：移除写死的「本机当前已就绪能力」与「前往中心开阔广场」，改为仅从实时能力目录（`agent/service.py` `registry()` / Console `/agent/capabilities`）与已发布地图确认实体动态派生建议芯片，缺失上下文时不虚构。复测：`python -m unittest tests.test_task_presentation tests.test_package_boundaries -v`、`node --test tests/*.test.mjs`、`python scripts/console_theme_tokens.py check`、`python scripts/check_sdd.py --base main`。
工作台将提供者的失败证据关联到原操作。仅当已绑定的工具响应含一致的 `operation_id` 和终态，才可把返回的候选或零运动事实写入该步骤。传输异常、未绑定的 HTTP 错误和其他操作的回执保留诊断，不作为本单已停稳或未派发的依据。

- `task-result-workbench@2.2.0` 外场复核。基线 `b6392f8` 与工作树升级合并后，在 Windows、Node 22.23.4 与项目签名 Python 上执行 `node --test tests/*.test.mjs`（87/87）、`python -m unittest discover -s tests -p test_task_presentation.py -v`（9/9）和同入口的 `test_package_boundaries.py`（2/2）。主题令牌检查、SDD 检查与 `git diff --check` 通过。
  - AC-4 在历史状态卡叠加新的里程计、只有角速、空停稳见证、已有运动操作却收到零运动卡片时，显示原采样与原操作。任务的零派发说明只适用于该任务。倒序的两次同任务读取在旧代码上将第二段覆盖回第一段；过期控制权伴随其它 holder 时，旧代码错误给出 stopped。两项使用真实刷新函数复现并修复，独立网关见证仍可单独读取。
  - AC-5 同名候选按钮的实体、地图与修订来自确认记录；候选嵌套来源冲突时禁用。Node 使用实际工作台宿主和驾驶舱渲染入口，检查同任务替换路径、撤线、换版、坐标帧不符、发布查询缺失和 ROS 路径优先级。
  - AC-6 使用应用真实刷新回调复测 PAUSED、BLOCKED、RECOVERY_REQUIRED 的另端恢复和旧请求竞态。推荐依据 15 秒内的工具目录、有效 RTK 观测和 Survey 的当前发布地图；订阅端按独立时效清除旧建议与路线。上述 Node 用例运行在 DOM 沙箱中，板端热负载、GNSS 实际固定解、地图配准与真实制动另行采集。
  - 回退可移除工作台清单条目使用原单行任务提示。恢复旧版时成套还原 HTTP 展示派生器、浏览器入口与插件清单及资源，重新加载页面；Agent 任务账本和 Survey 操作身份不做数据迁移。同页面 ES 模块版本更新见 SDD-086 的实际动态导入测试。
- **2026-12-08（P1-3 暂停停稳见证对齐，`task-result-workbench@2.3.1`）**：`console/web/app.js` 在 `syncMonitorTaskBanner()` 中将权威 `describeTaskMotionState(taskRecord, liveOk ? displayed() : null, motionMission)` 计算的 `motionInfo` 同步传入 `ui.task-result-workbench`；`console/web/task-result-workbench.js` 对 `state === 'PAUSED'` 的运动任务增加停稳见证守卫（Truth Guard 4），确保在单帧 `v=0,w=0` 无网关见证、缺角速度 `w`、里程计过期、控制权仍被占用或旧回执晚到等全部 5 类反例下，工作台绝不提前宣称“已停稳”，并与原运动面板共享唯一权威结论及 `operation_id` / `legId`。复测入口：`node --test tests/console_task_result_workbench.test.mjs tests/console_motion_and_atlas.test.mjs`。
