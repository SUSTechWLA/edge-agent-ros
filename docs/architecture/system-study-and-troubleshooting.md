# Trek 全系统细节精读与故障定位手册

本文档面向项目负责人与核心开发者，将仓库截至 `SDD-068` 的全部核心机制、进程拓扑、数据流细节、关键物理参数门限以及排障定位路径整理在一处，便于日常按模块深入阅读，并在仿真或实车联调遇到问题时快速定位到具体层级、话题与源码文件。

---

## 1. 全系统运行拓扑：进程、端口、ROS 2 话题与持久化账本

系统在设计上严格遵守 **DSH（DeepSeek Harness）具身分离原则**：**认知规划层完全不碰高频 ROS 控制流，事实总线绝不直接授予运动控制权，物理运动与停稳见证由内核与适配层独占**。

### 1.1 核心常驻服务与 HTTP 端口分工

| 服务名（Compose） | 默认端口 | 源码入口 | 状态所有者 / 核心职责 | 是否连 ROS 2 DDS？ |
|---|---|---|---|---|
| `agent` | `:8080`（内部） | [`agent/service.py`](../../agent/service.py) · [`agent/kernel/`](../../agent/kernel/) | **语言任务与步骤终态唯一所有者**；维护 `tasks.db`，调用模型规划器，冻结插件版本绑定（`pin`）与 `operation_id`，执行后置独立验收（`verification.py`） | 否（纯 HTTP 契约，解耦底层 ROS） |
| `model-provider` | `:8134` | [`model_provider/`](../../model_provider/README.md) | 统一兼容 Ollama `/api/chat` 协议的模型路由层，支持本地 `qwen3:4b-instruct`（自动注入 `think=false` 省去思维链延迟）与云端 `deepseek-flash` 无缝切换 | 否 |
| `survey-session` | `:8139` | [`exploration/survey_session.py`](../../exploration/survey_session.py) | **探索建图与长程走廊接力编排器**；维护 `sessions.json`，驱动空白探索、多站串联、GPS 吸附、拓扑巡圈、动态障碍驻车复查，并向前端输出 `map_atlas` 六层投影 | 是（订阅位姿/栅格/语义观测，委托网关执行动作） |
| `survey-readonly` / `survey-maps` | `:8138` | [`exploration/survey_providers.py`](../../exploration/survey_providers.py) | **无状态规划算子与不可变地图仓（`MapStore`）**：提供 `/frontier`、`/semantic`、`/resolve`、`/route`、`/corridor-review`、`/topological-patrol`、`/publish`、`/load` | 否（纯确定性输入输出计算与 SQLite/文件存储） |
| `console` | `:8765` / `:8910` | [`console/server/main.py`](../../console/server/main.py) · [`console/web/`](../../console/web/) | 实时观测台与六层交互地图工作台（[`exploration-mission.html`](../../console/web/exploration-mission.html)）；归档事件至 `history.db`，反向代理任务与人工复核请求 | 是（只读订阅，零运动下发权） |
| `sensor-health` | `:8136` | [`perception/sensor_health/provider.py`](../../perception/sensor_health/provider.py) | 独立监控 RGB/Depth/Scan/PointCloud2/IMU 断流、延迟、坐标系错配与时钟重置，提供 `diagnose` 工具回执 | 是（只读订阅） |
| `core` + `gateway` | ROS Service/Action | [`src/edge_core/`](../../src/edge_core/) · [`src/edge_gateway/`](../../src/edge_gateway/) | **C++20 物理运动权威**：维护运动操作幂等账本，执行曲线纯追踪、矩形车身包络扫掠防撞、TTC 动态制动，并在 `≤ 0.12 m` 且连续 `≥ 3` 帧零速后签发停稳证明 | 是 |
| `edge-adapter-wheeled` | ROS 话题桥 | [`ros_adapter/edge_adapter_wheeled/`](../../ros_adapter/edge_adapter_wheeled/) | **异构 ROS 控制适配层（LingAo 轮式实例）**：核验底盘控制画像 SHA-256，执行速度/加速度钳位、前向激光近障硬刹、`250 ms` 断联 `SAFE_HOLD` 零速锁存与 `BodyAuthority` v1 租约管理 | 是 |
| `rtk-livo-bridge` / `perception` | ROS 话题桥 | [`perception/slam_gnss_bridge.py`](../../perception/slam_gnss_bridge.py) · [`perception/node.py`](../../perception/node.py) | 在线解算单天线 RTK + 高频里程计双帧对齐 `T_map_odom`（已对齐且无有效解时可转 `INDOOR_ODOM_HOLD`），维护 `24 m × 24 m` 随车滚动局部栅格，隔离前后非对称双 MID-360 点云 | 是 |
| `promo-studio` | `:8189`（按需） | [`task_recorder/promo_studio.py`](../../task_recorder/promo_studio.py) | 零控制权多视角自动切镜导播与倍速宣传片录制插件 | 否（通过 CDP 驱动前端只读画面） |

