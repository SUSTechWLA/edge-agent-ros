# SDD-065 面向实机双 MID-360 + D435 + 单天线 RTK 的 FAST-LIVO2 室内外超长程语义地图与导航融合

## 背景与价值

在完成 `SDD-064` 校园超长程多站巡航仿真后，通过对实车机载计算单元（**NVIDIA Jetson Orin NX Super 16GB**，`L4T R36.5.2`，Ubuntu 22.04，ROS 2 Humble，`ROS_DOMAIN_ID=61`）的实地联机勘察，确认了现场 **灵遨（LingAo）Vehicle-1 实车硬件参数、非对称传感器布局与现有驱动协议** 与通用仿真假设存在五项关键差异：

1. **前后双 Livox MID-360 无共视区，不能混入同一 SLAM 前端**：实车 URDF（`lingao_mid360.urdf.xacro`）中，`front_mid360`（`192.168.123.210`）安装于车头 `(0.215, 0.000, 0.200) m` 并向下俯仰 `+40°`（`pitch = 0.6977 rad`），与前向 **Intel RealSense D435**（`640×480@30Hz` 彩色与对齐深度，无内置 IMU）拥有充足共视区，可联合前雷达内置 `200 Hz` IMU（`livox_frame`）运行 **FAST-LIVO2**；而 `rear_mid360`（`192.168.123.211`）安装于车尾 `(-0.170, 0.110, 0.250) m` 且反向 `yaw = 180°`，被中部负载舱隔断，**与前雷达及相机零共视、难以做高精度联合外参标定**。若将后雷达并入 FAST-LIVO2 或全局建图，旋转运动时的外参残差会拉花墙面并污染 ESIKF 状态估计。
2. **车载 GPS-RTK 为单天线 NMEA JSON 协议而非标准 `NavSatFix`**：实车 `rtk_gnss_driver`（串口 `115200`，NTRIP WGS84 端口 `8002`）发布 `/rtk/gngga`（`std_msgs/msg/String`），载荷为 `{"gngga": "$GNGGA,...", "lla": [lat, lon, alt]}`。一方面单天线静止时无全局航向角（`Yaw`）；另一方面室内门厅与林荫遮挡区 `fix_quality` 会从 `4`（RTK Fixed）退化为 `5`（Float）、`1`（单点）或 `0`（断流）。
3. **单一 `odom` 坐标系无法兼容室外 RTK 纠偏与底层平滑控制**：原生 FAST-LIVO2 无全局回环与 GNSS 约束，百米至千米级行驶存在累积漂移；但若把 RTK 位置修正直接灌入 `odom`，进出教学楼大门瞬间的坐标跳变会引发 `edge_gateway` / `edge_core` 猛烈转向冲击。
4. **实车底盘尺寸与控制链路需精确对齐**：现场实车 `base_foot` 底盘盒体为 `467 × 329 × 190 mm`（轴距 `0.240 m`、轮距 `0.281 m`、轮径 `0.150 m`），订阅 `/cmd_vel_safe`（超时 `0.3 s`），并同时存在同构 URDF 的四足/轮足扩展机型（`go2_mid360s`、`go2w_mid360s`）。
5. **缺少 FAST-LIVO2 真彩点云到本系统语义代价地图的转换器与外部经纬度下发入口**：手持/车载 FAST-LIVO2 产出的 `.pcd`/`.ply` 真彩点云（同机 `/home/cas/maps/map_3d/*.pcd`）需自动生成 `survey-maps` 所需的真彩正射图、基于三维高差 $\Delta z$ 与坡度的 `steppable` 四通道语义层、拓扑路网及 3D 语义地标，同时支持自然语言地名与外部 WGS84 经纬度双入口统一调度。

