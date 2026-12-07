# SDD-075 面向室内外与 Jetson Orin NX 预算的 FAST-LIVO2 + GPS 位姿层融合、重定位与手动高精地图

## 背景与价值

> 2026-12-03 独立审查补充：下述原验收数字保留为历史集成实验结果，不作为当前实车放行依据。原 6 项测试复跑通过，但新增反例发现定位、运动准入、地图证据及资源统计缺口；修复与实车复验进行中。参见[独立审查与升级验收](../testing/sdd075-independent-review.md)。原容器运行真实 ROS/C++ 控制链，标定记录与 LIVO 输入由合成夹具提供，不是实车 FAST-LIVO2 全链性能测试。

### 当前契约与实车验收边界

下述初版性能数字是特定合成场景记录，不能作为任意室内外环境的保证。当前 GNSS 在已输出的局部位姿之上估计 `SE(2)` 全局变换，未进入 FAST-LIVO2 的原始激光/视觉/IMU 联合残差，应称位姿层融合。现场 FAST-LIVO2 仍是 `img_en=0` 的 LIO 配置；相机时间对齐和完整视觉 LIVO 需另验。

现场严格模式由注册的 FAST-LIVO2 车体位姿适配器提供局部跟踪，感知节点唯一生成控制消费者的 pose/map/scan，GNSS 桥只给出有来源的全局变换和健康状态。每次发布必须保留真实采样时间，不能重复旧位姿来满足 50 Hz 指标。轮速仅作为此车型的独立停稳见证；`EpochContinuousOdomFuser` 的旧可选轮速桥不构成所有平台必需的定位依赖。

前雷达与相机外参通过不包含 GNSS 天线杆臂标定，也不证明接收机健康。室内有有效数据源但无定位的 `NO_FIX` 与接收机离线必须区分。2026-12-03 现场未发现 GPS/GGA 发布者；主动 GNSS 重定位未装，自动重定位关闭。只有输入来源、安装参数、时间、地图和定位代次均符合契约时才能使用全局对齐；无足够观测或净空时拒绝移动并请求所需人工信息。

### 初版设计目标与历史实现记录

面向 `LingAo 4WD + NVIDIA Jetson Orin NX（8 核 Arm Cortex-A78AE，16 GB 统一内存）`，目标建图底座采用 **FAST-LIVO2**（前俯 `+40°` `front_mid360` + 前视 `RealSense D435` 激光-惯性-视觉里程计），设计中的三阶段作业流程为：

1. **内场完成外参标定**（室内工位完成 `front_mid360 + D435` 外参标定；车载 GNSS 天线杆臂 `gnss_extrinsics` 由独立测量与来源验证补齐）；
2. **外场（含室内外连通区）完成手动采集 FAST-LIVO2 + GPS 高精地图**（遥控/手动推行采集 FAST-LIVO2 点云、里程计轨迹与同步 GPS，生成地理锚定高精地图并入库发布）；
3. **机器人开机自动重定位并自主导航**（无论机器人在**外场极度空旷无特征区**、**外场近建筑结构区**还是**室内无 GPS 区**任意未知位姿冷启动，以及在**室内 ↔ 室外频繁穿梭、GPS 浮动/多径/断流、外场空旷区 FAST-LIVO2 几何退化**等任何情况下，均须在 **Jetson Orin NX 嵌入式算力与内存红线内**稳定维持实时帧率并保障重定位效率、定位精度与自主导航稳定性）。

初版实现围绕以下 **7 项工程问题** 展开；其中安全、消费者与资源统计缺口在后续独立审查中修复，不能据此宣称已完成全工况实车验收：