### 1.2 核心 ROS 2 话题契约一览

| 话题名 | 消息类型 | 发布者 → 订阅者 | 关键语义与排障要点 |
|---|---|---|---|
| `/edge/cmd_vel_raw` | `geometry_msgs/Twist` | `edge_gateway` → `edge_adapter_wheeled` | 网关规划出的原始跟踪速度；启用适配层时不直接进底盘 |
| `/cmd_vel` | `geometry_msgs/Twist` | `edge_adapter_wheeled` → 底盘驱动 / Gazebo | 经速度/加速度钳位、`250 ms` 看门狗与急停锁存校验后的最终安全控制指令 |
| `/stop_cmd_vel` | `std_msgs/String` | 安全监控 / 操作员 → `edge_adapter_wheeled` | 发送 `"stop"` 立即进入 `ESTOP_LATCHED` 锁死零速；发送 `"release"` 解除锁存 |
| `/edge/adapter/status` | `std_msgs/String` (JSON) | `edge_adapter_wheeled` → 观测台 / 验收器 | 输出 `state`、`epoch`、`forwarded_commands`、`clamped_commands`、`watchdog_trips`、`stationary_verified` |
| `/edge/body/command` / `/edge/body/state` | `std_msgs/String` | 控制器 ↔ `edge_adapter_wheeled` | `BodyAuthority` v1 物理租约线协议：`v1 <boot_hex32> <epoch_uint64> quiet\|ready\|held <owner>` |
| `/odom` | `nav_msgs/Odometry` | 底盘 / SLAM 前端 → `perception` / `gateway` | `odom → base_link` 连续平滑局部里程计（严禁在此话题直接注入 GPS 阶跃跳变） |
| `/edge/perception/pose` | `nav_msgs/Odometry` | `perception/node.py` → `survey-session` / `console` | 融合 IMU 角速度后的高频位姿 |
| `/edge/perception/map` | `nav_msgs/OccupancyGrid` | `perception/node.py` → `survey-session` / `console` | 实时局部占据栅格（长程模式下为 `240 × 240`、`0.10 m` 随车平滑重锚滚动窗） |
| `/edge/localization/status` | `std_msgs/String` (JSON) | `slam_gnss_bridge.py` → `survey-session` / `console` | 输出 `mode`（`RTK_FIXED` / `INDOOR_ODOM_HOLD` / `UNALIGNED`）、`t_map_odom [tx, ty, yaw]` 与累积消漂米数 |
| `/scan` | `sensor_msgs/LaserScan` | 激光桥 / 双雷达切片器 → `perception` / `gateway` / `adapter` | 局部 `360°` 二维近场避障截面（实车后向 `rear_mid360` 仅收缩 `5 cm` 后合并至此，绝不进全局 SLAM） |
| `/sdd058/semantic/observation` | `std_msgs/String` (JSON) | 视觉信标 / YOLO+OCR 节点 → `survey-session` | 单帧语义观测输入（含 `label`、拍照位姿 `pose`、墙面反投影点 `point`、置信度与帧摘要 `evidence_ref`） |

### 1.3 四大持久化状态文件（重启不丢账）

