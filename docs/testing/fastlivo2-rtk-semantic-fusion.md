# 面向灵遨实机双 MID-360 + D435 + 单天线 RTK 的 FAST-LIVO2 融合闭环验证报告（SDD-065）

本报告记录对实车计算单元（**NVIDIA Jetson Orin NX Super 16GB**）联机勘察后落地的 [SDD-065](../specs/SDD-065-fastlivo2-rtk-semantic-map-fusion.md) 白盒测试与校园 Gazebo 室内外跨场景闭环实跑证据。

## 1. 实车联机勘察对齐表（`192.168.0.144` 只读核查，已脱敏）

脱敏硬件档案已固化于 [lingao-vehicle1-mid360.json](../../scene/campus_large/navigation/lingao-vehicle1-mid360.json)（仓库内不含任何 NTRIP 账号密码）：

| 实车部件 | 现场勘察真实参数 | 在 `SDD-065` 融合架构中的职责与隔离边界 |
|---|---|---|
| 机载计算单元 | **NVIDIA Jetson Orin NX Engineering Reference Developer Kit Super（16 GB RAM）**，`L4T R36.5.2`，CUDA `12.6`，Ubuntu `22.04.5`，ROS 2 Humble（`ROS_DOMAIN_ID=61`） | 承载 `lingao_base_driver`、单前雷达 `FAST-LIVO2`、`rtk_gnss_driver` 与本系统 `rtk-livo-bridge` + 软插件栈 |
| 灵遨底盘（Vehicle-1） | `lingao_mid360.urdf.xacro`：`467 × 329 × 190 mm`、轴距 `0.240 m`、轮距 `0.281 m`、轮径 `0.150 m`、`robot_base_frame = base_foot`；`/dev/lingao`（`230400`），订阅 `/cmd_vel_safe`（`timeout = 0.3 s`） | C++20 `edge_gateway` 加载实车尺寸包络（兼容 `go2_mid360s` 四足扩展） |
| 前向雷达 `front_mid360` | IP `192.168.123.210`（宿主机 `eno1: 192.168.123.222`），相对 `base_foot` 安装于 `(0.215, 0.000, 0.200) m`，向下俯仰 **`+40°`**（`pitch = 0.6977 rad`），带内置 `200 Hz` IMU `livox_frame` | **`slam_eligible = true`**：联合前视相机驱动 `FAST-LIVO2` 连续 `odom`、真彩点云语义建图及前向路缘/立体避障 |
| 前视深度相机 `D435` | Intel RealSense D435（无内置 IMU，`640×480@30Hz` 彩色与对齐深度 `/camera/camera/...`） | **`slam_eligible = true`**：与 `front_mid360` 强共视，提供 `FAST-LIVO2` 光度纹理着色与 3D 语义锚定 |
| 后向雷达 `rear_mid360` | IP `192.168.123.211`，安装于 `(-0.170, 0.110, 0.250) m`，反向 `yaw = 180°`，与前向雷达/相机**零共视区域** | **`slam_eligible = false, obstacle_only = true`**：严禁进入 `FAST-LIVO2` 与持久建图；附加 `+0.05 m` 外参容差膨胀，仅合入局部 360° 避障扫描 |
| 车载单天线 GPS-RTK | `rtk_gnss_driver`（`/dev/ttyCH341USB0`，`115200`，`5 Hz`，WGS84），发布 `/rtk/gngga`（`std_msgs/String` JSON `{"gngga":"$GNGGA,...","lla":[lat,lon,alt]}`） | 单天线无静止航向；室外 `fix_quality == 4` 行驶 `≥ 1.2 m` 在线解算 `Yaw` 并平滑更新 `T_map_odom`，室内无信号自动零跳变保持 |

## 2. Gazebo 室内外跨场景闭环实跑结果（`AC-3`、`AC-4`）

原始真值见证与导播清单见 [truth-witness-final.json](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/truth-witness-final.json)、[summary.json](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/summary.json) 与 [promo-manifest.json](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/promo-manifest.json)：

1. **偏离步道网 / 落入楼体的 GPS 经纬度零误动作拦截（`sdd065-gnss-off-02`）**
   - 输入自然语言指令：`前往GPS(52.002550, 4.372400)`。
   - 投射至站心 `ENU (37.8, 47.8) m`，距最近可通行步道 `13.3 m > 12.0 m`，任务立即进入 `BLOCKED`（`distance_traveled_m = 0.00 m`），前端 `#boundary-panel` 直观展示 `gnss_off_network` 诊断与邻近地标一键改发按钮。截图见 [01-gnss-off-network-boundary.png](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/01-gnss-off-network-boundary.png)。
2. **室内无 GPS 门厅出发 → 室外单天线 RTK 航向锁定与 `1.205 m` 里程计漂移在线消除 → 抵达 GPS 航点（`sdd065-livo2-rtk-02`）**
   - 输入混合自然语言指令：`从教学楼门厅出发，依次前往校园前广场、校园前广场南侧露台、GPS(52.001978, 4.371634)`。
   - 为严格检验 `T_map_odom` 双帧消漂能力，仿真器对 `/odom` 持续注入渐进里程计漂移（`+0.015 m/m` X, `-0.018 m/m` Y，全程累积原始里程计漂移达 **`1.205 m`**）：
     - **室内门厅段（`x < 5.5 m`）**：`/rtk/gngga` 输出 `fix_quality = 0`（`NO_FIX`），小车依靠连续 `odom` 与 360° 避障扫描平稳穿出 `1.4 m` 门框（见 [02-doorway-indoor-livo.png](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/02-doorway-indoor-livo.png)）；
     - **门廊过渡与室外段（`x ≥ 8.2 m`）**：`/rtk/gngga` 经历 `0 → 5 (RTK_FLOAT) → 4 (RTK_FIXED)`，`SingleAntennaRtkAligner` 在到达第 1 站前自动完成杆臂补偿轨迹配准（`procrustes_rms_m = 0.006 m`），切换至 `RTK_FIXED` 模式（见 [03-rtk-fixed-roam-follow.png](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/03-rtk-fixed-roam-follow.png)）；
     - **在线漂移消除与终点精度**：历经 `11` 个走廊接力段、真值实走 **`51.37 m`**，终态 **`SUCCEEDED / ARRIVED`**，全程 **`non_ground_contacts = []`（零碰撞）**、浏览器 **`page_errors = []`（零报错）**。到达终点时，尽管含漂移的原始 `/odom` 读数为 `(-14.168, -16.894)`（偏离真值 **`1.205 m`**），经 `rtk-livo-bridge` 在线修正后的 `map_pose` 为 `(-14.940, -15.967)`，与 Gazebo 物理世界真值 `(-14.939, -15.969)` 吻合度达 **`0.0023 m`（`2.3 mm`）**，距吸附后的目标步道点 `(-14.824, -15.980)` 物理停稳误差仅 **`0.115 m`（`≤ 0.12 m`）**！终点截图见 [04-gps-waypoint-arrived.png](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/04-gps-waypoint-arrived.png)，实录宣传片见 [fastlivo2-rtk-showcase.mp4](../../artifacts/verification/sdd065-fastlivo2-rtk-20261127/fastlivo2-rtk-showcase.mp4)。
