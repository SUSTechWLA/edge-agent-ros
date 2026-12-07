# 异构机器人 ROS 控制适配层（`ros_adapter`）

本模块将底层机体运动学极值钳位、近距包络保护、控制权租约（`BodyAuthority` v1）与断联故障保持状态机（`SafeHoldStateMachine`）从上层认知规划与语义导航模块中剥离，提供统一的异构机器人接入标准（[SDD-067](../docs/specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md)）。

## 1. 模块组成与首个示范实例

| 路径 | 职责 |
|---|---|
| [contract.py](contract.py) | 定义五类异构形态（轮式、四足、多旋翼无人机、机械臂、人形）的 `EmbodimentManifest` 校验、`BodyAuthorityWire` 编解码、`SafeHoldStateMachine` 租约看门狗与抽象基类 `BaseRosControlAdapter` |
| [slam_adapter.py](slam_adapter.py) | 定义 SLAM 无关生命周期契约（`BaseSlamAdapter`、`RosTopicSlamAdapter`、`SlamManifest`、`SlamLifecycleState`、`SlamResetReceipt`、`SlamHealthReport`），统一封装 `FAST-LIVO2`、`LIO-SAM`、`RTAB-Map`、`SLAM Toolbox` 与 `wheel_imu_local`，向 Agent/探索层隐藏 SLAM 具体实现 |
| [slam_manifests/](slam_manifests/) | 预置 5 种典型 SLAM 后端的标准化声明清单：[fast_livo2.json](slam_manifests/fast_livo2.json)、[lio_sam.json](slam_manifests/lio_sam.json)、[rtabmap.json](slam_manifests/rtabmap.json)、[slam_toolbox.json](slam_manifests/slam_toolbox.json)、[wheel_imu_local.json](slam_manifests/wheel_imu_local.json) |
| [graph_inspector.py](graph_inspector.py) | SLAM 解耦的 ROS 2 计算图与 QoS/Service/TF 预检探针（支持一次性诊断与 `--serve :8137` 只读 `/health` `/graph` HTTP 探测）：自动发现域内活跃节点、关键话题发布者数量、校验 `Reliability / Durability` RxO 兼容性及关键服务与 TF 连通性，并匹配 `SlamManifest`（[SDD-069](../docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md)） |
| [edge_adapter_wheeled/](edge_adapter_wheeled/) | 面向 **LingAo 四驱差速底盘 + NVIDIA Jetson Orin NX Super 16GB** 的首个示范适配包，校验现场控制档案 `lingao-chassis-control.json` SHA-256，支持 `campus_autonomy`（园区自主巡航）与 `attended_micro_motion`（标定微动换位）双运行模式 |
| [manifests/](manifests/) | 存放已校准/预定义的五种异构本体清单：[lingao_orin_nx_wheeled.json](manifests/lingao_orin_nx_wheeled.json)、[unitree_go1_quadruped.json](manifests/unitree_go1_quadruped.json)、[px4_uav_multirotor.json](manifests/px4_uav_multirotor.json)、[ur5e_manipulator.json](manifests/ur5e_manipulator.json)、[humanoid_loco_manipulator.json](manifests/humanoid_loco_manipulator.json) |

## 2. 异构机体接入模板（供四足 / 无人机 / 机械臂 / 人形控制工程师使用）

上层 `agent`、ROAM 四通道语义代价图、`exploration` 与 `edge_core` 账本无需针对新机体修改。接入一台新形态机器人只需两步：

1. 在 `ros_adapter/manifests/` 下编写该机体的 `EmbodimentManifest` JSON（声明 `morphology`、`footprint`、`kinematic_limits`、`safe_hold_policy` 与 `ros_endpoints`）。
2. 继承 `BaseRosControlAdapter` 并实现三个形态专属钩子：

