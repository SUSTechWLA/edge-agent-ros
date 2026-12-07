# SDD-067 异构 ROS 控制适配层封装（`edge_adapter_wheeled`）与全自然语言三阶段自主闭环

## 背景与价值

当前仓库在 [SDD-064](SDD-064-campus-long-horizon-agentic-navigation.md)、[SDD-065](SDD-065-fastlivo2-rtk-semantic-map-fusion.md) 与 [SDD-066](SDD-066-llm-topological-loop-and-roam-patrol.md) 中已具备移动四孔标定工位、四通道 ROAM 语义代价走廊、FAST-LIVO2 + GPS-RTK 融合建图及拓扑环绕规划能力，但在面向实车（LingAo 差速底盘 + NVIDIA Jetson Orin NX Super 16GB）长程上线与未来异构机体（四足、多旋翼无人机、机械臂、人形）统一管理时，仍存在两类关键工程断层：

1. **底层 ROS 运动控制缺少标准化异构适配层封装**：`edge_gateway`、`view_motion_actors` 与 `scripts/lingao_control/` 虽各自持有速度限幅、驻车静默核验与 `BodyAuthority` v1 租约协议，但尚未提炼出统一的异构本体清单（`EmbodimentManifest`）、`SafeHold` 故障保持状态机及可复制的参考适配包 `edge_adapter_wheeled`，不便后续底层控制工程师按同一模板接入四足、无人机或机械臂。
2. **“1. 自动标定 → 2. 自动探索与地图扫描 → 3. 自然语言理解与导航”跨阶段闭环存在真实衔接缺陷**：
   - **标定溯源断层**：阶段一标定生成的已核验 `calibration_revision` 无法在不改静态 JSON 的前提下注入阶段二 `survey_area` 地图发布溯源（`manifest.json` `calibration_id`）。
   - **空白地图探索至语言导航的活跃地图失配**：自然语言下发 `survey_area` 时，Agent 生成动态任务 ID（非静态配置的 `navigation_map_id`），导致紧随其后的自然语言导航在 `Survey.nav_step` 因 `navigation_map_id` 不匹配或与旧 `map_import` 并存而报 `BLOCKED（未找到唯一的已发布导航地图）`。
   - **多步自然语言规划准入拦截**：启用真实大模型规划器（`deepseek-flash` / `qwen3:4b-instruct`）后，口语化多步指令（如“先探索建图再前往门厅”或“先去门外北侧等候点再去门厅并报告状态”）会生成 `step >= 2` 的多步计划，而 `Survey.poll` 原先硬编码 `step == "1"` 与 `len(steps) == 1`，导致真实 LLM 多步计划被误拒（`invalid_task_binding` / `agent_intent_unavailable`）。
   - **校园空白地图探索缺少实时多视角语义观测源**：校园 Gazebo 默认未挂载基于实时激光视线遮挡与相机帧同步的语义路牌观测节点，空白地图探索虽能扫出占据栅格但缺少多视角 `confirmed` 语义入口。

**本次解决**：
1. 提炼异构 ROS 控制适配契约（`ros_adapter/contract.py`），封装首个面向 LingAo（Jetson Orin NX）的示范实现 `ros_adapter/edge_adapter_wheeled`，并提供四足、多旋翼无人机、机械臂、人形机体的标准 `EmbodimentManifest` 模板与开发指南。
2. 打通标定回执注入、空白地图探索自动晋升活跃导航地图、多步 LLM 任务绑定、口语化多站自然语言解析以及校园实时激光视线遮挡核验语义观测器（`exploration/campus_semantic_signs.py`）。
3. 在隔离 Gazebo 仿真中全程通过自然语言下发，连续跑通 **阶段一：自动标定 → 阶段二：空白地图自主探索与扫描 → 阶段三：自然语言理解与导航（含刚扫新图零重启接力与全园区自由口语巡航）** 完整闭环。

