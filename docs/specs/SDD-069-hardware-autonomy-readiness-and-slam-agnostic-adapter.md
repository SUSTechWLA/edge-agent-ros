# SDD-069 实车自主闭环就绪（LingAo + Orin NX）、无预建图在线滚动导航与 SLAM 解耦 ROS 图巡检

## 背景与价值

在完成 `SDD-067`（三阶段仿真闭环）与 `SDD-068`（六层交互式地图工作台）后，对物理实车 `LingAo Compact 4WD / LAUGV-50C + NVIDIA Jetson Orin NX Super 16GB`（`EDGE_ENVIRONMENT=hardware`、`ROS_DOMAIN_ID=61`）进行上车前全链路源码走查，定位到 **7 个实车阻塞项**：

1. **前端与代理仿真硬门禁**：[`console/server/exploration_mission.py`](../../console/server/exploration_mission.py) 硬编码仅允许 `environment == "simulation"`（实车返回 `404 exploration.disabled`），[`exploration/survey_session.py`](../../exploration/survey_session.py) `Survey.show()` 固定返回 `environment="simulation"`，且 [`console/web/exploration-mission.js`](../../console/web/exploration-mission.js) 将非 `simulation` 环境置为 `connected = false`（禁用自然语言任务下发按钮）。
2. **会话服务 Gazebo 分区硬退出**：[`exploration/survey_service.py`](../../exploration/survey_service.py) 强校验 `EDGE_SURVEY_MODE == "isolated_gazebo"` 及 `GZ_PARTITION=sdd058_*`，在无 Gazebo 的 Jetson 板端启动即 `SystemExit`。
3. **仿真时钟 `/clock` 与激光坐标系硬编码**：[`exploration/survey_freshness.py`](../../exploration/survey_freshness.py) 与 [`exploration/survey_ros.py`](../../exploration/survey_ros.py) 强依赖 Gazebo `/clock` 话题与单一 `laser_link` / `base_link` 帧名；物理实车 `use_sim_time=false` 无 `/clock` 话题，且可能使用 `base_foot`、`body`（FAST-LIVO2）等帧名，导致 `snapshot()` 恒为空。
4. **双三维 Livox MID-360 缺少在线 `/scan` 切片发布与 SLAM 解耦状态**：实车配备前俯 `40°` `front_mid360` 与后向 `180°` `rear_mid360`（发布 `sensor_msgs/PointCloud2`），[`perception/rtk_livo_bridge.py`](../../perception/rtk_livo_bridge.py) 虽具备纯函数 `fuse_asymmetric_lidars_to_scan()`，但 ROS 节点尚未订阅实车 `PointCloud2` 实时切片输出 `sensor_msgs/LaserScan`（`/scan`），也未标注无关具体算法实现的 `slam_backend` 身份。
5. **无预建图（ROAM 卫星/坐标先验 + 在线滚动局部代价图）直航支持不足**：当实车首次进入未知园区/场地且尚未执行 `survey_area` 预先建图时，若操作员直接下发 WGS84 经纬度或局部相对坐标指令，`nav_step` 因无已发布地图直接阻断，未能像 ROAM 论文那样基于实时滚动局部栅格（`allow_mapless_navigation`）直接滚动规划推进。
6. **板端镜像与 `deploy/robot` 发布分支漏装 `edge_gateway` 与回环插件集**：[`compose.hardware.yaml`](../../compose.hardware.yaml) 内联 Dockerfile 未安装 `libjson-c-dev`、未编译 `src/edge_gateway`，亦未拷入 `ros_adapter` 与 `model_provider`；[`scripts/release_robot.py`](../../scripts/release_robot.py) 未投影 `src/edge_gateway/` 与 `host` 网络回环插件描述（原仿真插件指向 Docker DNS `http://survey-session:8139`，在实车 `network_mode: host` 下无法解析）。
7. **缺少无侵入的 ROS 2 计算图与 QoS 预检工具**：实车排障时，Agent 与工程师需要在不绑定具体 SLAM 节点名的前提下，自动核验当前域内活跃 ROS 2 节点、关键话题发布者数量及 `Reliability / Durability` QoS 匹配关系。

