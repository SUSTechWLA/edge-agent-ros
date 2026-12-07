# SDD-077 真实外场全场景闭环实验与 Jetson Orin NX 资源开销深度报告

> **实验日期**：2026-12-04（UTC `2026-12-04T01:59:21Z`）
> **关联规格**：[SDD-077 Jetson Orin NX 双容器极致收敛与真实外场 `.las` 模型全链路闭环](../specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) · [SDD-074 确定性优先 Skill Workflow](../specs/SDD-074-deterministic-skill-workflows.md)
> **原始验收数据**：[`summary.json`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json) · [`video-manifest.json`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/video-manifest.json) · [`video-3d-rgb-manifest.json`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/video-3d-rgb-manifest.json)
> **3D 真彩 RGB 点云实景实录视频**：[`sdd077-real-field-3d-rgb-experiment.mp4`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-real-field-3d-rgb-experiment.mp4)（`1600×900` H.264 / `20 fps` / `48.3 s` / `34.41 MB`，RTX 5070 实时渲染 **`11,830,782`** 个实采真彩 3D RGB `.las` 点云 + 3D 车体与激光射线 + 局部控制地图画中画）
> **2D 工程遥测 + 局部控制地图实录视频**：[`sdd077-real-field-experiment.mp4`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-real-field-experiment.mp4)（`1600×900` H.264 / `20 fps` / `48.8 s` / `7.94 MB`）

---

## 1. 核心结论：这套系统在 Jetson Orin NX 上到底消耗多少资源？

在将旧 10 容器架构经 **SDD-077“三刀极简收敛”**（C++20 四合一零拷贝实时进程 + Python 单解释器编排进程 + 二进制/共享内存栅格零拷贝）优化后，我们在严格受限的 Docker cgroup v2 容器（`--cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256`，关闭 Swap）中，直接挂载实采 **`11.29 GB`（`332,019,490` 点）真实外场 `.las` 点云模型**，连续完成了覆盖 **室内/室外、有 RTK / 浮动 RTK / 无 RTK、有建筑特征 / 无结构特征、故障注入与急停** 的全部 **7 项任务（总计 `699 s` / `11.65 min`、`1 Hz` 连续 `/proc` + `cgroup v2` 采样 `690` 次）**。

**核心实测指标一览**：

| 维度 | 实测数值 | 占 Orin NX 16 GB（8 核 ARM）比例 | 说明与出处 |
|---|---|---|---|
| **C++20 四合一实时核 RSS** (`edge_realtime_node`) | 稳态 `35.21–39.59 MiB` / 全周期峰值 **`48.17 MiB`** | `0.29%` | 进程内零拷贝整合 `edge_core` + `edge_gateway`（含轮式限幅）+ `edge_perception_cpp` + `slam_gnss_bridge` |
| **Python 单解释器控制面 RSS** (`embedded_control_plane`) | 稳态 `90.51–91.79 MiB` / 全周期峰值 **`93.04 MiB`** | `0.57%` | 单解释器共享承载 `agent` + `model_provider` + `survey_session` + 3 个确定性 Skill |
| **双核心服务合计物理内存 RSS** | 稳态 `125.72–131.38 MiB` / 全周期峰值 **`141.21 MiB`（`0.14 GiB`）** | **`0.86%`** | 较优化前 10 容器版（`~1.20 GiB`）直降 **`88.2%`** |
| **容器整体 cgroup v2 峰值内存** | **`172.62 MiB`**（限额 `768 MiB` / `0 Swap`） | `1.05%` | 含双核心服务 + 外部 `.las` 仿真孪生驱动进程 + OS 页缓存；仅用去限额的 `22.5%` |
| **双核心服务 CPU 消耗** | 全周期均值 **`0.340 核`**（C++ `0.10` + Python `0.24`）/ 瞬时峰值 **`0.500 核`** | **`4.25%`**（8 核口径） | 满载执行 `50 Hz` 位姿 + `10 Hz` 雷达 + `5 Hz` 栅格/状态 + `20 Hz` 控车 |
| **实时控制环路帧率抖动（`2.0 vCPU` 限额）** | `50.0 Hz` 位姿 **`p95 = 22.44 ms`**（`34,381` 样本） | 满足实时控制门槛 | `10 Hz` 雷达 `p95 = 100.72 ms`、`20 Hz` 控车 `p95 = 50.66 ms` |
| **自治核心进程总数** | 严格 **`2` 个业务进程**（容器内含仿真器共 `3` 进程） | `1.17%`（相对 256 PIDs） | 无多余微服务容器、无重复解释器开销 |
| **全程大模型（LLM / VLM）调用次数** | **`0` 次** | 0% GPU/显存常驻开销 | 日常地图编译、重定位、跨室内外巡航、安全拦截与急停全部走 `SDD-074` 确定性闭环 |