**本次不解决**：四足步态 MPC、PX4 飞控混控器或机械臂碰撞球 IK 的底层硬件驱动实现（保留在各自形态适配子类中按模板填充）；不绕过 `edge_core` / `edge_gateway` 既有物理控制权。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 独立 ROS 控制适配模块 `ros_adapter/`（接入 `/edge/cmd_vel_raw -> /cmd_vel`、`/edge/body/command <-> /edge/body/state` 及 `/edge/adapter/status` 观测话题）、配置入口 `exploration/site_config.py`、探索与导航会话 `exploration/survey_session.py`、校园多视角语义观测节点 `exploration/campus_semantic_signs.py`，以及工具声明 `survey-area.json`（v2）与 `navigate-survey-place.json`（v6） |
| Definition | `embodiment_manifest_v1`（覆盖 `wheeled_differential` / `quadruped_legged` / `uav_multirotor` / `manipulator_arm` / `humanoid_loco_manipulation` 五种形态的包络、动力学极值、`safe_hold_policy` 与 ROS 端点）、`BodyAuthorityWire`（`v1 <boot_hex32> <epoch_uint64> quiet\|ready\|held <owner>`）、`SafeHoldStateMachine`（`DISARMED -> QUIET -> READY -> LEASE_HELD -> SAFE_HOLD -> ESTOP_LATCHED`，租约超时默认 `250 ms`） |
| Provider | `ros_adapter/edge_adapter_wheeled`（LingAo 差速底盘适配服务，校验 `lingao-chassis-control.json` SHA-256 `aea5049dc75e34a6acc03634016a89a01821bf3d4b683085afd1efd790386836`）、`exploration/campus_semantic_signs.py`（Gazebo 传感器视线核验语义观测源）、`model-provider`（`deepseek-flash` / `qwen3:4b-instruct` Ollama `/api/chat` 兼容路由） |
| Consumer | `edge_gateway`（消费 `/cmd_vel` 安全转发或 `/edge/body/state` 租约状态）、`calibration` 工位（消费 `attended_micro_motion` 适配遥测与驻车证明）、`Survey`（消费 Stage 1 标定回执、实时多视角语义观测与刚发布的探索地图）、`agent`（消费自由自然语言规划与多步工具回执） |
| 状态所有者 | 运动任务账本与终态归 `edge_core`；瞬时控制租约、速度钳位与 `SafeHold` 硬件锁存归 `ros_adapter` 实例；探索地图不可变产物与修订摘要归 `MapStore`；任务步骤序列归 `agent` |
| 上下文与证据 | 保留 `task_id`、`operation_id`（支持 `<task_id>/step/1..16`）、`calibration_id`（绑定 Stage 1 核验摘要）、`map_ref`（`id` + `revision` SHA-256）、`embodiment_id` 与 `/edge/adapter/status` 遥测计数（`forwarded_commands`、`clamped_commands`、`watchdog_trips`、`stationary_verified`） |
| 宿主变更 | `agent/planning.py` 仅补充自然语言探索/导航口语前缀归一化以兼顾本地快速匹配与模型规划回退；不改动 `edge_core` C++ 账本或 `edge_gateway` C++ 核心协议 |

**新概念说明**：
- **`EmbodimentManifest`（异构本体控制清单）**：最接近现有 `lingao-chassis-control.json` 与 `LOCOMOTION_PROFILES`；区别在于它由底层控制适配层持有，同时声明物理执行器包络、速度/加速度极值与断联时的形态专属 `safe_hold_policy`（如轮式零速锁存 `ZERO_TWIST_LATCH`、四足站立锁死 `STAND_LOCK`、无人机定点悬停 `HOVER_HOLD`、机械臂抱闸 `JOINT_BRAKE_HOLD`）。例如：当上游规划进程断联超过 `250 ms` 时，`edge_adapter_wheeled` 立即输出零速并递增 `watchdog_trips`，而四足适配实例触发站立保持而非直接掉电趴下。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | `edge-adapter-wheeled` 加载并校验 `EmbodimentManifest` 后进入 `QUIET -> READY`；未通过现场配置 SHA-256 校验时拒绝启动 | 无在途工作 | 发布 `/edge/adapter/status` 与 `/edge/body/state`，包含 `boot_id`、`epoch` 与 `manifest_sha256` |
| 依赖缺失 / 冲突 / 断连 | 若 `model-provider` 不可达且语句超出本地模板，Agent 以 `Unavailable` / `planner.not_configured` 拒绝，零误动作 | 控制流中断 `> 250 ms` 或激光前向包络侵入时，`edge-adapter-wheeled` 切入 `SAFE_HOLD` 并持续输出零速 | `watchdog_trips`、`perimeter_blocks` 与 `epoch` 单调递增并写入适配状态流 |
| draining / 卸载 | 收到 `/stop_cmd_vel`（`"stop"`）或 `SIGTERM` 时进入 `ESTOP_LATCHED`，拒绝后续非零运动指令 | 正在执行的底盘动作立即收到零速锁存，`edge_gateway` 按原 `operation_id` 采集驻车样本对账退出 | `finally` 块在关闭 ROS 上下文前强制广播零速帧 |
| 换版 / 旧 binding | 工具声明升级至 `survey_area` v2、`navigate_survey_place` v6；`Survey.poll` 兼容 v1–v6 | 若导航执行中途 `promoted_navigation_map` 被新探索覆盖，原在途导航检测 `row["map_ref"] != source["map_ref"]` 后安全 `BLOCKED` | `Survey` 会话持久化 `promoted_navigation_map` 与 `task_id` |
| 超时 / 崩溃 / 重启 | 重启后 `Survey` 从 `sessions.json` 恢复已晋升的探索地图与已核验 `calibration_id` | 同一 `operation_id`（含 `<task_id>/step/<k>`）重投时返回幂等状态与原证据，绝不重复触发空图清空或二次运动 | `MapStore` SQLite 与 `sessions.json` 原子写盘保障崩溃一致性 |

