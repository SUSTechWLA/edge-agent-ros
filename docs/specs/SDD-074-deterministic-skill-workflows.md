# SDD-074 声明式 Skill Workflow 沉淀与原子工具双轨编排

## 背景与价值

在实车（`LingAo + Orin NX`）与校园仿真闭环中，**传感器自主标定**、**空白区域自主探索建图**、**语义/拓扑长程导航**三类任务已经成为最高频的标准作业流。此前存在两个明显工程痛点：
1. **高频固定流程每步重复调用 LLM，延迟大且存在不确定性**：以 5 姿态自主标定为例，`feedback_plan()` 已通过确定性规则过滤出唯一合法的下一步原子工具，却仍在每一步无条件调用 `model_proposal`（`16–20` 次 LLM 往返，白白增加 `35–100+ s` 延迟，并偶发重复检查或选出次优视点）。
2. **缺少将成熟原子工具组合沉淀为可复用、可热插拔 Skill 的统一机制**：工程上希望把成熟流程沉淀为声明式 **Skill Workflow**（0 次或仅 1 次 LLM 入口），同时**完整保留底层原子工具**开放给 LLM 发现与自由组合，以便处理跨领域复合自然语言任务（如“先去东门查一下障碍，再回来标定前雷达”）。

**核心工程原则（确定性优先 / LLM 必要性原则）**：
- 凡是能通过确定性代码、状态机或声明式 Skill Workflow 解决的问题，**一律不走 LLM**；
- 调用 LLM 必须具备明确必要性（自由自然语言意图解析、跨领域复合原子工具编排、模糊语境消歧或未覆盖异常诊断）；
- 高频流程沉淀为 Skill Workflow（0-LLM 毫秒级执行），同时完整保留底层原子工具对 LLM 开放，做到“常规任务快且稳、复杂任务能泛化”。

**本次解决**：
- 在 `edge_contracts/` 定义纯标准库契约 `skill_workflow.v1`（声明式 `.skill.json` 清单格式、校验器、确定性候选打分与步骤选择器）；
- 在 `plugins/skills/` 沉淀三项内置高频 Skill：**传感器自主标定 (`sensor_calibration`)**、**自主探索建图 (`autonomous_exploration`)**、**语义与拓扑导航 (`semantic_navigation`)**；
- 在 `agent/skill_workflows.py` 与 `agent/planning.py` 接入热插拔 Skill 评估快路径，并在 `agent/service.py` 提供只读 `GET /agent/skills` 查询目录；
- 所有原子工具继续完整暴露在 `/agent/capabilities` 中；凡遇到未覆盖的异常、缺失运动权限或跨工具复合自然语言指令，自动无缝回退至 LLM 规划。

**本次不解决**：前端可视化拖拽编排 Skill 编辑器、跨多机分布式 Skill 同步，以及绕过 `edge_core` / `feedback_admission` 物理授权的直驱执行。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用 `agent/planning.py`（`build_plan` / `feedback_plan`）与 `plugins/skills/*.skill.json` 声明目录（支持 `EDGE_SKILL_DIR` 覆盖、支持 `EDGE_SKILL_WORKFLOWS=0` 一键关闭），新增只读观测端点 `GET /agent/skills` |
| Definition | `edge_contracts/skill_workflow.py`（仅标准库）：定义 `skill_workflow.v1` 清单契约，包含 `schema_version: 1`、`id`、`version`、`name`、`description`、`workflow_kind`（`feedback_workflow` \| `direct_workflow`）、`atomic_tools`、`goal`（`feedback_workflow` 绑定目标）、`priority`（有序确定性规则与 `option_ranking` 候选打分）、`patterns`（`direct_workflow` 确定性意图抽取与 `compound_block_pattern` 复合句拦截）与 `digest`（规范 JSON SHA-256） |
| Provider | 声明式清单目录 `plugins/skills/`（内置 `sensor-calibration.skill.json`、`autonomous-exploration.skill.json`、`semantic-navigation.skill.json`）+ `agent/skill_workflows.py` 热重载目录与评估器 |
| Consumer | `agent/planning.py`（在进入 `model_proposal` 前优先匹配已就绪 Skill，未命中或遇异常自动回退 LLM）、`agent/service.py`（暴露只读 `GET /agent/skills`） |
| 状态所有者 | 任务终态与步骤账本归 `agent`；物理预约冻结（`freeze_step`）、运动授权与幂等操作号归 `feedback_admission` / `physical_controller` / `edge_core`；Skill 清单本身无运行时私有状态、不绕过任何物理或写权限校验 |
| 上下文与证据 | 命中 Skill 选出的每一步保留完整 `operation_id`、`binding`、`version`、`physical_pin`、`verification`，在步骤与事件中如实标注 `provider = "skill/<id>@<version>"`、`feedback.skill = {id, version, digest, rule}`，并写入 `planner.skill_selected` 追踪事件；未命中时走原 `model_proposal` 路径 |
| 宿主变更 | `agent/planning.py` 增加 Skill 快路径前置钩子；`agent/service.py` 增加只读 `GET /agent/skills` 路由；不改动 `edge_core`、`edge_gateway` 与 `feedback_admission` 安全红线 |

