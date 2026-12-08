# SDD-069 实车自主闭环就绪（LingAo + Orin NX）、无预建图在线滚动导航与 SLAM 解耦 ROS 图巡检

## 背景与价值

AC-LIO-6（v1.0.2）保留 0.4 s 停发和 1.0 s 原始最大断流。短断流后的 LIO 车体位姿或角位移越界、原厂轮速移动或观测空洞、源切换、第二次断流仍锁定当前代次。若车体位姿和独立轮速均停稳，仅 LIO 某帧估计的线速度或角速度超出原阈值，持续停发，自该异常之后重计至少 2.0 s 连续停稳的双时钟新证据。连续异常保持停发；同一套位姿界限和轮速覆盖需要从断流前保持到恢复时刻。每次恢复或锁定提供采样时刻和触发测量数值。已锁定实例保留原事实，新进程必须新建代次。验收包含实车静止 Odometry 重放、位移/轮速/双时钟故障反例和实际隔离 DDS。

2026-12-03，实车停车后独立订阅 65 s，554 帧 LIO 中 6 帧估计线速度超过 25 mm/s，1271 帧原厂轮速最大 0.358 mm/s。一次 0.400 s 间隙前后速度最高 40.685 mm/s，车体位置差最大 5.824 mm。该观察发生在旧适配器锁定之后，原事故未保留可区分线速、角速与位移的逐帧回执。Humble、Jazzy 各通过 10 项回归。Humble 的独立 ROS 输入在 0.65 s 断流后给一帧 41 mm/s，恢复输出延时 2.08 s、沿用原锚点，1.12 s 长断流持续停发。生产 corrected Odometry 的线速度来自 `R_world_imu.transpose()*v_world`、角速度来自 IMU 去偏陀螺，二者属 child IMU 系；独立预测话题的坐标声明不兼容这个输入契约。实车原始序列重放与新进程的场地验收另行记录。[65 秒实车观测](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/field-stationary-65s.json) · [Humble 回执](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/disputed-twist-humble.json) · [Jazzy 回执](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/disputed-twist-jazzy.json) · [版本清单](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/pose-1.0.2-manifest.json) · [配置与回退](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/pose-1.0.2-release.md)

2026-12-03，AC-LIO-4/5 隔离 DDS 回归。Humble、Jazzy 各 8 项检验位姿适配器，在 0.45、0.80 s 的注入短断流后，至少等待 0.5 s 连续证据再发布第一条当前位姿。1.12 s 长断流后均为零输出。Humble 重新编译 C++ 地图消费者，`pose_mode=external` 的默认与选装模式分别验证。选装模式保留同一 GID 原地图独有的占据格，接受新位置实测障碍，手工重置和外部端点更换均产生新 `map_load_time`。复测 `tests/test_fast_livo2_pose.py`、`ctest` 和 `tests/system/floor_pose_epoch.py <可执行文件> --preserve-gap`。回退恢复默认 `external_preserve_frame_on_gap=false` 并在站点安全点更换适配器与地图代次。现场验收独立于合成测试。[Humble 位姿](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/short-gap-humble.json) · [Jazzy 位姿](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/short-gap-jazzy.json) · [Humble 地图](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/map-short-gap-humble.json)

AC-LIO-5：地图消费者允许显式选择 `pose_mode=external, external_preserve_frame_on_gap=true`，用于自行验证同一坐标锚点才能恢复输出的外部定位提供者。对同一发布者 GID、同 frame pair 的一次输出空窗，清除跨窗插值历史和排队的扫描，保留已测地图内容及 `map_load_time`。新增地图观测须由新窗口内位姿配对。手动重置、源 GID 变化及模拟时钟倒退仍创建新代次，既有默认外部模式在断流时也创建新代次。锁止、传感器新鲜度、扫描匹配窗口由原接口保持。

