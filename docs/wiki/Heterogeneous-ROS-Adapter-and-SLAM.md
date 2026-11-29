# 异构机器人 ROS 控制适配层与 SLAM 无关架构

[返回 Wiki 首页](Home.md) · [`ros_adapter` 模块手册](../../ros_adapter/README.md) · [实车就绪与 SLAM 解耦规格 (`SDD-069`)](../specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md)

---

## 一、设计原则：让上层 Agent 对“什么底盘、什么 SLAM”彻底无感

为了在不改动 Agent 内核、探索会话与 ROAM 走廊规划器的前提下，平滑扩展至不同机器人本体（差速/阿克曼轮式、四足、双足人形、多旋翼无人机、移动机械臂）与不同开源 SLAM 系统（`FAST-LIVO2`、`LIO-SAM`、`RTAB-Map`、`slam_toolbox`），`ros_adapter/` 提供了**控制适配 + SLAM 适配 + 计算图在线自省**三件套：

```mermaid
flowchart TB
    UPPER["上层 Agent / Exploration / ROAM Navigation<br/>只消费标准 /edge/perception/map · /edge/perception/pose · INDOOR_ODOM_HOLD<br/>只下发标准 NavigateTo Action"]

    subgraph ADAPTER["ros_adapter/ 标准解耦适配层"]
        GI["graph_inspector.py (:8137/graph)<br/>DDS 节点 / 话题类型 / QoS Durability / Service / TF 树在线探针"]
        SA["BaseSlamAdapter (slam_adapter.py)<br/>5 份内置 slam_manifests/*.json<br/>INITIALIZING → TRACKING_LOCAL → DEGRADED → LOST"]
        CA["BaseRosControlAdapter (contract.py)<br/>5 份内置 manifests/*.json<br/>SafeHoldStateMachine + 速度/加速度平滑限幅"]
    end

    SLAM_BACKENDS["任意 ROS 2 SLAM 节点<br/>FAST-LIVO2 · LIO-SAM · RTAB-Map · slam_toolbox · Wheel-IMU"]
    ROBOT_BODIES["异构机器人本体驱动<br/>LingAo 四驱轮式 · Unitree Go1 四足 · G1 人形 · Crazyflie 无人机 · 移动操作臂"]

    UPPER --> CA --> ROBOT_BODIES
    SLAM_BACKENDS --> SA --> UPPER
    GI -.->|"启动前与运行期只读体检"| SLAM_BACKENDS & ROBOT_BODIES
```

---

## 二、异构本体控制适配层（`BaseRosControlAdapter`）

位于 [`ros_adapter/`](../../ros_adapter/README.md)，已内置五类具身本体能力清单（`ros_adapter/manifests/*.json`）：

| 清单文件 | 机器人形态 | 运动学与越障门限（`steppable`） | 典型失联/急停安全驻留策略（`SafeHold`） |
|---|---|---|---|
| `lingao_orin_nx_wheeled.json` | 灵遨四驱差速实车 / 仿真车 | 平面差速（`vx, wz`），`allow_steppable: false`（台阶硬否决） | 零速锁死 + 触发 `/stop_cmd_vel`，让权原厂 `:7070` 遥控仲裁 |
| `unitree_go1_quadruped.json` | 宇树四足机器人 | 全向步态（`vx, vy, wz`），`allow_steppable: true`（允许越低矮台阶） | 阻尼站立驻留（`damped_stand`），持续失联转趴下保护 |
| `unitree_g1_humanoid.json` | 双足人形机器人 | 双足平衡步态，窄通道通过但严格限制坡度与加速度 | 双足平衡归零驻留（`balance_stand`），禁止瞬间断电摔倒 |
| `crazyflie_uav.json` | 旋翼无人机 | 三维速度/高度控制（忽略地面台阶，受顶棚净空约束） | 原地悬停（`hover_hold`），超时触发受控缓降 |
| `mobile_manipulator.json` | 轮式移动机械臂 | 底盘差速 + 机械臂收纳联锁（移动前校验臂处于 `stowed` 安全姿态） | 底盘零速 + 关节保持抱闸 |

