# SDD-097 第一阶段 Nav2 与 ROAM 只读融合及阿克曼异构验收报告

- **关联规格**：[SDD-097](../specs/SDD-097-nav2-roam-readonly-planner-fusion-and-ackermann-validation.md)
- **验收日期**：2026-12-09
- **基线源码修订**：`main@cb019271d40acfc95082f67c0ddc7d70e7c2ab00` + 当前工作树（完整保留 `SDD-095` / `SDD-096` 未提交修改）
- **原始证据原件**：
  - 真实 ROS 2 Jazzy Nav2 同图对照 + 零运动输出计数 + 阿克曼异构双组：[paired-benchmark.json](../../artifacts/verification/sdd097-nav2-roam-20261209/paired-benchmark.json)
  - 灵遨五阶段连续回归（工作树现编 `edge_core` / `edge_gateway` + Chromium CDP）：[lingao-known-map-5stage.json](../../artifacts/verification/sdd097-nav2-roam-20261209/lingao-known-map-5stage.json)

## 1. 验证环境与范围边界（主机 / 仿真 / 实车严格区分）

| 维度 | 本轮实测范围 | 镜像与版本身份 | 是否构成实车放行签收 |
|---|---|---|---|
| 主机契约与包边界 | Windows 宿主机 Verified PSF Python 3.13（`repository` + `planner` 全量门禁、`test_sdd097_nav2_roam_fusion` 16/16、`test_selection`、`test_package_boundaries`、`check_sdd.py --base main`、`git diff --check`、`docker compose config`） | 本地工作树 `cb01927+` | 主机契约签收 |
| 真实 ROS 2 Nav2 只读隔离仿真 | Linux/x86_64 Docker 隔离容器运行真实 `nav2_planner` + `lifecycle_manager` + `ros_adapter/nav2_readonly_bridge.py` + 独立 ROS 2 零运动监听节点 | `edge-agent-ros/nav2-planner:jazzy` (`sha256:d6143e8354f5`), ROS 2 `jazzy`, `ros-jazzy-nav2-planner 1.3.14-1noble.20261109.090519`, `ros-jazzy-nav2-smac-planner 1.3.14-1noble.20261109.090634` | **主机 Docker 仿真工况**（非 Orin NX 实板） |
| 灵遨五阶段连续仿真 | Linux/x86_64 Docker 隔离容器现编当前工作树 `src/edge_core` + `src/edge_gateway` + 生产 Survey/Agent/Console + Chromium CDP | `edge-rover-local:sdd077-orin` (`sha256:cc9cb45ee56e`), `current_cpp_build=true` | 仿真回归签收（保留既有灵遨执行链） |
| 阿克曼第二轮式底盘 | 只读规划层（ROAM Ackermann SE(2) + 真实 Nav2 `SmacPlannerHybrid` DUBIN）+ 独立闭环运动学自行车模型仿真（硬转向限幅 `|δ|<=atan(L/R_min)`） | `ackermann.ugv.wheeled` (`min_turning_radius_m=1.15`, `can_rotate_in_place=false`, `allow_reverse=false`, `require_goal_yaw=true`) | **仅规划与仿真层签收**；真实阿克曼底盘闭环与物理停车见证为**待验**（`physical_execution_signed_off=false`） |
| Orin NX 实板与真实车辆 | 本轮 Orin NX（`192.168.0.144`）离线不可达，未采板端同窗口功耗/热节流与实车运动数据 | — | **待现场实测** |

## 2. 真实 ROS 2 接收端零运动输出证明（AC-2）

在 `paired-benchmark.json` 整个测试窗口（16 次 ROS 图轮询采样 + 全部正反例与阿克曼规划调用）期间，独立 ROS 2 监听节点 `sdd097_zero_motion_monitor` 实测计数：

| 监测通道 | 实测计数 | 预期 | 结论 |
|---|---|---|---|
| `/cmd_vel` 消息数 | `0` | `0` | PASS |
| `/edge/cmd_vel_raw` 消息数 | `0` | `0` | PASS |
| `/cmd_vel` + `/edge/cmd_vel_raw` 发布者数峰值 | `0` | `0` | PASS |
| `/edge/submit_path` 服务数 | `0` | `0` | PASS |
| 运动 Action 服务数（`/edge/navigate_to`, `/edge/navigate_path`, `/navigate_to_pose`, `/follow_path`, `/follow_waypoints`） | `0` | `0` | PASS |
| 活跃 Action 服务清单 | `["/compute_path_through_poses", "/compute_path_to_pose"]` | 仅只读规划 Action | PASS |

