# 边缘端首次部署与异构机器人基础自检指南（含 QA）

[返回 Wiki 首页](Home.md) · [English Version](Edge-First-Deployment-and-Self-Test-Guide-EN.md) · [实车上车与工程治理](Real-Robot-Field-Bringup-and-Governance.md) · [系统核心架构与 DSH 插件](Architecture-and-DSH-Harness.md)

本指南面向首次拿到边缘计算板（如 NVIDIA Jetson、工控机或开发板）的研发同事，带你在 **15 分钟内**从零部署 **DSH Edge Agent ROS**（`deploy/robot`），并通过通用 ROS 2 基础自检脚本确认系统就绪，随后即可直接下发自然语言任务。

---

## 一、至少需要什么资源？（最低配置 vs 推荐配置）

| 档位 | CPU / GPU | 内存（RAM） | 可用磁盘 | 系统 / ROS 2 / Docker | 能跑什么能力 |
|---|---|---|---|---|---|
| **最低可跑（只读感知 + 云端大模型）** | 4 核 ARM64 或 x86_64 | **8 GiB** *(本系统 13 个容器实测仅占 ~0.4–1.0 GiB；操作系统 + 底层驱动约 2.5–3.0 GiB)* | **20 GiB** | Ubuntu 22.04 + ROS 2 Humble *(或 24.04 + Jazzy)*、Docker 24+、Docker Compose v2 | 完整 13 容器 `edge-agent-ros`、ROS 2 遥测/安全控车、Web 控制台、云端前沿大模型（Claude / GPT-Astra / Gemini / DeepSeek） |
| **推荐配置（实车自主闭环）** | **NVIDIA Jetson Orin NX 16 GB** *(或 Orin AGX / 带独显工控机)* | **16 GiB** *(Orin NX Super 实测：系统 + 灵遨底盘 + D435 + 全部 13 个容器仅用 **3.7 GiB**，仍余 **11 GiB**)* | **64 GiB+ NVMe** | Ubuntu 22.04.5 + JetPack 6（`L4T R36.x`）+ ROS 2 Humble + `nvidia-container-toolkit` | 双 Mid-360 三维 SLAM + RealSense RGB-D + RTK-GNSS + 六层 ROAM 语义地图 + 可选本地小模型（Ollama / Qwen3） |

### 支持的异构机器人形态
同一套 `edge-agent-ros` 部署和自检脚本开箱支持四类形态：
- **`wheeled`**：轮式差速 / 阿克曼小车（如灵遨 4WD + Orin NX）
- **`quadruped`**：四足机器狗（如 Unitree Go1 / Go2）
- **`humanoid`**：双足人形机器人（强制校验 `/joint_states` + `/imu` + `/odom`）
- **`uav`**：多旋翼无人机（自带地面旋翼安全互锁，默认跳过地面微动测试）

---

## 二、部署架构原则：宿主机管驱动，容器管 Agent

为避免污染板端环境、方便随时升级回滚，严格遵守两层分工：
1. **宿主机负责底层硬件驱动与物理安全仲裁**：底盘串口/CAN 驱动（如 `/dev/lingao`）、`/vehicle_mode_mux`（急停与遥控器抢占门）、激光雷达 / 相机 / RTK 的 ROS 2 驱动。
2. **Docker Compose（`network_mode: host`）负责 `edge-agent-ros`**：与宿主机共享 `ROS_DOMAIN_ID`，不污染宿主机 Python/ROS 依赖，升级只需一条 `git pull`，底层由 20 Hz `SafetyShield` 兜底。

推荐板端目录布局（代码与站点配置分离）：
```text
~/edge-agent-ros/     # 唯一受管代码目录：单分支检出 deploy/robot（切勿手工改源码）
~/edge-site/          # 站点专属配置与数据（脱离 Git，升级不丢失）
  ├── site.env        # ROS_DOMAIN_ID、RMW、传感器话题映射、国内镜像源
  ├── compose.site.yaml
  ├── secrets/        # 可选：云端大模型 API Key 文件（chmod 700）
  └── data/           # 运行日志与地图快照持久化目录
```

---

## 三、首次部署 5 步走

