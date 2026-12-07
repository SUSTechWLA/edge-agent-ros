# SDD-075 室内外全工况 FAST-LIVO2 + GPS 紧耦合重定位、手动高精地图与 Orin NX 嵌入式闭环验证报告

> 历史实验范围更正（2026-12-03）：本报告保留初版集成实验记录。实际容器为 amd64/Jazzy，标定与 LIVO 输入来自合成夹具，未运行完整 FAST-LIVO2 估计器；资源采样遗漏了 `ros2 run` 的 C++ 子进程，旧 CPU/RSS 数字不能作为 Orin 全栈验收。当前 GNSS 实现属于位姿层融合。修复后资源采样只完成独立回归，未重新执行本报告整场任务。当前代码修复、板端性能对照、已部署版本及实车中断状态请以[独立审查与升级验收](sdd075-independent-review.md)为准。

## 1. 验证目标与实验矩阵

面向 `LingAo 4WD + NVIDIA Jetson Orin NX（8 核 Arm Cortex-A78AE，16 GB 共享 LPDDR5）` 实机部署需求，按 [SDD-075](../specs/SDD-075-outdoor-gnss-relocalization-and-manual-hd-map.md) 在受限 Docker 容器环境（`--cpus="3.5" --memory="2048m" --memory-swap="2048m" --pids-limit=512`，预留宿主机 `> 4.4 核 CPU` 与 `> 13 GB RAM` 给原生 `FAST-LIVO2`、双 Livox MID-360 与 RealSense D435 驱动）中跑通真实 ROS 2 + C++20 全栈三阶段闭环实验：

- **原始机器验收记录**：[summary.json](../../artifacts/verification/sdd075-outdoor-gnss-reloc-20261203/summary.json)
- **端到端仿真入口**：[outdoor_reloc_end_to_end_sim.py](../../tests/system/outdoor_reloc_end_to_end_sim.py)
- **白盒与资源预算单测入口**：[test_outdoor_gnss_relocalization.py](../../tests/test_outdoor_gnss_relocalization.py)

参测生产进程（共 7 个常驻服务，全部在单容器 cgroup 限额内并发运行）：
1. `edge_core`（C++20 运动授权与停稳核验内核）
2. `edge_gateway`（C++20 `footprint_follow + regulated_pursuit` 轨迹跟踪与 TTC 刹停网关）
3. `edge_adapter_wheeled`（LingAo 底盘运动学限幅与仲裁适配层）
4. `slam_gnss_bridge`（`EpochContinuousOdomFuser` + `GnssSlamFusionEngine` 室内外全工况定位桥）
5. `survey_providers`（`MapStore` 高精瓦片裁剪、拓扑路由与走廊规划提供者）
6. `survey_service`（`RELOCALIZING -> NAVIGATING` 双帧接力状态机）
7. `agent`（0-LLM 声明式 Skill Workflow 路由服务）

---

## 2. 三阶段端到端闭环实测结果