本次交付在**不改动 C++20 `edge_core` / `edge_gateway` 运动安全权威**的前提下，建立 **“前向 `front_mid360 + D435` 跑 FAST-LIVO2 建图定位、后向 `rear_mid360` 严格隔离仅做局部盲区避障、单天线 `/rtk/gngga` + FAST-LIVO2 双坐标系（`map -> odom -> base_foot`）平滑融合、真彩点云转语义瓦片地图、自然语言/GPS 双入口走廊接力”** 的完整系统契约，并在校园 Gazebo 室内外跨场景仿真中完成闭环验证。实机容器镜像交叉推送与户外实地路测作为后续上线步骤单独执行。

## 设计与契约

### AC-GNSS-6 显式车体定位来源与真实 ENU 原点

AC-GNSS-7：单天线同停车位和旧航向不能证明重启后的全局朝向。缓存仅用于有相同地理原点的真实结构匹配，单点定位等待新基线。标准 NavSatFix 只输出实际质量与协方差，缺失精度不得进入紧约束。连续互相矛盾的 RTK 残差不改变已发布变换。传统双源桥须匹配新鲜的观测、保留同时间区间的轮速位移，跨源时钟空洞无法覆盖时显式停止提供连续位姿。地图消费者可用 `tracking_frame/global_frame/robot_base_frame/odom_epoch/odom_boot_id/tracking_source_gid/enu_origin/alignment_map_ref/tracking_stamp_ns` 核对对应关系。未知地图绑定不能借地理对齐回执确认地图匹配。局部扫描记录的创建时间不充当设备定位代次。

同一扫描的 `explore_odom` 发布者、原点与地图代次不随 GPS 变化。首次对齐与丢星后重获均需要可观测的真实运动基线，定位桥无运动接口。已对齐后，固定全局变换可跨越室内无星区，局部里程继续推进不确定度。重获需连续多条合格、时钟配对且对原变换残差一致的观测与足够基线，再恢复平滑约束。暂时的单帧波动不切换为新的全局坐标系。