1. **外场空旷区冷启动单天线 GPS 重定位死锁（Catch-22）与低速蠕动锚点漂移**：开机静止时局部 `odom` 从 `(0, 0, 0)` 起步，单天线 `/rtk/gngga` 静止仅能给出全局 `(East, North)` 坐标、无偏航角 `yaw`。原 `SingleAntennaRtkAligner` 要求已行驶 `≥ 1.20 m` 才置 `aligned=True`；而 `exploration/survey_session.py` 在 `require_global_alignment=True` 时因未对齐直接锁死拒绝移动（`localization_unaligned`）。同时，实车 `0.22–0.25 m/s` 起步加速阶段若更新静止簇里程计锚点会产生“尺蠖拖动”导致样本数无法增长。
2. **室内无 GPS 冷启动缺少基于 FAST-LIVO2 先验地图的零位移几何重定位能力**：当小车在室内门厅/走廊（`fix_quality == 0`）开机且无上次驻车热缓存时，纯 GPS 重定位器永远处于 `UNALIGNED`，缺少利用 FAST-LIVO2 高精地图室内墙体/门框结构特征进行零位移多分辨率相关性匹配（`INDOOR_LIVO_MAP_LOCK`）的互补重定位通道。
3. **GPS 协议等级过窄、缺少马氏门控与外场 FAST-LIVO2 退化无缝桥接**：原实现仅接纳 `/rtk/gngga` 的 `RTK_FIXED (4)`，忽略 `RTK_FLOAT (5)` / `DGPS (2)` 及标准 `sensor_msgs/NavSatFix`；无马氏距离（Mahalanobis）新息门控剔除 GPS 单点多路径跳变；当外场极度空旷导致 `FAST-LIVO2`（`/aft_mapped_to_init`）发生几何退化跳变或断流时，原桥接节点直接在 `livo_odom` 与 `wheel_odom` 两个不同原点的坐标系间硬切，引发数米级瞬时位姿阶跃。
4. **缺少 FAST-LIVO2 + GPS 室内外联合纠偏编译器与大尺度稀疏瓦片 `MapStore`**：手动推行采集跨室内外大范围场地时，FAST-LIVO2 原始 `camera_init` 坐标系存在外场尺度/偏航累积漂移，且相邻无地面点立面瓦片易漏判墙体；生产侧 `exploration/survey_providers.py`（`MapStore`）此前有 `2 MB` 请求体上限且不支持持久化 `enu_origin`、`walk_graph`、`hd_tiles` 与 `indoor_reloc_grid`。
5. **`map (ENU)` 与 `odom` 双坐标系门禁冲突及长航段中途纠偏未刷新**：`survey_session.py` 硬校验 `map_ref["frame"] == snap["pose"]["frame"]` 且局部安全边界仅按 `map` 坐标裁剪，导致局部漂移 `odom` 帧超界拒动；长航段行驶期间若 `T_map_odom` 在线纠偏更新，未实时重投影当前航段目标与局部走廊栅格。
6. **实车运行时服务清单 ID 失配与控制里程计源分裂**：`capabilities/hardware-autonomy/runtime/sdd058.*.json` 原内部 `"id"` 写成 `"hardware.*"`，违反 `ServiceSnapshot` 的 `path.stem == item["id"]` 强契约导致实车 9 项运行时服务全部被判无效；且 `compose/hardware-autonomy.yaml` 中 `core`/`gateway` 与 `survey-session` 订阅不同里程计话题。
7. **NVIDIA Jetson Orin NX 嵌入式 CPU / 统一内存与 `50 Hz` 实时帧率预算约束**：Orin NX 仅 8 核 Arm Cortex-A78AE 与 16 GB 共享 LPDDR5（宿主机需运行原生 `FAST-LIVO2`、双 Livox 驱动与 RealSense 驱动）。若 Python 扫描配准阻塞单线程 ROS 回调、周期轮询 DDS 话题图（`get_topic_names_and_types`）、无上限缓存地图瓦片或容器未配置硬 `cpus` / `mem_limit == memswap_limit`，会引发 `50 Hz` 位姿抖动甚至 NVMe Swap 卡死。

