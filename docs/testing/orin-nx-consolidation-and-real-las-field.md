# SDD-077 Jetson Orin NX 双容器“三刀”极致减负与真实外场 11.29 GB LAS 模型闭环验证报告

关联规格：[SDD-077](../specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) · 原始验收数据：[summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json)

## 1. 架构收敛与实测资源对比（Orin NX 视角）

针对 Jetson Orin NX 16GB（共享 LPDDR5 内存需同时承载 Ubuntu/ROS 2、FAST-LIVO2 点云里程计与本地量化 VLM/LLM 推理）的资源约束，本次在不破坏任何插件公开 HTTP/ROS 契约与热插拔边界的前提下，实施了**“三刀”嵌入式架构收敛**，并在严格 cgroup v2 限额（`--cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256`）下连续运行 660 秒真实外场多场景闭环：

| 维度 | 优化前（9～10 容器独立部署） | SDD-075 阶段（5 Python/C++ 混合进程） | **SDD-077“三刀”双容器收敛实测** | 收益幅度 |
|---|---|---|---|---|
| 容器 / 进程拓扑 | 9～10 个容器（6～7 个独立 Python 解释器 + 多个 DDS Participant） | 5 个服务进程（含 `ros2 run` Python 包装壳与 Python 实时桥） | **严格 2 个 OS 进程**：<br>① C++20 `edge_realtime_node`（四合一进程内零拷贝）<br>② Python `embedded_control_plane.py`（单解释器四合一） | 消除全部冗余 Python 解释器与跨容器 DDS 底噪税 |
| 实时数据面内存（`core + gateway + clamp + perception + bridge`） | `~320–410 MiB`（C++ 节点 + Python `edge_adapter_wheeled` + Python `slam_gnss_bridge`） | `~181 MiB` | **`30.52 MiB`**（直接启动 C++20 `-O3` 复合二进制，较 `55 MB` 目标再省 `45%`） | **下降 `> 83%`** |
| 编排控制面内存（`agent + model_provider + survey_providers + survey_session`） | `~650–950 MiB` | `~241 MiB` | **`91.79 MiB`**（共享单解释器 + 单 `rclpy` 上下文 + 进程内零拷贝栅格） | **下降 `> 85%`** |
| **Edge-Agent-ROS 全栈合计峰值 RSS** | **`~1,000–1,400 MiB`** | **`422.4 MiB`** | **`122.31 MiB`（约 `0.12 GiB`）** | **较原多容器下降 `> 88%`，为 Orin NX 释放 `> 1.0 GiB` 宝贵统一内存** |
| 全栈 CPU 占用（50Hz 位姿 + 10Hz 激光 + 5Hz 滚动建图 + 20Hz 控制） | `~0.9–1.4` 核 | `~0.68` 核 | **均值 `0.349` 核 / 峰值 `0.469` 核** | 释放 `> 7.5` 核供 FAST-LIVO2 与传感器驱动使用 |
| `/edge/perception/pose` `50 Hz` 实时尾延迟（`p95_dt`） | `~80.8 ms`（受 Python GIL 与 GC 抖动影响） | `80.82 ms` | **均值 `50.0 Hz`、`p50 = 20.08 ms`、`p95 = 22.90 ms`**（`32,863` 帧实测） | **尾延迟抖动降低 `71.7%`** |
| 内部占据栅格传输序列化开销 | 数万元素 JSON 整数列表 `"cells": [0, 100, ...]` 反复文本编解码 | JSON 整数数组 | **`array('b')`（`1 byte/cell`）+ 进程内 `bytes` 零拷贝 + `/dev/shm` `SharedGridRing` 内存映射** | 载荷体积缩小 `> 65%`，编解码提速 `> 10x` |

---

## 2. 真实外场扫描模型（`11.29 GB` / `3.32 亿` 点 `.las`）导入与问题攻克记录

本次直接使用真实外场三维激光扫描数据集（4 幅 ASPRS LAS 1.2 文件 `0.las..3.las`，总计 **`11.29 GB` / `332,019,490` 个真彩点**，CGCS2000 / WGS84 横轴墨卡托 `120°E` 中央子午线投影，解算站心原点 `origin_lla = [29.9330272, 120.5680267, 15.985]`）构建高精瓦片地图与 2.5D 物理传感器仿真环境，在真实点云测试中发现并彻底解决了以下 **5 项实景工程问题**：

1. **海量八叉树分块 `.las` 文件的流式空间均匀采样（`perception/las_field_importer.py`）**：
   - *现象*：真实移动测绘导出的 `.las` 按空间八叉树桶存储（每桶 `4,096–16,384` 点）；若按大跨度块跳跃读取会漏掉整片街区，若全量载入 `3.32 亿` 点则会瞬间撑爆内存。
   - *解决*：采用 `≤ 16,384` 记录步长配合桶内步进的固定小缓冲单遍流式扫描，内存增量 **`< 8 MB`**，宿主机 **`1.33 s`**（受限 2 核容器内 **`6.60 s`**）即完成 `160m × 160m` 测区编译，提取 `71` 个拓扑路网节点与 `218` 条可通行边。