```python
from ros_adapter.contract import (
    ActuationCommand, BaseRosControlAdapter, SafeActuation, SafeHoldReceipt, StationaryProof, TelemetrySample,
)

class QuadrupedStandLockAdapter(BaseRosControlAdapter):
    def compute_safe_command(self, cmd: ActuationCommand, telemetry: TelemetrySample | None) -> SafeActuation:
        # 1. 按四足步态极值钳位 vx / vy / wz，并检查台阶/路缘净空
        ...

    def execute_safe_hold(self, reason: str, *, latched: bool = False) -> SafeHoldReceipt:
        # 2. 断联 > 200ms 或异常时触发 STAND_LOCK（四足站立阻尼锁死，禁止直接掉电趴下）
        ...

    def verify_stationary_or_hold(self, samples: list[TelemetrySample]) -> StationaryProof:
        # 3. 校验足端接触与机身静稳时间窗，向 Core 返回驻车/悬停/抱闸完成证明
        ...
```

## 3. 启动与验证命令

### FAST-LIVO2 车体里程计

`python3 -B -m ros_adapter.fast_livo2_pose --config /etc/edge/lio-pose.json --epoch-dir /var/lib/edge/lio-epochs` 启动只读 v1.0.2 节点。输入为 FAST-LIVO2 的 IMU 原点 Odometry 与独立的原厂底盘停稳观测。输出为原始测量时间戳的车体 Odometry 及 JSON String 状态。节点发布话题由配置指定，定位和执行可分别启停。

配置需提供 `schema_version: 1`、监督器分配的 `boot_id`、地图 `epoch`、`input_topic/wheel_topic/output_topic/status_topic`、期望发布者节点全名 `input_node/wheel_node`，以及 `input_frame/input_child/wheel_frame/wheel_child/output_frame/output_child`。安装变换 `T_base_imu` 包含 `translation_m`、`quaternion_xyzw`、原始安装档 `source` 和其 `source_sha256`。新配置在新进程中加载，状态携带文件原始字节的 SHA-256、启动身份、地图代次、源 GID 与锚点。保留同一台车的持久 `--epoch-dir`。每个 epoch 只可认领一次，更换定位来源或进程需先结束原地图代次、停稳并配置新代次。

默认要求轮速与 LIO 至少同时连续静止 2 s，车体线速 ≤0.025 m/s、角速 ≤0.035 rad/s，姿态漂移 ≤0.035 m / 0.035 rad，最大帧龄和断流门槛均为 0.4 s。可在 `limits` 中覆盖各阈值，静止窗口下限为 2 s。启动时记录最后一帧车体位姿作为局部原点。运行期间沿用该锚点，轮速用于初始化及短断流后的独立停稳见证。重力倾斜和横滚均纳入完整三维转换。子坐标系速度按安装旋转和杆臂修正，已知协方差按相应雅可比变换。输入全零协方差沿用源消息的未提供语义。

每帧核对发布端点 GID、节点全名、采样时间和 frame pair。Humble 通过唯一 DDS endpoint 核验来源，支持回调 GID 的 ROS 版本额外核对消息身份。源间隔超过 0.4 s 立即停发。若实际源在 1.0 s 内恢复、两源全程见证停稳且至少 0.5 s、五个连续新样本合格，可在原锚点恢复。某帧 LIO 速度与实测位姿及原厂停稳相矛盾时保持 `SUSPENDED`，从最后异常后重计至少 2.0 s、十个合格的新帧。长断流、位姿或轮速移动、轮证空洞、二次断流、换源、倒时进入该代次永久 `BLOCKED`。状态的 `fault_evidence` 给出首次锁定的时刻与触发量。隔离 ROS 验证设置 `EDGE_TEST_POSE_ROS=1` 后运行 `PYTHONPATH=.:tests python3 -m unittest test_fast_livo2_pose`。实车新旧地图代次须由消费者单独验证。

```powershell
# 单元测试：覆盖五类异构清单校验、LingAo 速度钳位、250ms 断联看门狗、急停锁存与 BodyAuthority v1 协议
pwsh -NoProfile -File scripts/project-python.ps1 tests/test_ros_control_adapter.py -v
```