### 三项内置沉淀 Skill 与原子工具开放边界

| Skill ID | 类型 | 沉淀的高频流程 | 复用的原子工具（同时全部对 LLM 开放） | 复合/异常任务兜底 |
|---|---|---|---|---|
| `sensor_calibration` | `feedback_workflow` | `sensor_calibration_status` → `inspect_calibration_view` → `record_board_sample` ↔ `plan_capture_views`（按 `fills_missing_side / new_rgb_cells / corridor_risk / clearance_margin_m` 确定性择优）→ `move_to_pose` / `adjust_calibration_board` → `fit_sensor_extrinsics` → `verify_sensor_extrinsics`（同步兼容相机内参标定与时间偏移标定子目标） | `sensor_calibration_status`, `inspect_calibration_view`, `plan_capture_views`, `move_to_pose`, `record_board_sample`, `adjust_calibration_board`, `fit_sensor_extrinsics`, `verify_sensor_extrinsics` | 缺失运动权限 (`unmet_requirement`)、目标冲突、未登记异常状态或用户主动指定 `EDGE_SKILL_WORKFLOWS=0` 时自动回退 LLM |
| `autonomous_exploration` | `direct_workflow` | “探索某区域并建图 / 开始自主探索建图 / 扫描区域建图” 0-LLM 直达编排 | `survey_area` | 含跨任务串联词（如“先探索再标定 / 然后去某处”）时自动放行给 LLM 组合原子工具 |
| `semantic_navigation` | `direct_workflow` | “前往/返回某地 / 顺逆时针绕建筑转一圈 / 遍历巡检某区域” 0-LLM 直达编排 | `navigate_survey_place`（不拦截显式坐标 `inspect` 与状态查询） | 含跨领域复合目标（如“去东门后再标定”）时自动放行给 LLM 组合原子工具 |

### 生命周期与旧行为

SDD-058 AC-15 增加可选直接工作流 `scan_session`。它只匹配用户明确说出的开始、暂停、继续或结束保存扫描，绑定 `manage_scan_session`。运动任务结束不触发封存。缺少此工具时，其余工作流沿用原能力。

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 热新增 `.skill.json` | 下一规划轮次按目录修改时间自动热加载生效，无需重启 `agent` | 已下发/在途步骤保持原 `operation_id`、`binding` 与 `physical_pin` | `GET /agent/skills` 返回最新 `digest` 与 `ready` 状态 |
| 缺少所需原子工具 / 卸载 Skill | 缺失必要原子工具的 Skill 标记 `ready=false` 自动跳过，请求平滑回退 LLM 或原本地规则 | 已冻结在途步骤不受影响 | `GET /agent/skills` 明确列出 `missing_tools` |
| 历史单测与 `model_request` 注入 | 当调用方显式注入 `model_request` 且未传 `use_skills=True` 时保持原 LLM 路径，100% 兼容既有 `test_feedback_planner.py` 等单测；生产环境（`model_request is None`）默认启用 Skill 快路径 | 原有任务账本与事件结构完全兼容 | `tests/test_feedback_planner.py`、`tests/test_skill_workflows.py` |
| 关闭或回退 | 设置环境变量 `EDGE_SKILL_WORKFLOWS=0` 或移除 `plugins/skills/*.skill.json` 即刻切回纯 LLM 逐步决策 | 不影响任何在途任务终态 | 无数据迁移 |

## 验收与证据

### 驻车观察公共通道和地点名称

SDD-058 的楼层探索按栅格和实时定位选段。房门内外是否属公共空间、可见门牌文字的具体含义，单靠可通行栅格无法辨认。`navigation.public_scope@1.0.1` 独立 Service 按需消费带来源的同步彩色、已配准深度、CameraInfo、地图代次和采样时的车体姿态。它只在新场景驻稳或区域证据过期时向显式配置的 DeepSeek Flash 视觉路线请求一幅缩小的 JPEG。模型返回可见公共地面和房间入口范围以及带像素的地点候选。边缘端复核全段足迹、深度、坐标变换、来源、驻稳、时效，几何避障及底盘租约仍由原所有者核验。不同视点的同址同名地点及可到达停靠点由既有多视角验证器确认。