实机可通过 `--tracking-manifest` 选用带车体帧与具名发布者的既有 SlamBackendManifest。定位桥只接纳该端点严格递增、新鲜的车体 Odometry，固定其 DDS 归属、frame pair 与配置身份。输入失联、源变更、时间倒退时撤下实时位姿。室内初次上电可依靠局部 LIO 报告 `INDOOR_ODOM_HOLD`、`aligned=false`，全局坐标与变换为空。GNSS 约束仅由同采样时段的真实合格 Fix、可溯源的天线安装与可观测基线产生。第一次有效 Fix 可建立该桥代次独有的 ENU 原点。室外约束失联后保留原变换、标注实时 Fix 失效并延续局部 LIO。此模式保持轮速、算法原生 IMU 原点、示例地理原点和上一地图的缓存与当前定位隔离。重启重新绑定；跨地图复用地理注册须另有确认。原仿真模式、显式传入原点与既有适配器清单保留行为。实车看到 GPS 数据与实测户外 GNSS 约束分别验收。

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 新增公共纯算法契约 `edge_contracts/gnss_enu.py`、真彩点云语义建图工具 `perception/livo_map_builder.py`、ROS 2 双坐标系定位与非对称双雷达避障桥 `perception/rtk_livo_bridge.py`，并在既有 `exploration/survey_session.py`、`exploration/corridor_review.py`、`agent/planning.py` 与 `console/web/exploration-mission.*` 上做向后兼容扩展。 |
| Definition | 1) **非对称传感器职责契约**：`front_mid360`（`slam_eligible=True`, `pitch=+40°`）+ `D435`（RGB + 对齐深度）驱动 FAST-LIVO2 输出连续 `odom -> base_foot` 与真彩点云；`rear_mid360`（`slam_eligible=False`, `obstacle_only=True`, 外参容差膨胀 `+0.05 m`）仅投射至局部实时避障栅格与虚拟 `/scan`，严禁进入 SLAM 前端或持久地图。<br>2) **单天线 `/rtk/gngga` + `map (ENU) -> odom` 融合契约**：校验 NMEA `*hh` 异或校验和与 `lla`；仅当 `fix_quality == 4`（RTK Fixed）、`hdop <= 2.5`、`diff_age <= 5.0 s` 时接纳厘米级位置约束；单天线开机通过 `≥ 1.2 m` 有效位移的杆臂补偿 Kabsch/SVD 轨迹配准（或先验地图初值）锁定全局 `Yaw`，低通平滑更新 `T_map_odom`（单步平移平滑限幅、室内失锁自动冻结 `T_map_odom` 零跳变保持）。<br>3) **真彩点云语义建图契约（`livo_map_builder`）**：消费 ASCII/Binary `.pcd` 或 `.ply`（含 `x,y,z,rgb`），按地面网格统计高程分位数、坡度角与邻格台阶高差 $\Delta z$，生成 ROAM 四通道（`risk`, `traversable`, `preferred`, `steppable`）、真彩正射 PNG、兼容 ROS `map_server` 的 `.pgm/.yaml` 及深度锚定的 `semantic_scene` 实体。<br>4) **双入口任务与双帧接力契约（`navigate_survey_place` v4）**：兼容地标巡航与 WGS84 `gnss_goal`（自动转站心 `ENU` 并按 `max_snap_m <= 12.0 m` 吸附至 `walk_graph` 可通行边）；`survey-session` 在 `map` 系规划走廊，每段下发给 `edge_gateway` 前用最新 `T_odom_map` 变换至连续 `odom` 系执行。 |
| Provider | `fast-livo2`（实机 C++ 节点或仿真高保真退化/漂移源）、`rtk-livo-bridge`（发布 `/edge/localization/status`、平滑 `T_map_odom`、360° 前俯后平双雷达融合 `/scan` 与滚动 `/edge/perception/map`）、`livo-map-builder`（离线/准在线点云转 `survey-maps` 资产）、`survey-session`（双帧走廊接力与边界拦截）。 |
| Consumer | `edge_gateway` / `edge_core`（仅消费连续 `odom` 位姿与 360° 避障扫描，控制权唯一）、`agent`（自然语言地名或经纬度解析）、`console`（展示 `RTK FIXED / FLOAT / INDOOR LIVO`、航向锁定、`map->odom` 纠偏量与双雷达分工状态）。 |
| 状态所有者 | `edge_core` / `edge_gateway` 独占运动控制权与碰撞停稳门禁；`rtk-livo-bridge` 持有 `T_map_odom` 与定位健康状态；`survey-session` 持有 `map` 系巡航进度与航段坐标变换快照。 |
| 上下文与证据 | 每段走廊动作记录 `operation_id = <task_id>/leg/<k>`、`global_frame: "map"`、`tracking_frame: "odom"`、下发时刻 `t_map_odom` 快照、`rtk_fix_quality` 与传感器角色审计字段。严禁在仓库或公开日志写入实车 NTRIP 账号密码与私密驻地坐标。 |
| 宿主变更 | `agent/planning.py` 增量识别经纬度目标句式（如“前往北纬…东经…”）并向后兼容 `v1`–`v3` 全部语义地标指令。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 未启用 `rtk-livo-bridge` 的旧站点（`SDD-058`、`SDD-064`）默认 `T_map_odom = Identity`，原单帧 `odom` 行为 100% 不变；挂载 `compose/campus-fastlivo2-rtk.yaml` 后启用双帧融合与 `lingao.vehicle1.mid360_4wd` 实车参数 | 不影响已有运行任务 | 站点 `enu_origin`（`lat0, lon0, alt0`）随地图 `revision` 摘要绑定 |
| 单天线开机未对齐 / 定位未收敛 | 若无室内先验初值且单天线尚未完成航向锁定，下发全局 `map`/GPS 导航时若请求强制高精度对齐则拦截或先在安全净空区执行对齐；若 `/rtk/gngga` 校验失败或坐标越界直接返回 `BLOCKED` | 行驶中室内进楼导致 `fix_quality` 降为 `0/1/5` 时，自动门控剔除劣质 GPS，冻结 `T_map_odom` 由 FAST-LIVO2 无跳变接管 | 状态迁移（`RTK_FIXED ↔ INDOOR_LIVO_HOLD`）写入任务事件与前端状态栏 |
| 后向雷达外参粗略 / 断流 | `rear_mid360` 独立健康计时；断流超过 `ttl_s` 时禁止倒车并在状态栏告警 | `rear_mid360` 点云带 `+0.05 m` 外参容差包络仅更新局部实时障碍层，永不污染 FAST-LIVO2 位姿与全局地图 | `sensor_roles` 明确标注 `front_mid360: slam+obstacle`、`rear_mid360: obstacle_only` |
| 外部经纬度落入禁区 / 建筑内 | `gnss_goal` 转 `ENU` 后距 `walk_graph` 可通行步道超过 `max_snap_m`（`12 m`）时零误动作拒绝（`gnss_off_network`） | 在途无关任务不受影响 | 前端 `#boundary-panel` 显示投射后的 `ENU` 偏差与最近合法地标建议 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 实车 `/rtk/gngga` JSON/NMEA 解析、WGS84↔ENU 转换与单天线轨迹航向解算白盒测试（含校验和损坏、`fix_quality` `0/1/4/5` 切换、杆臂偏移、室内断流零跳变保持） | 损坏 NMEA 与非 `Fixed` 解绝不污染紧位置更新；运动 `≥ 1.2 m` 后单天线航向解算误差 `< 1.5°`；室内断流瞬间 `map` 位姿跳变 `= 0.000 m` | `tests/test_fastlivo2_rtk_fusion.py` | **通过**：`400 m` 尺度 WGS84↔ENU 往返误差 `< 1 mm`；篡改校验和与伪造 `lla` 均拒绝；单天线带杆臂运动 `≥ 1.2 m` 后航向误差 `< 1.0°`；切入室内 `fix_quality=0` 时 `T_map_odom` 零跳变保持 |
| AC-2 | FAST-LIVO2 真彩点云（`.pcd` / `.ply`）转语义代价地图与非对称双雷达隔离测试（`front_mid360` `+40°` 俯仰 + `D435` vs `rear_mid360` `180°` 带外参扰动） | 真彩点云准确生成真彩正射 PNG、`.pgm/.yaml` 与基于台阶高差 $\Delta z$ 的 `steppable` 四通道栅格（区分 `LingAo` 与 `Go2` 四足门限）；`rear_mid360` 加 `5 cm / 3°` 外参误差绝不进入持久地图或拉偏里程计，但后方出现障碍时局部避障栅格准确标占 | `tests/test_fastlivo2_rtk_fusion.py` | **通过**：`2.4 m` 室内天花板点云被正确滤除、铺装地面 `steppable=1.0`、`10 cm` 路缘台阶 `steppable=0.45`（`LingAo` 拦截、`Go2` 放行），同步产出 `orthophoto.png` 与 `map.pgm`；`rear_mid360` 被全局建图严格拒绝且准确检出车后 `1.2 m` 障碍 |
| AC-3 | 双坐标系（`map -> odom -> base_foot`）长程走廊接力与 WGS84 经纬度路网吸附/越界拦截测试 | 当 `FAST-LIVO2` `odom` 存在累积漂移而 `T_map_odom` 持续纠偏时，`survey-session` 将每段 `map` 走廊准确投射至当前 `odom` 帧；合法经纬度自动吸附至步道，落入楼体/湖面的经纬度零误动作返回 `BLOCKED`（`gnss_off_network`） | `tests/test_fastlivo2_rtk_fusion.py` + Gazebo 实测 | **通过**：`前往GPS(52.002550, 4.372400)` 投射至 `ENU (37.8, 47.8) m`（偏离步道 `13.3 m`），实现 `0.00 m` 零误动作拦截并渲染 `#boundary-panel`。见 [01-gnss-off-network-boundary.png](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/01-gnss-off-network-boundary.png) |
| AC-4 | 校园 Gazebo 室内外闭环实跑（采用实车 `lingao.vehicle1.mid360_4wd` 参数：从**无 GPS 的室内门厅**出发 → 穿门进入室外捕获 `/rtk/gngga` `RTK Fixed` 在线消除人为注入的里程计漂移 → 执行**自然语言地标 + WGS84 经纬度混合长程任务**，全程双 MID-360 前建图/后避障） | 全程零碰撞；室内 `fix_quality=0` 平稳穿门，出楼后 `RTK Fixed` 平滑收敛 `T_map_odom` 且 `/cmd_vel` 无跳变尖峰；机器人精确抵达经纬度对应目标点（世界真值误差 `≤ 0.15 m`），前端实时显示 `LIVO2 + RTK` 状态与双雷达角色 | 校园 Gazebo 实跑 + 独立世界真值见证 | **通过**：跨越室内 `NO_FIX (0)` → 门廊 `FLOAT (5)` → 室外 `RTK_FIXED (4)` 实走 `51.37 m`（`11` 段），全程零碰撞、零浏览器报错；在人为注入 **`1.205 m`** 渐进里程计漂移下，`rtk-livo-bridge` 实时纠偏（`procrustes_rms = 0.006 m`），最终物理真值停稳误差 **`0.115 m`**（`map_pose` 与物理真值偏差仅 **`2.3 mm`**）。见 [truth-witness-final.json](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/truth-witness-final.json) 与 [fastlivo2-rtk-showcase.mp4](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/fastlivo2-rtk-showcase.mp4) |
| AC-5 | 实车脱敏硬件档案与上线清单核验 + 原有 `repository` / `planner` 消费者回归 | 实车 `lingao-vehicle1-mid360.json` 与硬件部署配置不含任何现场 NTRIP 密钥；既有 `SDD-058`～`SDD-064` 测试、`check_sdd.py --base main` 与 `git diff --check` 全部通过 | `tests/system_suite.py --stages repository planner` | **通过**：脱敏检查、`repository` 与 `planner` 套件、`check_sdd.py --base main` 及 `git diff --check` 全部零错误通过 |