### 第 1 步：确认宿主机底层 ROS 2 域与通信中间件（RMW）
启动容器前，先确认宿主机底盘/传感器驱动跑在哪个 `ROS_DOMAIN_ID` 和 `RMW_IMPLEMENTATION` 上：
```bash
source /opt/ros/humble/setup.bash
echo "ROS_DOMAIN_ID=${ROS_DOMAIN_ID:-0} RMW=${RMW_IMPLEMENTATION:-rmw_fastrtps_cpp}"
ros2 node list
ros2 topic list | head -n 30
```
> **关键提示**：原生 ROS 2 Humble 默认使用 `rmw_fastrtps_cpp`。容器里的 `EDGE_RMW` **必须与宿主机完全一致**，否则容器看不到宿主机话题。

### 第 2 步：拉取纯净运行分支 `deploy/robot`
```bash
git clone --branch deploy/robot --single-branch https://github.com/SUSTechWLA/edge-agent-ros.git ~/edge-agent-ros
mkdir -p ~/edge-agent-ros/plugins/runtime ~/edge-site/secrets ~/edge-site/data
chmod 700 ~/edge-site/secrets
```

### 第 3 步：创建 `~/edge-site/site.env` 与 `compose.site.yaml`
按你实车的 `ROS_DOMAIN_ID`、RMW 和话题名调整下面参数（国内网络建议保留底部的镜像源配置，避免拉镜像超时）：
```bash
cat > ~/edge-site/site.env << 'EOF'
EDGE_ROS_DISTRO=humble
EDGE_ROS_DOMAIN_ID=61
EDGE_ROS_LOCALHOST_ONLY=1
EDGE_RMW=rmw_fastrtps_cpp
EDGE_HARDWARE_IMAGE=edge-agent-ros/hardware:v1.1.0
EDGE_ROBOT_ID=my-edge-robot-01

# 硬件话题映射（以灵遨 + Orin NX 为例，按实际车型调整）
EDGE_ODOM_TOPIC=/lingao/odom
EDGE_IMU_TOPIC=/lingao/imu/onboard_imu
EDGE_RTK_TOPIC=/rtk/gngga
EDGE_NATIVE_SCAN_TOPIC=/obstacle_scan
EDGE_SCAN_TOPIC=/scan
EDGE_FRONT_CLOUD_TOPIC=/livox/lidar_192_168_123_210
EDGE_REAR_CLOUD_TOPIC=/livox/lidar_192_168_123_211

# Web 控制台端口与安全初始控制档位
EDGE_CONSOLE_PORT=8765
EDGE_ADAPTER_MODE=attended_micro_motion
EDGE_HARDWARE_AUTONOMY_ACK=0

# 国内加速镜像源（海外网络可删除这三行；x86_64 机器把 ubuntu-ports 改为 ubuntu）
EDGE_ROS_BASE=docker.m.daocloud.io/library/ros:humble-ros-base
UBUNTU_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports
ROS_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ros2/ubuntu
EOF

cat > ~/edge-site/compose.site.yaml << 'EOF'
services:
  console:
    environment:
      EDGE_HTTP_BIND: 0.0.0.0
EOF
```

### 第 4 步：构建并启动 `edge-agent-ros`
```bash
cd ~/edge-agent-ros
docker compose --env-file ~/edge-site/site.env \
  -f compose.hardware.yaml \
  -f compose/hardware-autonomy.yaml \
  -f ~/edge-site/compose.site.yaml \
  build core

docker compose --env-file ~/edge-site/site.env \
  -f compose.hardware.yaml \
  -f compose/hardware-autonomy.yaml \
  -f ~/edge-site/compose.site.yaml \
  up -d

docker ps --format 'table {{.Names}}\t{{.Status}}'
```
启动后在局域网浏览器打开 `http://<小车IP>:8765/` 即可进入 Edge Console 任务台。

---

## 四、基础功能验收：通用异构机器人 ROS 2 自检脚本

