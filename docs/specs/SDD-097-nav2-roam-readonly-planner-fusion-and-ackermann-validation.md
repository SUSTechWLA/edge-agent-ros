# SDD-097 第一阶段 Nav2 与 ROAM 只读规划融合及阿克曼异构底盘验证

## 背景与价值

基线提交为 `main@cb01927` 及当前工作树已存在的 `SDD-095`（上车放行前安全准入加固）与 `SDD-096`（多模型协作评测插件）未提交改动。经逐项核对当前源码：

1. Survey 现有规划服务名为 `planning.survey_route`，由 `exploration/survey_providers.py` 在 `/route` 注册、实际规划入口为 `exploration/survey_route.py::route`，消费者为 `exploration/survey_session.py` 的试算预览（`preview_route`）与导航规划（`navigation_plan` 及探索返航），服务清单位于 `capabilities/hardware-autonomy/runtime/sdd058.route.json` 与 `scene/campus_large/navigation/runtime/sdd058.route.json`（现版本 `1.7.0`）。
2. 当前 `planning.survey_route` 仅支持内置 ROAM 2D 栅格走廊规划器，尚未接入标准 ROS 2 Nav2 只读路径计算（`nav2_msgs/action/ComputePathToPose`）；同时输入请求仅含二维 `[x, y]` 起点/终点，未携带地图内容摘要绑定、定位代次/变换来源或非完整约束机体运动学参数（最小转弯半径、禁止原地转向、倒车能力、终点朝向要求）。
3. `ros_adapter/contract.py` 当前仅定义 `wheeled_differential` 轮式形态，`edge_contracts/semantic_costmap.py` 仅定义 `lingao_wheeled` 与 `quadruped_legged` 两种 `LOCOMOTION_PROFILES`；同时 `src/edge_interfaces/action/NavigatePath.action` 与 `src/edge_interfaces/srv/SubmitMission.srv` 仅携带 `geometry_msgs/Point` 位置点序列，无法完整表达阿克曼底盘的航向角、最小曲率半径与前进/倒车档位约束。

**本次解决**：在不改变默认灵遨 ROAM 执行链路、不移交 `edge_core` / `edge_gateway` 控制权与独立停稳见证的前提下，落地第一阶段 Nav2 与 ROAM 只读融合：① 扩展纯标准库契约 `edge_contracts/nav2_planner.py` 与 `LOCOMOTION_PROFILES["ackermann_wheeled"]`；② 在 `planning.survey_route` 接入默认关闭的可选 Nav2 只读规划后端（独立 `nav2-readonly` Compose profile 与 `ros_adapter/nav2_readonly_bridge.py`，零速度/零运动派发）；③ 建立 ROAM → Nav2 硬/软代价映射、地图摘要强绑定、Survey 原生 SE(2) 位姿后置准入与受控回退；④ 完成同图配对基准实验、灵遨五阶段回归与阿克曼第二轮式底盘异构规划+独立仿真验收。