## 迁移与回退

- **仿真闭环启动**：通过 `compose/campus-fastlivo2-rtk.yaml` 叠加在现有校园 Gazebo 栈上启动 `rtk-livo-bridge`、模拟 `FAST-LIVO2` 漂移/双雷达点云与 `/rtk/gngga` 室内外信号源，以及 `lingao.vehicle1.mid360_4wd` 实车参数。
- **Jetson Orin NX 实机部署**：在实车 `ROS_DOMAIN_ID=61` 下保持 `lingao_base_driver`（`/dev/lingao` -> `/cmd_vel_safe`）、`realsense2_camera`、`rtk_gnss_driver`（`/rtk/gngga`，NTRIP 凭据仅存于车端本地私有文件）与单前雷达 `FAST-LIVO2` 运行，启动 `rtk-livo-bridge` 订阅 `front_mid360`（`192.168.123.210`）LIVO 输出与 `rear_mid360`（`192.168.123.211`）被动点云即可无缝切换上线。
- **回退入口**：撤下 `compose/campus-fastlivo2-rtk.yaml` 即可退回 `SDD-064` 单一 `odom` 模式，所有历史地图与任务契约完全兼容。

## 变更记录

### 2026-12-03　车体定位清单与单天线故障复测

AC-GNSS-8（1.0.1）要求重定位短基线提案同时收到实测覆盖、足够的测距和当前里程坐标系下的已知可通行栅格。以车体半径和安全余量构造从当前位置到候选终点的完整扫掠范围，包括转向、路径侧面和终点。任一覆盖缺口、范围内未知或占用栅格、越过地图边缘时拒绝提案。ROS 栅格原点可以旋转，负坐标使用向下取整。返回候选仍需要 Survey 的正常仲裁，准入函数只计算几何结果。