无论是**首次部署**还是**每次重启机器人**，在下发自然语言任务前运行一次自检脚本，自动校验四件事：
1. **传感器感知（`sensors`）**：按机器人形态检查必需/可选 ROS 2 传感器话题是否在线、时间戳是否新鲜。
2. **心跳存活（`heartbeat`）**：校验 ROS 2 节点图以及 Console / Graph-Probe / Survey HTTP 心跳。
3. **封装线速度与角速度控制（`motion_control`）**：先验证底层 20 Hz `SafetyShield` 能否拦截异常狂飙指令（`99 m/s`）和 `NaN`，再确认速度话题存在下游订阅者并默认锁存零速 `SafeHold`。
4. **自然语言任务准入门禁（`NL Tasks: READY | BLOCKED`）**：退出码 `0` 表示可安全下发自然语言任务；退出码 `2` 表示 `BLOCKED` 并打印精确排查提示。

### 1. 默认安全零运动自检（首次部署 / 重启后直接跑）
```bash
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=61 ROS_LOCALHOST_ONLY=1

# 轮式小车（指定本体 manifest）
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py \
  --manifest ~/edge-agent-ros/ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id 61

# 其他形态可按预设运行（四足 / 人形 / 无人机）：
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology quadruped --ros-domain-id 61
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology humanoid  --ros-domain-id 61
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology uav       --ros-domain-id 61
```

### 2. 可选：现场有人值守微动闭环校验
仅在空旷安全场地、操作员手持物理急停开关时运行，下发 `0.3 s` 低速线速度 + 角速度微脉冲并校验里程计闭环增量后自动刹停：
```bash
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py \
  --manifest ~/edge-agent-ros/ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id 61 \
  --motion-mode micro_pulse --allow-motion --ack
```

实机（灵遨 + Jetson Orin NX）健康输出示例：
```text
=== Edge-Agent Heterogeneous Robot Bringup Self-Test (DEGRADED) ===
Embodiment : lingao.orin_nx.wheeled (wheeled)
ROS Domain : 61 | Motion Mode: dry_run
NL Tasks   : READY

  [WARN] sensors         - All 1 required sensors active; 3/7 optional sensors offline
  [PASS] heartbeat       - ROS 2 graph alive (4 nodes) and all 3 HTTP heartbeats OK
  [PASS] motion_control  - Dry-run velocity control verified on /cmd_vel (2 subscriber(s), SafetyShield active, zero-twist latched)
```

---

## 五、13 个容器功能详解、DSH 插件思想与扩展指南

### 5.1 为什么拆成 13 个容器，而不是打成一个大单体？
全部 13 个容器**共用同一份基础镜像**（`edge-agent-ros/hardware:v1.1.0`），在 Jetson Orin NX 上全开总共只多占约 **`0.4 GiB` 内存**（空机 `3.3 GiB` → 全开 `3.7 GiB`）。拆分的价值在于：
- **最小权限与故障隔离**：绝大多数容器启用 `read_only: true` + `cap_drop: [ALL]`，没有写底盘权限；即使 Web 控制台、会话或探索模块异常崩溃，也绝不会影响 `core` / `gateway` / `edge-adapter-wheeled` 的物理安全停机链。
- **独立热插拔与排空换版**：任意插件提供者可单独升级、draining 或重启，不影响正在执行的任务。

| 分层 | 容器名 | 核心职责 |
|---|---|---|
| **一、底层运动与安全控制（3 个）** | `core` | C++20 `edge_core_node`：持有任务终态、物理运动租约（Lease）、导航 Action 与 SQLite 任务账本。 |
| | `gateway` | C++20 `edge_gateway_node`：高频检查局部障碍与停稳条件，输出限幅后的原始速度 `/edge/cmd_vel_raw`。 |
| | `edge-adapter-wheeled` | 异构底盘适配器（`ros_adapter`）：按本体 manifest 执行速度/加速度钳位与 `SafeHold`，输出 `/cmd_vel` 给宿主机 `/vehicle_mode_mux`。 |
| **二、感知、融合与图体检（3 个）** | `perception` | 实时维护滚动占据栅格地图，发布 `/edge/perception/map` 与 `/edge/perception/pose`。 |
| | `slam-gnss-bridge` | SLAM + RTK-GNSS 在线双帧消漂（支持室内 `INDOOR_ODOM_HOLD`），并将双 Mid-360 点云融合切片为标准 `/scan`。 |
| | `ros-graph-probe`（`:8137`） | 只读检测宿主机 ROS 2 话题、节点、TF 与新鲜度，供上车自检与排障使用。 |
| **三、认知规划与探索闭环（3 个）** | `agent`（`:8090`） | 自然语言任务规划大脑、工具/插件路由、重试恢复及云端大模型升级入口。 |
| | `survey-providers`（`:8138`） | 前沿探索、多视角语义地标确认、地图发布/加载与走廊审查服务提供者。 |
| | `survey-session` | 长程空白探索与多站巡航会话编排器。 |
| **四、控制台、会话与审计证据（4 个）** | `console`（`:8765`） | Web 任务控制台与六层交互式 ROAM 语义地图工作台（`http://<小车IP>:8765/`），负责观测、下发、回放与归档。 |
| | `task-facts`（`:8091`） | 只读任务事实查询服务（`task-state:ro`），隔离外部读取与 `agent` 写入。 |
| | `session` | 低噪声、带 Token 预算控制的会话摘要插件，服务人类与大模型复盘。 |
| | `evidence` | 按需证据溯源插件，按 `task_id` / `operation_id` 反查原始传感器回执与调用链。 |