## 3. ROAM vs 真实 Nav2 同图配对对比（AC-3 / AC-4）

每对请求严格共享同一发布地图、修订与 `canonical_map_digest`、起终点、`lingao_wheeled` 足迹与安全裕度（`r=0.30 m`, `margin=0.08 m`）、实时障碍快照与 `timeout_s=5.0 s`。所有用例稳态样本量 `N=5`、超时数均为 `0`；`open_space` 启用 `observed_prefix=true` 并严格分栏统计全局候选长度与已观测可执行前缀长度。

| 场景 | 规划器 | 规划成功 / 准入 | 全局长度 (m) | 已观测前缀 (m) | 最小净空 (m) | 终点误差 (m) | 冷启动 (ms) | 稳态 P50 (ms) | 稳态 P95 (ms) | 地图摘要核验 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `open_space`（含局部观测窗） | ROAM (`roam_astar`) | True / True | 9.000 | 3.750 | — | 0.000 | 27.86 | 12.51 | 12.87 | N/A |
| `open_space`（含局部观测窗） | Nav2 (`NavfnPlanner`) | True / True | 9.058 | 4.316 | — | 0.000 | 29.96 | 19.65 | 20.31 | True |
| `open_space`（含局部观测窗） | Nav2 (`SmacPlanner2D`) | True / True | 9.058 | 4.316 | — | 0.000 | 15.55 | 15.93 | 16.37 | True |
| `narrow_door`（1.2 m 门洞） | ROAM (`roam_astar`) | True / True | 9.576 | N/A | 0.518 | 0.000 | 30.31 | 30.17 | 30.47 | N/A |
| `narrow_door`（1.2 m 门洞） | Nav2 (`NavfnPlanner`) | True / True | 9.795 | N/A | 0.500 | 0.000 | 28.72 | 25.34 | 26.83 | True |
| `narrow_door`（1.2 m 门洞） | Nav2 (`SmacPlanner2D`) | True / True | 9.818 | N/A | 0.454 | 0.000 | 20.27 | **19.47** | **21.56** | True |
| `stairs_with_ramp_detour` | ROAM (`roam_astar`) | True / True | 10.577 | N/A | — | 0.000 | 32.74 | 32.58 | 33.25 | N/A |
| `stairs_with_ramp_detour` | Nav2 (`NavfnPlanner`) | True / True | 10.805 | N/A | — | 0.000 | 50.45 | 29.10 | 29.69 | True |
| `stairs_with_ramp_detour` | Nav2 (`SmacPlanner2D`) | True / True | 11.246 | N/A | — | 0.000 | 24.57 | **24.28** | **24.78** | True |
| `keepout_avoid_zone` | ROAM (`roam_astar`) | True / True | 9.365 | N/A | — | 0.000 | 22.35 | 22.51 | 23.51 | N/A |
| `keepout_avoid_zone` | Nav2 (`NavfnPlanner`) | True / True | 10.427 | N/A | — | 0.000 | 64.40 | 21.82 | 22.97 | True |
| `keepout_avoid_zone` | Nav2 (`SmacPlanner2D`) | True / True | 10.695 | N/A | — | 0.000 | 17.96 | **18.68** | **20.24** | True |
| `dynamic_live_obstacle` | ROAM (`roam_astar`) | True / True | 10.342 | N/A | 0.900 | 0.000 | 26.07 | 25.66 | 26.57 | N/A |
| `dynamic_live_obstacle` | Nav2 (`NavfnPlanner`) | True / True | 10.385 | N/A | 0.500 | 0.000 | 123.25 | 22.33 | 23.32 | True |
| `dynamic_live_obstacle` | Nav2 (`SmacPlanner2D`) | True / True | 10.583 | N/A | 0.500 | 0.000 | 21.64 | **22.04** | **22.53** | True |
| `unreachable_goal`（封闭不可达） | ROAM (`roam_astar`) | False / False | — | N/A | — | — | 24.44 | 24.23 | 25.27 | N/A |
| `unreachable_goal`（封闭不可达） | Nav2 (`NavfnPlanner`) | False / False | — | N/A | — | — | 92.60 | **7.00** | **7.53** | N/A |
| `unreachable_goal`（封闭不可达） | Nav2 (`SmacPlanner2D`) | False / False | — | N/A | — | — | 8.45 | **7.18** | **8.09** | N/A |

### 反例验收（5/5 PASS，AC-3 / AC-5）