1.0.1 按原导航评审输入复跑，无扫描、全未知仅一条远距射线、全方位近障均无提案；360 条已覆盖远距射线与可通行栅格得到 1.05 m 候选。新增检查包含栅格旋转、近侧未知和越图，Humble 联合通过 22 项。安装时 Survey 执行进程与定位桥应同时使用相同的公共几何准入版本。1.0.0 原包保留供审计。[原反例复跑](../../artifacts/verification/sdd065-gnss-upgrade-20261203/bootstrap-after.json) · [Humble 22 项](../../artifacts/verification/sdd065-gnss-upgrade-20261203/humble-regression-1.0.1.txt) · [1.0.1 发行清单](../../artifacts/verification/sdd065-gnss-upgrade-20261203/release-1.0.1.json)

车体定位桥 1.0.0 通过 `--tracking-manifest` 选择既有 `SlamBackendManifest`，固定车体位姿与健康回执的发布者、端点 GID、启动身份和定位代次。现场清单接受 `/edge/slam/base_pose` 的 `explore_odom → base_foot`。传感器健康区分没有报文、收到明确无解、源未经登记和已收到合格报文。首次实测合格观测可以冻结 ENU 原点，产生全局约束还需要经过验证的天线杆臂和实际运动基线。GNSS 安装被撤下仅影响全局约束，局部 LIO 可继续使用。现场 GPS 端点、天线杆臂与选定 HD 地图的绝对注册仍待核实。