1. **Agent 任务账本 `tasks.db`（SQLite WAL）**：位于 `agent` 状态卷，记录每次自然语言请求、模型原始输入输出摘要、冻结步骤 `operation_id` 及后置验证决定（[`agent/kernel/ledger.py`](../../agent/kernel/ledger.py)）。
2. **探索与长程导航会话 `sessions.json`（原子写盘）**：位于 `survey-session` 状态卷，记录空白建图覆盖进度、多视角语义观测缓冲、是否晋升活跃底图（`promoted_navigation_map`）及多站接力队列（[`exploration/survey_session.py`](../../exploration/survey_session.py)）。
3. **不可变地图目录 `map-catalog.sqlite` + `<map_id>/<revision>/`**：位于 `survey-maps` 状态卷，存放 `manifest.json`、`occupancy.json`、`map.pgm`、`map.yaml`（及可选 `orthophoto.png`），每次加载均重新校验全文件 SHA-256（[`exploration/survey_providers.py`](../../exploration/survey_providers.py)）。
4. **运行复盘与模块事件库 `history.db` / `module-events.sqlite`**：位于 `console` 与各模块日志卷，按源游标去重归档，支撑时间轴回放与 `session.read` 按需取证（[`console/server/history.py`](../../console/server/history.py)）。

---

## 2. 三大核心自主闭环逐跳细读

### 2.1 阶段一：自然语言多视角传感器自动标定（`SDD-059` / `SDD-061` / `SDD-067`）

- **启动入口**：[`scripts/calibration_station.py`](../../scripts/calibration_station.py)（`--mode sim-mobile | sim-stationary | hardware`），可叠加 [`compose/calibration-ros-adapter.yaml`](../../compose/calibration-ros-adapter.yaml)。
- **闭环步骤**：
  1. 用户下发 `请帮我自主标定当前传感器`，`agent` 启动受限闭环反馈规划（`feedback_plan`，[`agent/planning.py`](../../agent/planning.py)）。
  2. `inspect_calibration_view` 识别前方固定四孔 ArUco 标定板（`four_hole_board`），构建局部 `semantic_scene` 子图。
  3. `plan_capture_views`（v6，[`navigation/view_motion_site.py`](../../navigation/view_motion_site.py)）在靶板前方生成 ROAM 语义代价走廊，筛选兼顾左右横向视差基线、RGB 九宫格覆盖与障碍净空的候选拍摄位姿。
  4. `move_to_pose` 走 `physical` 轨独占 `rover.base` 租约，驱动底盘微动换位；到位后由独立见证器 `navigation.pose_witness` 连续采集 `≥ 75` 帧确认线/角速度归零且误差达标，才算换位成功。
  5. `capture_calibration_observation` 同步录制静止窗口内的 RGB 帧与 `front_mid360` 点云（提取 4 个圆孔三维圆心与板平面法向）。
  6. 采满多样化姿态（如 7 组训练 + 5 组独立留出验证）后，`solve_sensor_extrinsics` + `verify_sensor_extrinsics` 在未参与拟合的留出集上验算三维孔心误差（门限 `RMS ≤ 25 mm`、平面角误差 `≤ 2.0°`），通过后签发不可变标定版本 `cal.rev.<sha256>`。

### 2.2 阶段二：陌生环境建图与六种地图的母本/派生关系（`SDD-058` / `SDD-065` / `SDD-067` / `SDD-068`）

系统支持两套互补的建图作业流，最终都统一收敛到相同的 `MapStore` 六层地图契约：