AC-LIO-4（位姿适配器 v1.0.1）：已锚定的同一进程发现任一采样或到达间隔超过 0.4 s 即停发，状态为 `SUSPENDED`。仅当头一帧回归时两种间隔都不超过 1.0 s，且从停发前最后一帧至恢复的同源原厂轮速和位姿连续停稳、LIO 前后车体位姿一致，才允许在原坐标锚点上恢复。至少 0.5 s、五个连续的新鲜 LIO 样本和同一时间范围的轮速共同见证后，发布当前原始时间戳的位姿。绝不补发空窗。两源身份或帧名改变、倒时、长断流、轮证缺失、移动、姿态不连续进入本代次不可逆的 `BLOCKED`。下游新鲜度阈值和运动授权由原所有者保持。回退须使用新进程与新地图代次，已锁定的旧实例不能原地解锁。

2026-12-03 实车扩展前置记录：完成前 MID-360 → D435 空间标定后，用户要求本层自主探索、返回任务实测起点并保存语义导航地图。现场 FAST-LIVO2 话题无发布者，不能把点云预处理的 ready 标志作为 SLAM 已运行证据。先在停车锁保持时独立构建候选提供者，沿既有 `BaseSlamAdapter` / manifest 入口接入；原始驱动和唯一底盘安全出口保持各自所有权。

候选来源为本地 `chaos_ros_adaptation` 的 `src/fast_livo2`，父提交 `00fc6e397fa2d1844549ed2c03b7eec844f0e713`、包内来源 `hku-mars/FAST-LIVO2@0d2c034`。保留上游许可证、源码摘要及 Humble 兼容差异。独立构建与测试不授予运动权限，传感器话题、IMU/雷达/车体坐标、采样时钟、输出代次和静止漂移必须逐项实读。禁止直接使用另一机体的示例外参，禁止仅重命名 frame 把 IMU 位姿冒充底盘位姿。验收前不替换正式定位源；未验证的相机时间同步不作为视觉紧耦合已验收。回退入口为撤销候选服务与精确恢复前一版站点配置，原停车锁、地图与任务账本均保留。

位姿适配提供者 `ros_adapter.fast_livo2_pose` v1.0.0 只订阅标准 Odometry、发布具名车体 Odometry 与状态，不持有速度发布或运动授权。安装档明确 `T_base_imu`，按 `T_world_base = T_world_imu × inverse(T_base_imu)` 转换位置、姿态及杆臂速度，再用静止初始窗口冻结本轮局部原点。验收条件：AC-LIO-1 倾斜安装与非零杆臂的合成刚体转换正确；AC-LIO-2 初始化需连续静止且源时间推进，运动、旧帧、源更换、时钟回跳、断流及异常跳变不产生可用位姿；AC-LIO-3 真实 Orin 静止原始 LIO、转换后车体位姿、原厂轮速和消费者来源可逐帧追查。源码只证明前两项，第三项待实机。定位提供者更换必须先停稳并结束地图当前代次；新进程和新原点不可续接旧代次。

2026-12-03 AC-LIO-1/2 已在隔离网络验收。两个独立进程发送与消费 ROS Odometry，唯一发布者连续静止后适配器进入 READY，加入异名发布者后进入 BLOCKED，后续接收的新车体位姿数为 0。沿用源 stamp 的非零杆臂转弯、倾斜、协方差、两种时钟、新鲜度、重复代次及跨进程重启分别覆盖。Humble 与 Jazzy 各 5 项通过，Humble 联合既有适配器与就绪回归 19 项通过。生产部署需要持久的 epoch 目录，回退时撤下该输出，保留已认领 epoch。实现、测试、实测来源分别见 [位姿插件](../../ros_adapter/fast_livo2_pose.py)、[隔离测试](../../tests/test_fast_livo2_pose.py)、[Humble 实际 DDS 回执](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/humble.json) 与 [Jazzy 回执](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/jazzy.json)。上述输入均为合成轨迹，AC-LIO-3 由实机证据单独验收。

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

**AC-4 现场语义预检补充（2026-12-08）**。基础 ROS 图预检保持现有就绪含义。设施发现可显式要求指定的观察话题具有唯一 `std_msgs/msg/String` 发布者，未接入、类型不符或多发布者须返回未就绪。探针报告检查范围。图拓扑只覆盖注册状态；从新鲜图像、有效深度与现场标定，经识别到地图接纳的位置及来源，另由设施任务验收。外部感知提供者继续拥有其发布、切换和停止生命周期。

### AC-11 实车两种控制来源的停稳切换