## 验收与证据

### AC-6 原厂联锁下的实车探索租约

2026-12-03 隔离 ROS 验证采用实际 Adapter、守护及持久锁账本，原厂底盘输入替身。运行 `python3 tests/system/survey_native_guard.py`，异任务及历史代际提议均产生 0 次非零写入，限速为 0.18 m/s、0.25 rad/s。租约到时及守护被终止后均留下停车锁。该证据覆盖软件协议，现场仍须独立查看原厂接管、轮速、停止响应与唯一速度出口。

现场探索使用现有 Core 任务心跳、Gateway BodyAuthority v1 和轮式 Adapter。Adapter 收到同一代际、递增序号的合法 drive 后，仅发布私有速度提议。唯一实车守护进程按同一工位清场回执绑定任务，核实 Core 心跳、原 Adapter 租约、独占 ROS 发布者、新鲜净空和原厂停车链后，才向 `/cmd_vel` 仲裁入口转发。停车、失联、旧代际、超限或其他任务的提议不能授权运动。原标定模式仍只允许原标定执行器；同一时间只能启用一种来源。

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 五种异构本体 `EmbodimentManifest` 校验、`LingAoWheeledAdapter` 速度/加速度钳位、`250 ms` 断联看门狗、激光近障拦截、急停锁存与 `BodyAuthority` v1 状态机 | 非法清单被拒；超限指令被精确钳位并计数；超时 `> 250 ms` 自动零速进入 `SAFE_HOLD` 且 `epoch` 递增；急停锁存后拒绝恢复运动直至显式复位 | `python tests/test_ros_control_adapter.py -v` | **通过（`5/5`）**：校验轮式、四足、多旋翼、机械臂、人形五类清单与 `aea5049d...` 底盘画像摘要，验证速度/加速度钳位、`250 ms` 断联 `SAFE_HOLD`、前向激光急停与 `ESTOP_LATCHED` 锁存恢复 |
| AC-2 | 阶段一（Gazebo 移动标定工位）：接入 `edge_adapter_wheeled`（`attended_micro_motion`），下发自然语言标定指令 | 实测大模型 + ROAM `plan_capture_views` v6 驱动 LingAo 自主换位采集多视角 RGB + 前向倾斜 MID-360 四孔板样本，通过留出姿态外参核验（孔心 3D RMS `<= 25 mm`，相对 Gazebo SDF 真值平移误差 `<= 35 mm`、角度误差 `<= 1.5°`），导出核验回执与 `calibration_id`，且 `/edge/adapter/status` 记录零急停违例 | `scripts/calibration_station.py` + `compose/calibration-ros-adapter.yaml` + `tests/system/fixed_rover_calibration_witness.py` | **通过**：任务 `fixed-cal-dc38522c53194423`（`ollama/qwen3:4b-instruct`）自主采集 12 视角（7 训练 + 5 留出），留出 3D 孔心 RMS **`10.83 mm`**，相对 SDF 真值误差 **`7.72 mm / 0.0454°`**，`edge_adapter_wheeled` 转发 `10,975` 帧、`watchdog_trips = 0`；见 [stage1-calibration-summary.json](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-calibration-summary.json) |
| AC-3 | 阶段二（Gazebo 校园空白地图自主探索）：不预置 `campus-seed` 底图，注入阶段一核验 `calibration_id`，通过大模型自然语言下发探索指令 | 机器人从 `EMPTY_MAP`（`known = 0`，100% 未知栅格）起步，经 `edge-adapter-wheeled` 安全控制探索教学楼室内外前沿；`campus_semantic_signs.py` 基于实时 `/scan` 无遮挡视线与相机帧完成 `教学楼门厅`、`教学楼门外北侧等候点` 多视角确认（`>= 2` 视角、基线 `>= 0.18 m`），原子发布 `MAP_PUBLISHED` 地图产物且 `manifest.json` 携带阶段一 `calibration_id` | `tests/test_end_to_end_autonomy_loop.py` + 隔离校园 Gazebo 实跑 | **通过**：任务 `ba8addfaaa6e43f59869e9434300cd12`（`ollama/deepseek-flash`）从 `0 / 3,360` 空白图探索至 **`98.01%`（`3,293 / 3,360`）** 并回撤门厅发布 `MAP_PUBLISHED`，两处路牌均多视角 `confirmed`，`manifest.json` 携带 `cal.rev.21d6d46e...`；见 [published-blank-map/manifest.json](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json) |
| AC-4 | 阶段三（Gazebo 自然语言理解与导航）：在阶段二刚扫出的新地图上零重启连续下发口语化多站与未知边界自然语言指令，并在全园区语义拓扑图验证自由口语指令 | 新扫地图自动晋升为活跃导航地图；口语多站指令（如“先去教学楼门外北侧等候点看看，然后再回到教学楼门厅”）与多步指令由 `deepseek-flash` 准确解析并连续到点停稳（Gazebo `/ground_truth` 终点误差 `<= 0.12 m`，碰撞 `0` 次）；未知地点指令 `0.00 m` 位移 `BLOCKED`；全园区自由口语环绕/多站指令端到端通过 | `tests/test_end_to_end_autonomy_loop.py` + 隔离校园 Gazebo 实跑 + `PromoStudio` 录制 | **通过**：阶段 3A 在刚扫地图零重启往返 `SUCCEEDED`（终点误差 **`6.38 cm`**），歧义与未知指令均 **`0.0000 m`** 位移 `BLOCKED`；阶段 3B 全园区口语 3 步复合任务 `promo-video-t1` `SUCCEEDED` 并完成成片；见 [campus-stages-summary.json](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/campus-stages-summary.json) 与 [演示视频](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/autonomy-closed-loop-promo.mp4) |
| AC-5 | 原有消费者回归、测试选择器规则、前端工作台契约与仓库门禁 | `tests/test_selection.py` 覆盖 `ros_adapter/*` 与新增测试映射；`system_suite.py --stages repository planner`、`node --test tests/map_semantic_workbench.test.mjs`、`scripts/check_sdd.py --base main` 与 `git diff --check` 全部通过 | `python tests/system_suite.py --stages repository planner` | **通过**：`repository` 与 `planner` 阶段全绿，`map_semantic_workbench.test.mjs`、`check_sdd.py --base main`、`git diff --check` 全部通过；完整分析见 [端到端验收报告](../testing/end-to-end-autocal-explore-nav.md) |

