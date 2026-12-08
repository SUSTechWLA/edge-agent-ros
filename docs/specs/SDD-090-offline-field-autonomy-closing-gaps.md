# SDD-090 真实场地离线自主导航闭环补齐（询问/试算/执行分离、自建图多实例重用、运动停稳回执、叠图与换版容错）

<!-- 先读 ../plugin-development.md 与 ../../AGENTS.md。 -->

## 背景与价值

当前 `main`（`v1.1.1` + `SDD-074..089`）已具备任务账本、唯一 `operation_id`、后置独立见证、声明式 0-LLM Skill 工作流、多传感器外参标定与 Orin NX 边缘合并部署基础。但在面向下一阶段核心目标——**“一台车在真实场地断网重启后，仍能理解常用指令、走到正确的同类设施、向操作员准确解释为什么停下并复用自己建的地图”**——的源码与原件交叉复核中，定位到 6 处具体工程断点：

1. **询问、路线试算与物理执行边界混淆**：`plugins/skills/semantic-navigation.skill.json` 的 `nav.gnss_target` 使用无动作词约束的 `search` 匹配 `(?:经纬度|gps|wgs84)`，导致只读提问 `查一下当前经纬度` 被规划为带运动副作用的 `navigate_survey_place`；同时缺少 `去这里怎么走` 的只读路线试算路径与 `去这里，到了以后报告状态` 的确定性双步组合。
2. **自建图 → 保存 → 重启 → 多实例按名称导航存在断链**：`exploration/survey_session.py` 日常 `update_semantic` 对同名异处观测仅按 `label` 过滤基线，未开启 `multi_instance=True`，导致两处同名设施（如两个“消防栓”）长期停留在 `proposed / ambiguous_location`；`publish` 亦未随地图写入 `scene_graph.json`，导致重启后无法对自建地图执行“最近的”“所有的”“指定编号的”消歧导航，且导航回执缺少完整的观测来源摘要。
3. **界面暂停提示过度承诺物理停稳，且弱网丢失响应会丢失待确认任务 ID**：`console/web/interaction-center.js` 将通用暂停提示为“任务已安全暂停”，未区分“已停止派发新步骤”“正在停车／仍在移动”与“已观测停稳（含原 `operation_id`、速度、采样时间）”；`console/web/app.js` 在收到 `POST /agent/tasks` 成功响应后才写 `localStorage`，若后端已受理而响应因弱网丢失，刷新重提会产生新任务 ID。
4. **桌面监控首页提交导航跳离地图、同名实时观测被去重吞没、点选丢失实体 ID、叠图仅校验格子总数**：`app.js` 在 `#monitor` 下发任务后强制跳转 `#sessions`；`monitor-roam-atlas.js` 按 `label` 去重实时观测导致两扇同名门只显示一扇，点选生成任务仅传纯文本丢失 `entity_id` 与 `map_revision`，且 `resolveRoamField` 仅比较 `pub.risk.length === grid.cells.length`，允许 `map` 系 `4×1` 代价层错误叠到 `odom` 系 `2×2` 栅格上。
5. **合并进程换版绕过新提供者、本地调用无超时、WAL 写失败污染内存摘要、C++ Supervisor 凭 HTTP 200 误判成功**：`survey_session.py` 的 `_INPROCESS_ENDPOINTS` 仅按 URL 索引，同一地址换版至 `v2` 后账本记 `v2` 却仍调用进程内 `v1` 且无超时保护；`exploration/checkpoint.py` 在 SQLite 事务提交前提前更新 `_row_digests`，写盘失败后同实例重试会跳过落盘；`src/edge_core/src/agent_supervisor.hpp` 对外部复合规划器仅凭 `HTTP 200` 即写入 `SUCCEEDED`。
6. **离线设施检测缺省为空、`public_scope_service` 强绑云端模型名、板端压测门槛缺少自动核验器**：`perception/semantic_local_bridge.py` 仅有空视觉后端；`exploration/public_scope_service.py` 硬编码 `deepseek-flash` 阻碍离线本地模型回执接入；`SDD-085` 压测原件需由自动门槛评估器统一核对 `/scan` 频率、CPU 降幅、分类错误计数及 `tegrastats` 功耗热状态口径。

**本次交付**：在保持现有双轨插件架构、包单向依赖边界与 0-LLM 确定性优先原则的前提下，逐项修复上述 6 处断点并交付确定性契约与消费者回归测试。