本次交付解决上述 7 项实车自主闭环阻塞并补齐单元测试与板端投影；物理实车现场长跑由上车联调阶段实地执行验证。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用既有 `exploration` 会话服务、`ros_adapter` 异构适配包、板端 Compose 叠加层及 `capabilities/hardware-autonomy/` 插件清单目录，不引入平行框架 |
| Definition | `ros_adapter/graph_inspector.py` 定义 `evaluate_ros_graph_readiness()` 与 `qos_compatible()`；`exploration/survey_freshness.py` 扩展 `observation_issue(..., require_sim_clock=...)` |
| Provider | [`exploration/survey_service.py`](../../exploration/survey_service.py)（`EDGE_SURVEY_MODE=attended_hardware` + `EDGE_HARDWARE_AUTONOMY_ACK=1`）、[`perception/rtk_livo_bridge.py`](../../perception/rtk_livo_bridge.py)（双 MID-360 `PointCloud2 -> /scan` 与 SLAM 位姿桥）、[`capabilities/hardware-autonomy/`](../../capabilities/hardware-autonomy/)（`127.0.0.1` 回环工具与运行时插件描述） |
| Consumer | [`console/server/exploration_mission.py`](../../console/server/exploration_mission.py)、[`console/web/exploration-mission.js`](../../console/web/exploration-mission.js)、[`compose/hardware-autonomy.yaml`](../../compose/hardware-autonomy.yaml)、[`scripts/release_robot.py`](../../scripts/release_robot.py) |
| 状态所有者 | `survey-session` 持有探索/导航会话状态；运动控制租约、速度钳位与急停闭锁仍由 `edge_core`、`edge_gateway` 与 `edge_adapter_wheeled` 持有 |
| 上下文与证据 | 完整保留 `task_id`、`operation_id`、`parent_event_id`、`calibration_id` 与 `map_ref`（无预建图模式绑定 `live-rolling-window`） |
| 宿主变更 | 无 `agent/kernel` 内核改动；仅在板端镜像与发布脚本中补齐已有 `src/edge_gateway` 与 `ros_adapter` 编译及目录投影 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 默认板端观察模式（未叠加 `hardware-autonomy.yaml`） | `/api/exploration-mission` 仍返回 `404 exploration.disabled` | 不启动 `survey-session` 或 `gateway` | 默认只读观察安全边界与既有板端验收 100% 兼容 |
| 实车自主模式缺少人工确认（`EDGE_HARDWARE_AUTONOMY_ACK!=1`） | `survey-session` 启动即拒绝退出 | 无运动指令发出 | 防止误加载叠加层导致无人看管实车运动 |
| 墙钟模式下传感器断流或跨源时间戳失步 | 拒绝进入新腿段 | 立即触发 `reconcile(..., cancel=True)` 停车并记录 `observation_issue` | 单调到达账龄（`pose/scan ≤ 1.2s`，`grid ≤ 3.0s`）与源间偏斜（`≤ 1.5s / 3.5s`）双重门禁 |
| 无预建图在线滚动直航后完成 `survey_area` 发布 | 自动优先绑定新晋升的持久化 `map_ref`（带 SHA-256 摘要） | 在途坐标直航完成后正常收口 | 兼顾首次进场未知空间直航（ROAM 模式）与高频语义复访确定性 |
| 底层切换不同 SLAM（`FAST-LIVO2` / `RTAB-Map` / 轮速里程计） | 通过标准 `Odometry` 与 `/edge/localization/status` 无缝接入 | 若切换期间位姿中断则按看门狗触发 `ZERO_TWIST_LATCH` | `ros_adapter.graph_inspector` 识别活跃后端并检查 QoS 匹配 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 墙钟模式 `clock=None` 下新鲜/失步传感器，及 `attended_hardware` 缺少 `ACK` | 新鲜互洽帧通过、跨源偏斜 `>1.5s` 报 `inter_sensor_stamp_skew`；缺 `ACK` 直接 `SystemExit` | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac1_*`） |
| AC-2 | `EDGE_ENVIRONMENT=hardware` 默认态 vs `EDGE_ALLOW_HARDWARE_SURVEY=1` + `OBSERVE_ONLY=1` | 默认返回 `None`（`404`）；显式开启后返回 `127.0.0.1:8139`，前端识别 `hardware` 显示 `实车在线` | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、[`tests/map_semantic_workbench.test.mjs`](../../tests/map_semantic_workbench.test.mjs) | 通过（`test_ac2_*`、`5/5` JS 测试通过） |
| AC-3 | 无已发布地图且 `allow_mapless_navigation=True` 时，分别下发未知房间名与 WGS84 经纬度 | 未知纯语义名拦截并给出 `mapless_semantic_unknown` 建议；经纬度目标解析至 `live-rolling-window` 实时栅格启动导航 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac3_*`） |
| AC-4 | 双 MID-360 `PointCloud2` 字节流解包切片；ROS 2 图含 `FAST-LIVO2`/`RTAB-Map` 及 `VOLATILE` QoS 错配 | 正确解包合成 `360` 束 `/scan`；准确识别 SLAM 类别并拦截 `VOLATILE -> TRANSIENT_LOCAL` QoS 错误 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac4_*`） |
| AC-5 | 核验 `compose.hardware.yaml` + `compose/hardware-autonomy.yaml` 配置及 `release_robot` 清单 | Compose 语法零错误；`src/edge_gateway/`、`ros_adapter/`、`capabilities/hardware-autonomy/` 全部纳入发布清单且使用 `127.0.0.1` 回环端点 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、`docker compose config` | 通过（`test_ac5_*`） |
| AC-6 | 既有仿真探索、回归选择器、文档与 SDD 门禁 | 全部既有消费者零退化通过 | `tests/system_suite.py --stages repository planner`、`scripts/check_sdd.py --base main` | 通过 |
| AC-7 | `ros_adapter/slam_adapter.py` 跨后端切换（`fast_livo2` / `rtabmap` / `slam_toolbox` / `wheel_imu_local`）、`graph_inspector.py` 服务与 TF 校验及 `livo` 通用化兼容别名 | 四类 SLAM 均以统一生命周期（`INITIALIZING -> TRACKING_LOCAL -> DEGRADED -> reset`）运行；图探针校验服务/TF/QoS 并规范化 `INDOOR_ODOM_HOLD`（兼容历史 `INDOOR_LIVO_HOLD`）；旧 `perception.livo_*` 模块保持等价重导出 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、[`tests/test_fastlivo2_rtk_fusion.py`](../../tests/test_fastlivo2_rtk_fusion.py)、[`tests/test_package_boundaries.py`](../../tests/test_package_boundaries.py) | 通过（`test_ac7_*`） |
| AC-8 | 实车二次深审修复：C++ `core`/`gateway` 参数化边界与 `base_foot` 子帧、`EDGE_ROS_DISTRO=humble` + `ROS_LOCALHOST_ONLY=1` DDS 同构、`/cmd_vel` 原厂速度仲裁链与 `CustomMsg`/`/obstacle_scan` 兼容 | `edge_core` 与 `edge_gateway` 编译并跑通 `board` 导航契约且支持参数化 `site_bounds_xyxy_m` 与 `base_frame_id`；`hardware-autonomy.yaml` 输出 `/cmd_vel` 接入 `vehicle_mode_mux -> vehicle_web_remote` 不旁路遥控接管；支持 `CustomMsg` 点云提取与 `/obstacle_scan` 透传 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、`tests/system_suite.py --stages board` | 通过（`test_ac8_*`、`board` 实编译契约通过） |

## 迁移与回退

1. **实车启用命令（Jetson Orin NX，宿主运行 Ubuntu 22.04 + 原生 ROS 2 Humble，`ROS_DOMAIN_ID=61`、`ROS_LOCALHOST_ONLY=1`）**：
   ```bash
   EDGE_ROS_DISTRO=humble EDGE_ROS_DOMAIN_ID=61 \
     docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml build core
   EDGE_ROS_DOMAIN_ID=61 EDGE_ROS_LOCALHOST_ONLY=1 EDGE_HARDWARE_AUTONOMY_ACK=1 \
     docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml up -d
   ```
2. **ROS 2 计算图与 QoS 上车一键预检**：
   ```bash
   docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml \
     exec edge-adapter-wheeled python3 -B -m ros_adapter.graph_inspector
   ```
3. **一键安全回退至纯只读观察模式**：
   - 执行 `docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml down`，随后按原只读流程运行 `sh scripts/deploy.sh hardware observe`（此时 `gateway`、`edge-adapter-wheeled`、`survey-session` 全部下线，`/cmd_vel_safe` 零发布者，`:8765` 恢复只读观察站）。

## 变更记录

- `2026-11-28`：新增 `SDD-069`；实现墙钟新鲜度校验、`attended_hardware` 双重确认门禁、无预建图在线滚动坐标/GPS 导航、双 MID-360 `PointCloud2 -> /scan` 实时切片、SLAM 解耦 `ros_adapter/graph_inspector.py`、`capabilities/hardware-autonomy/` 回环插件集、`compose/hardware-autonomy.yaml` 与 `release_robot.py` 打包补全；运行 `tests/test_hardware_autonomy_readiness.py`、`node --test tests/map_semantic_workbench.test.mjs`、`scripts/check_sdd.py --base main` 与 `tests/system_suite.py --stages repository planner` 全部通过；物理实车现场闭环待上车实测。
- `2026-11-29`：补齐 `ros_adapter/slam_adapter.py`（`BaseSlamAdapter` + 5 份内置 `ros_adapter/slam_manifests/*.json`）、强化 `ros_adapter/graph_inspector.py` 服务/TF 校验与只读 HTTP `:8137` 探针，并将 `edge_contracts/gnss_enu.py`（`INDOOR_ODOM_HOLD`）、`perception/slam_map_builder.py`、`perception/slam_gnss_bridge.py` 与 `console/web/exploration-mission.js` 中的 `livo` 硬编码全面清理为 SLAM 无关标准契约（原模块保留兼容导出）；二次深审修复 C++ `edge_core` / `edge_gateway` 参数化场地范围与 `base_foot` 子帧匹配、`compose.hardware.yaml` `EDGE_ROS_DISTRO=humble` 同构编译、`ROS_LOCALHOST_ONLY=1`、原厂 `/cmd_vel -> vehicle_mode_mux -> vehicle_web_remote` 仲裁链对齐及 Livox `CustomMsg`/`/obstacle_scan` 兼容桥接；通过 `repository`、`planner` 与 `board`（含 C++ 真实容器编译与 `navigation_contract.py`）门禁验证。
- `2026-11-29（v1.0.0 里程碑封版与工程规范同步）`：固化 6 节点 ROS 2 容器实车拓扑闭环预演回执与 C++ 停稳契约至 `artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/`；将 `src/edge_interfaces/package.xml`、`src/edge_core/package.xml`、`src/edge_gateway/package.xml` 版本统一升级为首个大里程碑 `1.0.0`（对齐 `scripts/check_release.py v1.0.0`）；新增面向全员与多 AI Agent 的《代码仓工程规范》（`docs/engineering-governance.md`、`.github/copilot-instructions.md`、`AGENTS.md`）、ROAM 风格交互式项目展示页（`docs/project-page/index.html`）以及多页面 GitHub Wiki 源稿（`docs/wiki/*.md`）与自动导出工具 `scripts/publish_wiki.py`（同步注册 `tests/test_selection.py`）；全套文档链接、仓库契约、包导入边界与 SDD 检查通过。
- `2026-11-30`：修复 GitHub Wiki 源稿（`docs/wiki/Home.md`、`docs/wiki/Six-Layer-Semantic-Atlas-and-ROAM.md`、`docs/wiki/Three-Stage-Autonomy-Closed-Loop.md`）中的标题可读性与 CommonMark/GFM 渲染缺陷：将 `Home.md` 英文缩写 `## TL;DR（一句话读懂本项目）` 改为直观中文标题 `## 一句话读懂本项目`；修复中文引号/括号与 `**` 紧邻触发 CommonMark 侧翼定界符奇偶反转、导致 `**` 字面量外露的问题；转义 GFM 表格内联代码中的竖线（`\|ΣΔθ\|`）避免单元格被提前切分；复跑 `tests/document_contract.py`、`tests/repository_contract.py`、`scripts/check_sdd.py --base main`、`scripts/publish_wiki.py` 导出核验与 `git diff --check` 全部通过，远端 `.wiki.git` 待执行同步推送。
- `2026-11-30`：新增通用异构机器人 ROS 2 首次部署/重启自检模块（`ros_adapter/bringup_selftest.py`、`scripts/robot_bringup_selftest.py`、`tests/test_bringup_selftest.py`，覆盖 `wheeled`/`quadruped`/`humanoid`/`uav` 传感器感知、心跳、封装线/角速度与 `SafetyShield` 校验及自然语言任务准入）；修复 `exploration/survey_session.py` 在 `deploy/robot` 无仿真模块时的可选导入；新增新手向边缘端首次部署与 QA Wiki（`docs/wiki/Edge-First-Deployment-and-Self-Test-Guide.md`）；已在实机 `LingAo + Jetson Orin NX`（`192.168.0.144`，`ROS_DOMAIN_ID=61`）实测 13/13 容器 `Up` 且自检输出 `NL Tasks: READY`。
- `2026-11-30`：在 `ros_adapter/bringup_selftest.py` 中新增轻量容器健康体检（`containers`：运行态/重启循环/`OOMKilled`/宿主机剩余内存）以及复杂环境实测障碍物安全门禁（`read_clearance` 自动读取 LaserScan 或 RealSense 深度图，`< 0.80 m` 禁前进、`< 0.45 m` 禁全向微动）；实机 `LingAo + Jetson Orin NX` 已启用 `edge-agent-ros.service` 开机自启、通过 13/13 容器健康检（`11352 MiB` 空闲内存），实测前方 `0.34 m` 障碍成功触发自检安全否决，并朝右侧 `1.60 m` 开阔方向完成 `-11.15°` 顺时针原地慢转回正闭环运动验收（净偏航误差 `-0.44°`）。