- **作业流 A（小范围陌生室内：全自主在线前沿探索 `survey_area` v2）**：
  1. 通过环境变量 `EDGE_SURVEY_CALIBRATION_RECEIPT` 自动读取阶段一回执并校验 `passed == true`，提取 `calibration_id`（[`exploration/site_config.py`](../../exploration/site_config.py)）。
  2. 从 `EMPTY_MAP`（全部栅格 `-1` 未知）起步，前沿规划器按**统一探索包络 `explore_radius = radius + clearance_margin_m`（如 `0.30 + 0.55 = 0.85 m`）** 选取可达未知边界点，避免把车塞进后续连续轨迹无法转身脱困的窄死角。
  3. 行进中同步接收 `/sdd058/semantic/observation`：单视角观测仅记为 `proposed`；若探索近尾声仍有 `proposed` 地标，自动触发 `RESCAN (refocus)` 寻找视线夹角差 `≥ 9°` 的替代机位补拍。
  4. 满足 **5 项多视角判据**（两帧置信度 `≥ 0.75`、原始帧哈希不同、时间差 `≥ 0.12 s`、机位移动基线 `≥ 0.18 m`、墙面反投影点偏差 `≤ 0.30 m`）后，沿 `anchor → observer_pose` 视线回退 `0.75–1.15 m` 并经全图 **BFS 自由空间连通性证明**，算出车头正对路牌的停靠位姿 `entrance_pose [x, y, yaw]`，晋升为 `confirmed`（[`exploration/survey_semantic.py`](../../exploration/survey_semantic.py)）。
  5. 覆盖达标后自动执行 **`Return-to-Staging`** 回撤至出发门厅高净空区，原子发布 `MAP_PUBLISHED`，并将 `promoted_navigation_map = True` 持久化，零重启直接成为后续语言导航的活跃底图。

- **作业流 B（百米级大园区/厂房：SLAM 无关 3D 点云母本扫描 + 一键烘焙）**：
  1. 实车运行外部成熟 ROS 2 SLAM 节点（如 `FAST-LIVO2`，消费 `front_mid360 + D435` + `/rtk/gngga`），保存**唯一原始物理母本**：彩色 3D 点云（`.pcd / .ply`）+ 同步语义门牌观测日志。
  2. 调用 [`perception/livo_map_builder.py`](../../perception/livo_map_builder.py) 滤除 `≥ 1.75 m` 室内天花板，按邻域地面高程阶跃 $\Delta z$ 与粗糙度 $\sigma$ 自动烘焙出轻量运行时六层视图：① 2D 占据栅格、② 多视角语义入口、③ 禁区与标定溯源、④ ROAM 四通道（含 `steppable` 台阶层）、⑤ 北向真彩正射 `orthophoto.png`、⑥ 稀疏拓扑路网 `walk_graph + structures`。

### 2.3 阶段三：自然语言理解、拓扑环绕与 ROAM 走廊接力（`SDD-064` / `SDD-066` / `SDD-068`）

1. **多步口语拆解与意图识别**：
   - `agent` 调用 `deepseek-flash` / `Qwen3` 将复合口语（如“先去前广场转转，再去南侧露台看看，到地方后报告位置”）拆解为多步工具序列（`Survey.poll` 支持 `<task_id>/step/1..16` 绑定）。
   - 若命中环绕/遍历语义（如“顺时针绕教学楼转一圈”），调用 [`navigation/topological_patrol.py`](../../navigation/topological_patrol.py)：LLM 仅允许在 `walk_graph` 合法节点 ID 上选点（严禁生造浮点坐标），再经 **DSH 确定性几何环绕门禁**核验简单闭合环有向累积角 $|\sum\Delta\theta| \ge 315^\circ$、包围面积 $|A| \ge 40\text{ m}^2$ 及顺/逆时针符号；断头路建筑直接 `0.00 m` 位移返回 `BLOCKED (topology_loop_disconnected)`。
   - 若输入 `GPS(lat, lon)`，经 `lla_to_enu` 投影后吸附至 `≤ 12.0 m` 内的可越障步道边，偏离路网同样 `0.00 m` 拦截（[`edge_contracts/gnss_enu.py`](../../edge_contracts/gnss_enu.py)）。
2. **分段高清走廊与 ROAM 四通道 A\* 搜索**：
   - 长程路径按 `≤ 17 m` 切分为子走廊段，结合实时 `T_map_odom` 旋转对齐到当前局部 `odom` 系。
   - [`exploration/survey_route.py`](../../exploration/survey_route.py) 与 [`navigation/grid_corridor.py`](../../navigation/grid_corridor.py) 同时叠加发布底图与实时滚动激光栅格：
     - **单调安全铁律（`monotonic_cell_admitted`）**：几何障碍（`cell > 49`）无条件一票否决；`steppable < min_steppable`（轮式 `LingAo` `0.70`、四足 `Go1` `0.35`）直接拦截台阶路段；`TTL` 过期自动退回纯几何规划。
     - **已观测安全前缀（`observed_prefix`）**：单次下发给 `edge_gateway` 的连续折线严格截断在实时激光已确认净空的前缀内。