**本次解决**：
- 新增纯标准库核心引擎 `edge_contracts/gnss_relocalization.py` 与 `edge_contracts/hd_map_tiles.py`，升级 `edge_contracts/gnss_enu.py` 与 `edge_contracts/calibration_registry.py`；
- 构建 **FAST-LIVO2 + GPS 全工况五模态混合重定位器 + 无缝防退化里程计融合器（`EpochContinuousOdomFuser` + `GnssSlamFusionEngine`）**：
  1. **外场双天线/航向直锁（`GNSS_DUAL_HEADING_INSTANT`）**：`0.00 m`、`< 0.1 s` 锁定；
  2. **驻车热缓存核验恢复（`WARM_START_GNSS_VERIFIED` / `WARM_START_SCAN_VERIFIED`）**：室内外重启自动用实时 GPS 或局部 FAST-LIVO2 结构扫描双重核验上次驻车位姿，`0.00 m` 恢复；
  3. **外场近结构区 GPS 种子 + FAST-LIVO2 扫描精配准（`GNSS_SEEDED_LIVO_SCAN_LOCK`）**：GPS 锁定局部搜索窗 + 平坦查找表相关性匹配，`0.00 m` 锁定；
  4. **外场空旷退化区 GPS + 安全扇区短基线自动微动重定位（`GNSS_ACTIVE_SHORT_BASELINE`）**：自动识别 `degenerate_open_field` 拒绝伪航向，经 `edge_core` 驱动 `~1.0 m` 安全微动在 `~5–6 s` 内精确解算全局航向；
  5. **室内无 GPS 区 FAST-LIVO2 结构子图多分辨率匹配重定位（`INDOOR_LIVO_MAP_LOCK`）**：在 `NO_FIX` 室内利用预填充似然场平坦偏移表 + 解耦坐标下降亚栅格精化（单次匹配 `< 20 ms`，对称长走廊主旁瓣比门控防 `180°` 翻转）实现 `0.00 m` 重定位与在线防漂移微调；
  6. **FAST-LIVO2 退化无缝桥接（`EpochContinuousOdomFuser`）**：实时监控 FAST-LIVO2 增量与轮速-IMU 一致性，遇外场空旷跳变或断流时零阶跃切换轮速-IMU 增量护航并自适应放大 EKF 过程噪声，恢复后无痕重锚；
- 新增 **FAST-LIVO2 + GPS 手动高精地图弧长一阶局部线性核回归纠偏编译器 `perception/manual_hd_map.py`**，升级生产 `MapStore` 支持 `8 MB` 请求上限、`0.15 m` 稀疏 `hd_tiles` 动态 `corridor_bounds` 裁剪、LRU 容量上限与 `indoor_reloc_grid` 持久化；
- 在 `exploration/survey_session.py` 落地 `RELOCALIZING -> NAVIGATING` 自动重定位状态机、`map↔odom` 双帧准入与中途 `T_map_odom` 实时刷新，提供原子工具 `relocalize_outdoor_pose` 与 0-LLM `plugins/skills/outdoor-relocalization.skill.json`，修复 `capabilities/hardware-autonomy/runtime/*.json` 清单 ID；
- **面向 Jetson Orin NX 完成全栈嵌入式资源与帧率加固**：`compose/hardware-autonomy.yaml` 全量 10 容器配置硬 `cpus`（总计 `3.60 核`）、`mem_limit == memswap_limit`（总计 `2,336 MB`，零 Swap 抖动）、`pids_limit`、`OMP_NUM_THREADS=1`、`MALLOC_ARENA_MAX=2`；`slam_gnss_bridge.py` 实现室外对齐态 `0.00 ms` 扫描短路、独立后台单槽匹配线程（无锁匹配 + `RLock` 微秒级状态提交）与零轮询 DDS 话题直绑。