**本次明确不解决**：不在无真机连接の開発机环境伪造新的实车行驶里程或 `tegrastats` 实采日志；整车同时运行 `FAST-LIVO2`、视觉推理、驾驶舱与真实走廊行驶的长跑实测列为待验范围。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用既有声明式 Skill（`plugins/skills/semantic-navigation.skill.json` `v1.4.0`）、硬件自主只读 Tool（新增 `capabilities/hardware-autonomy/tools/preview-survey-place.json` → `POST :8139/preview`）、`Survey` 地图发布与场景图契约、`VisualDetectorBackend` 离线提供者接口、`Console` 既有任务与六层地图模块，以及 `analysis/orin_benchmark_gate.py` 离线验收评估器。 |
| Definition | 1) **意图四分流**：只读位置/经纬度询问 → `status`（或 `nav_locate`）；只读路线试算（“去X怎么走 / 预览去X的路线”）→ `preview_survey_route`（`effect="read"`，未安装时以 `planner.route_preview_only` 拒绝运动派发）；明确运动指令 → `navigate_survey_place`；“去X，到了以后报告状态” → `[navigate_survey_place, status]`（全程 0-LLM）。<br/>2) **自建图多实例契约**：`Survey.update_semantic` 默认启用 `multi_instance=True` 并按 `(label, point<=0.45m)` 过滤同实例近距帧，`publish` / `publish_sealed_window` 同步持久化 `scene_graph.json`；`resolve_scene_query` 支持 `[#entity_id]` / 显式 `entity_id`、“最近的”、“所有的”与区域/编号限定，回执完整保留 `entity_id`、`zone`、`zone_label`、`entrance_pose`、`map_ref`、`source_kind`、`evidence_ref` 与 `observation_sources`。<br/>3) **同屏运动停稳回执与待确认任务对账**：`describeTaskMotionState(task, live)` 独立输出 `dispatchState`（是否停止派发新步骤）与 `motionState`（`stopped` / `stopping` / `unknown`，绑定原 `operation_id`、实测线速度/角速度与采样时间）；`edge-pending-task` 在请求发出前落盘，重连优先按原 ID 查询对账。<br/>4) **地图叠图与实体身份绑定**：`isRoamOverlayCompatible(pub, grid, missionGrid)` 强校验 `stale === false`、`frame`、`width`、`height`、`resolution` 与 `origin`；实时观测按 `entity_id` 或 `(label, 0.45m 空间簇)` 保守去重；点选实体生成任务时携带 `[#entity_id]` 与 `data-entity-id` / `data-map-revision`，在 `#monitor` 提交任务保留当前地图视角。<br/>5) **换版、超时、WAL 与 C++ 终态**：`register_inprocess_endpoints` 记录提供者 `(plugin_id, plugin_version, binding)` 身份并在描述符换版时自动切回 HTTP，本地调用施加有界超时；`SessionWalStore.save` 仅在 SQLite 事务提交成功后更新 `_row_digests` 与 `_terminal_seen`；`AgentSupervisor` 校验响应 JSON 的 `state` 与 `verified` 字段并对齐查询/试算拦截。<br/>6) **离线感知与压测门禁**：新增 `OfflineFacilitySignBackend`（纯确定性相机内参+深度反投影与 SHA-256 证据摘要）；`public_scope_service.infer` 支持 `EDGE_PUBLIC_SCOPE_MODELS` 本地模型白名单（默认兼容 `deepseek-flash`）；新增 `analysis/orin_benchmark_gate.py` 自动评估压测 JSON 与 `tegrastats` 样本。 |
| Provider | `agent/planning.py`、`plugins/skills/semantic-navigation.skill.json`（`1.4.0`）、`edge_contracts/scene_graph.py`、`exploration/survey_semantic.py`、`exploration/survey_session.py`、`exploration/survey_service.py`、`exploration/checkpoint.py`、`exploration/public_scope_service.py`、`perception/semantic_local_bridge.py`、`src/edge_core/src/agent_supervisor.hpp`、`console/web/app.js`、`console/web/interaction-center.js`、`console/web/monitor-roam-atlas.js`、`analysis/orin_benchmark_gate.py`。 |
| Consumer | `Agent` 任务执行器、`:8139` `Survey` 消费者、`Console` 桌面观测台操作员、`C++20 edge_agent_supervisor`、板端压测验收流水线。 |
| 状态所有者 | `Agent` SQLite `tasks.db` 仍为语言任务终态与 `PAUSED` 权威所有者；`MapStore`（`map-catalog.sqlite` + 不可变修订目录）持有已发布地图与 `scene_graph.json`；`SessionWalStore` 持有探索/导航会话持久状态；`edge_core` 持有底盘物理控制权与停稳见证；前端 `localStorage['edge-pending-task']` 仅持有客户端幂等重投草稿。 |
| 上下文与证据 | 保留 `task_id`、`trace_id`、`operation_id`、`map_ref`（`id/revision/frame/digest`）及传感器观测 `source_id/source_kind/evidence_ref`；全部新增规划、路线试算、自建图消歧与离线检测均为 **0-LLM 确定性逻辑**，不新增任何 LLM 调用路径（符合 `SDD-074`）。 |
| 宿主变更 | `edge_contracts/scene_graph.py` 为零外部依赖纯标准库增量扩展；`agent/kernel/` 零修改，`test_package_boundaries.py` 保持零违规。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | `semantic_navigation` `1.4.0` 随 `plugins/skills/` 热加载生效；`preview_survey_route` 按站点清单选装。 | 已冻结步骤计划保持原 `version` 与 `binding` 不变。 | `GET /agent/skills` 可见更新后的 `1.4.0` 与摘要。 |
| 依赖缺失 / 冲突 / 断连 | 未安装 `preview_survey_route` 时，“去X怎么走”明确拒绝运动派发（`planner.route_preview_only`）；断网离线时本地状态、自建图导航与 `OfflineFacilitySignBackend` 正常闭环。 | 弱网响应丢失时客户端保留 `edge-pending-task`，恢复连接先查原任务，绝不重复建单。 | 断网不触发未授权动作，不阻塞本地确定性任务。 |
| draining / 卸载 | 服务进入 `draining` 时，`Survey.service` 通过 `ServiceSnapshot` 拒绝无绑定新请求。 | 已绑定旧 binding 的调用继续校验快照一致性。 | 目录快照与提供者身份双重校验。 |
| 换版 / 旧 binding | 同一 URL 下的提供者升级至 `v2`（`plugin_version` 或 `binding` 变化）时，自动绕过旧进程内函数并走新版 HTTP 端点。 | 在途调用期间若 `binding` 突变，抛出 `provider_binding_changed` 安全中断并核对原移动。 | 消除“账本记 `v2`、实际跑 `v1`”的版本错位。 |
| 超时 / 崩溃 / 重启 | 进程内慢调用超过 `timeout` 时抛出 `TimeoutError`；SQLite 写盘失败不污染 `_row_digests`，下轮重试完整补写。 | 重启后 `Survey` 从 `SessionWalStore` 与 `MapStore` 完整恢复自建图与 `scene_graph.json`，可立即按“最近/全部/指定编号”导航。 | 有界线程池隔离超时调用，WAL 事务保证原子性。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 硬件站点工具集输入四类指令：①`我在哪` / `查一下当前经纬度`；②`去大厅怎么走`（安装与未安装 `preview_survey_route` 两种目录）；③`去大厅` / `前往北纬31.2801,东经121.5002`；④`去大厅，到了以后报告状态` | ① 生成只读 `status` 步骤；② 安装时生成只读 `preview_survey_route` 并返回路线与入口，未安装时明确 `Refused(planner.route_preview_only)` 零运动步骤；③ 生成 `navigate_survey_place`；④ 0-LLM 生成 `[navigate_survey_place, status]` 两步计划 | `tests/test_sdd090_offline_field_autonomy.py`、`tests/test_skill_workflows.py` | 通过（0-LLM 四分流及未安装试算工具零运动拦截全部通过） |
| AC-2 | 常规 `Survey` 采集走廊内两处同名“消防栓”（东侧/西侧，各两份独立视角观测 + 动态行人干扰）→ 发布保存 → 销毁进程并重启 `Survey` → 断网依次执行“去最近的消防栓”“巡检所有消防栓”“去指定编号 `[#ent-...]` 的消防栓” | 动态行人被拒绝入图；两处消防栓均确认为 `confirmed` 并落盘 `scene_graph.json`；重启后三条自然语言指令全部精确命中对应实体，导航回执完整包含 `entity_id`、`zone_label`、`entrance_pose`、`map_ref` 与 `observation_sources` | `tests/test_sdd090_offline_field_autonomy.py` | 通过（自建图→保存→重启→最近/全部/指定编号导航及回执溯源全链路验证通过） |
| AC-3 | ① 导航任务处于 `PAUSED` 时分别注入静止里程计、减速中里程计与过期里程计；② `POST /agent/tasks` 网络中断丢失响应后刷新重连（后端已落盘 vs 后端未收到两种分支） | ① 同屏独立输出“已停止派发新步骤”与物理运动状态（仅新鲜零速显示“已观测停稳”并附 `operation_id`/速度/时间）；② 已落盘时恢复原任务不重生 ID，未收到时复用原待确认 ID 重提 | `tests/console_motion_and_atlas.test.mjs`、`tests/console_task_dialog.test.mjs` | 通过（三态停稳回执与弱网 `edge-pending-task` 双分支恢复全部通过） |
| AC-4 | ① `map` 系 `4×1` 代价层叠向 `odom` 系 `2×2` 栅格，或过期 `stale=true` 代价层叠图；② 两扇同名“玻璃门”实时观测输入；③ 点选其中一扇门生成任务并在 `#monitor` 提交 | ① 非兼容或过期代价层被拒绝并安全回退本地几何净空层；② 两扇同名门同时保留且各自可选；③ 点选携带 `[#entity_id]` 与 `map_revision`，`#monitor` 提交不跳转离开地图页 | `tests/console_motion_and_atlas.test.mjs`、`tests/map_semantic_workbench.test.mjs` | 通过（异构尺寸/坐标系/过期叠图拦截、同名双实例保留与地图原位提交全部通过） |
| AC-5 | ① 同地址提供者描述符从 `v1` 换版为 `v2`；② 进程内处理函数超时阻塞；③ `SessionWalStore` SQLite 写锁失败后原样重试；④ `AgentSupervisor` 收到外部规划器未核验的 `HTTP 200` | ① 自动切至 `v2` HTTP 提供者，不再误调旧 `v1` 本地函数；② 按声明 `timeout` 抛出 `TimeoutError`；③ 重试成功落盘不丢更新；④ C++ 监督器拒绝将无 `verified:true` 的 `HTTP 200` 记为 `SUCCEEDED` | `tests/test_sdd090_offline_field_autonomy.py` | 通过（换版交接、超时隔离、WAL 失败重试补写与 C++ 终态源码/逻辑契约全部通过） |
| AC-6 | ① 断网下 `OfflineFacilitySignBackend` 多视角检测设施并对遮挡未知通道保持 `unknown`；② `public_scope_service.infer` 校验本地模型白名单；③ `orin_benchmark_gate` 核验 `round2-optimized-final.json` 与 `tegrastats` 样本 | ① 离线产出带 SHA-256 证据的静态设施观测且未知栅格零放行；② 默认保持 `deepseek-flash` 兼容并支持配置离线模型；③ 自动识别 `/scan=4.98Hz`、CPU `-66.1%`（未达 `-70%` 门限）及 `errors=150` 未分类告警 | `tests/test_sdd090_offline_field_autonomy.py`、`tests/test_public_scope.py` | 通过（离线设施感知、本地模型白名单与压测原始数据自动门禁核验全部通过） |

