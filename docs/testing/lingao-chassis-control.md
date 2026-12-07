# 在 Jetson 上用程序控制 Lingao 底盘

本手册适用于现场已部署的 Lingao 轮式底盘。SSH 是执行入口。通过 SSH 登录 Jetson 后，ROS 进程和 DDS 发布器在车端运行。硬件 ROS 网络使用 Humble、Domain 61 和 localhost-only。

```bash
ssh cas@192.168.0.144
source /opt/ros/humble/setup.bash
source ~/humble_ws/install/setup.bash
export ROS_DOMAIN_ID=61 ROS_LOCALHOST_ONLY=1
```

## 控制与反馈

| 接口 | 类型 | 用途 |
| --- | --- | --- |
| `/cmd_vel` | `geometry_msgs/msg/Twist` | 程序的普通速度入口，经过 `vehicle_mode_mux` |
| `/mode_mux/selected_cmd_vel` | `geometry_msgs/msg/Twist` | 原厂仲裁器输出，供诊断 |
| `/cmd_vel_safe` | `geometry_msgs/msg/Twist` | `vehicle_web_remote` 仲裁后的底盘驱动输入，开发者只订阅 |
| `/lingao/odom` | `nav_msgs/msg/Odometry` | 驱动回读，车体坐标系 `base_foot`，参考坐标系 `odom` |
| `/stop_cmd_vel` | `std_msgs/msg/String` | 原厂软件停车锁。收到 `stop` 后安全出口保持零速 |
| `http://127.0.0.1:7070/api/status` | HTTP GET | 软件停车锁、人工接管、遥控输入和轮速 |

`linear.x` 单位为 m/s，`angular.z` 单位为 rad/s。车头为正 X，俯视逆时针为正 Z。其余四个分量设为零。

| 动作 | `linear.x` | `angular.z` | 验收 |
| --- | ---: | ---: | --- |
| 停车 | 0 | 0 | 实车验证普通速度归零与软件停车锁 |
| 前进 | 正 | 0 | 实车验证 0.10 m/s |
| 后退 | 负 | 0 | 原厂接口支持，实车需单独完成后方覆盖与停车验收 |
| 原地左转 | 0 | 正 | 实车验证 +0.12 rad/s |
| 原地右转 | 0 | 负 | 原厂接口支持，实车需独立验收 |
| 弧线 | 非零 | 非零 | 车端接口支持组合输入。弧线中心半径约为 `abs(linear.x / angular.z)`，实车扫掠和制动待验 |

人工接管优先于普通速度，软件停车锁优先于两者。底盘实体急停独立于上述软件。原厂 MQTT 桥与普通程序共用 `/cmd_vel`，程序需要监测来源竞争。停车锁的解除恢复原厂速度仲裁，解除前先确认底盘静止、普通速度为零、没有活动任务，并由现场人员确认。设备重启或服务重启后重新检查停车状态。

## 可直接运行的试车工具

### 2026-10-31 接管备份的锁车恢复

车端备份 `/home/cas/vehicle_access/follow/backups/20261031-migration/vehicle-web-remote` 有两份可独立核验的文件。恢复补丁只适用于下列字节身份。

| 工件 | SHA-256 |
| --- | --- |
| 备份 `server.py` | `febdc683f7c5b68718cbdaada1bb8b817a6c0bc45502f825a81ae0d5befaab5c` |
| 备份 `config.json` | `27b7c9682e4e4c2d1b80b695bfbf15c4fe0d5eed3c09978f923fc5685cf3c5b7` |
| 应用补丁后的 `server.py` | `528865522be6bf0770f21d9111d5d2606d1bcdb5b4d15eeb0bc58e51d82e0599` |

将核准的两份备份复制到独立暂存目录，在该目录运行 `patch --fuzz=0 -p1 -i /path/to/vehicle-web-remote-20261031.patch`，再用 `sha256sum server.py config.json` 核对产物。在已加载 ROS Humble、域 61、`ROS_LOCALHOST_ONLY=1` 的车端环境中，候选入口为 `/usr/bin/python3 -B /path/to/staged/server.py --host 127.0.0.1 --port 7070`。现场切换须持有原任务人员锁，先撤回旧安全出口并以连续轮速回读确认静止。切换期间只运行一个安全出口仲裁程序。恢复版启动即锁车。停锁期间保留原始车辆配置、操作账本与人员锁卷，以便对账和回退。[补丁](../../scripts/lingao_control/vehicle-web-remote-20261031.patch)

该程序依赖 Python 标准库和 ROS 的 `rclpy`、`action_msgs`、`geometry_msgs`、`nav_msgs`、`std_msgs`。电池和云台接口使用可选的 `lingao_msgs`。缺少相机桥时 `/api/status` 会报告视频不可用，两文件备份单独运行时没有 `static/index.html` 的操作界面。停车锁由 `/stop_cmd_vel` 的 `stop` 指令保持，浏览器 `/api/stop` 表示遥控摇杆暂时停止。正式有人值守时需实际验证独立急停与可用的人工接管入口。