2026-12-03 在隔离 Docker 实际构建 Core，2 项 CTest 通过。用 `python3 tests/system/survey_native_guard.py --core <built_edge_core_node>` 观测空账本为 idle，已受理操作为 occupied。强制中止 Core、用同一数据库重启，状态为 RECOVERY_REQUIRED，未发出错误的 idle。Gazebo 身体租约验收旁证在 `.ci-results/field-survey-native-20261203/body-runtime-gazebo.json`。本轮隔离测试使用 amd64，现场 Orin 编译与实车切换以独立证据归档。

新探索配置须显式选择。切换时先锁原厂停车并确认底盘静止、原工位无未结运动、Core 无在途任务。保留原厂 mux、HMI 和驱动；原 HMI 是 `/cmd_vel_safe` 唯一发布者。新守护进程启动保持停车，沿同任务的人员确认与显式 rearm 核验轮速、原厂零速和独占控制链。Gateway、Adapter、守护与感知的 ROS 执行身份对齐；上限前进 0.18 m/s、后退 0.14 m/s、转向 0.25 rad/s。丢失执行器、守护、租约或持续动作心跳时停止，保留原停车锁。回退在停车及排空后恢复原标定来源和被动 Adapter，不能用旧 Adapter 直接接原厂安全出口。独立实机验收需另行记录。

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 墙钟模式 `clock=None` 下新鲜/失步传感器，及 `attended_hardware` 缺少 `ACK` | 新鲜互洽帧通过、跨源偏斜 `>1.5s` 报 `inter_sensor_stamp_skew`；缺 `ACK` 直接 `SystemExit` | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac1_*`） |
| AC-2 | `EDGE_ENVIRONMENT=hardware` 默认态 vs `EDGE_ALLOW_HARDWARE_SURVEY=1` + `OBSERVE_ONLY=1` | 默认返回 `None`（`404`）；显式开启后返回 `127.0.0.1:8139`，前端识别 `hardware` 显示 `实车在线` | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、[`tests/map_semantic_workbench.test.mjs`](../../tests/map_semantic_workbench.test.mjs) | 通过（`test_ac2_*`、`5/5` JS 测试通过） |
| AC-3 | 无已发布地图且 `allow_mapless_navigation=True` 时，分别下发未知房间名与 WGS84 经纬度 | 未知纯语义名拦截并给出 `mapless_semantic_unknown` 建议；经纬度目标解析至 `live-rolling-window` 实时栅格启动导航 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac3_*`） |
| AC-4 | 双 MID-360 `PointCloud2` 字节流解包切片；ROS 2 图含 `FAST-LIVO2`/`RTAB-Map` 及 `VOLATILE` QoS 错配 | 正确解包合成 `360` 束 `/scan`；准确识别 SLAM 类别并拦截 `VOLATILE -> TRANSIENT_LOCAL` QoS 错误 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py) | 通过（`test_ac4_*`） |
| AC-5 | 核验 `compose.hardware.yaml` + `compose/hardware-autonomy.yaml` 配置及 `release_robot` 清单 | Compose 语法零错误；`src/edge_gateway/`、`ros_adapter/`、`capabilities/hardware-autonomy/` 全部纳入发布清单且使用 `127.0.0.1` 回环端点 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、`docker compose config` | 通过（`test_ac5_*`） |
| AC-6 | 既有仿真探索、回归选择器、文档与 SDD 门禁 | 全部既有消费者零退化通过 | `tests/system_suite.py --stages repository planner`、`scripts/check_sdd.py --base main` | 通过 |
| AC-7 | `ros_adapter/slam_adapter.py` 跨后端切换（`fast_livo2` / `rtabmap` / `slam_toolbox` / `wheel_imu_local`）、`graph_inspector.py` 服务与 TF 校验及 `livo` 通用化兼容别名 | 四类 SLAM 均以统一生命周期（`INITIALIZING -> TRACKING_LOCAL -> DEGRADED -> reset`）运行；图探针校验服务/TF/QoS 并规范化 `INDOOR_ODOM_HOLD`（兼容历史 `INDOOR_LIVO_HOLD`）；旧 `perception.livo_*` 模块保持等价重导出 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、[`tests/test_fastlivo2_rtk_fusion.py`](../../tests/test_fastlivo2_rtk_fusion.py)、[`tests/test_package_boundaries.py`](../../tests/test_package_boundaries.py) | 通过（`test_ac7_*`） |
| AC-8 | 实车二次深审修复：C++ `core`/`gateway` 参数化边界与 `base_foot` 子帧、`EDGE_ROS_DISTRO=humble` + `ROS_LOCALHOST_ONLY=1` DDS 同构、`/cmd_vel` 原厂速度仲裁链与 `CustomMsg`/`/obstacle_scan` 兼容 | `edge_core` 与 `edge_gateway` 编译并跑通 `board` 导航契约且支持参数化 `site_bounds_xyxy_m` 与 `base_frame_id`；`hardware-autonomy.yaml` 输出 `/cmd_vel` 接入 `vehicle_mode_mux -> vehicle_web_remote` 不旁路遥控接管；支持 `CustomMsg` 点云提取与 `/obstacle_scan` 兼容桥接 | [`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、`tests/system_suite.py --stages board` | 通过（`test_ac8_*`、`board` 实编译契约通过） |
| AC-9 | 运行 `scripts/publish_wiki.py` 导出至带 GitHub `.wiki.git` 远端的本地 Wiki 工作树 | 自动从 `.wiki.git` 远端解析实际 `owner/repo`（避免默认回退至私有仓导致 404）；Wiki 页面零 `viewscreen` Mermaid 动态代码块依赖（避免 `3.36 MB` 跨域脚本加载超时触发 `Unable to render rich display`），将全部 PNG 图片（含 `core-architecture.png`、4 幅 `wiki-*.png` 架构图及 `#six-map-deck` 六层截图）自包含拷贝至 `<wiki-repo>/images/` 并改写为 Gollum `[[/images/...]]` 标签 | [`tests/repository_contract.py`](../../tests/repository_contract.py)、[`tests/document_contract.py`](../../tests/document_contract.py) | 通过（`test_publish_wiki_*`） |
| AC-10 | 新增 C++20 `-O3` 原生感知包 `src/edge_perception_cpp/`（`edge_perception_node`）替代高频 Python 点云过滤、双 Mid-360/深度 `/scan` 切片融合与轮速-IMU-滚动占据栅格热路径，在容器内完成 `colcon build`、`ctest` 与仿真闭环实测 | 单 C++20 节点亚毫秒级完成：① 直接消费 `livox_ros_driver2` 26 字节 `PointXYZRTLT` 点云并按 Livox `tag & 0x3F == 0`、盲区/远距、自遮挡盒与 `O(N)` 3D 哈希体素离群点过滤输出 FAST-LIVO2 就绪 `10 Hz` `/livox/lidar_front/filtered`、`/livox/lidar_rear/filtered` 与 `/edge/perception/lidar_quality`（`engine: "cpp_O3"`、`proc_ms`）；② 非对称双 Mid-360（前 `+40°`、后 `180°` 附 `0.05 m` 安全裕度）+ D435 对齐深度（`16UC1`/`32FC1` 附 `0.04 m` 裕度）合成 `RELIABLE` `10 Hz` 360 束 `/scan`（未观测半球严格输出 `NaN`，绝不伪造 `16 m` 空旷）；③ 轮速+IMU 陀螺融合输出 `20 Hz` `/edge/perception/pose` 与 `10 Hz` `TRANSIENT_LOCAL` `240×240` Bresenham 滚动占据栅格 `/edge/perception/map`、`/edge/perception/status`（`engine: "cpp_O3"`、`map_proc_us`）、`/edge/survey/reset_mapping`（`std_srvs/Trigger`）及仿真 `/clock` 回退清零；`slam_gnss_bridge` 支持 `--external-scan-fusion` 轻量模式仅做 RTK + FAST-LIVO2 状态桥接 | [`src/edge_perception_cpp/test/perception_core_test.cpp`](../../src/edge_perception_cpp/test/perception_core_test.cpp)、[`tests/test_hardware_autonomy_readiness.py`](../../tests/test_hardware_autonomy_readiness.py)、Docker 仿真闭环实测 | **通过**：`-O3 -Wall -Wextra -Wpedantic` 零告警编译、`ctest` 通过（20k 点滤噪 `0.253 ms`、扫描融合+240×240 栅格 `0.163 ms`）；`compose/desktop-monitor.yaml` 实时仿真实测前雷达 `0.279 ms`、后雷达 `0.316 ms`、栅格 `58 µs`、`/edge/survey/reset_mapping` 通过、`perception+fusion` CPU 由 `19.01%` 降至 `6.88%`（`-64%`）且地图更新率提升 `5×`（`1.0 -> 5.0 Hz`，实车 `10 Hz` 雷达下同步至 `10 Hz`） |

### Orin NX 原生 LIO 候选的验收（AC-11）

候选以独立源码补丁、基线提交、板端二进制 SHA 和参数标识。停车采集同一段前 MID-360 原始点云、IMU 和独立轮速。在专用 DDS 域用同一份输入和相同参数对照基线，比较 1、2、4 线程上限，记录逐帧延迟 p95、扫描数、有效点数、点到平面残差和静止位移。稠密云有订阅或保存需求时应继续发布。传感器时间须从已验证的逐点绝对纳秒转换，保留稀疏点的实际时间差。缺少时间字段、字段单位错配或越界的扫描不进入估计。噪声筛选必须保留独立避障与停车观测的原始输入。

候选及其回放只能使用私有工作目录和独立节点，原版本和地图代次均由现场主管持有。运动期间不更换估计器。在车体静止、任务排空和原始记录冻结后才可切换版本并启动新地图代次。无可复现收益时保留原版。静止回放验收覆盖算力与局部几何一致性，运动下的地图闭环误差须另行实测。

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

- 2026-12-08 · 为 `ros_adapter.graph_inspector` 增加可选设施观察话题拓扑检查，并令 HTTP 图探针遵守同一 TF 配置。通过 `python -m unittest tests.test_hardware_autonomy_readiness` 验证缺发布者、歧义发布者、错误类型和唯一正确类型。只读隔离 Linux ROS 进程在无设备与合成发布者场景均返回实际拓扑。真实 D435 像素到多视角设施入图待站点验证。

- `2026-12-03（AC-11）` 在独立 ROS 2 port 源副本提供 [Orin LIO 补丁](../../capabilities/hardware-autonomy/fast-livo2-00fc6e-orin-perf1.patch)。ARM64 原生 CTest 覆盖 14 项，私域 164 静止录包回放对比 1、2、4 线程。在无稠密云用户的现场配置下，2 线程候选三轮发送到校正里程计 p95 为 45–53 ms，原 4 线程为 57–116 ms。实车前 MID-360 的同窗只读试验还验证了显式本地 UDP 接收缓冲可从 307 帧提升至 400 帧。整条运动、图像参与的视觉 LIVO 及各图像消费者仍待独立验收。复跑命令、工件身份、日志限制、回退和完整适用范围见 [板端交付记录](../../artifacts/verification/sdd069-orin-lio-perf-20261203/README.md)。

- `2026-11-28`：新增 `SDD-069`；实现墙钟新鲜度校验、`attended_hardware` 双重确认门禁、无预建图在线滚动坐标/GPS 导航、双 MID-360 `PointCloud2 -> /scan` 实时切片、SLAM 解耦 `ros_adapter/graph_inspector.py`、`capabilities/hardware-autonomy/` 回环插件集、`compose/hardware-autonomy.yaml` 与 `release_robot.py` 打包补全；运行 `tests/test_hardware_autonomy_readiness.py`、`node --test tests/map_semantic_workbench.test.mjs`、`scripts/check_sdd.py --base main` 与 `tests/system_suite.py --stages repository planner` 全部通过；物理实车现场闭环待上车实测。
- `2026-11-29`：补齐 `ros_adapter/slam_adapter.py`（`BaseSlamAdapter` + 5 份内置 `ros_adapter/slam_manifests/*.json`）、强化 `ros_adapter/graph_inspector.py` 服务/TF 校验与只读 HTTP `:8137` 探针，并将 `edge_contracts/gnss_enu.py`（`INDOOR_ODOM_HOLD`）、`perception/slam_map_builder.py`、`perception/slam_gnss_bridge.py` 与 `console/web/exploration-mission.js` 中的 `livo` 硬编码全面清理为 SLAM 无关标准契约（原模块保留兼容导出）；二次深审修复 C++ `edge_core` / `edge_gateway` 参数化场地范围与 `base_foot` 子帧匹配、`compose.hardware.yaml` `EDGE_ROS_DISTRO=humble` 同构编译、`ROS_LOCALHOST_ONLY=1`、原厂 `/cmd_vel -> vehicle_mode_mux -> vehicle_web_remote` 仲裁链对齐及 Livox `CustomMsg`/`/obstacle_scan` 兼容桥接；通过 `repository`、`planner` 与 `board`（含 C++ 真实容器编译与 `navigation_contract.py`）门禁验证。
- `2026-11-29（v1.0.0 里程碑封版与工程规范同步）`：固化 6 节点 ROS 2 容器实车拓扑闭环预演回执与 C++ 停稳契约至 `artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/`；将 `src/edge_interfaces/package.xml`、`src/edge_core/package.xml`、`src/edge_gateway/package.xml` 版本统一升级为首个大里程碑 `1.0.0`（对齐 `scripts/check_release.py v1.0.0`）；新增面向全员与多 AI Agent 的《代码仓工程规范》（`docs/engineering-governance.md`、`.github/copilot-instructions.md`、`AGENTS.md`）、ROAM 风格交互式项目展示页（`docs/project-page/index.html`）以及多页面 GitHub Wiki 源稿（`docs/wiki/*.md`）与自动导出工具 `scripts/publish_wiki.py`（同步注册 `tests/test_selection.py`）；全套文档链接、仓库契约、包导入边界与 SDD 检查通过。
- `2026-11-30`：修复 GitHub Wiki 源稿（`docs/wiki/Home.md`、`docs/wiki/Six-Layer-Semantic-Atlas-and-ROAM.md`、`docs/wiki/Three-Stage-Autonomy-Closed-Loop.md`）中的标题可读性与 CommonMark/GFM 渲染缺陷：将 `Home.md` 英文缩写 `## TL;DR（一句话读懂本项目）` 改为直观中文标题 `## 一句话读懂本项目`；修复中文引号/括号与 `**` 紧邻触发 CommonMark 侧翼定界符奇偶反转、导致 `**` 字面量外露的问题；转义 GFM 表格内联代码中的竖线（`\|ΣΔθ\|`）避免单元格被提前切分；复跑 `tests/document_contract.py`、`tests/repository_contract.py`、`scripts/check_sdd.py --base main`、`scripts/publish_wiki.py` 导出核验与 `git diff --check` 全部通过，远端 `.wiki.git` 待执行同步推送。
- `2026-11-30`：新增通用异构机器人 ROS 2 首次部署/重启自检模块（`ros_adapter/bringup_selftest.py`、`scripts/robot_bringup_selftest.py`、`tests/test_bringup_selftest.py`，覆盖 `wheeled`/`quadruped`/`humanoid`/`uav` 传感器感知、心跳、封装线/角速度与 `SafetyShield` 校验及自然语言任务准入）；修复 `exploration/survey_session.py` 在 `deploy/robot` 无仿真模块时的可选导入；新增新手向边缘端首次部署与 QA Wiki（`docs/wiki/Edge-First-Deployment-and-Self-Test-Guide.md`）；已在实机 `LingAo + Jetson Orin NX`（`192.168.0.144`，`ROS_DOMAIN_ID=61`）实测 13/13 容器 `Up` 且自检输出 `NL Tasks: READY`。
- `2026-11-30`：在 `ros_adapter/bringup_selftest.py` 中新增轻量容器健康体检（`containers`：运行态/重启循环/`OOMKilled`/宿主机剩余内存）以及复杂环境实测障碍物安全门禁（`read_clearance` 自动读取 LaserScan 或 RealSense 深度图，`< 0.80 m` 禁前进、`< 0.45 m` 禁全向微动）；实机 `LingAo + Jetson Orin NX` 已启用 `edge-agent-ros.service` 开机自启、通过 13/13 容器健康检（`11352 MiB` 空闲内存），实测前方 `0.34 m` 障碍成功触发自检安全否决，并朝右侧 `1.60 m` 开阔方向完成 `-11.15°` 顺时针原地慢转回正闭环运动验收（净偏航误差 `-0.44°`）。
- `2026-11-30（GitHub Wiki 图片自包含打包与远端自动识别）`：针对线上 Wiki（`SUSTechWLA/edge-agent-ros/wiki`）架构全景图与 `#six-map-deck` 六层地图截图无法展示的问题，生成高清光栅图 `docs/architecture/core-architecture.png` 替换 Wiki 源稿中的 `.svg` 引用（规避 GitHub Wiki 不支持 `.svg` 内联渲染的限制），并升级 `scripts/publish_wiki.py` 支持从目标 `.wiki.git` 远端自动识别 `owner/repo`（避免未传 `--repo` 时误指向私有仓 `ChaosOrderAI/dsh-edge-agent-ros` 导致 404）、将全部引用图片拷贝至 `<wiki-repo>/images/` 且输出兼容公开/私有仓与 Markdown 表格的 `[[/images/...]]` 标签；在 `tests/repository_contract.py` 新增 `AC-9` 回归断言并通过 `document_contract.py`、`repository_contract.py` 与 `check_sdd.py` 验证，远端 `.wiki.git` 待执行同步推送。
- `2026-11-30（消除 GitHub Wiki Mermaid Unable to render rich display 报错）`：实测复现 `Architecture-and-DSH-Harness` 页面 Mermaid 图表因 GitHub `viewscreen.githubusercontent.com` 跨域沙箱串行拉取 `mermaidMarkdown.js`（`1.82 MB`）与 `elk` 布局模块（`1.54 MB`）超过父页面富视图超时门限而熔断报错（且 `elk` 默认将 `L1` 倒置排在 `L4` 上方）；新增 4 套源码级矢量图与 `1.5x` 高清 PNG 光栅图（`docs/architecture/wiki-l4-l0-stack.{svg,png}`、`wiki-three-stage-loop.{svg,png}`、`wiki-ros-slam-adapter.{svg,png}`、`wiki-cloud-frontier-safety.{svg,png}`），替换 `docs/wiki/` 全部 4 处 Mermaid 代码块并纳入 `publish_wiki.py` 自包含 `[[/images/...]]` 打包；在 `tests/repository_contract.py` 增补零 ` ```mermaid ` 残留与 19 张 PNG 完整性断言，复跑 `tests/document_contract.py`、`tests/repository_contract.py`、`scripts/check_sdd.py --base main` 与 `git diff --check` 通过，并已同步推送至远端 `SUSTechWLA/edge-agent-ros.wiki.git`（提交 `8597bbd`）。
- `2026-11-30（Orin NX Humble 实车联调兼容修复）`：在灵遨 4WD + Jetson Orin NX（Ubuntu 22.04 / ROS 2 Humble / Python 3.10 / `rmw_fastrtps_cpp` / `ROS_DOMAIN_ID=61`）实机验证中，发现并修复三项板端运行问题：① `agent/kernel/task_facts.py` 对 Python 3.11+ 新增的 `sqlite3.Connection.setlimit` 增加 `hasattr` 兼容保护，消除 Python 3.10 下 `/agent/task-events` 返回 500（`agent.journal_unavailable`）；② `compose/hardware-autonomy.yaml` 与 `compose/calibration-hardware-mobile.yaml` 为所有 `network_mode: host` 的 ROS 容器统一补齐 `ipc: host`（并在 `console` 显式配置 `EDGE_BASE_FRAME=base_foot`、`EDGE_IMU_FRAME=livox_frame` 与双 Mid-360/RTK 话题默认值），打通 FastRTPS SHM 容器间通信，实机验证 `odom`（`21.4 Hz`）、`pose`（`21.4 Hz`）、`imu`（`43.9 Hz`）、`scan`（`9.9 Hz`）、`map`（`240×240`、`1.0 Hz`）与前/后双 Mid-360 及 D435 全链路实时在线；③ 待验范围：实车有人值守运动授权与自主标定闭环须在配置远端或板端 LLM 规划端点并确认场地净空与急停后执行。回退上述文件即可恢复旧配置。
- `2026-11-30（官方 livox_ros_driver2 驱动点云质量净化与 FAST-LIVO2 预处理链）`：新增纯标准库滤噪模块 `edge_contracts/mid360_filter.py` 与 ROS 2 高质量点云处理器 `perception/mid360_cloud_processor.py`（直接消费官方 `livox_ros_driver2` 的 26 字节 `PointXYZRTLT` 点云，严格按 Livox `tag` 位掩码 `0x3F` 剔除空间飞点/环境噪点/多回波幽灵、近距盲区与孤立离群点，并单帧原样保留逐点 `timestamp`/`line`/`intensity` 供 FAST-LIVO2 运动去畸变），同步在 `console/server/cockpit_streams.py` 启用 `tag` 滤噪、车体自遮挡剔除与静止态短窗玫瑰扫描稠密化（运动时自动退回单帧无拖影）。回退上述文件即可恢复原状；待验范围：待 FAST-LIVO2 建图节点上机运行后实测长时间闭环建图精度。
- `2026-11-30（C++20 -O3 传感器高频感知层重构 AC-10）`：针对高频传感器处理与占据栅格更新在 Python 下的 CPU 开销与帧率瓶颈，新增原生 C++20 ROS 2 包 `src/edge_perception_cpp/`（`package.xml` 版本 `1.1.0` 对齐全仓、`perception_core.hpp` 纯头文件算法、`edge_perception_node.cpp` 一体化节点与 `perception_core_test.cpp` 单元测试），将 Livox `PointXYZRTLT` `tag` 滤噪+孤立离群剔除、双 Mid-360 + D435 对齐深度 `/scan` 合成、轮速+IMU 航向融合与 `10 Hz` 滚动 Bresenham 占据栅格建图整体迁至 C++20 `-O3` 热路径；同步接入 `compose.hardware.yaml`、`docker/Dockerfile`、`compose/hardware-autonomy.yaml`、`compose/desktop-monitor.yaml`、`perception/slam_gnss_bridge.py`（新增 `--external-scan-fusion` 轻量模式）、`scripts/release_robot.py` 与 `tests/test_selection.py`。回退方式：在 `compose/hardware-autonomy.yaml` 将 `perception` 切回 `python3 /opt/edge/perception/node.py` 且 `slam-gnss-bridge` 切回 `--fuse-mid360-scan` 即可无损恢复旧 Python 路径；待验范围：实车 `192.168.0.144` 上电后验证真实双 `livox_ros_driver2` 负载下的板端 CPU 降幅与首单自主标定任务。
- `2026-12-01（实车 LingAo + Orin NX C++20 -O3 感知栈上线实测通过）`：在灵遨实机 `192.168.0.144`（Ubuntu 22.04 / ROS 2 Humble `aarch64` / `ROS_DOMAIN_ID=61`）的 `edge-agent-ros/hardware:v1.1.1-live` 镜像内完成 `src/edge_perception_cpp` 零告警编译与 `ctest` 通过（Orin NX `aarch64` 实测 20k 点滤噪 `0.709 ms`、扫描融合+240×240 栅格 `0.402 ms`），移除旧 Python `edge-mid360-processor` 并上线 C++ `perception` + `--external-scan-fusion` `slam-gnss-bridge` + NumPy 加速 `console`。真机双 `livox_ros_driver2` + D435 负载下实测：感知链总 CPU 由 `260.84%`（`99.15% + 104.48% + 57.21%`）骤降至 `18.16%`（`11.79% + 6.37%`，降幅 `-93.0%`）、内存由 `129.4 MiB` 降至 `65.8 MiB`（`-49%`）；稳态滤噪耗时 `0.42–0.80 ms`（前雷达实时剔除 `464` 空间/环境噪声点与 `15` 孤立飞点，输出 `7,798` 干净 `PointXYZRTLT`、`fast_livo2_ready=true`）、栅格积分 `85 µs`、`/edge/perception/map` 刷新率从 `1.0 Hz` 跃升至 `10.1 Hz`；旧镜像保留为 `edge-agent-ros/hardware:v1.1.1-prev` 可一键回退。待验范围：实车首次四孔板自主标定闭环及标定后真彩点云融合实测。