## 迁移与回退

- **部署与升级**：随 `main` 合入后通过 `python3 scripts/release_robot.py <commit>` 单向生成 `deploy/robot`（严禁手改 `deploy/robot`）。已有 SQLite 账本（`tasks.db`、`map-catalog.sqlite`、`sessions.wal.sqlite3`）零表结构破坏性变更，旧地图无 `scene_graph.json` 时仍保持原有精确名称解析行为。
- **一键回退**：若现场需回退，恢复上一版 `robot/v*` 标签镜像与配置；客户端 `edge-pending-task` 为纯可选本地键，旧前端与旧提供者均可无缝读取既有任务与地图产物。

## 变更记录

- 2026-12-07：立项并完成 SDD-090 实现与回归验证。系统性解决 Codex 评估指出的询问/试算/执行分离、自建图多实例保存重启导航、同屏物理停稳回执与弱网待确认任务 ID 持久化、六层地图叠图几何/坐标系/时效校验与多实例点选绑定、合并进程换版/超时/WAL 事务缓存一致性及 C++ Supervisor 终态核验、离线设施视觉后端与板端压测自动门禁核验器，并同步更新 `tests/test_selection.py` 选测矩阵。待验范围：LingAo + Orin NX 实车连接状态下的走廊断网自建图、重启导航及 `tegrastats` 随车长跑实测。