**本次不解决**：双天线硬件底层固件烧录、跨城市高斯分带切换，以及完全无 GPS 且无任何先验几何边界的纯对称迷宫寻北。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用 `edge_contracts/` 公共纯算法层、`perception/slam_gnss_bridge.py` 定位桥、`exploration/survey_providers.py`（`MapStore`）、`exploration/survey_session.py` 会话状态机、原子工具清单 `relocalize-outdoor-pose.json` 与声明式 Skill `plugins/skills/outdoor-relocalization.skill.json`（严格遵循 `SDD-074` 确定性优先原则，重定位、手动采图与常规导航执行环路 **0 次 LLM 调用**） |
| Definition | 1) **`GnssSlamFusionEngine` & `EpochContinuousOdomFuser`（`edge_contracts/gnss_relocalization.py`）**：支持 `RTK_FIXED (4)`、`RTK_FLOAT (5)`、`DGPS (2)`、`SINGLE (1)` 及标准 `NavSatFix` 协方差输入；提供五模态重定位与几何可观性门禁（`degenerate_open_field` 拒绝盲猜航向）；对齐后运行 3 自由度 `SE(2)` EKF（含杆臂雅可比、马氏距离野值剔除与平滑步长钳位）。<br>2) **外场手动高精地图契约（`edge_contracts/hd_map_tiles.py` & `perception/manual_hd_map.py`）**：强校验阶段 1 `verified=True` 的 `active_calibration.json`（含 `front_mid360` 外参与 `gnss_extrinsics` 天线杆臂，硬门禁拒绝 `rear_mid360` 进入全局地图），通过弧长 `s` 一阶局部线性核回归消除手动采集期间的外场尺度漂移与室内外门洞边界偏置，以最近纠偏轨迹高度锚定立面瓦片地面高程，自动构建闭环拓扑 `walk_graph`、`0.15 m` 稀疏 `hd_tiles` 与 `indoor_reloc_grid`。<br>3) **开机自动重定位与 Orin NX 实时预算契约（`exploration/survey_session.py` & `compose/hardware-autonomy.yaml`）**：支持 `relocalize_outdoor_pose` 独立工具与 `navigate_survey_place` 前置自动重定位（`phase="RELOCALIZING"`），通过 `edge_core` 派发经 360° `/scan` 净空核验的短基线探测动作（`op = <task_id>/reloc/<k>`，`~1.0 m`）；巡航期间实时重投影 `active_map_goal`；容器组严格锁定 CPU / 内存 / 零 Swap 包络，扫描匹配后台异步执行，绝不阻塞 `50 Hz` `/edge/perception/pose`。 |
| Provider | `slam-gnss-bridge`（发布 `/edge/localization/status` 与 `50 Hz` 连续 `/edge/perception/pose`）、`manual-hd-map`（离线/准在线编译导入）、`survey-providers`（持久化并提供有界 LRU `hd_tiles` 裁剪）、`survey-session`（`/relocalize`、`/register-hd-map` 与 `/navigate` HTTP 工具端点） |
| Consumer | `agent`（0-LLM Skill Workflow 路由及复合自然语言编排）、`edge_core` + `edge_gateway`（仅消费统一连续 `/edge/perception/pose` 与 `/scan` 执行受控位移与 3 帧停稳核验）、`console`（展示重定位模式、收敛耗时、协方差精度与高精地图六层图谱） |
| 状态所有者 | `edge_core` + `edge_gateway` 独占物理底盘控制权与 3 帧静止见证；`slam-gnss-bridge` 持有 `T_map_odom` 与定位不确定度；`survey-providers`（`MapStore`）持有不可变高精地图归档；`survey-session` 持有重定位/导航任务进度；`agent` 持有语言任务终态 |
| 上下文与证据 | 保留完整 `task_id`、`operation_id`（含 `<task_id>/reloc/1` 与 `<task_id>/leg/<k>`）、`calibration_id`、`map_ref`（SHA-256 `revision`）、`relocalization_receipt` 与 Orin NX 资源/帧率遥测 `orin_nx_resource_and_framerate_telemetry` |
| 宿主变更 | 无 `agent/kernel` 变更；仅新增声明式 `plugins/skills/outdoor-relocalization.skill.json`、补充 `semantic-navigation.skill.json` 触发短语及对应工具清单 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 旧单帧室内站点（无 `enu_origin`、`frame="odom"`） | 保持 `T_map_odom = Identity`，不触发 GPS 重定位，既有 `SDD-058`～`SDD-074` 行为 100% 不变 | 不受影响 | 原单测与仿真套件全量回归验证 |
| 外场冷启动（单天线 GPS 有效、空旷无特征、航向未知） | 下发导航或重定位指令后自动进入 `RELOCALIZING`，选最开阔安全扇区经 `edge_core` 前进 `~1.0 m` 在 `~5–6 s` 内锁定 `T_map_odom`，随即无缝切入 `NAVIGATING` | 微动期间若遇到突发近距障碍，由 `edge_gateway` TTC 刹停并按原操作号对账 | 记录 `relocalization_started` 与 `relocalization_verified` 收据 |
| 室内无 GPS 冷启动（`NO_FIX=0`、具备已发布高精地图室内结构先验） | 后台单槽扫描匹配器在 `< 1.5 s`、`0.00 m` 零位移下锁定 `INDOOR_LIVO_MAP_LOCK`，穿门驶出室外后无缝切换 `RTK_FIXED` | 穿门过渡零里程计阶跃、零停车中断 | `reloc_motion_distance_m = 0.0` 与 `post_exit_localization_mode = RTK_FIXED` |
| 外场冷启动无 GPS 信号（`NO_FIX`）且无有效结构先验，或四周净空 `< 0.85 m` | 零速度输出返回 `BLOCKED`（`gnss_and_structure_unavailable` / `relocalization_clearance_insufficient`） | 物理位移严格 `0.00 m` | `#boundary-panel` 提示检查天线遮挡或移至开阔区 |
| 巡航途中外场 FAST-LIVO2 退化跳变、GPS 降级 `RTK_FLOAT` 或出现单点多路径跳变 | 新息马氏门控剔除单点野值；`EpochContinuousOdomFuser` 零阶跃切换轮速-IMU 护航；驶入无信号区无缝切入 `INDOOR_ODOM_HOLD` | `survey-session` 按最新 `T_map_odom` 动态刷新目标点，`edge_gateway` 跟踪 `50 Hz` 连续位姿零冲击 | `outliers_rejected`、`livo_degeneration_events_bridged` 与世界真值误差写入证据 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 五模态 FAST-LIVO2 + GPS 重定位与防退化融合白盒测试：① 双天线/航向直锁与热启动缓存核验；② 外场近建筑 GPS 种子+扫描精配准 vs 外场空旷区 `degenerate_open_field` 门禁 + 对称走廊 `180°` 歧义拒绝；③ 单天线短基线加权解算（含低速起步防尺蠖漂移）；④ **室内无 GPS（`NO_FIX=0`）FAST-LIVO2 结构似然场零位移重定位**；⑤ `SE(2)` EKF 马氏门控剔除 GPS 多路径尖峰 + **外场 FAST-LIVO2 退化跳变时 `EpochContinuousOdomFuser` 零阶跃切换与无损恢复** | 五模态精度 `< 0.05 m / < 1.5°`；空旷场与对称走廊严格拒锁伪航向；`4.8 m` GPS 野值与 `2.5 m` FAST-LIVO2 跳变无损拦截，连续 `odom` 步进误差 `< 0.01 m` | `tests/test_outdoor_gnss_relocalization.py` | **通过（6/6）**：五模态重定位、对称走廊拒锁、`4.8 m` 多径剔除与 `EpochContinuousOdomFuser` 退化/恢复零漏步全部断言通过 |
| AC-2 | 阶段 1 内场标定（`front_mid360 + D435` 外参及 `gnss_extrinsics` 天线杆臂）→ 阶段 2 **FAST-LIVO2 + GPS 室内外连通手动采图**（室内无 GPS 段 + 外场空旷漂移段 + `.pcd` 点云 + `rear_mid360` 隔离）→ 一阶局部线性核回归纠偏编译并经生产 `MapStore` 裁剪 `0.15 m` 四通道子图 | 未核验标定或混入 `rear_mid360` 严格拒绝；纠偏后全局配准 RMS `< 0.06 m`；生产 `MapStore.load(corridor_bounds=...)` 动态输出 `0.15 m` 局部子图与室内重定位锚点 | `tests/test_outdoor_gnss_relocalization.py` & `tests/system/outdoor_reloc_end_to_end_sim.py` | **通过**：`66.83 m` 跨室内外采图路线（`38` 个 GNSS 锚点）纠偏后 RMS **`0.0423 m`**，生成 `9` 块稀疏高精瓦片、`11` 节点拓扑图与 `3` 个室内锚点 |
| AC-3 | 阶段 3 全工况自动重定位状态机（外场空旷 `RELOCALIZING -> NAVIGATING` 微动锁位 & 室内无 GPS 零位移锁位）、`map↔odom` 双帧接力、异常零误动作拦截及 0-LLM Skill 路由 | 室内外冷启动下发自然语言导航指令均 **0 次 LLM 调用** 自动完成重定位与巡航；无 GPS 且无结构时 `0.00 m` 零位移 `BLOCKED`；`outdoor_relocalization` 与 `semantic_navigation` Skill `ready=True` | `tests/test_outdoor_gnss_relocalization.py` & `tests/test_skill_workflows.py` | **通过**：`skill/semantic_navigation@1.1.0` 与 `skill/outdoor_relocalization@1.0.0` 均 0-LLM 命中；无信号空旷场安全阻断位移 **`0.0 m`** |
| AC-4 | **模拟 NVIDIA Jetson Orin NX 资源上限（`--cpus="3.5" --memory="2048m" --memory-swap="2048m" --pids-limit=512`）**的隔离容器三阶段真实 ROS 2 + C++20 闭环仿真实验（阶段 1 标定 → 阶段 2 手动建图发布 → 阶段 3A 外场空旷冷启动重定位 + 抗 `4.8 m` 多径/`2.4 m` LIVO 跳变穿门入室导航 → 阶段 3B 室内 `NO_FIX` 零位移重定位 + 穿门出外场恢复 `RTK_FIXED` → 阶段 3C 安全阻断） | 1) 外场冷启动 `≤ 1.1 m`、`< 8.0 s` 锁定位姿；室内 `NO_FIX` `0.00 m`、`< 2.0 s` 锁定位姿；双向室内外到点世界真值误差 `≤ 0.20 m`；<br>2) **Orin NX 资源与帧率稳定性**：全栈 7 常驻服务峰值总 RSS `≤ 900 MB`、零 OOM、CPU 均值 `< 1.0 核`；`/edge/perception/pose` 均值 `≥ 44 Hz`（`p50 ≤ 26 ms`），`/scan` `≥ 8.5 Hz`，`/edge/localization/status` `5.0 Hz`，活跃 `/cmd_vel` `~20 Hz`；`compose/hardware-autonomy.yaml` 全容器显式声明 CPU/RAM/零 Swap 上限 | `tests/system/outdoor_reloc_end_to_end_sim.py` & `tests/test_outdoor_gnss_relocalization.py` | **通过**（原件：`artifacts/verification/sdd075-outdoor-gnss-reloc-20261203/summary.json`）：<br>• 阶段 3A：`0.999 m / 5.66 s` 重定位（`T_map_odom` 误差 `3.4 cm / 0.79°`），室外站误差 **`0.1226 m`**，穿门入室终点误差 **`0.1216 m`**（消除原始 `odom` `27.9 m` 漂移），剔除 `1` 次多径野值、桥接 `1` 次 LIVO 跳变；<br>• 阶段 3B：室内 `NO_FIX` **`0.0 m / 1.23 s`** 锁定（误差 **`0.0447 m / 0.28°`**），穿门抵外场东基站误差 **`0.0647 m`** 并自动恢复 `RTK_FIXED`；<br>• Orin NX 遥测：7 服务总峰值 RSS **`421.93 MB`**（cgroup 峰值 **`338.98 MB`**，单 C++ 节点仅 `28 MB`），CPU 均值 **`0.239 核`**（峰值 `0.481 核`）；位姿 **`47.35 Hz`**（`p50 = 11.04 ms`），控制 **`19.99 Hz`**，激光 **`9.66 Hz`**，地图 **`4.98 Hz`**，定位状态 **`5.00 Hz`** |
| AC-5 | 实车 `capabilities/hardware-autonomy/runtime/*.json` 清单 ID 一致性、包分层边界、消费者选测矩阵、六层地图前端契约与文档门禁回归 | `test_package_boundaries.py`、`test_selection.py`、`test_hardware_autonomy_readiness.py`、`test_fastlivo2_rtk_fusion.py`、`test_end_to_end_autonomy_loop.py`、`map_semantic_workbench.test.mjs`、`repository_contract.py`、`document_contract.py`、`check_sdd.py` 与 `git diff --check` 全部零错误通过 | 全量本地契约与回归门禁 | **通过**：Python 单测/契约套件、Node.js 六层地图工作台测试、`check_sdd.py --base main` 与 `git diff --check` 全部零错误通过 |