2026-12-03 的现场恢复还发现了跨 UID 的 DDS 数据缺口。宿主原厂驱动由 UID 1000 运行，容器内 UID 0 的读端能看到部分端点，却不能证明速度已到达驱动环境。隔离域对照与原生读端复核后，将四个运动角色、目标跟踪、周界桥和接管服务统一为 `1000:1000`，为 ROS 指定可写的临时日志目录，并保留原任务卷及人员锁。感知节点与标定观察者同样需要一致 UID。不要通过放宽新鲜度或只查看端点数量代替数据交付验证。[DDS 对照](../../artifacts/verification/sdd059-lingao-field-20261203/dds-transport-crosscheck.json)

最终配置下，从原生驱动用户环境以至多 20 Hz 发送全零消息，三段速度话题均收到带符号零标记，恢复的接管服务是安全出口唯一发布者，原厂驱动是订阅者。短暂解除软件停车仅用于零标记检验，结束后立即重锁；共记录 117 帧车轮里程计，未发送非零速度。该记录证明静止时的软件通路，不代表已经测过行进制动或实体急停。四孔标定原任务保留新方法 1/5 组，仍暂停等待现场急停与退场确认。[最终零速回执](../../artifacts/verification/sdd059-lingao-field-20261203/final-zero-route.json) · [任务收据](../../artifacts/verification/sdd059-lingao-field-20261203/task-receipt.json)

现场版本与回退文件保存在 `/home/cas/edge-site/releases/cal-20261203-028ZLR/`，`installed-state.final.json` 记录最终镜像、挂载、UID 和锁快照，`rollback/` 保留变更前的站点覆盖层与卷所有权。恢复配置须先暂停任务并核对未结物理操作为零，保留人员锁和停车锁，再按所恢复镜像与源码配套切换；通过相同原生读端检查后才可重新进入有人值守的运动验收。历史任务样本不能跨测量阶段混用。

用 `ros:humble-ros-base`，`docker run --network none --ipc private`，`ROS_DOMAIN_ID=96` 与 `ROS_LOCALHOST_ONLY=1`，只读挂载程序暂存目录和 [隔离夹具](../../tests/system/lingao_remote_recovery.py)。对原件运行 `python3 -B /fixture.py /backup/server.py --legacy`，可复现启动即放行以及解除停车后转发锁中缓存的旧速度。对恢复件运行 `python3 -B /fixture.py /backup/candidate/server.py`。夹具验证启动及重启停锁、六分量有符号零穿透、超时停车、接管与急停优先级，以及解锁后清除缓存并等待新的选中零速。解除人员锁、11 月 25 日现场专用试车工具的已验收工件身份，以及实体停车距离需分别核验。

把整个 `scripts/lingao_control` 目录复制到 Jetson，包含 `control_profile.py` 和 `lingao-chassis-control.json`。这份 JSON 同时供仿真运动执行器、现场试车脚本、现场独立制动进程读取，定义话题、消息类型、车体坐标轴、速度单位与上限、停车锁和静止观察时长。每次现场操作回执中的 `chassis_profile_sha256` 可与仿真见证回执比对。现场工具在建 ROS 连接前核对已验收配置的内容，主进程在发令前还核对制动助手读到的文件摘要。[共享底盘配置](../../scripts/lingao_control/lingao-chassis-control.json)

现场专用检查仍包括 Jetson 身份、原厂进程归属、软件停车锁、人工接管、实车试车档位和独立截止。待测动作的授权和验收按现场流程取得。以下在 Jetson 上执行，已加载前述 ROS 环境。

```bash
cd /path/to/edge-agent-ros/scripts/lingao_control
cmake -S . -B build -DPython3_EXECUTABLE=/usr/bin/python3
cmake --build build -j2
python3 chassis.py --help
python3 chassis.py preflight forward-50cm
```

`preflight` 用带可识别符号位的零速消息验证三段话题，检查底盘当前回读、原厂急停订阅者、活动导航及人工接管。试车档位为 `forward-50cm` 和 `left-10deg`。在现场确认扫掠范围和实体急停可用后，选择一条命令执行。每次生成一个操作 UUID。中断后先按原 UUID 查回执，避免重复动作。

```bash
op="$(cat /proc/sys/kernel/random/uuid)"
python3 chassis.py run forward-50cm --operation-id "$op" --attended
cat "$HOME/.local/state/edge-lingao-control/$op.json"
```

要执行原地左转，将上面的档位改为 `left-10deg`。试车后软件停车锁保持生效。随后要重新试车时，由现场按原厂流程解除。程序有独立截止进程，检测到竞争速度、里程计过期、人工接管、停止信号或异常运动即停。控制接口一秒归零后的机械制动拖尾在本次实车观测中约 1.7 cm，留出额外净空。