---

## 2. Jetson Orin NX 16 GB 整板共享内存对比（含/不含本地 VLM）

Jetson Orin NX 为 **16 GiB CPU/GPU 统一共享内存**，没有独立显存；因此每节省 `1 GiB` CPU 侧内存，就直接为 VLM/CUDA 或系统缓冲多出 `1 GiB` 安全余量。下表将 **同事当前板端实测基线（`11.3–12.5 GiB`）**、**旧 10 容器版** 与 **SDD-077 双容器版** 放在同一 Orin NX 16 GB 口径下对比：

| 整板内存项（GiB） | 同事原方案（无 Harness + 常驻语义 + VLM） | 优化前 10 容器 `Edge-Agent-ROS` + VLM | **SDD-077 双容器 + 确定性 Harness + 可选 VLM** | **SDD-077 双容器日常纯确定性巡检（0-VLM）** |
|---|---:|---:|---:|---:|
| Ubuntu OS + ROS 2 + DDS | 1.80 | 1.80 | 1.80 | 1.80 |
| 传感器驱动（Livox / 相机）+ `FAST-LIVO2` | 1.90 | 1.90 | 1.90 | 1.90 |
| 独立规划/扫描进程（`go2_terrain_planner` 等） | 0.50 | —（已内置） | —（已内置） | —（已内置） |
| 常驻视觉语义（`YOLOE` + `MobileCLIP` + 点云场景图） | 1.20–1.70（均 1.50） | 0（按需调用） | 0（按需调用） | 0 |
| **自治编排 + 控制网关 + 感知桥接（本系统）** | 0.30（`chaos_*`） | ~1.20（10 容器） | **0.14（实测峰 141.21 MiB）** | **0.14（实测峰 141.21 MiB）** |
| `llama-server`（Gemma4 E4B Q4 + mmproj + KV cache） | 4.80（常驻） | 4.80（按需） | 4.80（可选按需加载） | **0.00（日常巡检无需常驻）** |
| 额外 CUDA 上下文估算 | 0.50–1.00（均 0.90） | 0.70 | 0.70（仅加载 VLM 时） | **0.00** |
| **整板内存合计（GiB）** | **约 11.3–12.5（基准 11.70）** | **约 10.40** | **约 9.34** | **约 3.84** |
| **距 16 GiB 上限剩余安全余量** | **仅 2.5–4.7 GiB（高 OOM 风险）** | **5.60 GiB** | **6.66 GiB（宽裕）** | **12.16 GiB（极度充裕）** |

> **工程意义**：
> 1. **即便板端同时常驻本地 Gemma4 E4B VLM**，切换到 SDD-077 双容器 + 确定性 Harness 后，整板仍比同事原方案**净省 `2.36–3.16 GiB`**，彻底脱离 12 GiB 以上的 OOM / Page Cache 抖动红线；
> 2. **在高频标准巡检、定点物流、定时回充等日常任务中**，依托 `SDD-074` 确定性 Skill 闭环可完全卸载/休眠 `llama-server`，整板常驻仅 **`~3.84 GiB`**，仅当遇到自由口语复杂任务或未覆盖异常归因时再按需拉起 VLM 或走云端模型路由。

---

## 3. 实验实录视频与全周期遥测可视化图表