AC-V1 图像请求只经固定观察角色和已配置服务商，按图像、标定、来源和模型回执追溯。AC-V2 同一场景复用短期观察，整段足迹超出可见范围、房门、陈旧观测或注册缺失时，回 `room_entry` 或 `unknown`。模型离线返回等待，保留地图。AC-V3 同一位置重复采样不能确认地标。AC-V4 消费者在请求前后校验目录 binding，撤回或 draining 后停车。服务重启清空空间观察，以新采样恢复。图像、深度仅驻内存，外发仅允许站点授权的彩色缩略图。请求记录保留摘要及上游身份。真实房门边界、反射、遮挡与两视角深度仍须实车验收。

### AC-6 配有反馈策略的工位受理直达 Skill

工位可在现有反馈策略的 `commissioned_direct_tools` 中登记工具名与部署清单 binding。缺省沿用原反馈规划。初次受理且无预约的新任务，只有在一项已登记的直达 Skill 完整匹配、其全部依赖均有相符许可、可用且未进入 draining 时，才可使用该 Skill 的原提案。适用接口为有 HTTP 提供者的 read/idempotent Tool。参数、效果、产物、验证与操作号沿用普通计划契约。工位无需为这条路径启用原生 ROS 控制客户端。匹配后的能力撤回或绑定变化应可定位到原工具，不应改投其他工具。

原反馈历史及物理意图继续同一反馈轮。已有普通计划及软件预约按原步骤、游标与操作号续办。没有明确直接匹配的复合请求仍由原工位的受限反馈规划处理。只读续办的原有权限检查继续生效。首装需要更新 Agent，此后已登记绑定的工具可按现有目录和策略热挂载。撤下对新操作生效，已发送操作仍按原操作号对账。验收覆盖首轮探索、歧义或复合指令、缺少依赖、清单更新或 draining、普通在途操作，以及反馈意图恢复。

反馈物理预约绑定整份反馈策略的原始字节。生产工位可在已结算时将 `commissioned_direct_tools` 设置为同目录的 JSON 文件名，文件内容为工具名与 binding 的映射，此后可单独原子替换该文件并保留反馈策略摘要。已配置空映射或已撤回绑定时，明确的直达任务会等待许可，涉及其他目标的反馈规划可继续运行。回退时先撤回直达工具，已发送操作按原 ID 结算后恢复宿主与原部署配置。

2026-12-03 隔离 ROS 验收。Agent 实际 Journal、普通规划器及 dispatch 回归 15 项通过，含匹配后撤下仍为 `PENDING` 且无 dispatch，在途撤下后以同一操作号验收、每轮合计仅一条 dispatch 事件。Skill、反馈、分层、选择器及原站标定回归 81 项通过。入口为 `tests/agent_verification_contract.py`、`tests/test_skill_workflows.py`、`tests/test_feedback_admission.py`。这些测试验证工具准入与对账，实车探索的覆盖范围、回起点及地图质量须由现场任务独立验收。

