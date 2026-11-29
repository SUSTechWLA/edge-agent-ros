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

```powershell
# 单元测试：覆盖五类异构清单校验、LingAo 速度钳位、250ms 断联看门狗、急停锁存与 BodyAuthority v1 协议
pwsh -NoProfile -File scripts/project-python.ps1 tests/test_ros_control_adapter.py -v
```