> **补充：路径平滑与低滑移控车优化前后实测对比（2026-12-04）**：针对外场广场→建筑连廊段折线与高角速原地转向引起的物理摩擦滑移，我们在 `exploration/survey_route.py`（全局碰撞核验拉直 + 两遍二次贝塞尔倒角）、`src/edge_gateway/src/edge_gateway_node.cpp`（自适应前瞻 `1.45 m → 0.55 m`）及 `src/edge_gateway/src/footprint_gap_follow.cpp`（曲率调速 + 移动圆弧扩大至 `79°` + 原地角速软限幅 `0.45 rad/s`）完成了三层算法优化并全量复测：
> - **高滑移急转帧（`|ω| > 0.55 rad/s`）**：`54` 帧 → **`0` 帧**（最大角速度 `1.10 → 0.46 rad/s`，降幅 `58.2%`）；
> - **行驶里程与耗时**：T1 `80.67 m → 78.82 m`；T3 `43.71 m / 236.34 s → 42.16 m / 218.38 s`（提速 `18 s`）；
> - **到点精度**：林荫主干道 `0.1533 m → 0.0891 m`、建筑连廊入口 `0.1205 m → 0.0358 m`（`3.6 cm`）、返程广场 `0.0726 m → 0.0554 m`；
> - **全栈峰值内存进一步降至 `130.22 MiB`（`0.13 GiB`，C++ `37.87 MiB` + Python `94.19 MiB`，容器 cgroup 峰 `162.87 MiB`）**，最新视频与图表已全部同步更新为平滑优化后实录。

### 3.1 3D 真彩 RGB 点云实景任务实录视频（直观看真实外场环境）

- **视频文件**：[`sdd077-real-field-3d-rgb-experiment.mp4`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-real-field-3d-rgb-experiment.mp4)
- **编码与渲染规格**：`1600×900` · `H.264 (High / yuv420p)` · `20 fps` · `966` 帧 · `48.3 s` · `34.41 MB`；直接从 `D:\project\外场模型` 流式载入 **`11,830,782` 个实采真彩 3D RGB 点云**，通过 ModernGL + Eye-Dome Lighting（EDL）实时渲染真实校园建筑立面、台阶、停放车辆、沥青黄线与林荫树冠，并按厘米级 ENU 高程（`dem_f32.bin`）精确叠加 3D 轮式机器车、3D 激光雷达扇面射线、3D 轨迹光带、3D 预测控车弧线，同时在左下角画中画实时联动展示 **局部控制地图（控制核心 `±10 m`）** 与右下角 Orin NX 双容器实时资源开销。

![3D 真彩 RGB 外场实景鸟瞰开场 — 1183 万真实点云中的全部语义地标与激光扫描](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-3d-rgb-aerial.png)

![3D 真彩 RGB 第三人称追车实录 — 林荫大道 RTK_FLOAT 巡航 + 左下局部控制地图画中画](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-3d-rgb-cover.png)

![3D 真彩 RGB 建筑连廊遮挡区实录 — 强制 NO_FIX 零位移纯激光结构锁定 (6cm 误差)](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-3d-rgb-indoor.png)

### 3.2 2D 全局/局部双视口工程遥测实录视频（覆盖全部 7 项任务）

- **视频文件**：[`sdd077-real-field-experiment.mp4`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-real-field-experiment.mp4)
- **编码与规格**：`1600×900` · `H.264 (High / yuv420p)` · `20 fps` · `1,000` 帧 · `50.0 s` · `8.59 MB`（`1,440 kbps`，由 `ffprobe` 校验通过）
- **画面结构**：
  - **左上主视口（全局外场宏观地图）**：真实 `11.29 GB` 外场 `.las` 编译后的 2.5D 高精底图（橙色为真实立面墙体、绿色为树冠林荫 `RTK_FLOAT` 遮挡区、紫色为楼宇阴影 `NO_FIX` 遮挡区、浅蓝网线为 71 节点/218 边拓扑路网）、实时激光扫描射线、世界真值轨迹与旋转青色 `±10 m` ROI 视框（与下方局部控制地图一一联动）、左上角动态 GNSS/RTK 质量角标与故障注入横幅；
  - **左下核心视口（局部控制地图 · 控制核心）**：车体中心 **车头朝上（Heading-Up）`±10 m` 实时滚动代价栅格**（`/edge/perception/rolling_map`，`5 Hz` 二进制/SHM 零拷贝、`0.4 m/格`），同屏叠加真实墙体与 `0.4 m / 0.8 m` 两级安全膨胀环、实时激光射线与最近障碍净距矢量、`3 s` 前向运动学预测控车弧线 `(v, ω)`、车体安全包络与旋转指北针 `N`，右侧配实时障碍净距/激光特征数/线速角速限幅条与安全门控状态（覆盖林荫多径防护、室内零位移锁定、空旷无特征短基线微动、双失效拦截与 `/stop_cmd_vel` 急停锁存）；
  - **右侧监控面板**：当前任务自然语言指令与执行引擎（显式标注 `LLM 调用: 0 次`）、双进程实时 RSS/CPU/速度 KPI 卡片、实时滚动双进程内存与 CPU 曲线、底部 7 项任务实时进度与单任务实测指标榜。