### 第一阶段已知地图签收修订（2026-12-07）

本轮以同一仿真会话中的用户行为作为验收单位。此前 AC-1 至 AC-6 为模块覆盖，第一阶段以以下追加条款及独立运行原件为准。

语义导航 Skill 1.4.0 在物理工具匹配前识别路线、距离、耗时和可达性询问。显式查询经纬度时，Agent 从站点只读 RTK 快照读取 WGS84 经纬度、来源和接收年龄。默认读取本机 Console 的 `/api/live-sensor-frame?sensor=rtk`，可用 `EDGE_RTK_FRAME_URL` 指向已配置站点的同契约服务。未定位、过期或服务不可用时返回 `tool.gnss_unavailable`。普通位置查询保留原里程计契约。

[路线问询语料](../../tests/fixtures/sdd090-route-questions.json)共 35 条。Python 的两个移动匹配式、直达 Skill、站点直达查询及规划入口使用同一组样本，核对有只读预览时传入的地点及无预览时的拒绝码。SDD-051 的具身试算仍按站点注册的双引用只读契约绑定本体和目的地。明确要求地理坐标的状态步骤验证来源、时效、定位质量及经纬度范围，外部状态工具也执行相同检查。仅目的地包含经纬度且到达后要求普通状态时读取里程计。