> **最小精简集（6 容器）**：如果只需要基础导航与 Web 控制台、不跑空白探索，核心只需 `core`、`gateway`、`edge-adapter-wheeled`、`perception`、`agent`、`console`；在 16 GB 边缘板上直接跑全套 13 容器最省心。

---

### 5.2 DSH（DeepSeek Harness）插件思想体现在哪里？
1. **Definition / Provider / Consumer 三元解耦**：
   - **Definition（契约）**：写在 `edge_contracts/` 和 `plugins/`、`capabilities/` 清单中，定义输入输出 Schema、权限和校验规则；核心代码绝不硬编码 `if plugin_id == ...` 业务分支。
   - **Provider（提供者）**：独立运行的 HTTP/ROS 服务（如 `session`、`evidence`、`survey-providers`、`model_provider`、`perception/sensor_health`），各自管私有状态和事件日志，不让消费方直接改写其账本。
   - **Consumer（消费方）**：`agent`、`console`、`survey-session` 只通过服务注册目录与公开契约调用 Provider，不导入私有实现。
2. **热插拔生命周期边界**：支持安装、首次发现、draining（排空）、换版、卸载与回退；进入 draining 后立即拒绝新读取，防止返回脏数据。
3. **双轨执行隔离（SoftRuntime vs Physical Lease）**：纯软件/只读工具走低风险沙箱；任何带物理运动副作用的指令必须走 `core` 物理租约 + `gateway` + `ros_adapter` 20 Hz 安全护盾 + 后置独立见证。

---

### 5.3 后续新增一个工具类或新传感器，该如何设计？
遵守**“先定标准 ROS 2 / 契约，再做独立 Provider，不改宿主内核”**的 4 步法：
1. **新传感器（如热成像、毫米波雷达、气体传感器、超声波阵列）**：
   - 底层硬件驱动留在**宿主机**，向同域 `ROS_DOMAIN_ID` 发布标准 ROS 2 消息（`sensor_msgs/*`），明确 TF 坐标系与墙钟新鲜度上限；
   - 在 `edge-agent-ros` 中新增独立 Provider（参考 `perception/sensor_health/` 或 `perception/map3d/`），订阅标准话题、做标定/新鲜度校验并输出结构化事实或注册为只读 Tool；
   - 在 `ros_adapter/bringup_selftest.py` 或本体 manifest 中加入该传感器的自检项。
2. **纯软件工具类（数据分析、外部接口查询、算法辅助）**：
   - 无物理副作用的纯软件工具，直接以声明式只读插件挂到 `plugins/` 或 `capabilities/`，复用 `agent` 既有路由与重试机制，不改 `edge_core` 与 `agent` 内核。
3. **隔离验收**：必须验证该新插件独立启停或崩溃时，无关任务与底层运动安全不受任何影响。

---

### 5.4 决策表：什么情况下需要启动新的容器？