AC-GNSS-6/7 的联合回归在隔离的 ROS 2 Humble 跑完 21 项，另一独立 Jazzy 实例通过 7 项。以单个真实 DDS 里程计消息和新 GGA 复测超时，过期后撤下当前位置，更新数保持零。两个合成输入分别以 50 Hz 和 10 Hz 驱动，连续轮速可见时覆盖落在两帧 LIO 之间的完整位移。单天线旋转 180° 后停在同一地点不能复用旧航向，10 次交替多径全部拒绝。复测命令为 `EDGE_TEST_GNSS_ROS=1 PYTHONPATH=.:tests:$PYTHONPATH python3 -m unittest test_vehicle_tracking_gnss test_fastlivo2_rtk_fusion test_outdoor_gnss_relocalization -v`，在独立 DDS 域执行。[Humble 联合回归](../../artifacts/verification/sdd065-gnss-upgrade-20261203/humble-regression.txt) · [Jazzy 回归](../../artifacts/verification/sdd065-gnss-upgrade-20261203/jazzy-regression.txt) · [过期里程计回执](../../artifacts/verification/sdd065-gnss-upgrade-20261203/dds-expired-odometry-after.json) · [GNSS 健康与坐标](../../artifacts/verification/sdd065-gnss-upgrade-20261203/dds-site-manifest-after.json) · [门控与异步位移](../../artifacts/verification/sdd065-gnss-upgrade-20261203/engine-after.json)

站点在停车安全点切换桥接进程。安装包包含四个 Python 模块和清单，依赖文件的 SHA 在同目录发布记录里。回退时停用新桥，恢复原备份镜像、挂载和启动参数，发布者按旧契约重新出现。两个进程不得同时发布同一定位状态。跨进程重启的 ENU 注册需重新确认，扫描会话保留自己的原始里程代次。室外接入时在清单显式登记接收机话题与发布节点 FQN，通过站点标定记录提供实测的 `gnss_extrinsics`，在真实运动上另验掉星、重获及地图对准误差。此次接收机样例来自隔离 DDS 测试。[部署文件与 SHA-256](../../artifacts/verification/sdd065-gnss-upgrade-20261203/release.json)