2. **地面高程起伏（DEM）与林荫大道悬挑树冠（`> 2.05 m`）假障碍滤除**：
   - *现象*：测区整体 `Z` 跨度达 `4.55–63.35 m`，主干道两侧行道树树冠在路面上方 `2.1–8.0 m` 处交汇；传统固定高度投影会将整条林荫主干道封死为不可通行墙体 `100`。
   - *解决*：先构建 `1.0 m` 形态学最小侵蚀地面数字高程模型（DEM）与局部坡度场，仅将相对局部地面 `dz ∈ [0.28 m, 1.85 m]` 的持续立面或坡度 `> 22°` 判为障碍，将 `dz ≥ 2.05 m` 的悬挑树冠透空放行（`hd_cells = 0`）并生成 `11,637` 个树荫 `RTK_FLOAT` 退化区栅格。
3. **连续多层建筑立面遮挡（`NO_FIX`）与路旁独立树干的几何区分**：
   - *现象*：初版将所有 `dz ≥ 1.15 m` 的障碍点均向外膨胀生成建筑 `NO_FIX` 阴影，导致路旁单棵行道树树干也产生 `5m × 5m` 的 `NO_FIX` 盲区，吞没了真实的林荫 `RTK_FLOAT` 路段；同时对称双墙窄巷易引发 `180°` 航向模糊。
   - *解决*：通过 `3×3` 邻域连续立面占据数与高空立面点（`dz ≥ 2.15 m`）联合判定真实连续建筑幕墙（`35,505` 栅格），并在提取建筑入口地标时引入**障碍方向偶极矩（Dipole Asymmetry）评分**，自动优选非对称 L 型建筑转角入口（实测零位移配准峰值比 `peak_ratio = 1.81`）。
4. **移动测绘车扫描阴影条带闭合与 33 米长距离 `NO_FIX` 走廊抗漂移拉回（`slam_gnss_bridge_core.hpp`）**：
   - *现象*：真实点云在宽阔平坦路面中央存在局部扫描盲区窄条（`-1`）；同时机器人在连续 33 米楼宇 `NO_FIX` 遮挡下叠加 `3.0%` 轮速尺度漂移后：若在单面直墙段盲目做扫描微调，会沿直墙无约束纵向滑移；若仅用固定 `0.45 m` 搜索半径，到达 L 型建筑转角时累积的 `~0.85 m` 里程计漂移已超出搜索窗，导致到点残差达 `1.00 m`。
   - *解决*：① 在平坦路面（坡度 `≤ 14°`）增加零障碍邻域保守盲区闭合；② 在 C++20 `SlamGnssBridgeCore` 中引入二维结构各向异性门控（`anisotropy >= 0.025` 且 `peak_ratio >= 1.25`）拒绝单面直墙纵向滑移，同时将局部扫描纠偏半径按 EKF 实时位置标准差动态缩放为 `clamp(2.5 * pos_std_m + 0.45, 0.55, 1.65)`，驶入建筑连廊 L 角点时在 `< 1 ms` 内将 33 米 `NO_FIX` 累积漂移精准拉回，使世界真值到点误差从 `1.0046 m` 骤降至 **`0.1038 m`**。
5. **单解释器控制面高频/低频话题单次回调竞态消除（`scripts/embedded_control_plane.py`）**：
   - *现象*：合并控制面后，单次 `spin_once` 每次仅消费 1 条回调，导致 `50 Hz` `/edge/perception/pose` 更新时间戳略早于同帧 `/edge/slam/base_pose` 时出现瞬时配准空窗并误取消在途航段。
   - *解决*：在每次 `survey.tick()` 前执行非阻塞就绪回调批量排空（最多 16 条，`timeout_sec=0.0`），并为 `agent.Robot` 隔离独立 `SingleThreadedExecutor`，彻底消除跨话题同帧时序竞态。

---

## 3. 全场景闭环验收结果汇总

测试脚本：[real_field_las_orin_nx_sim.py](../../tests/system/real_field_las_orin_nx_sim.py) · 原始收据：[summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json)