| 场景 | 是否需要新容器 | 原因与推荐做法 |
|---|---|---|
| **重感知 / GPU 推理 / 新传感器专属处理**（如热成像检测、3D 建图、VLM 推理） | **需要** | 需要独立 `mem_limit`、GPU/CPU 限额、`read_only` 沙箱与独立故障重启边界。 |
| **需要访问外网或持有敏感 API 密钥**（如云端大模型网关 `model_provider`、云桥接） | **需要** | 将外网权限与密钥严格隔离在 `core`/`gateway` 之外。 |
| **希望独立热升级 / draining**，不想重启 `agent` 或 `core` | **需要** | 独立 Provider 容器（同 `session`、`evidence`、`map3d` 模式）。 |
| **同生命周期、同权限域的轻量软件工具/查询** | **不需要** | 直接作为新端点挂入已有 Provider（如 `survey-providers`），或在 `frontier_harness` 沙箱中运行。 |
| **调整底盘限速、话题重映射、新增云端模型路由** | **不需要** | 纯声明式配置（`ros_adapter/manifests/*.json`、`~/edge-site/site.env`、`model_provider/config/routes.json`）。 |
| **宿主机已稳定运行的底层硬件驱动**（底盘、Mid-360、RealSense、RTK） | **不需要** | 留在宿主机原生运行，统一通过标准 ROS 2 话题接入。 |

---

## 六、常见 QA 与现场排障手册

### Q1：`docker compose build` 卡在 `registry-1.docker.io` 超时怎么办？
**原因**：国内直连 Docker Hub 受限或极慢。  
**解决**：在 `~/edge-site/site.env` 中配置 `EDGE_ROS_BASE=docker.m.daocloud.io/library/ros:humble-ros-base`、`UBUNTU_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports`（x86_64 改为 `ubuntu`）及 `ROS_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ros2/ubuntu`。

### Q2：容器全绿了，但 `ros2 node list` 或自检脚本看不到宿主机底盘/雷达话题？
**原因**：容器与宿主机的 DDS 域或 RMW 中间件不一致。  
**解决**：在宿主机查看底盘驱动环境变量（`tr '\0' '\n' < /proc/<驱动PID>/environ | grep -E 'ROS_|RMW_'`），确保 `~/edge-site/site.env` 中以下三项与宿主机完全一致：
- `EDGE_ROS_DOMAIN_ID`（如 `61`）
- `EDGE_ROS_LOCALHOST_ONLY`（如 `1`）
- `EDGE_RMW`（原生 Humble 默认 `rmw_fastrtps_cpp`，如宿主机改用 CycloneDDS 则填 `rmw_cyclonedds_cpp`）。

### Q3：`agent` 容器报错 `mkdirat .../etc/edge/plugins/runtime: read-only file system`？
**原因**：父目录 `./plugins` 以只读（`:ro`）挂载，宿主机上尚不存在嵌套挂载点 `plugins/runtime`。  
**解决**：执行 `mkdir -p ~/edge-agent-ros/plugins/runtime` 后重新 `docker compose ... up -d`。

### Q4：`edge-adapter-wheeled` 反复重启并报 `ValueError: unknown_operating_mode:...`？
**原因**：`site.env` 中的 `EDGE_ADAPTER_MODE` 不在本体 manifest 声明的模式列表中。  
**解决**：改为合法档位：`attended_micro_motion`（首次上车最安全）、`campus_autonomy` 或 `frontier_direct_control`。

### Q5：板子内存紧张或提示 `8765` / `8090` 端口被占用？
**原因**：板端残留了历史实验容器或旧版网页遥控服务。  
**解决**：用 `docker ps -a` 和 `ss -tlnp | grep -E '8765|8090'` 排查并停用旧栈，再执行 `docker system prune -af --volumes` 释放空间与内存。

### Q6：后续如何接入云端大模型（Claude / GPT-Astra / Gemini / DeepSeek）？
将 API Key 文件放入 `~/edge-site/secrets/`（`chmod 600`），在 `~/edge-site/site.env` 中配置 `EDGE_ANTHROPIC_KEY_FILE` / `EDGE_OPENAI_KEY_FILE`，并在 `docker compose` 命令后追加 `-f compose/frontier-brain.yaml`。详见 [云端智脑自修复与直接控车](Cloud-Frontier-Brain-and-Direct-Control.md)。