嵌入式宿主 1.3.0 在启动时冻结本地处理函数的清单身份。缺身份、清单换版或显式 `EDGE_DISABLE_INPROCESS_PROVIDERS=1` 时按当前公开 HTTP 契约调用。每个进程内端点独享一个限时调用槽；调用方超时后，后台函数可能继续运行，原 operation 用于核对结果。宿主换版须交接在途操作并保留原账本。板级性能审计需要完整的热、功耗及错误计数记录。

可选 C++ 监督器持久化运动工具步骤并按原 operation 向 Survey 派发，支持无模型的到达后再查询状态。结构化地图实体绑定在该入口拒绝，已配置的 Python Agent 支持此类绑定。[原生四类意图与拒绝回执](../../artifacts/verification/sdd090-known-map/native.json)来自隔离 Linux x86_64 容器的真实编译程序和 Survey 准入检查，传感读数与到达结果由测试提供。复测入口为 `tests/system/sdd090_native_intents.py <编译出的 edge_agent_supervisor> --output <结果路径>`。

原生回归在只读预览可用、缺失、清单声明有副作用的三个环境运行 116 个任务。35 条预览各调用一次只读工具，缺失和声明有副作用的环境分别拒绝全部 35 条且无工具调用。5 次显式导航覆盖普通目的地、地理目的地及到达后所需的普通或地理状态。

| AC | 成功与失败判据 |
|---|---|
| K1 意图 | 距离、耗时、可达性和路线疑问只提交只读试算，缺该工具以 planner.route_preview_only 拒绝。显式经纬度查询只返回有效地理观测或注明不可用。常规导航及到达后汇报全程零模型调用。 |
| K2 试算起点 | 只有新鲜有限位姿及同帧或已核验配准才生成路线；缺位姿、时钟过期、异帧拒绝，定位恢复后可以重试。 |
| K3 地图绑定 | 点选只接受已确认的规范实体和地图修订。客户端把 entity_binding 的 entity_id、label、map_id、map_revision 随任务提交；Agent 持久化并关联工具操作。Survey 在建单、解析与派发前核对当前地图及精确实体，换版或实体不符须 BLOCKED 且零新运动。普通文本及历史任务仍可使用。 |
| K4 幂等与暂停 | 丢失提交响应、刷新遇 503、重连及人工重提均对账原 ID。调度、实测双分量速度、原操作停稳见证分别展示，缺项未知；单帧零速不生成停稳见证。 |
| K5 多目标与隔离 | 同帧不同检测能同时入图；重放同一检测不增加独立视角。离线视觉需要源图像摘要与采样时间。无注册身份不得借用请求 binding；慢函数饱和时独立快速查询仍能完成。 |
| K6 连续仿真 | 同一前端、Agent HTTP 账本、Survey 与仿真运动链完成问距、定位故障、换版拒绝、弱网接管、在途暂停、恢复与独立到达见证。两门两消防栓；保存原始任务、修订、实体、操作及运动计数。禁止测试写终点或核验标志。 |

工具提供者拥有运动及停稳事实；任务 ID、地图修订及见证不从 UI 文案推导。已接纳任务与原 operation 对账，退回前一版前先完成在途交接。版本、兼容及实际复测结果在本节追加。

K3 补充。地标页通过现有探索查询的 `view=published` 读取与导航准入相同的唯一已发布地图。旧单被拒绝后仍可重新点选当前地图。按 task_id 查询保留原任务证据；当前没有唯一地图时，发布图视图返回空 mission。

K5 慢调用隔离补充。用同步屏障确认八个独立慢端点均已进入提供者函数且未返回，再验证不同端点的快速请求与故障诊断能在 0.5 秒内取得结果。汇聚服务的 HTTP 执行槽和健康读取应分别有资源；在 Survey 持有写锁等待慢端点期间，状态查询返回最近成功持久化的轻量任务事实及时间，明确标注只读降级。需要完整发布地图或地面图的请求在锁争用时返回可重试的 503。此项测量限定于可阻塞 I/O，不对任意占满 CPU、内存或所有连接的负载承诺延迟。

2026-12-07 K5 复测在 Windows、PSF CPython 3.13.17 的回环网络运行。独立和合并宿主使用相同的 `SurveyProviderHTTP`，保留 8 个规划/地图槽、2 个语义查询槽和 2 个连接用于健康或诊断。旧的同端点串行超时样例仅占用一个执行槽。新回归用 Barrier 确认八个进程内函数同时阻塞，再用八个 Event 确认公开 HTTP 的八个规划/地图 handler 均进入，期间 Survey.tick 正持有写锁。健康 1.479 ms、诊断 1.223 ms、语义解析 1.322 ms、活动任务 40.697 ms、另一已受阻任务的诊断 61.187 ms。拥塞期间完整发布图及地面图读到可重试的 503。解除阻塞后查得活动请求数为零。[逐请求计时、路径与返回状态](../../artifacts/verification/sdd090-known-map/query-isolation.json)