**AC-4 资源判据（R11）**。隔离容器须从本进程所在 cgroup 读取 CPU 配额、内存、swap 与 PID 上限，并记录指令集。逐服务 RSS 和 CPU 采样包括启动器、实际 C++ 节点以及观测到的子孙。同一进程以 PID 与启动时钟标识，重叠路径只计一次；服务重启、PID 复用与退出不能沿用旧 CPU 差分。900 MiB 依据同一采样时刻各服务 RSS 之和的最大值，同时记录独立的容器内存读数。缺少实际 Core 或 Gateway 进程、预算证据或有效采样时，本轮不满足该判据。低于采样间隔的短命进程与共享页重复计入 RSS 是逐进程测量的限制。

**Producer → Consumer → 测试阶段映射**：
- `edge_contracts/gnss_enu.py`、`edge_contracts/gnss_relocalization.py`、`edge_contracts/hd_map_tiles.py`、`edge_contracts/calibration_registry.py` → 全仓契约消费者 → `STAGES`
- `perception/manual_hd_map.py`、`perception/slam_gnss_bridge.py`、`exploration/survey_providers.py`、`exploration/survey_session.py`、`exploration/survey_service.py`、`exploration/survey_ros.py`、`plugins/skills/*.skill.json`、`capabilities/hardware-autonomy/**`、`compose/hardware-autonomy.yaml` → `Agent` / `Survey` / `Perception` / `Board` → `planner`、`observations`、`board`、`ui`、`campus-world`、`rover-commissioning`