当机体能力下线且原任务已有受站点授权的锁车人工采样等待回执时，操作者可通过原任务的 retry 重新规划静止工作。历史回执须关联本任务最后一个已成功步骤和站点授权摘要，明确等待人员、要求退场，且该步骤没有物理预约。重规划保留原操作和游标。显式运动、未结物理操作及无有效证据的普通能力拒绝沿用既有语义。

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 加载 `plugins/skills/` 中 3 个内置 `.skill.json` 清单，验证 `skill_workflow.v1` 契约、SHA-256 摘要、缺失原子工具 `ready=false` 降级及热增删文件刷新 | 全部 3 个内置 Skill 校验通过、计算稳定 `digest`；移除必需原子工具后 `ready=false` 并列出 `missing_tools`；非法清单被拒绝且不影响其他合法 Skill | `tests/test_skill_workflows.py` | **通过**：3 项内置 Skill 校验通过、64 位 SHA-256 摘要稳定、缺失工具降级与热插拔目录隔离均通过 |
| AC-2 | `sensor_calibration` Skill 驱动完整 10+ 步自主标定状态机（初始查状态 → 摆板检查 → 采样 → 规划视点 → 按 `fills_missing_side` / `corridor_risk` 确定性择优 `move_to_pose` → 补采 → 人工补姿 → 拟合 → 独立留出验证），注入一个“一旦调用 LLM 即抛错”的断言桩 | 全程 **0 次 LLM 调用** 走完全部步骤；每步 `provider == "skill/sensor_calibration@1.0.0"` 且携带完整 `physical_pin`、`verification`、`feedback.skill` 证据；遇到 `unmet_requirement` 时按预期回退 LLM | `tests/test_skill_workflows.py` | **通过**：8 步完整闭环 `llm_calls = []`（`0` 次 LLM 调用），`move_to_pose` 确定性选中 `view.best_left_side`，缺运动权时按预期回退 LLM |
| AC-3 | `autonomous_exploration` 与 `semantic_navigation` Skill 处理常规探索/导航/绕楼自然语言请求（0 次 LLM），同时处理跨领域复合任务（如“先去教学楼门厅，再帮我标定相机”）与原子工具目录查询 | 常规探索/导航 0-LLM 命中对应 Skill；复合任务不被单个 Skill 截胡而交由 LLM 组合原子工具；`/agent/capabilities` 依然完整保留全部原子工具；`EDGE_SKILL_WORKFLOWS=0` 可一键关闭 | `tests/test_skill_workflows.py` | **通过**：探索/导航/绕楼 0-LLM 命中对应 Skill，跨领域复合句交由 LLM 并完整暴露全部原子工具，`EDGE_SKILL_WORKFLOWS=0` 开关有效 |
| AC-4 | 既有反馈规划器、包分层边界、测试选择器与文档门禁回归 | `test_feedback_planner.py`、`test_feedback_admission.py`、`test_package_boundaries.py`、`test_selection.py`、`repository_contract.py`、`check_sdd.py` 与 `git diff --check` 全部通过 | `python -m unittest ...` & `scripts/check_sdd.py` | **通过**：11 个测试模块共 `86/86` 全绿，`check_sdd.py --base HEAD` 与 `git diff --check` 零错误 |
| AC-5 | 实车与仿真故障注入闭环：全底盘人员锁、相机先验 3D ROI 四孔 `10×` 提速（含全点云回退与原始归档无损保留）及远距/偏心靶板相机引导自动逼近 `~2.4 m` 甜点区 | 旧任务超时或暂停后，`/guard-state/operator_board_lock` 持续阻止所有任务移动，直至持锁原任务收到真实 `confirm_zone_clear`；24 万点背景杂波下相机先验 ROI 提取四孔 `< 0.5 s` 且原始 `.npz` 未裁剪；靶板置于 `3.8–4.4 m` 偏心位置且初始雷达漏检时，0-LLM 自动确认相机初位、平滑逼近至 `~2.4 m` 甜点区并采满 5 组拟合验证 | `tests/test_autonomous_sim_fault_suite.py` & 实车 `192.168.0.144` | **仿真全量通过（实机待上电同步）**：Docker 10 模块共 `82/82` 全绿（`AC-5a..AC-5e`：其中原锁语义的验收已由 2026-12-03 的 AC-44 回归更新；24 万点+板后站人杂波下 3D ROI 提取耗时 `< 0.10 s` 提速 `>50×` 且 `.npz` 100% 原始无裁剪；`4.15 m` 偏心远距 0-LLM 自动逼近 `~2.44 m` 甜点区零重复位姿采满 5 组并通过 `VERIFIED`；全包围受阻 1 步转 `adjust_calibration_board`；多房间死岛探索与平滑绕障均一次通过） |

**Producer → Consumer → 测试阶段映射**：
- `edge_contracts/skill_workflow.py`、`agent/skill_workflows.py`、`plugins/skills/*.skill.json`、`agent/planning.py`、`agent/service.py` → `Agent` / `Console` / `Calibration` / `Survey` → `repository`、`planner`、`rover-commissioning`、`campus-world`

## 迁移与回退

到达和待确认语句的准入遵守 SDD-090 K1a。部署站点直达匹配、普通 Skill 匹配及备用模型计划共用同一运动授权边界，待确认语句不能出现在运动步骤中。原生内建路由记录 `cpp20/navigation_intent@1.1.0`。可用 `tests/fixtures/sdd090-navigation-admission.json` 在两种实现复测，并以同地点的明确移动命令作正对照。

- **零迁移**：新增纯标准库契约与 `plugins/skills/` 声明清单，不修改历史任务账本、不重启底层 `edge_core` 即可热启用。
- **一键回退**：运行期设置 `EDGE_SKILL_WORKFLOWS=0` 即可立即关闭 Skill 快路径并完全恢复原有逐轮 LLM 决策；代码层面 `git revert` 本次提交即可完整回退。