**Producer → Consumer → 测试阶段映射**：
- `ros_adapter/*`、`compose/ros-adapter-wheeled.yaml`、`compose/calibration-ros-adapter.yaml` → `edge_gateway` / `view_motion` / `calibration` / `campus` → `repository`、`planner`、`motion-world`、`board`、`campus-world`、`rover-commissioning`
- `exploration/site_config.py`、`exploration/survey_session.py`、`exploration/survey_semantic.py`、`exploration/campus_semantic_signs.py` → `Survey` / `Console` / `Agent` → `repository`、`planner`、`ui`、`campus-world`、`rover-commissioning`

## 迁移与回退

1. **启用方式**：
   - 标定工位叠加 `-f compose/calibration-ros-adapter.yaml` 启动 `edge-adapter-wheeled` 适配监控与驻车核验。
   - 校园探索与语言导航工位叠加 `-f compose/model-provider.yaml -f compose/model-provider-cloud.yaml -f compose/ros-adapter-wheeled.yaml`，并可通过 `EDGE_SURVEY_CALIBRATION_RECEIPT` 或 `EDGE_SURVEY_CALIBRATION_ID` 传入阶段一核验产出的标定身份。
2. **兼容与回退**：
   - 不叠加 `compose/ros-adapter-wheeled.yaml` 时，`edge_gateway` 保持原有直连 `/cmd_vel` 行为；未设置 `EDGE_SURVEY_CALIBRATION_*` 且未运行新 `survey_area` 时，`Survey` 保持原有 `navigation_map_id` 静态底图匹配逻辑。
   - 回退时移除叠加 Compose 文件并执行 `git revert` 对应提交，重启服务后通过 `GET /agent/plugins`、`GET /api/exploration-mission` 与 `python tests/system_suite.py --stages repository planner` 复核原绑定与历史会话可读性。