| 验收场景 | 输入指令 / 注入扰动 | 规划与执行链路（确定性优先 `SDD-074`） | 实测结果 |
|---|---|---|---|
| **阶段 0：真实外场 `.las` 流式建图入库** | 挂载外场 `0.las..3.las`（`332,019,490` 点）编译并发布至 `MapStore` | 0-LLM 确定性流式编译 + 二进制 `cells_bin` 进程内读取 | **通过**（`6.60 s` 完成编译，`71` 节点 / `218` 边，地图摘要 `3ea13b2c...`） |
| **场景 A：开阔广场冷启动 + 跨三态 GNSS 多站中文巡航** | 冷启动后下发 `「依次前往林荫主干道、建筑连廊入口」`；途中注入 `3.0%` 轮速漂移、`4.5 m` GPS 多径跳变与 `2.6 m` FAST-LIVO2 退化跳变 | `skill/semantic_navigation@1.1.0`（**0 次 LLM 调用**）+ C++20 `GNSS_SEEDED_LIVO_SCAN_LOCK`（`0.10 s` 锁定）+ EKF 多径剔除 + `EpochContinuousOdomFuser` 无缝桥接 | **`SUCCEEDED`**<br>• 遍历完整三态 GNSS `[0, 4, 5]`（`RTK_FIXED → RTK_FLOAT → NO_FIX`）<br>• 第 1 站（林荫主干道）世界误差：**`0.0556 m`**<br>• 第 2 站（建筑连廊入口，33m `NO_FIX` 后）世界误差：**`0.1038 m`**<br>• 多径异常剔除：`1` 次；LIVO 跳变桥接：`1` 次 |
| **场景 B：无 GPS 楼宇阴影冷启动零位移重定位 + 返程导航** | 强制 `NO_FIX` 冷启动于建筑连廊入口，依次下发 `「开机自动重定位」` 与 `「前往中心开阔广场」` | `skill/outdoor_relocalization@1.0.0` + C++20 `INDOOR_LIVO_MAP_LOCK` 相关性扫描配准 + `skill/semantic_navigation@1.1.0` | **全部 `SUCCEEDED`**<br>• 重定位底盘位移：**`0.0000 m`**（耗时 `1.07 s`）<br>• 重定位世界位姿误差：**`0.0600 m`**<br>• 返回中心开阔广场到点误差：**`0.0766 m`**（自动切回 `RTK_FIXED`） |
| **场景 C：C++20 网关内建底盘限幅与急停锁存** | 向 `/stop_cmd_vel` 注入非零急停触发帧并核验 `/cmd_vel` 输出 | `edge_gateway` 内置 C++20 `WheeledKinematicClamp`（`ZERO_TWIST_LATCH`） | **通过**（`/cmd_vel` 线速度瞬时锁存为 **`0.00000 m/s`**） |

---

## 4. 复现命令与回退入口

### 4.1 受限 Docker（模拟 Orin NX 资源上界）一键复现

```powershell
# 1. 运行宿主机“三刀”契约、二进制/共享内存栅格与 LAS 导入单测
& '.\scripts\project-python.ps1' -m unittest -v tests/test_orin_nx_consolidation_and_las_field.py

# 2. 在 2.0 核 CPU / 768 MB RAM / 0 Swap 受限容器中挂载真实外场 .las 模型执行全闭环验收
docker run --rm --cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256 `
  -e ROS_DOMAIN_ID=77 -e ROS_LOCALHOST_ONLY=1 -e RMW_IMPLEMENTATION=rmw_cyclonedds_cpp `
  -v "d:/project/外场模型:/field_las:ro" `
  -v "$PWD/artifacts/verification/sdd077-orin-nx-real-field-20261203:/artifacts_out" `
  --entrypoint /bin/bash edge-rover-local:sdd077-orin -c `
  "source /opt/ros/jazzy/setup.bash && source /opt/edge/install/setup.bash && python3 -B /opt/edge/tests/system/real_field_las_orin_nx_sim.py --las-dir /field_las --artifact-dir /artifacts_out"
```

### 4.2 板端双容器部署与回退开关

- **Orin NX 双容器极简部署**：使用 [orin-nx-embedded.yaml](../../compose/orin-nx-embedded.yaml)（`docker compose -f compose.hardware.yaml -f compose/orin-nx-embedded.yaml up -d`）。
- **无损回退开关**：
  1. 切回 [hardware-autonomy.yaml](../../compose/hardware-autonomy.yaml) 即可恢复原独立多容器拓扑（原 `edge_core_node`、`edge_gateway_node`、`edge_perception_node`、`slam_gnss_bridge.py`、`edge_adapter_wheeled` 全部保持 100% 兼容）；
  2. 在 `control-plane` 容器中设置 `EDGE_DISABLE_INPROCESS_PROVIDERS=1` 或 `EDGE_DISABLE_BINARY_GRID=1` 可即时回退至传统跨 HTTP JSON 栅格传输链路以便独立抓包排障。

## 5. 未验证项与边界说明

1. 本轮闭环在宿主机 Docker（`x86_64` Linux cgroup v2，`--cpus=2.0 --memory=768m --memory-swap=768m`，ROS 2 Jazzy）中基于真实采集的 `11.29 GB` 外场 `.las` 点云物理孪生完成端到端实测。
2. 尚未在物理 **Jetson Orin NX 16GB（`arm64` Ubuntu 22.04 + ROS 2 Humble 实车驱动）** 上与真实 Livox Mid-360 双雷达硬件、`FAST-LIVO2` 实机进程及 TensorRT/CUDA `llama-server`（Gemma4 / Qwen）同板并发长跑验收；上车时按 `EDGE_ROS_DISTRO=humble` 构建同一套双容器镜像即可直接联调。