### `SafeHoldStateMachine` 四态安全机
每个控制适配器内置统一状态机：`DISARMED → ARMED_IDLE → TRACKING → SAFE_HOLD / FAULT_LOCKED`。一旦上游命令超时（看门狗触发）、里程计/激光失鲜或收到急停信号，立即在本地毫秒级切入 `SAFE_HOLD` 清零输出，绝不等待高层大模型响应。

---

## 三、SLAM 无关生命周期适配层（`BaseSlamAdapter`）

针对“全局带语义 3D 点云是否必须强绑 `FAST-LIVO2`”的工程痛点，`SDD-069` 将 SLAM 彻底抽象为标准 ROS 2 节点契约（[`ros_adapter/slam_adapter.py`](../../ros_adapter/slam_adapter.py) + `ros_adapter/slam_manifests/*.json`）：

| SLAM 后端清单 | 类别 | 输入传感器 | 提供的全局/局部产物 | 适用场景 |
|---|---|---|---|---|
| **`fast_livo2.json`（默认推荐）** | 紧耦合激光-惯性-视觉里程计 | Livox MID-360 点云 + IMU + RGB 相机 | 高频低漂移里程计 + 真彩稠密 3D 点云（PCD） | 实车园区室内外长程高精度建图与定位 |
| `lio_sam.json` | 因子图激光-惯性 SLAM | 3D LiDAR + 9 轴 IMU + 可选 GPS 因子 | 关键帧位姿图 + 全局点云地图 | 室外大尺度非结构化道路与园区 |
| `rtabmap.json` | RGB-D / LiDAR 视觉闭环 SLAM | RealSense RGB-D + 可选 2D/3D 激光 | 3D 点云 + 2D 投影栅格 + 视觉回环检测 | 室内多房间办公楼与实验室 |
| `slam_toolbox.json` | 2D 激光位姿图 SLAM | 2D `/scan`（或双 MID-360 水平切片）+ `/odom` | 标准 `nav_msgs/OccupancyGrid` + 序列图保存服务 | 轻量级室内平坦地面快速建图 |
| `wheel_imu_local.json` | 零建图纯局部里程计兜底 | 底盘轮速计 + IMU + 实时激光切片 | 仅局部 `odom -> base_foot` + 实时滚动栅格 | 无全局 SLAM 节点时的 Tier 0 在线避障直航 |

上层 `edge_contracts/gnss_enu.py`、`perception/slam_map_builder.py` 与 `perception/slam_gnss_bridge.py` 统一使用 SLAM 无关状态 `INDOOR_ODOM_HOLD`（保留旧名 `INDOOR_LIVO_HOLD` 100% 向下兼容导出）。

---

## 四、Edge Agent 如何感知现场有哪些 ROS 2 节点？（`graph_inspector`）

Edge Agent **绝不在业务规划代码里轮询硬编码进程名**，而是通过 [`ros_adapter/graph_inspector.py`](../../ros_adapter/graph_inspector.py) 调用 `rclpy` 原生 DDS 图自省接口完成四项上线前体检：

1. **节点与 SLAM 自动识别**：枚举在线节点命名空间，自动匹配当前运行的是 `FAST-LIVO2`、`RTAB-Map` 还是纯里程计模式。
2. **话题类型与 QoS 兼容性核查**：重点拦截 `/edge/perception/map` 常见的 `VOLATILE` vs `TRANSIENT_LOCAL` QoS 错配（防止晚启动节点收不到地图首帧）。
3. **关键 ROS 2 Service 可达性**：校验 `/edge/submit_mission`、`/edge/get_mission`、`/edge/cancel_mission` 与 `/edge/survey/reset_mapping` 是否已注册。
4. **TF 坐标帧链完整性**：监听 `/tf` 与 `/tf_static` 核实 `odom -> base_foot`（或 `base_link`）及激光子帧连通，并可通过 `--serve --port 8137` 暴露只读 `/health` 与 `/graph` HTTP 探针供运维面板实时查看。

继续阅读下一章：**[实车上车指南、分支版本 Tag 治理与多 AI 开发规范 →](Real-Robot-Field-Bringup-and-Governance.md)**