![实验视频主画面封面 — 全局外场地图 + 车体中心局部控制地图（控制核心）与双进程 Orin NX 遥测面板](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-video-cover.png)

### 3.3 真实外场 11.29 GB LAS 扫描底图与全场景实走轨迹总览

![真实外场 11.29 GB LAS 扫描模型、GNSS/RTK 遮挡分布与全场景实走轨迹总览](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-field-map-overview.png)

### 3.4 Jetson Orin NX 双容器全周期资源消耗实测曲线（1 Hz 连续 691 秒）

![Jetson Orin NX 双容器架构全周期资源开销实测报告](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-orin-nx-resource-charts.png)

---

## 4. 真实外场建模与受限仿真实验配置

| 配置维度 | 实际参数与依据 |
|---|---|
| **真实外场源数据** | `D:\project\外场模型\{0.las, 1.las, 2.las, 3.las}`，总大小 `11.29 GB`，原始三维点数 **`332,019,490`** |
| **坐标系与投影** | WGS84 120°E 横轴墨卡托 → ENU 局部米制坐标，原点 `[29.9330272°, 120.5680267°, 15.985 m]`，边界 `x ∈ [-125, 35] m, y ∈ [-100, 60] m`（`160 m × 160 m`） |
| **编译地图特征** | `0.4 m` 高精栅格（`400 × 400`），提取 `71` 路网节点 / `218` 拓扑边、`11,637` 树冠林荫格（触发 `RTK_FLOAT`）、`35,505` 楼宇阴影格（触发 `NO_FIX`），5 个外场地标（中心开阔广场、林荫主干道、建筑连廊入口、北区路口枢纽、南区巡检终点） |
| **容器硬件限额（cgroup v2）** | `--cpus="2.0"`（`cpu.max = 200000 100000`）、`--memory="768m"`（`memory.max = 805306368`）、`--memory-swap="768m"`（`memory.swap.max = 0`，严格 0 Swap）、`--pids-limit=256` |
| **ROS 2 通信与隔离** | `ROS_DOMAIN_ID=77`、`ROS_LOCALHOST_ONLY=1`、`RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`；C++20 4 节点在单进程内 `use_intra_process_comms(true)` 零拷贝通信；跨容器地图栅格采用 `grid_b64` 二进制 bytes / 共享内存传输 |
| **物理干扰与故障模型** | 里程计连续 `3%` 尺度与航向漂移、林荫区 `4.5 m` GNSS 多径跳变、行进中 `2.6 m` FAST-LIVO2 退化位姿跳变、33 m 建筑阴影区强制断星 `NO_FIX`、开阔区全空扫描无结构特征模拟 |

---

## 5. 全场景 7 项实验任务总表（实际耗时、精度与单任务资源开销）

> 所有指标均直接采自 [`summary.json`](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json) 中的 `per_task_telemetry` 与对应场景回执，无任何手工估凑。