- **2026-11-27（实地勘察与规格立项）**：远程勘察车端 `NVIDIA Jetson Orin NX Super (16GB)`，确认 `lingao_mid360.urdf.xacro` 实测尺寸（`467×329×190 mm`，`base_foot`）、前俯 `40°` `front_mid360`（`192.168.123.210`）+ `RealSense D435` 共视组合、后向零共视 `rear_mid360`（`192.168.123.211`，仅用于局部避障）及单天线 `/rtk/gngga` JSON 协议，制定 `SDD-065` 融合规格与 `AC-1`–`AC-5`。
- **2026-11-27（融合实现与校园 Gazebo 室内外消漂闭环验收）**：
  - **原因与关键实现**：
    1. 新增 `edge_contracts/gnss_enu.py`：实现 WGS84↔ENU 精密投影、实车 `/rtk/gngga` NMEA 校验与 JSON 解析、杆臂补偿单天线 Kabsch/SVD 轨迹航向解算器（`SingleAntennaRtkAligner`）及拓扑路网经纬度吸附（`snap_enu_to_walk_graph`）；
    2. 新增 `perception/livo_map_builder.py`：支持 FAST-LIVO2 真彩 `.pcd`/`.ply` 点云滤除室内天花板并按局部高度差 $\Delta z$ 自动构建 `steppable` 四通道语义层、真彩正射 PNG 与 `.pgm/.yaml`，硬门禁拒绝 `rear_mid360` 进入全局建图；
    3. 新增 `perception/rtk_livo_bridge.py` 与 `compose/campus-fastlivo2-rtk.yaml`：融合前向 `+40°` `front_mid360` 与后向 `180°` `rear_mid360`（仅避障，`+0.05 m` 外参裕度），在线发布平滑 `T_map_odom` 与 `/edge/localization/status`；
    4. 修复 `navigation/grid_corridor.py` `allow_live_window` 下拒绝旋转子图 `yaw` 的限制及 `agent/planning.py` `points_in` 将 `GPS(lat, lon)` 误判为室内局部坐标的缺陷，升级 `navigate-survey-place.json` 至 `v4`、`sdd058.corridor` 至 `v1.6.0`，并在前端 `exploration-mission.js` 实时展示 `LIVO2 + RTK` 融合纠偏与非对称双雷达状态。
  - **变更路径**：`edge_contracts/gnss_enu.py`、`perception/livo_map_builder.py`、`perception/rtk_livo_bridge.py`、`navigation/grid_corridor.py`、`exploration/site_config.py`、`exploration/survey_ros.py`、`exploration/survey_session.py`、`exploration/corridor_review.py`、`agent/planning.py`、`console/web/exploration-mission.js`、`scene/campus_large/navigation/lingao-vehicle1-mid360.json`、`scene/campus_large/navigation/campus-full-tour.json`、`scene/campus_large/navigation/tools/navigate-survey-place.json`、`scene/campus_large/navigation/runtime/sdd058.corridor.json`、`compose/campus-fastlivo2-rtk.yaml`、`tests/test_fastlivo2_rtk_fusion.py`、`tests/test_selection.py`。
  - **复测命令与结果**：运行 `python -m unittest -v tests/test_fastlivo2_rtk_fusion.py`、`python tests/system_suite.py --stages repository planner`、`python scripts/check_sdd.py --base main` 及校园 Gazebo 室内外 `1.205 m` 漂移注入闭环实测，全部通过；证据见 `artifacts/verification/sdd065-fastlivo2-rtk-20261127/` 与 `docs/testing/fastlivo2-rtk-semantic-fusion.md`。
  - **待验范围**：在 `192.168.0.144`（Jetson Orin NX Super）实机 `ROS_DOMAIN_ID=61` 下将手持调通的 `FAST-LIVO2` 绑定至 `front_mid360`（`192.168.123.210`）+ `D435` 话题、固定 `/dev/rtk` 与 `/dev/lingao` udev 串口别名，并采集园区真实 `.pcd` 执行户外路测。