## 变更记录

- **2026-12-02（设计立项与实现验收）**：
  - **原因**：用户指出高频标定/探索/导航任务每步重复调用 LLM 导致延迟过高，希望将高频标准能力沉淀为可组合、可热插拔的 Skill Workflow，同时保留全部原子工具供 LLM 处理更复杂的自然语言任务。
  - **变更路径**：`docs/specs/SDD-074-deterministic-skill-workflows.md`、`edge_contracts/skill_workflow.py`、`agent/skill_workflows.py`、`plugins/skills/sensor-calibration.skill.json`、`plugins/skills/autonomous-exploration.skill.json`、`plugins/skills/semantic-navigation.skill.json`、`agent/planning.py`、`agent/service.py`、`tests/test_skill_workflows.py`、`tests/test_selection.py`。
  - **复测命令与结果**：`PYTHONPATH=tests python -m unittest tests.test_skill_workflows tests.test_feedback_planner tests.test_feedback_admission tests.test_planner_model_selection tests.test_semantic_costmap tests.test_semantic_scene tests.test_topological_patrol tests.test_capability_catalog tests.test_package_boundaries tests.test_selection tests.repository_contract -v`（`86/86` OK）、`python scripts/check_sdd.py --base HEAD`（通过）、`git diff --check`（无错误）。
  - **待验范围**：实车 `192.168.0.144` 部署并运行 0-LLM 自主标定端到端闭环验证。
- **2026-12-02（实机问题复盘与自主标定/探索/局部平滑导航联合优化）**：
  - **原因**：实机 `192.168.0.144` 联调发现：(1) 上一轮超时/暂停任务残留 `operator_board_lock` 污染同底盘后续新任务；(2) 24 万点全场景 RANSAC 耗时 `5–8 s` 且远距（`3.85 m`）偶发漏识四孔；(3) 标定板偏远时缺少相机引导自动逼近 `~2.4 m` 甜点区能力；(4) 局部地图导航采用逐段驻停与阶跃航向门限导致启停顿挫。
  - **变更路径**：`calibration/{circle_target.py,board_provider.py,board_session.py,front_placement.py,view_planner.py}`、`calibration/station/{autonomous-board-motion.json,lingao-orin-nx-mobile.example.json}`、`plugins/skills/sensor-calibration.skill.json`、`navigation/{view_motion_site.py,view_motion_actors.py}`、`exploration/survey_route.py`、`capabilities/hardware-autonomy/site-default.json`、`compose/hardware-autonomy.yaml`、`compose.hardware.yaml`、`src/{edge_interfaces,edge_core,edge_gateway,edge_perception_cpp}/**`、`console/web/{app.js,calibration-studio.html,interaction-center.js,interaction-center.css,index.html}`、`console/server/main.py`、`edge_contracts/human_interaction.py`、`tests/test_autonomous_sim_fault_suite.py`、`tests/test_selection.py`。
  - **复测命令与结果**：Docker `python3 -m unittest tests.test_autonomous_sim_fault_suite tests.test_lingao_autonomous_calibration tests.test_front_placement tests.test_circle_target tests.test_board_solver tests.test_capture_views tests.test_view_motion_site tests.test_survey_providers tests.test_survey_session tests.test_ros_control_adapter -v`（`82/82` OK）；宿主 `python -m unittest tests.test_package_boundaries tests.test_selection tests.repository_contract tests.test_skill_workflows tests.test_feedback_planner -v`（`56/56` OK）；前端 `node --test tests/human_interaction.test.mjs tests/calibration_studio.test.mjs tests/map_semantic_workbench.test.mjs`（`20/20` OK）；C++ `colcon test --packages-select edge_perception_cpp edge_core edge_gateway`（`5/5` 套件 `0` 失败）及 `watchdogs.py`（`3/3` 通过）。
  - **待验范围**：实车 `192.168.0.144` 当前离线，待上电联网后一键执行热部署与现场实测复核。
- **2026-12-08**：修复到达问句误触发移动（P1）：`edge_contracts/skill_workflow.py` 在执行 `compound_block_pattern` 时同时校验保留末尾问号的原始 NFKC 文本；`plugins/skills/semantic-navigation.skill.json` 升级至 `1.6.0`，在 `compound_block_pattern` 与 `nav.named_place` / `nav.gnss_target` 规则中拦截疑问句、到达状态问句（`开到东侧大门了吗？` 等）及路线试算问句。复测：`python -m unittest tests.test_skill_workflows tests.test_sdd090_offline_field_autonomy -v`。