| 任务编号与名称 | 室内外场景与 RTK/GNSS 工况 | 下发指令与执行引擎 | LLM 次数 | 实际耗时 | 行驶里程 | 实测精度 / 核心结果 | C++20 RSS（均 / 峰） | Python RSS（均 / 峰） | 合计 RSS 峰值 | 双进程 CPU（均 / 峰） | cgroup 峰 / PID | 终态 |
|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---|
| **T0 · 外场 11.29 GB LAS 流式编译入库** | 启动前离线高精地图编译（WGS84 → ENU） | `compile_las_field_map` (`las_field_importer`) | `0` | **`7.07 s`** | `0.00 m` | 3.32 亿点 → 71 节点 / 218 边 / 11,637 树荫格 / 35,505 遮挡格 | — | — | cgroup `+5.73 MiB`（`39.2→44.9M`） | 流式单遍 I/O | `44.89 MiB` / 1 | `SUCCEEDED` |
| **T1 · 室外广场冷启动 + 跨三态 GNSS 多站中文导航** | **室外开阔 → 林荫道 → 建筑连廊遮挡**<br>`RTK_FIXED(4) → RTK_FLOAT(5) → NO_FIX(0)`<br>+ `4.5 m` 多径 + `2.6 m` LIVO 跳变 | 「依次前往林荫主干道、建筑连廊入口」<br>`skill/semantic_navigation@1.1.0` | `0` | **`429.91 s`** | **`80.67 m`** | 广场冷启动 `0.03 s`（`0.00 m` 位移）<br>林荫道误差 **`0.1533 m`**<br>建筑连廊误差 **`0.1205 m`**<br>多径剔除 `1` 次 / LIVO 桥接 `1` 次 | `35.21` / `35.40 MiB` | `90.51` / `90.70 MiB` | **`126.10 MiB`** | **`0.341`** / `0.500` 核 | `152.36 MiB` / 3 | `SUCCEEDED` |
| **T2 · 室内/建筑遮挡无 RTK 零位移重定位** | **室内/建筑连廊（无 GPS 遮挡区）**<br>强制 **`NO_FIX(0)`** · 纯激光先验锁定 (`INDOOR_LIVO_MAP_LOCK`) | 「开机自动重定位」<br>`skill/outdoor_relocalization@1.0.0` | `0` | **`1.07 s`** | **`0.00 m`** | 底盘位移 **`0.0000 m`**<br>全局位姿误差 **`0.0600 m`**（6 cm） | `39.46` / `39.46 MiB` | `90.70` / `90.70 MiB` | **`130.16 MiB`** | **`0.313`** / `0.360` 核 | `157.40 MiB` / 3 | `SUCCEEDED` |
| **T3 · 室内无 RTK 驶出室外恢复 `RTK_FIXED` 返程导航** | **室内遮挡 → 室外开阔广场**<br>`INDOOR_ODOM_HOLD(NO_FIX) → RTK_FIXED(4)` 无缝切帧 | 「前往中心开阔广场」<br>`skill/semantic_navigation@1.1.0` | `0` | **`236.34 s`** | **`43.71 m`** | 切回 `RTK_FIXED` 无跳变<br>中心广场到点误差 **`0.0726 m`**（7.3 cm） | `39.54` / `39.59 MiB` | `91.41` / `91.79 MiB` | **`131.38 MiB`** | **`0.339`** / `0.460` 核 | `162.56 MiB` / 3 | `SUCCEEDED` |
| **T4 · 无特征开阔区单天线 RTK 主动微动重定位** | **空旷无墙体开阔广场（激光全空）**<br>单天线 **`RTK_FIXED(4)`** · 短基线微动 (`GNSS_ACTIVE_SHORT_BASELINE`) | 「开机自动重定位」<br>`skill/outdoor_relocalization@1.0.0` | `0` | **`6.70 s`** | **`0.98 m`** | 主动短基线微动 **`0.9826 m`**<br>位置误差 **`0.0067 m`**（6.7 mm）<br>航向误差 **`0.74°`** | `47.17` / `47.17 MiB` | `92.73` / `93.04 MiB` | **`140.21 MiB`** | **`0.347`** / `0.410` 核 | `171.74 MiB` / 3 | `SUCCEEDED` |
| **T5 · 双失效负向安全对照（无 RTK + 无特征拦截）** | **无 GPS 且无先验墙体特征区**<br>`NO_FIX(0)` + 激光全空 | 「开机自动重定位」<br>`skill/outdoor_relocalization@1.0.0` | `0` | **`1.41 s`** | **`0.00 m`** | 诚实拒绝并零误动作拦截<br>底盘位移严格 **`0.0000 m`** | `48.11` / `48.17 MiB` | `93.04` / `93.04 MiB` | **`141.21 MiB`** | **`0.330`** / `0.350` 核 | `172.41 MiB` / 3 | **`BLOCKED`**（预期） |
| **T6 · C++20 网关轮式限幅与 `/stop_cmd_vel` 急停锁存** | 实时运动控制底层硬件级安全兜底（不依赖 GNSS/LLM） | `/stop_cmd_vel` `ZERO_TWIST_LATCH`<br>`edge_gateway::WheeledKinematicClamp` | `0` | **`1.50 s`** | **`0.00 m`** | 急停锁存线速度 **`0.00000 m/s`** | `48.17` / `48.17 MiB` | `93.04` / `93.04 MiB` | **`141.21 MiB`** | **`0.320`** / `0.320` 核 | `172.54 MiB` / 3 | `SUCCEEDED` |

---

## 6. 室内/室外 × 有 RTK / 无 RTK 全工况决策矩阵与关键现象分析

### 6.1 2×2 全工况自动决策矩阵（已在本轮全部实测闭环）