## 迁移与回退

1. **实车三阶段接入（LingAo + Jetson Orin NX，`ROS_DOMAIN_ID=61`）**：
   - **阶段 1（内场外参标定）**：沿已部署的标定插件启动任务，核验后由标定所有者发布 `active_calibration.json`。本次已完成前 MID-360 与 D435 空间外参；此过程不生成 GNSS 杆臂或传感器时间标定。手动高精 GNSS 建图前必须另行验证相关标定分量，不能手写 `verified=true` 替代。
   - **阶段 2（外场手动采集 FAST-LIVO2 + GPS 高精地图）**：先确认真实跟踪、GPS 数据源、时间与安装参数，再在受控操作下采集。编译入口仍为 `python3 -B -m perception.manual_hd_map compile --bundle <采集目录> --calibration <已验证标定记录> --publish-url <已注册地图发布服务> --survey-register-url <已注册Survey服务>/register-hd-map`。没有合格观测时保持未知；轨迹或地点标签不证明可通行地面。编译和注册均需实际回执，不能将返回工具成功等同于真实地图质量通过。
   - **阶段 3（重定位与自主导航）**：使用现场完整 Compose 覆盖层及冻结镜像，核对服务和控制所有者、已结算操作、停稳状态及新鲜传感器。通过预检后才通过正常 Agent/Skill 入口发起任务。主动短基线移动必须受完整足迹净空与操作账本约束。`3.60 核 / 2.3 GB` 是配置预算，原 amd64 实验未证明 Orin 连同 FAST-LIVO2、传感器和可视化在此预算下达标。
