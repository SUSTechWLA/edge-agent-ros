# 多模态感知、滚动栅格与 FAST-LIVO2 + RTK 双帧融合（`perception/`）

本目录负责将底层传感器数据转化为带时间戳与来源身份的局部栅格、2.5D 语义代价图以及 `map (ENU) ↔ odom (LIVO2)` 双坐标系定位对齐状态。所有感知节点均不持有底盘运动控制权。完整导航与感知协作链路见 [具身智能导航核心架构与模块实现](../docs/architecture/navigation-core.md)。

## 核心模块组成

| 模块路径 | 对应规格 | 核心职责 |
|---|---|---|
| [`node.py`](node.py) | `SDD-001` / `SDD-064` | **轮速 + IMU 位姿融合与局部固定/滚动占据栅格**：输出 `/edge/perception/pose` 与 `/edge/perception/map`。开启 `rolling:=true` 时，局部栅格（如 `24 m × 24 m`、`0.10 m`）在车体偏离中心超过 `30%` 跨度时自动执行 `recenter_if_needed` 整格平移并保留重叠区已知障碍，以恒定 $O(1)$ 内存支撑数百米至千米级长程巡航。 |
| [`slam_map_builder.py`](slam_map_builder.py) | `SDD-065` / `SDD-069` | **SLAM 无关三维彩色点云与单天线 RTK 全局建图器**（[`livo_map_builder.py`](livo_map_builder.py) 保留兼容导出）：读取任意三维 SLAM 导出的彩色稠密点云（ASCII/Binary `.pcd` 或 `.ply`），提取局部地面分位数高程与邻域最大阶跃 $\Delta z$ 生成四通道 ROAM 语义层（`risk / traversable / preferred / steppable`）与真彩正射底图，原子落盘 `manifest.json` + `occupancy.json` + `map.pgm`。 |
| [`slam_gnss_bridge.py`](slam_gnss_bridge.py) | `SDD-065` / `SDD-069` | **SLAM 无关里程计 + 单天线 RTK 消漂与双 MID-360 切片桥**（[`rtk_livo_bridge.py`](rtk_livo_bridge.py) 保留兼容导出）：订阅连续里程计（`/odom`、`/aft_mapped_to_init` 等）与 `/rtk/gngga` JSON，在户外 `RTK Fixed`（`quality=4`）且行驶基线 `≥ 1.20 m` 后发布 `/edge/localization/status`（含 `T_map_odom` 与 `slam_backend`），进入无 GPS 室内切换标准状态 `INDOOR_ODOM_HOLD` 零跳变保持；同时实时解包双 MID-360 `PointCloud2` 合成 $360^\circ$ `/scan`。 |
| [`camera/`](camera/README.md) · [`rgbd/`](rgbd/README.md) · [`map3d/`](map3d/README.md) | `SDD-020`–`027` | 多相机 HTTP 只读预览、RealSense 对齐深度像素三维测距、三维点云与校园正射纹理地图插件。 |
| [`spatial_facts/`](spatial_facts/README.md) · [`sensor_health/`](sensor_health/README.md) | `SDD-040` / `SDD-051` | 带标定与协方差来源的空间观测事实网关，以及传感器断流/退化独立健康诊断。 |

## 1. 轮式/LIVO 里程计、IMU 与滚动二维占据栅格（`node.py`）

| 输入 topic | ROS 2 类型 | 需要满足的契约 |
|---|---|---|
| `/odom` | `nav_msgs/Odometry` | `odom → base_link`，米、弧度；单位四元数；递增采集时间戳 |
| `/imu` | `sensor_msgs/Imu` | `imu_link` 的 `+Z` 与 `base_link` 的 `+Z` 对齐，角速度 `rad/s` |
| `/scan` | `sensor_msgs/LaserScan` | `laser_link`，米，逆时针为正，`range_min/range_max` 有限 |
| `/clock` | `rosgraph_msgs/Clock` | 可选。仿真时间向后跳变会清空位姿历史与地图并从空图重新累计 |

节点在每段里程计采样间隔内积分 IMU Z 轴角速度，正常融合报告 `wheel_imu`，陀螺间隙超过 `100 ms` 降级报告 `wheel_only`，超过 `1 s` 无新里程计报告 `stale_odom`。激光扫描按采样时间插值匹配两侧位姿（间距上限 `150 ms`），自由格编码 `0`、占用格编码 `100`、未知格编码 `-1`。长程校园站通过站点配置注入 `"perception_grid": {"cells": 240, "resolution_m": 0.10, "rolling": true}` 启用随车平滑重锚窗口。

## 2. 实车 LingAo Vehicle-1 非对称双 MID-360 + D435 + 单天线 RTK 接入（`SDD-065`）

针对实车机载 **NVIDIA Jetson Orin NX Super 16GB** 上的真实硬件拓扑（详见 [`lingao-vehicle1-mid360.json`](../scene/campus_large/navigation/lingao-vehicle1-mid360.json)）：

1. **前向主雷达 `front_mid360`（`192.168.123.210`）+ `RealSense D435`**：安装于 `base_foot` 前方 `(+0.215, 0.0, +0.200) m` 并向下俯仰 **`+40°`（`0.6977 rad`）**，与前向彩色/深度相机视场高度重合，共同承担 `FAST-LIVO2` 紧耦合定位建图、地面色彩语义提取与前向台阶/坑洼检测。
2. **后向补盲雷达 `rear_mid360`（`192.168.123.211`）**：安装于 `(-0.170, +0.110, +0.250) m`、朝后 `yaw = 180°`，与前向传感器**零共视区域**。`fuse_asymmetric_lidars_to_scan` 严格将其标记为 `slam_eligible=False, obstacle_only=True`，仅转换至车体系并向内收缩 `5 cm`（`rear_extrinsic_margin_m=0.05`）合并入局部 `360°` 避障扫描，杜绝未精标外参污染全局点云地图。
3. **单天线 `/rtk/gngga` 双帧融合**：`rtk_livo_bridge.py` 订阅 `std_msgs/String` JSON（含 NMEA `GNGGA` 语句与 `lla` 数组），仅使用 `RTK Fixed (quality=4)` 在线修正 `T_map_odom`，并在穿过楼门进入室内无信号区时自动切换 `INDOOR_LIVO_HOLD`，实现室内外超长程零跳变连续导航。

```bash
# 1. 离线将 FAST-LIVO2 彩色点云 + 轨迹 + RTK 记录编译为统一 ENU 语义地图包
python3 -m perception.livo_map_builder \
  --pcd /data/fast_livo2/all_raw_points.pcd \
  --poses /data/fast_livo2/traj_lidar.txt \
  --rtk /data/fast_livo2/rtk_gngga.jsonl \
  --origin-lla 52.002120 4.371850 2.40 \
  --out /var/lib/edge-survey-maps/site-enu-map

# 2. 在线启动 RTK + FAST-LIVO2 双帧对齐桥
python3 -m perception.rtk_livo_bridge \
  --origin-lla 52.002120 4.371850 2.40 \
  --odom-topic /aft_mapped_to_init \
  --rtk-topic /rtk/gngga
```