复测入口为 `scripts/project-python.ps1 -B -m unittest discover -s tests -p test_sdd090_offline_field_autonomy.py -v`。设置 `SDD090_QUERY_ISOLATION_EVIDENCE` 为结果文件路径可保存本次计时。测试还覆盖 JSON 和 WAL 重启后首次读、写入失败、原任务选择、旧停稳见证隔离。工作台展示读取暂忙与上次保存时间，运动面板忽略降级响应中的见证。物理导航、板端性能和连接洪峰需另测。回退时先核对并交接在途 operation，再将宿主、Survey 和静态工作台恢复为上一个已签收版本，沿用原任务账本。旧版共用八个 HTTP 连接，锁争用期间的读取可能超时。

### 2026-12-07 · K1 至 K6 连续签收

第一阶段用同一站点和原始 SQLite 账本跑完五个阶段。标准 Agent 以语义导航 Skill 1.4.0、导航工具 6.2 与路线试算工具 1.1 完成桌面点选和执行。新增对真实浏览器重新输入、503 对账、未结算单帧零速、异步控制权释放的覆盖。现场相同运行方式可通过原任务/操作核对并回退配套组件。命令、每条 AC 对应的测试与未经实车验证的范围见[第一阶段签收报告](../testing/sdd090-known-map-acceptance.md)。[带源码摘要的五阶段原件](../../artifacts/verification/sdd090-known-map/acceptance.json)

### 2026-12-07 · 真实外场 3.32 亿点 LAS 全自然语言与全前端上线前验收（合并原 SDD-091）

#### 离线导航复审的追加 AC（2026-12-08）

- **K1a** Python Agent 与可选原生 Supervisor 对“开到东侧大门了吗”、历史到达疑问、要求先等人工确认的句子均返回可区分的受阻码，运动工具调用为零；带问号或省略标点同样适用。未授权的原子运动也不得通过备用模型计划执行。明确的同地点出发命令与到达后报告保持可用。
- **K1b** “去最近的灭火器有多远”进入只读路线试算；“操作灭火器灭火”仍须核对实际作业能力。
- **K3a** 使用已发布图谱核对完整设备号及目标名。验证同区域未知设施、缺失的十一号、真实存在的一号及十一号。在提供走廊图且已知起点时，就近或同类自动选取优先考虑有连通路线的端点，已知断连目标不得用直线距离参与就近派发；旧图无拓扑时继续由栅格路线服务复核。
- **版本与回退** 解析服务升级到 1.1.0；原在途 Survey 使用已经绑定的服务身份，新请求读取新版本。若回退则先完成或交接在途操作，再还原对应清单与代码。原生路由通过独立来源标识记录自己的执行身份。
- **实测记录** 同一已发布地图、真实规划及 Survey 工具入口、计数底盘的五条输入（到达询问、等待确认、区域内无该设施、编号不存在、明确前往大门）对应新增运动次数 0、0、0、0、1。测试入口为 `test_language_admission_through_survey_to_counted_rover`。原生签收用只读挂载源码的 Linux x86_64 容器重新编译 C++20 Supervisor，以三种试算工具清单执行 146 项。Windows 的十组 Python 专项收集 97 项，95 项通过，两项依赖 NumPy 的投影测试另在容器完整通过。上车行驶与板端制动本轮待验。