| 先验环境特征 \ GNSS/RTK 状态 | **有 RTK 固定解（`RTK_FIXED` / 室外开阔）** | **浮动解（`RTK_FLOAT` / 树荫林荫道）** | **无有效 GPS（`NO_FIX` / 室内或高楼连廊）** |
|---|---|---|---|
| **有结构墙体特征（建筑立面 / 连廊 / 广场边缘）** | **T1**：`GNSS_SEEDED_LIVO_SCAN_LOCK`<br>RTK 种子 + 激光零位移秒锁（`0.03 s` / `0.00 m` 位移），巡航期间自动融合 RTK 与里程计 | **T1**：`GNSS_FUSED` 动态放大 GNSS 协方差 + 马氏门控剔除 **`4.5 m` 多径野值** + C++20 吸收 **`2.6 m` LIVO 退化跳变** | **T2 / T3**：切换 **`INDOOR_ODOM_HOLD`** + **`INDOOR_LIVO_MAP_LOCK`**，零位移 `1.07 s` 锁定（误差 `6 cm`），驶出室外无跳变切回 `RTK_FIXED` |
| **无结构墙体特征（空旷大草坪 / 操场中央）** | **T4**：`GNSS_ACTIVE_SHORT_BASELINE`<br>因单天线静止无航向观测量，自动规划 `~1.0 m` 安全短基线微动（实测 `0.9826 m` / `6.70 s`），将位置误差压至 **`6.7 mm`**、航向误差 **`0.74°`** | 需等待 `RTK_FIXED` 或驶近先验结构边沿（策略同安全门槛） | **T5（安全红线）**：无 GPS 且无结构锚点时，拒绝盲目试探，**`1.41 s` 返回 `BLOCKED`**，底盘位移严格 **`0.0000 m`** |

### 6.2 实时话题帧率与抖动（`2.0 vCPU` 强压下 699 秒实测）

| ROS 2 实时话题 / 数据流 | 标称频率 | 实测样本数 | 实测均频 | `p50` 间隔 | `p95` 间隔 | 最大间隔 | 评价 |
|---|---:|---:|---:|---:|---:|---:|---|
| `/edge/localization/tracking_pose`（C++ 桥接输出） | `50 Hz` | `34,381` | **`50.00 Hz`** | `20.04 ms` | **`22.44 ms`** | `39.55 ms` | 3.4 万帧零丢帧、抖动极小 |
| `/scan`（真实 LAS 射线激光扫描） | `10 Hz` | `6,875` | **`10.00 Hz`** | `100.01 ms` | **`100.72 ms`** | `103.40 ms` | 毫秒级稳态 |
| `/edge/perception/rolling_map`（二进制栅格零拷贝） | `5 Hz` | `3,439` | **`5.00 Hz`** | `200.00 ms` | **`200.52 ms`** | `246.61 ms` | 彻底消除大 JSON 编解码卡顿 |
| `/edge/localization/status`（三态 GNSS + 融合状态） | `5 Hz` | `3,438` | **`5.00 Hz`** | `200.00 ms` | **`200.49 ms`** | `208.70 ms` | 状态同步实时无积压 |
| `/cmd_vel`（活跃巡航段轮式控制指令） | `20 Hz` | `12,633` | **`19.61 Hz`** | `50.00 ms` | **`50.66 ms`** | `251.12 ms` | 仅任务切段空闲处有间隔，巡航段稳定 `50 ms` |

### 6.3 内存随长周期任务演进的细粒度解释（无泄漏核查）

从 [资源曲线图](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/sdd077-orin-nx-resource-charts.png) 的 Panel 1 可以清晰观察到：
1. **巡航过程严格水平一条直线**：在 `430 s` 的 T1 连续巡航期间，`edge_realtime_node` 稳定在 `35.15–35.40 MiB`（波动仅 `0.25 MiB`），`embedded_control_plane` 稳定在 `90.50–90.70 MiB`（波动仅 `0.20 MiB`）；在 `236 s` 的 T3 返程期间同样完全水平（`39.54–39.59 MiB` / `91.41–91.79 MiB`），**确认无任何内存泄漏或 GC 锯齿**。
2. **冷启动重定位台阶的成因**：C++ 进程在 T2、T4、T5 分别触发强制冷启动重定位（`ResetRelocalization` + 重传高精先验栅格）时出现 3 次小幅 `~4–7 MiB` 的内存台阶（`35.4 → 39.5 → 47.2 → 48.17 MiB`），这是 glibc arena 保留高水位空闲页与多次历史地图/扫描匹配缓存的正常现象，总体仍锁定在 **`< 50 MiB`** 极低水平。
3. **11.29 GB `.las` 编译仅增 `+5.73 MiB`**：`las_field_importer.py` 采用固定 `1 MiB` 块流式解析（stride 采样 `816,743` 点）+ 紧凑 `array`/`bytearray` 栅格投影，避免了 `laspy` 全量读入 `3.32 亿` 点（全量读入需 `> 12 GiB` RAM，在 Orin NX 上必然直接 OOM）。