**本次不做**：不引入任何新增 LLM 调用（严格保持 `SDD-074` 0-LLM 确定性路由）；不启用 Nav2 `controller_server`、`bt_navigator`、`behavior_server` 或任何速度命令输出；不修改 `NavigatePath.action` / `SubmitMission.srv` 的 ROS 接口定义，真实阿克曼实车闭环运动与物理停稳见证单列为后续适配阶段，严禁以灵遨执行回执代签。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用既有扩展点：① `planning.survey_route`（`sdd058.route` 升级 `1.7.0 → 1.8.0`，同一公共服务名保持唯一可解析提供者）；② 可选隔离只读子提供者 `nav2.readonly_planner`（独立 Compose profile `nav2-readonly`，仅在显式配置 `EDGE_NAV2_PLANNER_URL` 或请求 `planner_backend="nav2"` 时启用，默认关闭）；③ `ros_adapter/contract.py`（新增 `wheeled_ackermann` 形态）与 `ros_adapter/manifests/ackermann_ugv_wheeled.json`；④ `edge_contracts/semantic_costmap.py`（新增 `ackermann_wheeled` 运动配置）与 `edge_contracts/nav2_planner.py`（纯标准库契约）。不新建平行插件框架。 |
| Definition | ① `planning.survey_route`（`sdd058.route@1.8.0`）完全向后兼容既有字段（`published_grid`、`live_grid`、`pose`、`goal`、`bounds`、`footprint_radius`、`clearance_margin_m`、`max_step`、`avoid`、`semantic_layers`、`execution_mode`、`observed_prefix`、`allow_live_window`、`rejected`）及回执状态 `WAYPOINT / PARTIAL / COMPLETE`；新增可选结构化输入：`map_ref`（`id`/`revision`/`frame`/`digest`）、`localization`（`epoch`/`stamp_ns`/`fresh`/`transform_source`/`frame`）、`vehicle_profile`（足迹、最小转弯半径、倒车、原地转向、终点朝向容差与地形跨越下限）、`start_pose` / `goal_pose`（`[x, y, yaw]`）、`planner_backend`（`roam` 默认 / `nav2`）、`planner_id`（`NavfnPlanner` / `SmacPlanner2D` / `SmacPlannerHybrid` / `SmacPlannerLattice`）、`allow_roam_fallback`（布尔，默认 `False`）、`timeout_s`、`correlation_id`。<br>② 摘要绑定：`canonical_map_digest()` 绑定地图几何、坐标系、占据栅格字节、禁行区及语义硬约束；`build_nav2_costmap_2d()` 将占据/越界/禁行区/语义硬否决（`risk >= risk_block`、`traversable < min_traversable`、`steppable < min_steppable`）映射为 Nav2 `254`（LETHAL），将偏好与非硬风险映射为严格 `< 253`（`1..220`）的软代价并生成 `costmap_digest`。<br>③ 回执取证：候选回执保留 `backend_id`、`backend_version`、`planner_id`、`correlation_id`、`map_ref`（含 `map_digest` / `costmap_digest` / `loaded_map_digest`）、原生 SE(2) `native_poses`（`[[x, y, yaw], ...]`，禁止扁平化 XY 绕过朝向与曲率校验）、`elapsed_ms`、`validation`（独立校验器报告）、`fallback_used`、`fallback_from`、`backend_error_code`（稳定错误码，如 `planner.map_revision_mismatch`、`planner.map_digest_mismatch`、`planner.localization_stale`、`planner.transform_invalid`、`planner.frame_mismatch`、`planner.kinematics_unsupported`、`planner.backend_timeout`、`planner.backend_unavailable`、`planner.candidate_rejected`）。 |
| Provider | ① 纯契约：`edge_contracts/nav2_planner.py`、`edge_contracts/semantic_costmap.py`（仅标准库）。<br>② 规划与校验：`exploration/survey_route.py`、`exploration/survey_providers.py`、`navigation/ackermann_planner.py`（纯 Python 无 `rclpy` SE(2) 规划与阿克曼仿真参考核）。<br>③ Nav2 只读桥与隔离部署：`ros_adapter/nav2_readonly_bridge.py`（顶层零 `rclpy`，运行期仅调用 `nav2_msgs/action/ComputePathToPose` 且零速度/运动发布）、`compose/nav2-planner-readonly.yaml`、`docker/Dockerfile.nav2-planner`、`capabilities/nav2-planner/config/nav2_readonly_planner.yaml`。<br>④ 第二底盘适配清单：`ros_adapter/contract.py`、`ros_adapter/manifests/ackermann_ugv_wheeled.json`。 |
| Consumer | `exploration/survey_session.py`（`preview` 试算预览、`navigation_plan` 导航规划与探索返航）、`tests/system/nav2_roam_paired_acceptance.py`（同图配对基准、真实 Nav2 隔离验收与阿克曼异构双组仿真）。默认灵遨站点不启用 `nav2-readonly` profile，行为 100% 沿用 ROAM；缺失或停用 Nav2 时仅影响显式指定 `planner_backend="nav2"` 的试算/对照请求，无关任务与默认 ROAM 零影响。 |
| 状态所有者 | 物理运动授权、在途锁与停稳见证仍唯一归属 `edge_core` / `edge_gateway`；任务终态与 `operation_id` 唯一归属 Agent `Journal`；活动地图发布与修订唯一归属 `MapStore`；Nav2 只读后端与 `planning.survey_route` 均为无副作用只读计算，不写任务账本、不发速度话题、不申请运动租约。 |
| 上下文与证据 | 全链路透传 `task_id` / `trace_id` / `operation_id` / `correlation_id` 与 `map_ref`（含 `map_digest` / `costmap_digest`）；全局候选路径（`global_path`）与通过 `route_admission` + `segment_admitted` + 实时观测前缀检查的可执行段（`through_points` / `path`）严格分字段存储，禁止混淆长度统计；独立校验器逐例产出最小净空、曲率/最小转弯半径、原地旋转/未声明倒车检测与终态朝向误差。 |
| 宿主变更 | 最小宿主扩展：不改动 `agent/kernel/`、`src/edge_core`、`src/edge_gateway`、`src/edge_interfaces`；仅在 `exploration/survey_route.py` 与 `exploration/survey_session.py` 增加向后兼容的可选规划后端委托、上下文校验与回执透传，并同步升级两处 `sdd058.route.json` 清单版本至 `1.8.0`。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 默认灵遨部署不启动 `nav2-readonly` profile，`planning.survey_route` 默认走 ROAM；启用 `nav2-readonly` profile 后，`nav2-planner-server` 经 `lifecycle_manager` 进入 `active` 且 `nav2-readonly-bridge` `/health` 返回 `ready=true` 及 `loaded_map_digest` 才算健康（容器 running 不等于健康）。 | 不影响既有 ROAM 路线、地图加载与在途灵遨导航。 | 记录 ROS 发行版、Nav2 版本、`planner_id` 列表、`cmd_vel_publishers=0` 与 `motion_action_clients=0`。 |
| 依赖缺失 / 冲突 / 断连 | Nav2 离线、超时、返回非法/穿越禁行区路径或 `loaded_map_digest` 不符时，保留原始 `backend_error_code`；仅当请求显式 `allow_roam_fallback=True` 且 `motion_started=False`（未产生运动副作用）时可回退 ROAM 并重跑同等准入。若地图修订不符、定位过期、变换失效或安全约束本身无效，**双后端必须同时拒绝**，严禁回退绕过。 | 已派发到 `edge_core` 的在途任务不受只读后端失联影响，继续按原 `operation_id` 对账。 | 回执显式记录 `fallback_used`、`fallback_from`、`backend_error_code` 与独立准入失败码。 |
| draining / 卸载 | 停用 `nav2-readonly` profile 前无需移交物理控制权（因其从未持有控制权）；若站点曾将 `EDGE_ROUTE_PLANNER_BACKEND=nav2`，须先确认当前无在途运动任务或完成停车与控制权交接，再切回 `roam` 并核对 `sdd058.route` binding 与 `/health`。 | 在途任务继续按原 `task_id` / `operation_id` 完成停车与见证，不中断、不重派。 | 保留 `edge-agent-hardware_*` 全部 8 个持久化数据卷、地图目录与历史事件。 |
| 换版 / 旧 binding | `sdd058.route` 由 `1.7.0` 升至 `1.8.0`；旧请求不带新增可选字段时完全沿用原 ROAM 路径与回执格式；`map_ref.revision` 或 `map_digest` 变化时立即拒绝旧绑定。 | 已冻结旧任务的 `bindings["planning.survey_route"]` 与历史预览回执可读可回放。 | `capabilities/hardware-autonomy/runtime/sdd058.route.json` 与 `scene/campus_large/navigation/runtime/sdd058.route.json` 同步升版。 |
| 超时 / 崩溃 / 重启 | Nav2 请求受有界 `timeout_s`（默认 `5.0 s`，上限 `30.0 s`）保护，超时取消 `ComputePathToPose` goal 并返回 `planner.backend_timeout`；重启后 `loaded_map_digest` 置空，必须重新绑定当前发布图摘要后方可放行候选。 | 零运动副作用，重启不产生重复派发。 | 独立计数记录 `timeouts`、`rejections` 与零运动命令接收计数。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 默认灵遨链路与旧契约回归（未启用 Nav2 + 旧格式请求 + 灵遨五阶段连续用例 `known_map_acceptance.py`） | ① 不传 `planner_backend` 时默认走 `roam.grid_corridor`，旧请求与 `WAYPOINT/PARTIAL/COMPLETE` 回执 100% 兼容，保持 `0-LLM`；② `tests/system/known_map_acceptance.py` 五阶段全通过，实体 ID 与地图修订从点选到到达一致，503 断联后接回原任务，暂停恢复后终态与停车见证绑定原 `operation_id`，由当前工作树真实编译 Core/Gateway 产出回执。 | `tests/test_sdd097_nav2_roam_fusion.py` (`TestAC1DefaultLingaoRoamUnchanged`)、`tests/test_survey_providers.py`、`tests/test_survey_session.py`、`tests/system/known_map_acceptance.py` | **PASS（主机 + Docker 仿真）**：单测全通；灵遨五阶段（当前工作树重编 C++ Core/Gateway + Chromium CDP）5/5 通过，绑定实体 `poi-ad2ddfd8fe752739` 一致，Stage 5 终点误差 `0.0438 m`，`leg/1 CANCELED → leg/2 SUCCEEDED` 原 `operation_id` 停稳见证闭环；原件见 `artifacts/verification/sdd097-nav2-roam-20261209/lingao-known-map-5stage.json`。 |
| AC-2 | Nav2 只读隔离接入（真实 ROS 2 `nav2_msgs/action/ComputePathToPose` + 真实接收端零命令计数） | ① 独立隔离容器仅运行 `nav2_planner`（含 `NavfnPlanner`/`SmacPlanner2D`/`SmacPlannerHybrid`）与 `ros_adapter/nav2_readonly_bridge.py`，显式传已核验起终点位姿与 `planner_id`；② 真实 ROS 2 接收端统计整个测试窗口内 `/edge/submit_path`、`/edge/navigate_to`、`/edge/navigate_path`、`/cmd_vel`、`/edge/cmd_vel_raw` 收到消息/目标数严格均为 `0`。 | `tests/test_sdd097_nav2_roam_fusion.py` (`TestAC2Nav2ReadOnlyBoundary`)、`tests/system/nav2_roam_paired_acceptance.py`（真实 Nav2 隔离容器） | **PASS（Docker x86_64 真实 ROS 2 Jazzy + Nav2 `1.3.14-1noble`）**：实测 `cmd_vel_msg_count=0`、`edge_cmd_vel_raw_msg_count=0`、`max_cmd_vel_publisher_count=0`、`edge_submit_path_service_count=0`、`motion_action_server_count=0`，ROS 图仅暴露 `/compute_path_to_pose` 与 `/compute_path_through_poses`；原件见 `artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json`。 |
| AC-3 | 地图摘要绑定、ROAM→Nav2 代价映射与 Survey 原生 SE(2) 后置准入 | ① `build_nav2_costmap_2d` 将占据、越界、禁行区与 ROAM 不可通行/不可跨越语义严格映射为 `254`，软偏好严格 `< 253` 且不覆盖硬约束；② `loaded_map_digest` 不匹配、旧地图修订、过期定位、错坐标系或变换失效时明确拒绝；③ Nav2 返回越过禁行区、缺少朝向/曲率违规的候选时，Survey 独立校验器与 `route_admission`/`segment_admitted` 明确拦截，且保留原生 SE(2) 位姿不扁平化绕过；全局候选与实时已观测前缀严格分离。 | `tests/test_sdd097_nav2_roam_fusion.py` (`TestAC3MapDigestCostmapAndAdmission`)、`tests/system/nav2_roam_paired_acceptance.py` | **PASS（主机 + Docker 真实 Nav2）**：硬约束 100% 映射 `254` 且含 `costmap_lethal_fingerprint` 校验，软偏好/净空梯度严格 `<= 220`；`open_space` 实测分离全局 `9.00–9.06 m` 与已观测前缀 `3.75–4.32 m`；`loaded_map_digest` 不符与越界禁行区候选 100% 拦截并保留原生 SE(2) 位姿；原件见 `paired-benchmark.json`。 |
| AC-4 | ROAM vs Nav2 同图配对对比与独立校验器 | 同一发布图、修订、起终点、足迹与裕度、障碍快照与时限下，覆盖开阔地、窄门、台阶+坡道绕行、禁行区、临时障碍、不可达目标及 5 类反例；分栏记录全局候选与通过现场复核的可执行前缀，独立校验器逐例核对规划成功率、准入成功率、最小净空、路径长度、终点误差、运动学可行性、冷启动与稳态 P50/P95、样本量与超时数。 | `tests/system/nav2_roam_paired_acceptance.py` + `artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json` | **PASS（Docker x86_64 真实 Nav2，6 正例 × 3 规划器 = 18/18 + 5/5 反例，超时 0）**：暖图稳态 P50：`SmacPlanner2D` 在窄门（`19.47 vs 30.17 ms`）、台阶绕坡（`24.28 vs 32.58 ms`）、禁行区（`18.68 vs 22.51 ms`）、临时障碍（`22.04 vs 25.66 ms`）及不可达拒判（`7.18 vs 24.23 ms`）显著快于 ROAM；冷启动同步代价地图 `28.7–123.2 ms`；Orin NX 实板工况待板端上电后补采。 |
| AC-5 | 后端失联、超时与受控 ROAM 回退 | ① Nav2 断连或超时返回稳定错误码（`planner.backend_unavailable` / `planner.backend_timeout`）；② 仅在 `allow_roam_fallback=True` 且无运动副作用时回退 ROAM、保留原错误码并重跑同一组准入；③ 地图/定位/安全约束失效时，即使开启回退也必须拒绝；④ 停用 `nav2-readonly` profile 切回 ROAM 后 binding 与健康恢复正常，在途任务不受影响。 | `tests/test_sdd097_nav2_roam_fusion.py` (`TestAC5OutageFallbackAndRollback`)、`tests/system/nav2_roam_paired_acceptance.py` | **PASS（主机 + Docker 真实 Nav2）**：断连无回退报 `planner.backend_unavailable`；运动前 `allow_roam_fallback=True` 回退 ROAM 成功并保留原错误码；`motion_started=True` 禁止静默回退；旧图/过期定位/错坐标系即使开启回退仍由双后端同时拒绝；`compose/nav2-planner-readonly.yaml` 校验通过。 |
| AC-6 | 第二种轮式底盘（阿克曼 `ackermann_wheeled`）异构接入与独立仿真验收 | ① 通过 `ros_adapter/manifests/ackermann_ugv_wheeled.json` + `LOCOMOTION_PROFILES["ackermann_wheeled"]` 声明足迹、`min_turning_radius_m=1.15`、`can_rotate_in_place=False`、`allow_reverse=False`、`require_goal_yaw=True`；② 同一自然语言任务、同一语义实体、同一版地图切换机体 profile；③ 场景 A（双车可达）：阿克曼沿符合最小转弯半径弧线入位，独立运动学与自行车模型闭环仿真证实零原地旋转、零过小半径、零未声明倒车且全程无碰撞；④ 场景 B（窄角）：灵遨可通过，阿克曼合规绕行或在无绕行空间时明确报不可达；⑤ `NavfnPlanner` 等全向 2D 规划器对阿克曼显式报 `planner.kinematics_unsupported`，`SmacPlannerHybrid` 与 SE(2) 参考核按曲率约束规划；⑥ 明示真实阿克曼实车闭环执行与停车见证留待后续适配。 | `tests/test_sdd097_nav2_roam_fusion.py` (`TestAC6AckermannSecondChassisHeterogeneous`)、`tests/system/nav2_roam_paired_acceptance.py`（真实 Nav2 `SmacPlannerHybrid`） + `artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json` | **PASS（规划与独立运动学/自行车仿真层；实车运动未代签）**：Group A 同图同实体 `ent-east-bay-01` 切换 profile，Nav2 `SmacPlannerHybrid`（DUBIN）实测 `R_min=1.634 m`、闭环跟踪 `yaw_err=0.0986 rad`（零倒车/零原地转/零碰撞），`NavfnPlanner` 显式报 `planner.kinematics_unsupported`；Group B1 阿克曼绕行宽廊（`16.83 m` / `20.16 m`）闭环达标；Group B2 `1.0 m` L 形窄角灵遨通过（`8.0 m`）、双阿克曼规划器均诚实报 `no_path`。实车底盘执行与停车见证标明 `physical_execution_signed_off=false`。 |