2. **回退入口**：
   - 停止受影响的新请求，由控制所有者停稳并对账在途操作后再替换提供者。`EDGE_AUTO_RELOCALIZE=0` 须由实际进程重新读取配置后生效，不能代替停车、撤销已发动作或排空确认。
   - 使用现场快照恢复明确的源文件、镜像、清单和配置，保留已有任务、地图及操作账本；不得覆盖卷来回退业务数据。更换 LIO 或位姿进程时创建新 boot/epoch，保留历史 claim，消费者显式接纳新来源。旧地图只在消费者支持相应格式和帧契约时读取，不能保证任意新格式向旧版本兼容。
   - 本轮实际安装与回退入口见[独立审查报告](../testing/sdd075-independent-review.md)及[后端发布收据](../../artifacts/verification/sdd058-lingao-survey-20261203/commissioned-backend.json)。现场失联后不得按过期快照继续运动。

## 变更记录

- 2026-12-03，AC-4 / R11 修正 `tests/system/outdoor_reloc_end_to_end_sim.py` 的采样归属。每个被测服务具有独立进程会话，汇总其子孙 RSS 与按身份计算的 CPU 时间，报告记录实际 ELF 和所在 cgroup 上限。隔离 `edge-rover-local:sdd075-sim` 容器中运行 `R11_EXPECT_SMALL_CGROUP=1 R11_ROS_FIXTURE=1 python3 -B tests/test_outdoor_resource_accounting.py -v`，以 `--cpus=1.25 --memory=256m --memory-swap=256m --pids-limit=64`、可执行的临时目录、禁网和已加载的 Jazzy / 工作区运行环境复验。三项用例验证真实 Core/Gateway 子进程、持续耗用 CPU 与 24 MiB 内存的原生孙进程、重启、退出及 PID 复用。另在 3.5 核 / 2 GiB / 零 swap / 512 PID 的隔离容器中核对 AC-4 预算读取。此次只复验资源统计，原三阶段性能数保留其历史范围。[独立新回执](../../artifacts/verification/sdd075-independent-review-20261203/navigation-review/r11-corrected.json)