其他车端程序可以用子进程复用同一入口。把调用方生成的 UUID 与业务任务一起保存，以便中断后对账。

```python
import json
from pathlib import Path
import subprocess
import sys

def attend_trial(script_dir: Path, profile: str, operation_id: str):
    result = subprocess.run(
        [sys.executable, str(script_dir / "chassis.py"), "run", profile,
         "--operation-id", operation_id, "--attended"],
        check=False,
    )
    receipt = Path.home() / ".local/state/edge-lingao-control" / f"{operation_id}.json"
    evidence = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else None
    return result.returncode, evidence
```

仅在操作者已经核对现场条件时调用此函数。判断物理结果时检查 `verified`、`mcu_stopped`、`final_hmi.estop` 和起止位姿。父进程或 SSH 在运行中断开后，沿原 UUID 确认结果。已武装却缺少停稳回执时，先用实体急停和实车状态复核。

## ROS CLI 与程序集成

### 恢复标定 guard 软件停锁

原厂急停、原任务人员锁、运动 guard 软件停锁分别由各自控制者处理。真实退场确认后，读取原 `GET /lock-status`。使用其中 `locked=false`、`reason=zone_clear`、原任务身份、`updated_ns` 和 `unsettled_operations=0`，向同一控制器的 `POST /operator-rearm` 发送以下形状的请求。传输长整数时间时可以使用十进制字符串保留精度。

```json
{"task_id":"original-task-id","confirmed":true,"confirmed_at_ns":"<exact updated_ns>","operation_id":"<recovery UUID>"}
```

控制器在独占当前账本期间确认该底盘没有未对账操作，guard 检查原厂 HMI 已解除急停、人工接管空闲、实际 mux 与安全出口身份、传感器与车轮来源，以及两级连续零速和至少 1.5 秒的轮式里程计停稳。原任务人员锁和其他任务的锁均不能借此清场。成功回执须同时具有 `rearmed=true` 与 `currently_latched=false`。HTTP 409 给出 guard 当前拒绝原因，HTTP 422 表示清场身份或物理账本条件不足。原 ID 重投只返回原恢复回执；若后来又触发停锁，仍会报告 `currently_latched=true`。重臂没有速度副作用，后续运动走原任务新的物理准入。若操作失联，先按原恢复 ID 查询并核对原厂状态与软件锁。

每次成功重臂在持久 guard 卷保留一个按恢复操作身份散列命名的小文件，另有最多一份临时请求和最近一次回执。已消费文件随本体对账档案保留，升级、状态备份与回退须保留该卷。在后续停车后删除回执会破坏重投保护。

在无网络、私有 IPC 的 ROS Humble 容器中使用与上文相同的候选，额外挂载 `--tmpfs /guard-state`，配置只读的工程目录、硬件标定示例 profile 和 `EDGE_MOTION_SITE=hardware_calibration/lingao`，可运行 `python3 -B tests/system/lingao_guard_rearm.py /backup/candidate/server.py`。测试经过真实锁控制器 HTTP、ROS guard、接管候选、合成 mux 与驱动，覆盖条件不足拒绝、持锁方确认、未对账数 0→1→0、有效重臂，以及新的停止不会被旧恢复 ID 清除。

以下命令可核对话题接线、底盘反馈和停车状态。

```bash
ros2 topic info /cmd_vel -v
ros2 topic info /cmd_vel_safe -v
ros2 topic echo /lingao/odom --once
curl -fsS http://127.0.0.1:7070/api/status
ros2 topic pub --once /stop_cmd_vel std_msgs/msg/String "{data: stop}"
```

原厂相对运动程序支持正负距离、正负相对航向。安装目录中的帮助可直接核对参数。

```bash
ros2 run lingao_base move_relative.py --help
```

程序参数 `--distance` 用米，`--speed` 用 m/s，`--angle` 用度，`--yaw-rate` 用度每秒。距离和角度二选一。原厂程序默认向 `/cmd_vel` 写入并订阅 `/lingao/odom`。场地程序调用时使用上面的受控工具。词义或任务调用保持在 Agent 层，控制器接收明确的操作 UUID、方向、限制和部署授权。DDS 消息到达与真实动作完成分别用安全出口和 MCU 验证。

| 常见问题 | 先核对 |
| --- | --- |
| `/cmd_vel` 有指令，原厂切换口始终为零 | 仲裁器模式、活动导航、跟随模式、DDS 图、同级控制来源 |
| 切换口有指令，安全口始终为零 | `/api/status` 中的 `takeover.estop`、`takeover.active` 和 `control.active` |
| 安全口有非零指令，轮式里程计没有变化 | 核对实体急停、驱动运行、供电和地面起步阻力。保留原请求与回执 |
| 停车后里程计过期或丢失 | 按未确认停稳处理，现场核对并对账原操作 |
| Nav2 或 MQTT 已经接手 | 从对应控制端取消或退出该任务，复核停稳后再提交新的试车操作 |