3. **动态避障驻车复查与底层适配执行**：
   - 行进中若行人横穿或前方净距 `< 0.55 m`，`edge_gateway` 触发 TTC 刹停，`Survey` 进入 `RECHECKING_CLEARANCE`，调用 [`exploration/corridor_review.py`](../../exploration/corridor_review.py) 独立核验同一网关实例下连续 `≥ 5` 帧（`≥ 650 ms`）净空恢复后自动续跑。
   - 所有速度指令最终经 `edge_adapter_wheeled` 限幅与 `250 ms` 心跳看门狗守卫后送达底盘。

---

## 3. 核心物理阈值与算法参数速查表（调参与排障必查）

| 参数 / 门限 | 当前设定值 | 所在文件与函数 | 物理含义与修改影响 |
|---|---|---|---|
| 到点位置容差 / 静止帧数 | `≤ 0.12 m`（精细停靠 `0.085 m`）+ `≥ 3` 帧零速 | `src/edge_core/` · `exploration/survey_session.py` | 决定何时签发运动 `SUCCEEDED`；实机编码器有微小抖动时检查零速阈值 `0.02–0.025 m/s` |
| 适配层断联看门狗超时 | `250 ms` | `ros_adapter/manifests/lingao_orin_nx_wheeled.json` | 超过 `250 ms` 未收到新速度帧立即切入 `SAFE_HOLD` 锁零速并递增 `watchdog_trips` |
| 适配层前向激光硬刹距离 | `campus: 0.32 m` / `micro_motion: 0.25 m` | `ros_adapter/edge_adapter_wheeled/adapter.py` | 前向 `±38°` 锥区内激光小于该值立即拒绝正向前进速度（允许缓慢后退脱困） |
| 底盘外接圆半径 / 走廊净距裕度 | `radius = 0.30 m` + `clearance_margin_m = 0.25–0.55 m` | `scene/campus_large/teaching-navigation.json` · `survey_session.py` | 探索选点使用 `radius + margin`，确保扫图结束时不贴门框死角驻车 |
| 多视角语义确认 5 门限 | `conf ≥ 0.75`、`Δt ≥ 0.12 s`、**基线 `≥ 0.18 m`**、落点偏差 `≤ 0.30 m` | `exploration/survey_semantic.py` (`_multiple_views`) | 若实车外参未标准，移动后墙面反投影点偏差会 `> 0.30 m`，导致门牌一直卡在 `proposed` |
| 同标签观测空间去重步长 | `0.16 m` | `exploration/survey_session.py` (`update_semantic`) | 防止多块路牌同视场高频刷满 `94` 条滑窗挤掉早期基线视角 |
| 语义停靠位离墙回退距离 | `0.75 m / 0.95 m / 1.15 m` + 全图 BFS 连通 | `exploration/survey_semantic.py` (`_entrance`) | 沿 `anchor → observer_pose` 回退，确保停在墙正面自由区且车头正对目标 |
| 轮式 vs 四足越障门限 | `LingAo: min_steppable = 0.70` / `Go1: 0.35` | `edge_contracts/semantic_costmap.py` (`LOCOMOTION_PROFILES`) | 点云邻域高程阶跃 `5.5–16 cm` 映射为 `steppable ≈ 0.45`，轮式禁入、四足放行 |
| 单天线 RTK 航向锁定基线 | `RTK Fixed (quality=4)`、`HDOP ≤ 2.0`、轨迹跨度 `≥ 1.20 m` | `edge_contracts/gnss_enu.py` (`SingleAntennaRtkAligner`) | 单天线静止无航向，需在开阔区走满 `1.2 m` 完成 SVD 配准后才置 `aligned = True` |
| GPS 经纬度最大路网吸附半径 | `12.0 m` | `exploration/survey_session.py` (`max_gnss_snap_m`) | 超出 `12 m` 判定为落入建筑或禁行草坪，触发 `gnss_off_network` 零位移拦截 |
| 拓扑环绕闭合门限 | 累积有向角 `\|ΣΔθ\| ≥ 315°` 且包围面积 `\|A\| ≥ 40 m²` | `navigation/topological_patrol.py` (`verify_topological_plan`) | 杜绝在断头路上“原路去、原路回”伪造假绕楼（原路折返累积角为 `0°`） |