## 迁移与回退

- **默认关闭**：生产与默认仿真配方均不启用 `nav2-readonly` profile，`EDGE_ROUTE_PLANNER_BACKEND` 默认为 `roam`，灵遨零配置变化。
- **启用可选 Nav2 只读对照**：
  ```sh
  # 1. 构建最小 Nav2 只读规划镜像（仅含 nav2_planner + costmap_2d + lifecycle_manager，无控制器/行为树）
  docker build -f docker/Dockerfile.nav2-planner -t edge-agent-ros/nav2-planner:jazzy .
  # 2. 启动可选 Nav2 只读 profile（隔离于灵遨运动链路）
  docker compose -f compose/nav2-planner-readonly.yaml --profile nav2-readonly up -d
  # 3. 核验 Nav2 只读桥健康与零控制输出证明
  curl -sf http://127.0.0.1:8142/health
  ```
- **一键停用 Nav2 并切回原灵遨 ROAM 配方**：
  1. 先核对当前无在途运动操作（若存在在途任务，按原 `task_id` / `operation_id` 完成停车与控制权交接）：
     ```sh
     curl -sf http://127.0.0.1:8765/api/state | python3 -c 'import json,sys; d=json.load(sys.stdin); print("active_op:", d.get("active_operation"))'
     ```
  2. 停用可选 Nav2 profile（不删除任何 `edge-agent-hardware_*` 持久化卷）：
     ```sh
     docker compose -f compose/nav2-planner-readonly.yaml --profile nav2-readonly down
     ```
  3. 确保站点配置恢复 `EDGE_ROUTE_PLANNER_BACKEND=roam`（或移除该环境变量与 `EDGE_NAV2_PLANNER_URL`），保持 `sdd058.route` 唯一注册；
  4. 核对服务健康与 `planning.survey_route` binding：
     ```sh
     curl -sf http://127.0.0.1:8138/health
     curl -sf http://127.0.0.1:8139/status | python3 -c 'import json,sys; d=json.load(sys.stdin); print("survey_ok:", "missions" in d or "status" in d)'
     curl -sf http://127.0.0.1:8090/agent/skills
     ```
  5. 若需回退整批代码变更：`git revert <SDD-097 commit>`，任务账本、地图库与 8 个持久化卷均无 schema 破坏性变更。