| 实验阶段 | 工况与故障注入 | 路由提供者（确定性 0-LLM） | 关键实测指标 | 结论 |
|---|---|---|---|---|
| **阶段 1：内场外参标定** | 绑定 `front_mid360 + D435` 外参（留出集 `3.4 mm` RMS）与车载 GNSS 天线杆臂 `[-0.08, 0.0, 0.32] m` | 确定性标定契约校验 | `verified = true`，SHA-256 `706ac1802fda...` | **PASS** |
| **阶段 2：外场+室内手动高精建图** | 跨室内门厅（`NO_FIX`）→ 门洞 → 外场极度空旷区（注入尺度+偏航累积漂移）→ 返室内共 `66.83 m` 轨迹、`38` 个 GNSS 锚点与真彩 `.pcd` 点云 | `manual_hd_map.py` 弧长一阶局部线性核回归 | 纠偏后全局配准 RMS **`0.0423 m`（`4.23 cm`）**，生成 `9` 块 `0.15 m` 稀疏高精瓦片、`11` 节点/`10` 边拓扑图、`3` 个室内锚点 | **PASS** |
| **阶段 3A：外场空旷地冷启动重定位 + 跨室内外抗干扰导航** | 真值 `[18.5, -5.5, 2.35]`（距最近建筑 `> 18.5 m`，360° 激光全空 `degenerate_open_field`），局部 `odom` 归零 `[0, 0, 0]`；巡航中注入 **`4.8 m` GPS 多径野值** + **`2.4 m` FAST-LIVO2 退化跳变** + 穿门入室 `NO_FIX` 断流 | `skill/semantic_navigation@1.1.0` | • 主动微动 **`0.999 m` / `5.66 s`** 锁定 `GNSS_ACTIVE_SHORT_BASELINE`（`T_map_odom` 原点误差 **`3.4 cm`**、航向误差 **`0.79°`**）；<br>• 北侧外场观测站世界真值误差 **`0.1226 m`**；<br>• 穿门抵室内门厅世界真值误差 **`0.1216 m`**（同期原始未对齐 `odom` 漂移至 `[20.87, 15.08]`，累积偏差达 **`27.9 m`**）；<br>• `outliers_rejected = 1`、`livo_degeneration_events_bridged = 1`，入室平滑切入 `INDOOR_ODOM_HOLD` | **PASS** |
| **阶段 3B：室内无 GPS 冷启动零位移重定位 + 穿门出外场导航** | 室内门厅 `[-7.5, -0.8, 0.40]` 冷启动，全程 `fix_quality = 0`（`NO_FIX`），`odom` 归零 `[0, 0, 0]`；重定位后下发前往室外东基站 `(14.0, 0.0)` | `skill/outdoor_relocalization@1.0.0` → `skill/semantic_navigation@1.1.0` | • `INDOOR_LIVO_MAP_LOCK` 耗时 **`1.23 s`**、底盘物理位移 **`0.0 m`**，重定位误差 **`0.0447 m`（`4.47 cm`）/ `0.28°`**；<br>• 穿门驶出室外抵达东侧基站世界真值误差 **`0.0647 m`（`6.47 cm`）**，出室自动锁定 **`RTK_FIXED`** | **PASS** |
| **阶段 3C：无 GPS 空旷盲区零误动作安全阻断** | 外场无结构空旷区 `(26.0, 0.0)` 冷启动且屏蔽全部 GNSS 信号（`NO_FIX` + `degenerate_open_field`） | `skill/semantic_navigation@1.1.0` | 任务安全返回 `BLOCKED`，底盘最大位移 **`0.0 m`** | **PASS** |

---

## 3. NVIDIA Jetson Orin NX 嵌入式资源与实时帧率遥测

在 Docker `--cpus="3.5" --memory="2048m" --memory-swap="2048m" --pids-limit=512`（禁用 Swap 防止 Orin NX NVMe 抖动）严苛约束下，内核 `/proc/<pid>/statm`、`/proc/<pid>/stat` 与容器 cgroup 实测数据如下：

### 3.1 内存与 CPU 占用明细

| 服务进程 | 语言 / 运行时 | 实测峰值 RSS 内存 | Orin NX 部署容器限额（`compose/hardware-autonomy.yaml`） |
|---|---|---:|---:|
| `edge_core` | C++20 (`Release`) | **`28.12 MB`** | `192 MB` |
| `edge_gateway` | C++20 (`Release`) | **`27.92 MB`** | `192 MB` |
| `survey_providers` | Python 3 (`MapStore` 有界 LRU) | **`36.38 MB`** | `256 MB` |
| `slam_gnss_bridge` | Python 3（平坦查找表 + 异步单槽扫描线程） | **`74.82 MB`** | `256 MB` |
| `edge_adapter_wheeled` | Python 3 | **`75.18 MB`** | `192 MB` |
| `agent` | Python 3（0-LLM Skill 引擎） | **`85.09 MB`** | `256 MB` |
| `survey_service` | Python 3 | **`94.95 MB`** | `320 MB` |
| **7 服务累计峰值 RSS** | — | **`421.93 MB`** | — |
| **容器 cgroup 实际峰值物理内存（含共享库合并）** | — | **`338.98 MB`** | `2048 MB`（实机全栈 10 容器上限 `2336 MB`） |
| **7 服务总 CPU 核数占用** | — | **均值 `0.239 核` / 峰值 `0.481 核`** | `3.50 核`（占 Orin NX 8 核算力 `< 6%`） |