## 实车验收

| 试验 | 轮式里程计结果 | 停车 |
| --- | --- | --- |
| 0.10 m/s 直行 1 秒 | 9.39 cm，峰值 0.0995 m/s | 已停稳 |
| 目标前进 50 cm | 49.80 cm，峰值 0.1010 m/s | 约在发令后 5.06 s 请求停车，随后已停稳 |
| 目标原地左转 10° | 10.38°，中心最终偏移 0.84 mm，角速度峰值 0.1334 rad/s | 约在发令后 1.58 s 请求停车，随后已停稳 |

原始回执均含起止 `odom` 位姿、三段速度话题和轮式里程计序列。位移和转角来自轮式里程计。实车验证使用现场监护的单次命令。标定任务的无人自主换位还需物理运行时取得经过验证的碰撞制停、独占控制和短时授权。[实车结果与归档摘要](../evidence/lingao-chassis-commissioning-20261125.md) · [物理运行时](../specs/SDD-050-body-runtime.md)

## Console 重建后的 MID360 与局部地图

2026-12-03，灵遨现场使用域 61、`rmw_fastrtps_cpp` 和宿主机网络、IPC。两支 MID360 的原始点云由原厂驱动发布，前后过滤点云及局部栅格由 UID 1000 的 `edge_perception` 发布。12 秒同时对照中，宿主 UID 1000 收到前过滤流 105 帧、后过滤流 78 帧、地图 105 帧。UID 0 的 Console 环境能读到原始前后点云和 RGB，这三个消费流却均为零。现场将 Console 身份与感知进程对齐后，在另一个 12 秒窗口收到 71、50、78 帧。HTTP 端恢复了前后两支 MID360 的新鲜实测点，低分辨率局部画面包含前雷达 220 点、后雷达 140 点。地图是 `wheel_imu_local` 的 240 × 240 栅格，分辨率 0.10 m，`fast_livo2_active=false`。[两组容器读数、同期原生读数及 HTTP 回执](../../artifacts/verification/sdd059-lingao-field-20261203/console-lidar-local-map-recovery.json)

现场启动依次叠加 `compose.hardware.yaml`、`compose/hardware-autonomy.yaml`、`/home/cas/edge-site/compose.site.yaml` 和 `/home/cas/edge-site/compose.calibration.yaml`。最后一层为 `console` 选择 `edge-agent-ros/hardware:field-console-028zlr-base` 和 `user: 1000:1000`，设置 `ROS_HOME=/tmp/ros-cas`、`ROS_LOG_DIR=/tmp/ros-cas/log`。该站点同时将挂载到 `/var/lib/edge-console` 的历史卷属主恢复为 `1000:1000`。重建前从同一目录按以上顺序用 `docker compose ... config` 核对有效值、读写历史卷和只读任务卷。现场回退资料在 `/home/cas/edge-site/releases/cal-20261203-028ZLR/rollback/`，其中 `calibration.pre-console-uid.yaml` 和 `console-volume-owners.json` 分别记录原覆盖层与卷属主。

从工程根目录运行以下只读检查，可核对这台车的最终 Console 配置。历史卷的实际属主与写入能力仍需在容器内核对。

```sh
docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml \
  -f /home/cas/edge-site/compose.site.yaml -f /home/cas/edge-site/compose.calibration.yaml \
  config --format json | jq -e '.services.console |
    .user == "1000:1000" and .environment.ROS_HOME == "/tmp/ros-cas" and
    .environment.ROS_LOG_DIR == "/tmp/ros-cas/log" and
    any(.volumes[]; .target == "/var/lib/edge-console" and .read_only != true)'
```

仓库只渲染前两层时，Console 继承镜像用户，历史卷 `console-history` 挂载为可写。复用该站点身份的最小仓库改动是给灵遨增加显式选用的 Compose 末层，并通过 `scripts/release_robot.py` 收入板端发行投影。UID/GID 由部署者按原厂驱动和感知进程填写；已有历史卷在站点迁移时单独核对属主。该改动和自动化回归尚待实现。回归应对照启用和未启用末层的两份合并配置，验证 Console 用户、ROS 日志路径、历史卷可写且原内容可读。再从重建后的 Console 用实际接收计数及新鲜时间戳核对前后过滤流和栅格，最后用 `/api/state` 和 `/api/live-sensor-frame?sensor=front_mid360`、`sensor=rear_mid360` 核对网页消费到的两路点云。[仓库硬件覆盖层](../../compose/hardware-autonomy.yaml) · [板端发行投影](../../scripts/release_robot.py)