---

## 4. 故障定位速查表（遇到问题先查哪儿、怎么沟通？）

后续联调或上实机时，遇到任何现象可按此表 **1 分钟定位所属模块与取证命令**，把表中的「关键状态字段」发给我即可精准解决：

| 现象分类 | 最可能的原因层级 | 第一时间查看的接口 / 命令 | 对应源码文件 |
|---|---|---|---|
| **1. 下发自然语言直接报 `REJECTED` 或 `planner.not_configured`** | `L4` 模型路由或工具目录绑定未生效 | `curl http://127.0.0.1:8910/agent/tasks?id=<任务ID>` 看 `error.code`；查 `model-provider :8134/api/tags` | `agent/planning.py` · `agent/service.py` · `model_provider/` |
| **2. 多步自然语言第 2 步报 `invalid_task_binding` 或卡住** | `L3` 会话步骤号或工具版本不匹配 | 核对 `scene/.../navigation/tools/*.json` 版本（`survey_area` v2、`navigate_survey_place` v6）与容器挂载 | `exploration/survey_session.py` (`poll`) |
| **3. 刚扫完新地图，紧接着发导航报「未找到唯一的已发布导航地图」** | `L3` 动态地图晋升标志或坐标系不一致 | 查 `GET /api/exploration-mission` 中 `map_ref` 是否存在，以及 `/odom` 与地图 `frame` 是否同为 `odom` | `exploration/survey_session.py` (`publish`, `nav_step`) |
| **4. 探索时明明路过了门牌，地标却一直是虚线 `proposed` 不变实心 `confirmed`** | 语义核验 5 条件未满足（外参漂移导致落点偏差 `>0.30m` 或基线 `<0.18m`） | 在前端切到 **「② 多视角语义图」** 看采样视线扇区；或 `ros2 topic echo /sdd058/semantic/observation --once` 看 `point` 是否跳变 | `exploration/survey_semantic.py` (`_multiple_views`, `_entrance`) |
| **5. 探索或导航中途小车停住不动，前端显示 `等待核验停稳` (`RECOVERY_REQUIRED`)** | `L0` 网关重启（`boot_id` 变化）或里程计未满足 `≤0.025 m/s` 静止证明 | 查 `/edge/adapter/status` 的 `stationary_verified` 与 `docker logs gateway core` | `src/edge_core/` · `exploration/survey_session.py` (`reconcile`) |
| **6. 车在门口/走廊前停下显示 `通道复查中`，但前面明明没障碍** | 探索遗留近墙驻车净距 `< 0.55 m`，或实车前后雷达自滤除框太小扫到了自己车壳 | 在前端切到 **「① 占据栅格图」** 悬停看 `最近障碍 X.XXm`，或切 **「③ 安全包络图」** 看双环探针哪一侧变红！ | `exploration/survey_route.py` · `perception/slam_gnss_bridge.py` (`fuse_asymmetric_lidars_to_scan`) |
| **7. 轮式车在平地某处报 `locomotion_terrain_boundary` 拒走** | 点云地面高程噪声导致局部 $\Delta z > 5.5\text{ cm}$，触发 `steppable < 0.70` | 在前端切到 **「④ ROAM 四通道图 → 越障台阶层」**，切换 `LingAo / Go1` 按钮即可一眼看到哪几格被判成了台阶 | `perception/livo_map_builder.py` · `edge_contracts/semantic_costmap.py` |
| **8. 网关发了速度，但实车轮子不转或一顿一顿** | `ros_adapter` 看门狗触发（上游帧间隔 `>250ms`）、前向激光近障硬刹或急停未释放 | `ros2 topic echo /edge/adapter/status --once` 核查 `watchdog_trips`、`perimeter_blocks`、`state`（是否为 `SAFE_HOLD` / `ESTOP_LATCHED`） | `ros_adapter/edge_adapter_wheeled/adapter.py` · `ros_node.py` |
| **9. 室外进室内瞬间地图路线歪斜或跳变** | 检查浮动解（`quality=5`）进入 `RTK_FLOAT_HOLD` 后的变换、里程计连续性及时间同步 | 查 `GET /api/exploration-mission` 中 `long_horizon.localization` 的 `mode` 与 `rtk.fix_quality`（仅 `quality==4` 才允许更新 `T_map_odom`） | `edge_contracts/gnss_enu.py` · `perception/slam_gnss_bridge.py` |
| **10. 不确定车上哪个 ROS 驱动断了、QoS 不兼容或底层哪个 SLAM 在跑** | 传感器驱动掉线、`BEST_EFFORT/RELIABLE` QoS 不匹配或主机未授时 | 运行 `python3 -m ros_adapter.graph_inspector` 巡检计算图与 QoS，或在工作台输入 `检查导航传感器` | `ros_adapter/graph_inspector.py` · `perception/sensor_health/provider.py` |
| **11. 实车启动后 `/api/exploration-mission` 报 404 或 `survey-session` 退出** | 未显式开启实车自主门禁（默认只读保护） | 确认叠加 `-f compose/hardware-autonomy.yaml` 且传入 `EDGE_HARDWARE_AUTONOMY_ACK=1`、`EDGE_ROS_DOMAIN_ID=61` | `exploration/survey_service.py` · `console/server/exploration_mission.py` |