## 变更记录

- **2026-12-09（立项与基线核对）**：基于 `main@cb01927` + 当前工作树 `SDD-095` / `SDD-096` 未提交改动，创建 `SDD-097` 并在 `docs/specs/README.md` 登记为第 65 份活跃核心规格；完成 `planning.survey_route`、`sdd058.route@1.7.0`、`NavigatePath.action` / `SubmitMission.srv` 与 `ros_adapter` 清单核对，定义 AC-1 至 AC-6 与零副作用只读回退契约。
- **2026-12-09（实现与实测闭环）**：落地 `edge_contracts/nav2_planner.py`、`edge_contracts/semantic_costmap.py`（`ackermann_wheeled`）、`navigation/ackermann_planner.py`、`ros_adapter/nav2_readonly_bridge.py`、`ros_adapter/manifests/ackermann_ugv_wheeled.json`、`exploration/survey_route.py`、`exploration/survey_session.py`、`sdd058.route@1.8.0` 及可选只读部署配置（`compose/nav2-planner-readonly.yaml`、`docker/Dockerfile.nav2-planner`、`capabilities/nav2-planner/config/nav2_readonly_planner.yaml`）。在真实 ROS 2 Jazzy Nav2 `1.3.14` 隔离实测中定位并修复上游 `getWorldCoords`（`origin + mx * res` 缺 `+0.5*res`）与 `SmacPlannerHybrid` `floor(x+0.5)` 半栅格偏差（引入严格刚体平移 `T^-1 o Smac o T` 与软净空势场），复测命令 `unittest tests.test_sdd097_nav2_roam_fusion`（16/16）、`tests/system_suite.py --stages repository planner`（PASS）、`tests/system/known_map_acceptance.py`（5/5 PASS，终点误差 `0.0438 m`）、`tests/system/nav2_roam_paired_acceptance.py`（18/18 正例 + 5/5 反例 + 零运动计数 + 阿克曼 Group A/B1/B2 全 PASS）、`scripts/check_sdd.py --base main` 与 `git diff --check` 均通过；验收报告见 `docs/testing/sdd097-nav2-roam-fusion-acceptance.md`。待验范围：Orin NX 实板同窗口资源采样（本轮板端 `192.168.0.144` 离线）及真实阿克曼实车闭环运动/停车见证（需后续扩展 `NavigatePath.action` / `SubmitMission.srv` SE(2) 契约）。