- 将原独立外场验收单 `SDD-091` 合并至本规格：使用源自真实外场扫描（`D:\project\外场模型\0.las..3.las`，3.32 亿点 / 11.29 GB）的完整 `56m×56m` 四分区/11 设施地图与 `80,144` 真彩 3D RGB 体素（`3,840` 点/帧真彩点云 + D435 真彩投影 + 真实 WGS84 RTK + 360° 光线投射），在无头 Edge `158.0.4370.45` 中通过真实 CDP 事件执行全量端到端验收（`tests/system/prelaunch_field_las_site.py` + `tests/system/prelaunch_field_browser.mjs`）。
- 本轮定位并修复 7 项生产缺陷：① `edge_contracts/scene_graph.py` 跨类编号冲突（`1号消防栓` vs `1号充电桩`）、`GATE-E/W` 字母数字 OCR、分区批量与分区名解析；② `plugins/skills/semantic-navigation.skill.json` 升版 `1.5.0`（多站逗号巡访、日常口语动词、英文指令与否定禁行守卫）；③ `agent/planning.py` 补齐口语状态/距离试算、先查状态再导航、前端推荐复合按钮、`planner.negated_motion` 与 `EDGE_INSPECT_MAX_COORD_M`；④ `exploration/survey_session.py` 多站切分与口语前后缀；⑤ `console/web/interaction-center.js` 取消非人工介入时的自动遮挡弹层；⑥ `console/web/app.css` 修复落点弹窗按钮挤压；⑦ `console/web/cockpit.js` 扩展外场 3D 视距与格网裁剪半径。
- 实测结果：**32 / 32 PASS**（19/19 多样化自然语言任务 / 33 条指令 + 13/13 前端功能模块与真实子页，`0` 碰撞，`0` JS/Console 错误）；交付物见 [上线前完整验收报告](../testing/sdd091-prelaunch-field-acceptance.md)、[browser-acceptance-report.json](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/browser-acceptance-report.json) 与 97.00s H.264 视频 [prelaunch-field-console-acceptance.mp4](../../artifacts/verification/prelaunch-field-20261207/prelaunch-field-console-acceptance.mp4)。
- **2026-12-08**：修复外场自然语言复审发现的 3 项零误动作 P1 缺陷及提供者运动事实回执：
  1. `agent/planning.py` 新增 `is_arrival_status_question()` 与非只读能力疑问句守卫，确保「开到东侧大门了吗？」等到达询问返回 `planner.arrival_status_unknown`（0 运动，不再派发导航或路线试算）；
  2. `edge_contracts/scene_graph.py` 扩展多字中文编号解析 `_parse_cn_number()` 与整数边界匹配（修复「巡检十一号消防栓」截断为 1 号误选 `FH-01`），并增加 `_residual_target_after_scope()` 阻止区域匹配吞掉未识别设施名（修复「前往连廊建筑区的图书馆」误选 `建筑连廊入口`）；
  3. `exploration/survey_session.py` 在 `finish()` 中显式落账 `evidence.motion_dispatched` 布尔事实以区分前置拦截与已派发运动。复测：`python -m unittest tests.test_sdd090_offline_field_autonomy tests.test_skill_workflows tests.planning_contract -v`。

### 2026-12-08 · 默认门禁与连续会话

默认 `planner` 阶段执行 SDD-090 的离线专项、场景导航及工作台协议测试。在同一个发布地图上分别提交“开到东侧大门了吗？”“前往连廊建筑区的图书馆”“巡检十一号消防栓”。每条都记录底盘提交数前后值，要求增量为零。地图有大门、区域入口及一号消防栓，但未登记图书馆或十一号消防栓。对照的合法目标须能派发。LAS 浏览器矩阵须再次记录这三个案例的独立计数。

五阶段验收保留一份任务账本。在第二个同名消防栓上，必须从结果卡真实点击、经弱网重读到恢复执行，逐项比对选择、HTTP 请求、持久任务、Survey 解析与到达回执的实体和地图修订。独立原生 Gateway 生成停车见证。默认 CI 同时运行全部前端契约，板端部署验证仅渲染配置。实际 Orin NX 的视觉链路、制动与整板负载另行记录。

复测在 12 月 8 日完成。三条反例在默认 planner 与真实浏览器 LAS 站点的独立运动计数均为零。五阶段最终到达误差 0.0426 m，LAS 矩阵 32/32 通过。[验收命令、受理边界与回退](../testing/sdd090-known-map-acceptance.md)

### 2026-12-08 · Orin NX 上车前整改（P1-1 至 P1-4 软件收口与板端门禁）

在 `main@6918104`（含 `SDD-094`）干净基线上，围绕实车放行前的四项阻塞（P1-1～P1-4）补齐全部可在开发机实现并验证的软件契约、静态预检、错误归因与自动化门禁，同时严格区分“开发机回环/桌面已验”与“须在 Orin NX 实板/LingAo 实车完成的现场项”。全程保持 0-LLM 确定性路由、零新包边界违规，严禁手改 `deploy/robot`。