---

## 5. 推荐阅读顺序（按模块由浅入深）

建议按以下 **5 步**分阶段阅读，每一步都有对应的单元测试可边改边跑验证理解：

1. **先看公共契约层（零外部依赖，最容易读懂全局数据结构）**：
   - [`edge_contracts/semantic_costmap.py`](../../edge_contracts/semantic_costmap.py)（ROAM 四通道与轮/足参数）
   - [`edge_contracts/gnss_enu.py`](../../edge_contracts/gnss_enu.py)（WGS84 ↔ ENU 与单天线 RTK 航向配准）
   - [`ros_adapter/contract.py`](../../ros_adapter/contract.py)（五类异构机器人清单与 `SafeHold` 状态机）
2. **再看底层适配与运动安全边界**：
   - [`ros_adapter/edge_adapter_wheeled/adapter.py`](../../ros_adapter/edge_adapter_wheeled/adapter.py)（LingAo 速度钳位、激光近障与驻车核验）
   - 配合跑 `.\scripts\project-python.ps1 tests/test_ros_control_adapter.py -v`
3. **接着看建图、语义核验与 ROAM 路线规划（纯算法，输入输出最清晰）**：
   - [`exploration/survey_semantic.py`](../../exploration/survey_semantic.py)（多视角基线核验 + BFS 逆视线入口求解）
   - [`exploration/survey_route.py`](../../exploration/survey_route.py) + [`navigation/grid_corridor.py`](../../navigation/grid_corridor.py)（四通道走廊 A\* 与观测前缀截断）
   - [`navigation/topological_patrol.py`](../../navigation/topological_patrol.py)（LLM 拓扑选点与 `315°` 闭合环绕门禁）
   - [`perception/livo_map_builder.py`](../../perception/livo_map_builder.py)（3D 彩色点云烘焙六层地图）
4. **再看状态编排总枢纽**：
   - [`exploration/survey_session.py`](../../exploration/survey_session.py)（串起阶段二空白探索、标定溯源注入、地图自动晋升、长程接力与 `map_atlas` 投影）
   - 配合跑 `.\scripts\project-python.ps1 tests/test_end_to_end_autonomy_loop.py -v`
5. **最后看 Agent 内核与前端六图交互工作台**：
   - [`agent/planning.py`](../../agent/planning.py) · [`agent/kernel/verification.py`](../../agent/kernel/verification.py)（自然语言规划与后置独立见证）
   - [`console/web/exploration-mission.html`](../../console/web/exploration-mission.html) · [`exploration-local.js`](../../console/web/exploration-local.js) · [`exploration-mission.js`](../../console/web/exploration-mission.js)（六种地图前端渲染与拾取交互）