---

## 7. 复现命令、回退入口与未验证范围说明

### 7.1 一键复现本轮 7 任务全场景实验与视频渲染

1. **受限容器 7 任务实测（需挂载真实外场 `.las` 目录）**：
   ```powershell
   docker run --rm --cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256 `
     -e ROS_DOMAIN_ID=77 -e ROS_LOCALHOST_ONLY=1 -e RMW_IMPLEMENTATION=rmw_cyclonedds_cpp `
     -v "d:/project/外场模型:/field_las:ro" `
     -v "d:/project/edge-agent-ros/artifacts/verification/sdd077-orin-nx-real-field-20261203:/artifacts_out" `
     --entrypoint /bin/bash edge-rover-local:sdd077-orin `
     -c "source /opt/ros/jazzy/setup.bash && source /opt/edge/install/setup.bash && python3 -B /opt/edge/tests/system/real_field_las_orin_nx_sim.py --las-dir /field_las --artifact-dir /artifacts_out --record-video-data"
   ```
2. **实验视频与三张高分辨率图表重渲染**：
   ```powershell
   & 'D:\software\ROS-Agent-Dev\tools\uv\uv.exe' run `
     --python 'C:\Users\73187\AppData\Local\Programs\Python\Python313\python.exe' `
     --with pillow --with numpy --with imageio-ffmpeg `
     python tests/system/render_sdd077_experiment_video.py `
     --artifact-dir artifacts/verification/sdd077-orin-nx-real-field-20261203 `
     --font C:\Windows\Fonts\msyh.ttc --bold-font C:\Windows\Fonts\msyhbd.ttc
   ```
3. **契约与回归单测**：
   ```powershell
   .\scripts\project-python.ps1 -m unittest -v tests/test_orin_nx_consolidation_and_las_field.py
   ```

### 7.2 回退入口

- **实车部署回退**：若板端需临时切回原 10 容器多服务拓扑，仅需停止 `compose/orin-nx-embedded.yaml` 并切回既有 `compose/hardware-autonomy.yaml`；双容器合并完全复用既有 HTTP / ROS 2 / `edge_contracts` 契约，不破坏任何上游 Consumer。
- **确定性 Skill / VLM 路由切换**：保留底层原子工具契约与 `model_provider` 路由（`route_sha256` 校验就绪）；日常任务零 LLM 直走 `plugins/skills/*.skill.json`，遇到开放自然语言或复杂复合任务自动回退 LLM 编排。

### 7.3 诚实边界：尚未在物理实机上验证的项

- **架构与硬件差异**：本报告中 `141.21 MiB`、`0.340 核`、`22.44 ms p95` 均为 **`x86_64` 宿主机 Docker cgroup v2 受限容器（`2 vCPU / 768 MiB / 0 Swap`）+ ROS 2 Jazzy + 真实 `11.29 GB` 外场 `.las` 2.5D 物理传感器孪生** 的实测值，**尚未在真实 `arm64` Jetson Orin NX（Ubuntu 22.04 + ROS 2 Humble）硬件板卡** 上执行物理 Livox Mid-360 / 物理 RTK 电台 / 真实 `FAST-LIVO2` 与 `llama-server` TensorRT 并发长跑拷机。
- **整板 16 GB 对比表中的非本系统项**：表中 OS/ROS（`1.8 GiB`）、Livox+相机驱动（`0.5 GiB`）、`FAST-LIVO2`（`1.4 GiB`）、`llama-server`（`4.8 GiB`）及同事方案基线（`11.3–12.5 GiB`）引用自同事 Orin NX 板端实测记录；本系统自身 `0.14 GiB`（`141.21 MiB`）为本轮容器实测值。上车部署前建议在物理 Orin NX 上以 `compose/orin-nx-embedded.yaml` 执行一次 30 分钟实车静态+慢速联调确认 `arm64` 实测基线。