1. `stale_map_revision`：双后端同步拒绝 `planner.map_revision_mismatch`，`fallback_used=false`。
2. `stale_localization`：双后端同步拒绝 `planner.localization_stale`，`fallback_used=false`。
3. `wrong_frame`：双后端同步拒绝 `planner.frame_mismatch`。
4. `nav2_offline_and_controlled_fallback`：无回退报 `planner.backend_unavailable`；运动前 `allow_roam_fallback=true` 切回 ROAM 通过同等准入并保留 `backend_error_code=planner.backend_unavailable`；`motion_started=true` 严禁静默回退。
5. `nav2_keepout_violation_candidate`：Survey 独立校验器拦截穿越禁行区候选（`path.keepout_violation`），回执完整保留 21 个原生 SE(2) 位姿。

## 4. 灵遨五阶段连续回归（AC-1）

- 命令：`python tests/system/known_map_acceptance.py --image edge-rover-local:sdd077-orin --output artifacts/verification/sdd097-nav2-roam-20261209/lingao-known-map-5stage.json`
- 结果：**PASS（Stage 1–5 全部通过）**，`current_cpp_build=true`，`ui=chromium`
- 关键实测：
  - Stage 1–2：0-LLM 试算路由、缺定位/错坐标系均零运动拦截；
  - Stage 3–4：同名消防栓 `poi-ad2ddfd8fe752739` 与 `known-map@b3f64f8d...` 一致，503 断联后接回原任务，暂停后完成独立停稳见证（`leg/1 CANCELED`）；
  - Stage 5：恢复续跑到达终点，实测终点误差 **`0.0438 m`**（4.38 cm），原操作 `cc787b24-0fb6-4a14-a210-95d1aa746ac1/leg/2` 与 Gateway `navigation.arrived`（`quiet_samples >= 3`）闭环吻合。

## 5. 第二底盘（阿克曼 `ackermann_wheeled`）异构验收（AC-6）

同一自然语言地点查询 `"东门泊位"`、同一语义实体 `ent-east-bay-01`、同一版地图 `campus_hetero_a@rev-ha-1`，仅切换 `vehicle_profile` 即可比较：

| 测试组 | 配置 / 规划器 | 状态 | 规划长度 (m) | 规划最小转弯半径 (m) | 闭环自行车仿真达标 | 仿真执行最小半径 (m) | 仿真终点误差 (m) | 仿真朝向误差 (rad) | 原地转 / 倒车步数 |
|---|---|---|---:|---:|---|---:|---:|---:|---|
| Group A（双车可达） | `lingao_wheeled` / ROAM | SUCCEEDED | 8.161 | — | N/A（差速） | — | — | — | — |
| Group A（双车可达） | `ackermann_wheeled` / ROAM SE(2) | SUCCEEDED | 8.438 | 1.218 | **True** | 1.440 | 0.029 | 0.257 | `0 / 0` |
| Group A（双车可达） | `ackermann_wheeled` / Nav2 `SmacPlannerHybrid` | SUCCEEDED | 8.623 | **1.634** | **True** | **2.052** | 0.219 | **0.099** | `0 / 0` |
| Group A（能力反例） | `ackermann_wheeled` / Nav2 `NavfnPlanner` | **BLOCKED** | — | — | — | — | — | — | 显式拒绝 `planner.kinematics_unsupported` |
| Group B1（窄角+宽绕行） | `lingao_wheeled` / ROAM | WAYPOINT | 15.738 | — | N/A | — | — | — | — |
| Group B1（窄角+宽绕行） | `ackermann_wheeled` / ROAM SE(2) | WAYPOINT | 16.830 | 1.210 | **True** | 1.206 | 0.063 | 0.258 | `0 / 0` |
| Group B1（窄角+宽绕行） | `ackermann_wheeled` / Nav2 `SmacPlannerHybrid` | WAYPOINT | 20.156 | **1.625** | **True** | **2.078** | 0.218 | **0.072** | `0 / 0` |
| Group B2（1.0 m 无绕行窄角） | `lingao_wheeled` / ROAM | WAYPOINT | 8.000 | — | N/A | — | — | — | — |
| Group B2（1.0 m 无绕行窄角） | `ackermann_wheeled` / ROAM SE(2) & Nav2 `SmacPlannerHybrid` | **PARTIAL (`no_path`)** | — | — | — | — | — | — | 均诚实报不可达，零误放行 |

> [!IMPORTANT]
> 现有 `NavigatePath.action` 与 `SubmitMission.srv` 仅携带二维 `geometry_msgs/Point` 序列，不含航向角、最小转弯半径或前进/倒车档位契约；本轮阿克曼验证仅在**只读规划与独立运动学自行车仿真层**完成，真实阿克曼实车闭环跟踪与物理停车见证作为下一阶段适配项单列，严禁以灵遨执行回执代签。