- **2026-12-03（独立审查、失败输入归档与升级验收补充）**：
  - **原因**：用户要求核验原 SDD-075 的合理性，并要求补足 Orin NX 加速、点云过滤质量，升级后开展实车自主探索、建图和导航。
  - **路径**：本规格、`docs/testing/sdd075-independent-review.md` 与 `artifacts/verification/sdd075-independent-review-20261203/` 中逐文件选取的合成复现入口及证据。
  - **AC-1 补充**：驻车位置相近不能独立证明旧航向；未知 NavSatFix 协方差不得提升为 RTK_FIXED；矛盾的连续野值不得因次数绕过一致性检验；过期里程计不得与新 GNSS 配对；异步 50 Hz/10 Hz 流的断流与恢复必须明确连续性或阻断，不得报告无损却漏位移。
  - **AC-2 补充**：严格模式必须具有所需 GNSS 杆臂来源；轨迹走廊、顶棚或低离群不能独立证明地面自由；降分辨率不能通过抽样漏掉已知障碍；注册地图不得覆盖在途任务。
  - **AC-3 补充**：缺失/稀疏扫描、未知栅格不得被作为完整净空证明；非法变换、错帧/错地图/过期代次不得出具重定位成功回执；按现场真实位姿生产者及消费者接线验收。
  - **AC-4 补充**：资源采样覆盖实际节点进程树或整个 cgroup；分别记录真实 LIO/LIVO 帧率、IMU 预测输出、延迟分位和最大间隔。Orin 优化须用同一数据包对照点保留、残差/轨迹与 CPU/GPU/内存，静止测试不能替代运动建图精度。
  - **复测与边界**：原 `test_outdoor_gnss_relocalization.py` 6/6 通过，新增反例确认失败行为，详细命令与源码摘要见审查报告。首次审查未改变运行代码或车辆控制；随后升级按上述 AC 独立验收，修复结果与现场结果分别追加，未验项不得沿用历史 PASS。

- **2026-12-03（规格立项、FAST-LIVO2+GPS 全工况重定位与高精地图实现、Jetson Orin NX 资源/帧率优化与三阶段闭环验收）**：
  - **原因**：解决实机在外场极度空旷弱特征场地及室内外过渡场景下的开机自动重定位、手动 FAST-LIVO2+GPS 高精建图与长程自主导航稳定性问题，并严格对齐 NVIDIA Jetson Orin NX 嵌入式算力、内存与实时帧率红线。
  - **变更路径**：`docs/specs/SDD-075-outdoor-gnss-relocalization-and-manual-hd-map.md`、`edge_contracts/gnss_enu.py`、`edge_contracts/gnss_relocalization.py`、`edge_contracts/hd_map_tiles.py`、`edge_contracts/calibration_registry.py`、`perception/manual_hd_map.py`、`perception/slam_gnss_bridge.py`、`exploration/survey_providers.py`、`exploration/survey_session.py`、`exploration/survey_service.py`、`exploration/survey_ros.py`、`exploration/site_config.py`、`plugins/skills/outdoor-relocalization.skill.json`、`plugins/skills/semantic-navigation.skill.json`、`capabilities/hardware-autonomy/hardware-site.yaml`、`capabilities/hardware-autonomy/site-default.json`、`capabilities/hardware-autonomy/runtime/*.json`、`capabilities/hardware-autonomy/tools/relocalize-outdoor-pose.json`、`scene/campus_large/navigation/tools/relocalize-outdoor-pose.json`、`compose/hardware-autonomy.yaml`、`tests/test_outdoor_gnss_relocalization.py`、`tests/test_hardware_autonomy_readiness.py`、`tests/system/outdoor_reloc_end_to_end_sim.py`、`tests/test_selection.py`、`docs/testing/outdoor-gnss-relocalization-and-hd-map.md`、`artifacts/verification/.gitignore`、`artifacts/verification/README.md`、`artifacts/verification/sdd075-outdoor-gnss-reloc-20261203/summary.json`。
  - **复测命令与结果**：运行 Python 契约与单元套件（`test_outdoor_gnss_relocalization`、`test_fastlivo2_rtk_fusion`、`test_hardware_autonomy_readiness`、`test_end_to_end_autonomy_loop`、`test_skill_workflows`、`test_package_boundaries`、`test_selection`、`repository_contract`、`document_contract`）、前端工作台套件（`node --test tests/map_semantic_workbench.test.mjs`）、`scripts/check_sdd.py --base main` 及 Orin NX 限额容器三阶段闭环仿真（`docker run --cpus="3.5" --memory="2048m" --memory-swap="2048m" --pids-limit=512 ... outdoor_reloc_end_to_end_sim.py`），全部以退出码 `0` 通过；全栈 7 服务峰值 cgroup 内存 `338.98 MB`、均值 CPU `0.239 核`、位姿 `47.35 Hz`、外场冷启动 `0.999 m / 5.66 s` 锁定、室内 `NO_FIX` `0.0 m / 1.23 s` 锁定、全航段到点真值误差 `0.0647–0.1226 m`。
  - **待验范围**：实车 `LingAo + Jetson Orin NX` 宿主机挂载真实 `FAST-LIVO2` 与室外 RTK/GPS 接收机开展外场空旷草坪/广场实地采图与冷启动路测。