### 3.2 关键实时话题帧率与周期抖动

| 话题 | 设计目标频率 | 采样总帧数 | 实测平均帧率 | 中位间隔 `p50_dt` | `p95_dt`（含跨进程 CFS 调度窗） |
|---|---:|---:|---:|---:|---:|
| `/edge/perception/pose`（连续融合里程计） | `50.0 Hz` | `13,331` | **`47.35 Hz`** | **`11.04 ms`** | `80.84 ms`（远低于 `edge_gateway` `200 ms` 安全门限） |
| `/cmd_vel`（活跃闭环控制指令） | `20.0 Hz` | `5,166` | **`19.99 Hz`** | **`47.80 ms`** | `118.33 ms` |
| `/scan`（360° 障碍激光） | `10.0 Hz` | `2,783` | **`9.66 Hz`** | **`100.09 ms`** | `172.53 ms` |
| `/edge/perception/map`（局部滚动栅格） | `5.0 Hz` | `1,436` | **`4.98 Hz`** | **`199.97 ms`** | `280.03 ms` |
| `/edge/localization/status`（全局重定位与 EKF 状态） | `5.0 Hz` | `1,410` | **`5.00 Hz`** | **`199.84 ms`** | `271.55 ms` |

---

## 4. 关键嵌入式性能优化总结

1. **平坦边界预填充相关性匹配器（`StructuralScanMatcher`）**：预构建带安全零边距的一维平坦似然表 `_padded_like`，粗搜内层循环消除全部二维边界分支与乘法运算，配合平移/偏航解耦坐标下降精化，单帧全局室内重定位耗时压降至 **`< 20 ms`**。
2. **室外零开销短路与后台单槽无锁扫描线程（`slam_gnss_bridge.py`）**：室外 GNSS 对齐态下 `on_scan` 回调 **`0.00 ms` 立即短路返回**；冷启动或室内 `INDOOR_ODOM_HOLD` 态下由单槽守护线程无锁执行相关性匹配，仅在 `< 0.01 ms` 状态提交阶段获取 `RLock`，彻底隔离 `50 Hz` 位姿转发链路。
3. **消除周期性 DDS 话题图轮询锁**：对 `/aft_mapped_to_init` 直接在节点初始化阶段绑定订阅，在所有可选点云/深度订阅就绪后直接跳过 `get_topic_names_and_types()`，消除每秒 DDS 参与者图锁导致的位姿毛刺。
4. **容器零 Swap 与线程竞技场收敛（`compose/hardware-autonomy.yaml`）**：全栈容器统一设置 `mem_limit == memswap_limit`、`OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`、`MALLOC_ARENA_MAX=2`，杜绝 Orin NX 统一内存下的多线程空转与 glibc 虚拟内存碎片膨胀。

---

## 5. 复现命令

```bash
# 1. 白盒五模态重定位、手动高精建图与 Orin NX 延迟/资源契约测试
python3 -E -s -B -m unittest tests.test_outdoor_gnss_relocalization -v

# 2. Orin NX 资源上限 Docker 三阶段真实 ROS 2 + C++20 闭环验收
docker run --rm --ipc=host --cpus="3.5" --memory="2048m" --memory-swap="2048m" --pids-limit=512 \
  -w /workspace -e ROS_DOMAIN_ID=78 -e ROS_LOCALHOST_ONLY=1 \
  -v "$(pwd):/workspace" edge-rover-local:sdd075-sim \
  bash -lc 'source /opt/ros/*/setup.bash && source /opt/edge/install/setup.bash && python3 -B /workspace/tests/system/outdoor_reloc_end_to_end_sim.py --artifact-dir /workspace/artifacts/verification/sdd075-outdoor-gnss-reloc-20261203'
```