## 变更记录

- **2026-11-28（基线与设计立项）**：针对实车长程自主上线需求，立项 SDD-067，封装 `ros_adapter`（含首个示范实例 `edge_adapter_wheeled` 及五类异构机器人清单模板），并修复自动标定 → 空白地图探索扫描 → 自由自然语言理解与导航三阶段闭环中的标定溯源传递、动态探索地图自动晋升、多步大模型任务绑定与实时多视角语义路牌核验缺陷。
- **2026-11-28（实现落盘、7 项跨阶段缺陷修复与 Gazebo 三阶段全闭环验收）**：
  - **变更路径**：新增 `ros_adapter/`（`contract.py`、`edge_adapter_wheeled/`、`manifests/*.json`、`README.md`）、`compose/ros-adapter-wheeled.yaml`、`compose/calibration-ros-adapter.yaml`、`exploration/campus_semantic_signs.py`、`tests/test_ros_control_adapter.py`、`tests/test_end_to_end_autonomy_loop.py` 及报告 `docs/testing/end-to-end-autocal-explore-nav.md`；更新 `exploration/site_config.py`、`exploration/survey_session.py`、`exploration/survey_strategy.py`、`exploration/survey_semantic.py`、`compose/campus-core.yaml`、`scene/campus_large/teaching-navigation.json`、`scene/campus_large/navigation/tools/{survey-area.json,navigate-survey-place.json}`、`agent/planning.py`、`scripts/release_robot.py`、`tests/test_package_boundaries.py`、`tests/test_selection.py`、`tests/system_suite.py` 与 `tests/system/campus_dynamic_fixture.py`。
  - **关键修复**：打通标定回执注入（`EDGE_SURVEY_CALIBRATION_RECEIPT`）、动态 `survey_area` 地图自动晋升活跃导航底图（`promoted_navigation_map`）、`Survey.poll` 多步 LLM 任务（`step/1..16`）支持、`provider` 来源归因、`campus-core.yaml` 独立挂载、多路牌同视场空间去重防冲刷，以及探索包络净距对齐（`explore_radius = 0.85 m`）+ `Return-to-Staging` 回撤驻车。
  - **复测命令与结果**：`python tests/system_suite.py --stages repository planner`、`node --test tests/map_semantic_workbench.test.mjs`、`python scripts/check_sdd.py --base main`、`git diff --check` 全部通过；隔离 Gazebo 连续实跑三阶段自然语言闭环（运行号 `sdd067-autocal-explore-nav-20261128`）全部达标。
  - **待验范围**：实车 `LingAo + Jetson Orin NX Super 16GB` 物理场地有人值守三阶段闭环复测。
- **2026-12-02（局部地图连续轨迹跟踪、包络绕障与加减速斜率平滑合入）**：
  - **原因**：将 `NavigatePath.action`、`edge_core` 连续折线派发与 `edge_gateway` 的 `FootprintGapFollow` + `regulated_pursuit` + 可配置室内走廊净距 `footprint_margin_m` + 梯形加减速斜率限幅正式合入主线源码并接入 `compose/hardware-autonomy.yaml` 与 `capabilities/hardware-autonomy/site-default.json`，消除局部地图导航逐段驻停与转向顿挫。
  - **变更路径**：`src/edge_interfaces/**`、`src/edge_core/**`、`src/edge_gateway/**`、`src/edge_perception_cpp/src/perception_core.hpp`、`compose/hardware-autonomy.yaml`、`compose.hardware.yaml`、`capabilities/hardware-autonomy/site-default.json`、`exploration/survey_route.py`、`tests/test_autonomous_sim_fault_suite.py`。
  - **复测命令与结果**：`colcon test --packages-select edge_perception_cpp edge_core edge_gateway`（`5/5` 套件 `0 errors, 0 failures`）、`python3 src/edge_gateway/test/watchdogs.py`（`3/3` 通过）、`edge_perception_node + edge_core_node + edge_gateway_node` 实时 ROS 2 多节点连续折线绕障闭环仿真 `SUCCEEDED`（终点误差 `0.0013 m`，障碍中心最小净距 `0.721 m`，中段连续速度 `min_mid_v = 0.148 m/s` 零驻停），以及 `tests.test_autonomous_sim_fault_suite`（`AC-5a..AC-5e` 全绿）。
  - **待验范围**：实车 `192.168.0.144` 上电联网后同步镜像并复核室内局部地图点到点平滑导航。