| 编号 | 对应阻塞 | 稳定 AC 判据 | 验证入口 |
|---|---|---|---|
| **P1-1a** | 同版 ARM64 部署与恢复 | `scripts/robot.sh` 支持可选 `EDGE_HARDWARE_IMAGE_DIGEST`（`sha256:...`）校验（对照 `RepoDigests`/`Id`），并在 `orin preflight` 与 `orin start` 明确核验：镜像架构为 `linux/arm64`、源码修订 `org.opencontainers.image.revision == EDGE_REVISION`、`EDGE_HARDWARE_AUTONOMY_ACK=1`、6 个外部持久卷齐全，以及 `control-plane` 使用支持 `entity_binding` 的 Python Agent（显式阻断 `EDGE_USE_CPP_SUPERVISOR=1` 或将其静默降级为纯文本导航）。 | `tests/system/orin_deployment_contract.py` |
| **P1-1b** | 重启/回退账本对账 | 重启并重开同一 `tasks.db` + `survey-maps` + `sessions.json` 卷目录后，可完整读回原任务与 `entity_binding`、已发布地图修订，并按原 `operation_id` 对账，重复提交或唤醒不触发重复底盘派发。 | `tests/system/orin_deployment_contract.py`、`tests/test_orin_prelaunch_rectification.py` |
| **P1-2a** | 分任务类传感器前置矩阵 | `ros_adapter/graph_inspector.py::evaluate_ros_graph_readiness()` 输出结构化 `task_readiness` 矩阵，将 `known_map_read_query`、`known_map_navigation`、`gnss_wgs84_query` 与 `live_visual_facility_discovery` 的必需/可选传感器清晰拆离；不把 GNSS 或在线视觉检测误设为所有已知地图任务的前置条件；缺定位或 `odom/map` 配准失败时阻断试算与执行；GNSS 不可用时普通状态仍返回有来源且显式标明坐标系的局部坐标。 | `tests/test_orin_prelaunch_rectification.py`、`tests/test_hardware_autonomy_readiness.py` |
| **P1-2b** | 已有地图导航 vs 现场视觉入图溯源 | 成对验证：① 消费已有发布地图（无 GNSS、无在线视觉提供者，默认 `NullVisualBackend`）完成试算与导航；② 现场视觉入图经 `OfflineFacilitySignBackend` 串联 `stamp_s` + 64 位 `image_sha256` → 多视角确认 → 发布地图 `entity_id` / `map_id` / `map_revision`；缺失图像摘要或单视角未确认时仅保留为未入图候选，绝不冒充已确认实体。 | `tests/test_orin_prelaunch_rectification.py`、`tests/test_sdd090_offline_field_autonomy.py` |
| **P1-3a** | 暂停与停稳见证工作台对齐 | `console/web/app.js` 将权威 `describeTaskMotionState()` 产出的 `motionInfo` 传入 `task-result-workbench`；处于 `PAUSED` 的运动任务卡片在 5 类反例（单帧 `v=0,w=0` 无网关见证、缺角速度 `w`、里程计过期、控制权仍被占用、旧回执/跨段晚到）下绝不提前宣称“已停稳”，并与原运动面板展示一致的 `operation_id`、`legId` 与核验状态。 | `tests/console_task_result_workbench.test.mjs`、`tests/console_motion_and_atlas.test.mjs` |
| **P1-3b** | 实车低速制动与原操作见证审计 | 新增确定性实车制动/暂停回执审计器 `analysis/field_braking_witness.py`，强制核验受控低速运行记录中的 `task_id`、`operation_id`、`motion_operation_id`、控制权释放、双轴里程计、物理制动距离、Gateway 停车回执及恢复后到达结果，并拒绝全部 5 类反例。真实 LingAo 物理制动采集留作现场待验。 | `tests/test_orin_prelaunch_rectification.py` |
| **P1-4a** | 点云微包聚合与三段扫描频率诊断 | 修复 `edge_perception_node` 微包聚合器的周期翻倍与处理耗时死区叠加缺陷（抽离纯 C++20 `CloudCoalesceGate`）；`analysis/orin_benchmark_gate.py` 区分 `raw_lidar_hz`（上游驱动）与 `filtered_lidar_hz`（`/livox/front_filt`）及 `/scan` 三段频率，明确标注降频发生段。 | `src/edge_perception_cpp/test/perception_core_test.cpp`、`tests/test_orin_prelaunch_rectification.py` |
| **P1-4b** | 并发错误严审与板端压测采集工具 | 收紧 `analysis/orin_benchmark_gate.py` 的 `workload_error_accounting`：仅 `expected_refusal` 归类为预期边界拒绝，任何 `timeout`、`http_503_backpressure`、`resource_starvation`、`connection_error` 或 `unexpected_5xx` 均须明确判 `FAIL` 并输出分类明细；新增零依赖板端压测与 `tegrastats` 同窗采集 CLI `scripts/orin_nx_board_benchmark.py`。实机 Orin NX 全栈同窗跑分留作上板待验。 | `tests/test_orin_prelaunch_rectification.py`、`tests/test_sdd090_offline_field_autonomy.py` |

- **回退入口**：若上板部署需回退，先由运动所有者停稳并按原 `operation_id` 完成在途对账，随后还原上一版 `robot/v*` 镜像与原外部持久卷（`state`/`task-state`/`survey-maps`/`survey-state`/`model-journal`/`calibration-state`），无需迁移 SQLite 账本。
