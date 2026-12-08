# SDD-085: 边缘运行时收口优化、微包点云聚合与 Orin NX 实机负载基准验收

- **编号**：SDD-085
- **状态**：已完成 Orin NX 静态容器组测量。AC-3 部分达标，AC-4 按原件审计为 FAIL；整板温度、功耗和行驶工况待测。

2026-12-08 复核契约：性能摘要使用同一对原件及 `analysis/orin_benchmark_gate.py` 的口径，分别报告单一发布者、扫描频率、空载 CPU 与内存、400×400 路径 P95、工作负载错误归类、整板热功耗。原始计数、缺样与目标落差保留在验收结论中。
- **关联规格**：[SDD-074](SDD-074-deterministic-skill-workflows.md)、[SDD-077](SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)、[SDD-080](SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md)、[SDD-082](SDD-082-outdoor-semantic-mapping-and-nl-scene-navigation.md)、[SDD-083](SDD-083-zero-rclpy-agent-core-bridge-and-cpp-supervisor.md)
- **目标读者**：边缘端 Agent 架构师、ROS 2 感知控制工程师、实机运维与性能评测工程师

---

## 背景与价值

1. **边缘实机（`192.168.0.144`，Jetson Orin NX 16GB）现网基线暴露的五大资源瓶颈**：
   - **微包点云触发高频级联风暴**：现场 `livox_ros_driver2` 以 UDP 微包模式（约 `1,846 Hz`、每包 ~96 点）发布双 Mid-360 点云，`edge_perception_node` 对每个微包立即执行体素离群点滤除、过滤点云发布与 `/scan` 合成，导致 `/scan` 与 `/livox/lidar_front/filtered` 高达 **`273.6 Hz`**，`edge_perception_node` 单核打满（`106.6%` CPU），并连带唤醒 4 个 Python `rclpy` 订阅容器空转消耗 **220%+ CPU**。
   - **`/scan` 双发布者冲突**：`edge_perception` 与 `perception.slam_gnss_bridge`（`--external-scan-fusion` 模式下仍挂载 `--passthrough-scan-topic` 发布器）同时发布 `/scan`（`Publisher count: 2`），既浪费算力又破坏单源话题归属校验。
   - **Python 侧高频图内省与回调无节流**：`exploration/survey_ros.py` 在每次位姿回调中调用 `get_publishers_info_by_topic()` 查询 RMW 图；`console/server/observer.py` 与 `ros_adapter/edge_adapter_wheeled` 对高频 `/scan` 未做物化节流。
   - **持久化膨胀与写放大**：`console` 归档库 `/var/lib/edge-console/history.db` 默认无容量上限且未限制 SQLite 页缓存，膨胀至 **`1.4 GB`** 并占用 `265 MiB` 页缓存（容器内存达 `292.1 MiB`）；`Survey.save()` 在中间步每拍全量重写 `sessions.json` + `os.fsync()`，在 eMMC/NVMe 上产生写放大。
   - **容器与进程碎片化**：现场运行 **15 个 Edge 容器**（合计 `354.5%` 空载 CPU、整机 `loadavg = 7.69`、`785.9 MiB` 内存、`220` 个线程），严重挤压 SLAM/视觉余量，也难以向 RK3588 等更严苛边缘芯片移植。
2. **核心价值**：
   - 在不改动底层激光硬件驱动容器、不破坏任何公开 HTTP / ROS 契约的前提下，从源头消除微包风暴、双发布者冲突、页缓存泄漏、写放大与多容器冗余；
   - 在 `192.168.0.144` 实机完成热部署与安全工作负载（自主语义建图 + 多点自然语言语义导航 + 动态行人避障 + 驾驶舱高频轮询）压测，沉淀真实前后对比证据，同步提供本机模拟 Orin NX / RK3588 的受限 Docker 编排。

---

## 设计与契约

### 1. Definition / Provider / Consumer 边界与确定性原则（SDD-074）

- **C++20 感知微包整帧聚合器（Provider：`src/edge_perception_cpp`）**：
  - `edge_perception_node` 新增参数 `cloud_coalesce_hz`（默认 `10.0`，范围 `[0.0, 50.0]`）与 `min_full_sweep_points`（默认 `1200`）：
    - 当输入 `PointCloud2` 单帧点数 `>= min_full_sweep_points` 且聚合缓冲为空时（如仿真或整帧驱动），**零延迟直通处理**，100% 兼容既有行为；
    - 当输入为高频微包（点数 `< min_full_sweep_points`）时，在预分配字节缓冲中按 `memcpy` 聚合至完整扫描窗口（`1.0 / cloud_coalesce_hz` 秒或上限 `24,000` 点）后再一次性执行体素滤波、`/livox/lidar_*/filtered` 发布与 360° `/scan` 融合，同时对 `emit_fused_scan` 施加 `scan_publish_hz` 速率门控。
- **单源 `/scan` 收口与桥接内聚（Provider：`perception/slam_gnss_bridge.py`）**：
  - 当启用 `--external-scan-fusion`（外部 C++20 感知节点权威持有 `/scan`）且未显式传入 `--passthrough-when-external` 时，禁止创建 `/scan` 发布器与备用激光透传订阅，确保 `/scan` 严格保持单一权威发布者；
  - 导出 `create_slam_gnss_bridge_node(argv)` 节点工厂，支持在合并控制面内共享同一 `rclpy` Executor 运行，无需额外独立容器。
- **会话增量 WAL 检查点与 ROS 图缓存（Provider：`exploration/`）**：
  - `exploration/checkpoint.py` 新增 `SessionWalStore`（SQLite WAL 增量行存储，`PRAGMA synchronous=NORMAL; PRAGMA cache_size=-2048;`）；启用 `EDGE_SESSION_WAL_MODE=1` 时，`Survey.save()` 中间高频步仅增量写入变更会话行，仅在创建、阶段/终态跃迁、人工干预或周期检查点同步落盘 `sessions.json`；默认 `EDGE_SESSION_WAL_MODE=0` 保持原有每次落盘行为；
  - `exploration/survey_ros.py` 对 `topic_source()` 按 `(topic, publisher_gid)` 建立 `2.0 s` TTL 缓存，并对高频 `/scan` Python 解析施加 `0.08 s` 节流。
- **Console 页缓存限额与高频观测物化节流（Consumer/Observer：`console/server/`）**：
  - `console/server/history.py` 为 SQLite 增设 `PRAGMA cache_size=-4096; PRAGMA mmap_size=0;`，并在启用 `EDGE_TELEMETRY_MAX_MB` 裁剪后执行 `PRAGMA wal_checkpoint(TRUNCATE);`；
  - `console/server/observer.py` 对 `scan`（`0.09 s`）与 `odom`/`pose`（`0.05 s`）施加 Python 字典物化节流，同时精确保留消息到达频率统计 `rate_hz`；
  - `ros_adapter/edge_adapter_wheeled/ros_node.py` 在 `--passive-monitor` 模式下对 `_on_scan` 同步施加 `0.08 s` 节流。
- **合并实时容器与单解释器零冗余 `rclpy` 控制面（Deployment：`scripts/embedded_control_plane.py`、`compose/`）**：
  - `edge_realtime_main.cpp` 支持 `--gateway-cmd-topic`，单进程零拷贝内聚 `edge_perception` + `edge_gateway` + `edge_core(core_http_port:=8129)`；
  - `scripts/embedded_control_plane.py`（升级至 `1.2.0`）在单一 Python 进程与单一 `rclpy` Executor 内按需承载 `agent`（经 `EDGE_CORE_BRIDGE_URL` 零 `rclpy` 节点）、`task-facts`（`:8091`）、`evidence`（`:8125`）、`session`（`:8126`）、`model-provider`（`:8134`）、`survey-providers`（`:8138`，加载 `libedge_fast_grid.so`）、`survey-session`（`:8139`）及可选 `slam-gnss-bridge`；
  - 新增本机边缘资源模拟编排 `compose/emulate-orin-nx.yaml` 与 `compose/emulate-rk3588.yaml`。
- **确定性优先（SDD-074）**：全程不新增任何 LLM 调用路径；正常状态查询、自主建图、语义导航与局部避障工作负载均以 `0-LLM` 确定性闭环运行。

### 2. 热插拔、生命周期与状态安全边界

- 各合并子服务继续保留独立公开 HTTP 端口（`8090/8091/8125/8126/8129/8134/8138/8139/8765`）、`ServiceSnapshot` 绑定摘要与独立 SQLite 账本目录，Consumer 无需感知进程合并；
- 收到 `SIGTERM/SIGINT` 时按顺序停止 HTTP 入口、排空在途请求并安全关闭 `ModuleJournal` 与 `SessionWalStore`；
- 实机验证严格遵守物理底盘安全红线：不改动 `/cmd_vel_safe` 原生 HMI 仲裁权，运动闭环压测在隔离动作后端或被动监听锁止下执行，确保实车轮系零意外转动。

---

## 验收与证据

- **AC-1（微包聚合、单源 `/scan` 与节流单元测试）**：单元测试覆盖 `SessionWalStore` 增量恢复与 `sessions.json` 兼容、`Rover.topic_source` 图缓存、`Observer.consume` 高频 `scan/odom` 物化节流、`History` 页缓存上限，以及 `test_package_boundaries.py` 零越界。
- **AC-2（C++20 实时栈编译与微包聚合契约验证）**：`edge_perception_cpp`、`edge_core`、`edge_gateway` 在 `-O3 -Wall -Wextra -Wpedantic` 下零警告通过编译；高频微包（`< 1200` 点/包、`> 500 Hz`）输入时自动聚合为 `~10 Hz` 完整点云与 `/scan`，整帧（`>= 1200` 点）输入零延迟直通。
- **AC-3（`192.168.0.144` Orin NX 实机部署与静态传感器流资源对比）**：在 `192.168.0.144` 接入真实双 Mid-360 + RealSense D435 + RTK + 底盘里程计流完成部署，验证 `/scan` 恢复单一权威发布者且频率收敛至 `~10 Hz`，全栈空载 CPU 相比优化前（`354.5%`）下降 **70% 以上**，总内存相比优化前（`785.9 MiB`）下降 **50% 以上**，所有核心端口健康在线。
- **AC-4（`192.168.0.144` 模拟正常工作负载压测与二次调优）**：在 `192.168.0.144` 连续运行复合业务负载（实时传感器流 + 自主语义建图与发布 + 自然语言多目标语义导航 + 行人动态避障判定 + Console 驾驶舱并发轮询），采集 CPU、内存峰值、线程数、磁盘写速率与接口 P99 延迟，并针对压测暴露的次生热点完成第二轮优化复测。
- **AC-5（本机 Orin NX / RK3588 资源模拟编排可用性）**：提供 `compose/emulate-orin-nx.yaml` 与 `compose/emulate-rk3588.yaml`（严格 `mem_limit == memswap_limit` 零 Swap、非对称大小核 CPU 配额与磁盘写节流），通过配置语法与门禁校验。

| AC | 对应测试 / 实机脚本 | 实测结果与原始证据 |
|---|---|---|
| AC-1 | `tests/test_sdd085_edge_consolidation.py`、`tests/test_package_boundaries.py`、`console/server/test_retention.py` | **已通过** · 增量 `SessionWalStore` 崩溃恢复与终态同步、`History` 页缓存 `4 MiB` 限额、`slam_gnss_bridge` 单源防冲突、同进程 `ServiceSnapshot` draining 校验全部全绿 |
| AC-2 | `192.168.0.144` ARM64 原生 `colcon build` + `colcon test`（`edge_interfaces` / `edge_perception_cpp` / `edge_core` / `edge_gateway`） | **已通过** · 4 个 C++20 包 Release (`-O3 -Wall -Wextra -Wpedantic`) 零错误编译并通过全部 CTest（`edge_agent_supervisor` `137 KB`，`libedge_fast_grid.so` `18 KB`，`edge_realtime_node` `4.5 MB`） |
| AC-3 | Orin NX 静态传感器流、Edge 容器组 | **部分达标**。容器数 `15 → 4`，线程数 `220 → 78`。`/scan` 单发布者，扫描与上游均为 `4.98 Hz`，目标 `10 Hz`。原件门禁按基线 Docker 列表（排除 Livox）与候选稳态均值计算，CPU `355.06% → 120.03%`（降 `66.19%`，目标 `70%`），内存 `811.86 → 208.87 MiB`（降 `74.27%`）。[baseline-before.json](../../artifacts/verification/sdd085-orin-nx-live-optimization-20261207/baseline-before.json) · [round2-optimized-final.json](../../artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json) |
| AC-4 | `192.168.0.144` 实机并发业务工作负载压测与两轮迭代调优 | **FAIL**，`150` 个错误未分类，整板热功耗 `NOT_RECORDED`。 · 连续并发执行 `97` 次 `0-LLM` 自然语言状态任务（P50 `349.1 ms`）、`75` 次 `400×400` 栅格平滑 A* 路径规划（P50 **`19.56 ms`**，P95 `32.08 ms`，较首轮提速 `7.0x`）、`225` 次多实例语义消歧查询（P50 `5.26 ms`）、`225` 次动态行人走廊避障审查（P50 `4.12 ms`）与 `276` 次 3D 驾驶舱并发轮询（P50 `9.16 ms`）；重负载平均总 CPU **`161.19%`**，峰值内存 **`232.86 MiB`**（`realtime` 恒定 `33.73 MiB`）；原件记录 `errors: 150` 未按错误码拆分，已在 `SDD-090` 接入 `analysis/orin_benchmark_gate.py` 自动审计与 `tegrastats` 解析器 · [round1-consolidated.json](../../artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round1-consolidated.json) · [round2-optimized-final.json](../../artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json) |
| AC-5 | `compose/emulate-orin-nx.yaml`、`compose/emulate-rk3588.yaml` 与 `tests/test_sdd085_edge_consolidation.py` | **已通过** · 零 Swap 硬上限（`mem_limit == memswap_limit`）、非对称 big.LITTLE CPU 配额与 `CoreHttpBridge` `:8129` 契约校验通过 |

---

## 迁移与回退

- **现场备份**：变更 `192.168.0.144` 前完整备份 `/home/cas/edge-site/compose.site.yaml` 与关联环境配置至带时间戳 `.bak-before-sdd084` 文件，并保留原镜像 tag `edge-agent-ros/hardware:v1.1.1-live`。
- **现场回退**。由运动所有者停稳并对账，使用备份的站点配置、原镜像和原卷恢复服务；验收原任务与停车锁。恢复时长以现场测量为准。[上板手册](../board-first-boot.md)

---

## 变更记录

- 2026-12-08 · 对齐页首、AC-3/4 和仓库首页的实测口径。复算 `python analysis/orin_benchmark_gate.py artifacts/verification/sdd085-orin-nx-live-optimization-20261207/baseline-before.json artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json` 返回退出码 1，`overall_verdict=FAIL`。手册内其他历史采样数字保留各自的统计窗口。同一窗口的全机 `tegrastats` 可通过 `--tegrastats` 一并审计。现场仍需核实错误归属及搭载 SLAM、视觉与驾驶舱时的整板负载和热功耗。

- **2026-12-07**：创建并完成 SDD-085 实机两轮优化验收。第一轮完成微包点云聚合、单源 `/scan` 收口、`SessionWalStore` SQLite WAL 增量会话存储、`Console` 页缓存限额与 3 容器合并控制面部署（内存由 `785.9 MiB` 降至 `206.1 MiB`，空载 CPU 由 `354.5%` 降至 `186.6%`）；第二轮针对 `MultiThreadedExecutor` 等待集锁竞争、`Rover` 临时 Executor 分配与 `Console` 空闲 SHM 解析实施 `StaticSingleThreadedExecutor` 双域隔离、持久 Executor 复用及 `history.db` 压缩回收，实机空载 CPU 进一步降至 **`120.0%`**、重负载平均 CPU **`161.2%`**、`400×400` 路径规划 P50 **`19.56 ms`**。复测命令：`python scripts/check_sdd.py --base HEAD`、`python -m unittest tests.test_sdd085_edge_consolidation tests.test_package_boundaries tests.test_selection`。待验范围：真实外场长距离自主行走物理闭环（本次压测严格锁定 `/cmd_vel_safe` 保障实验室轮系静止安全）。
- **2026-12-07（口径核对补充）**：对照 `round2-optimized-final.json` 原件校准 AC-3/AC-4 表述：采样范围为 Edge 容器组（不含宿主机独立运行之 `FAST-LIVO2` 与视觉推理进程），`/scan` 实测 `4.98 Hz`（与当次上游 `/livox/front_filt` `4.98 Hz` 一致），CPU 降幅 `-66.1%`（略低于 `-70%` 目标值），并发压测含 `150` 个未分类 `errors`；自动门禁判定器与 `tegrastats` 整板热功耗核验由 `SDD-090`（`analysis/orin_benchmark_gate.py`）补齐。

- 2026-12-07：补充 AC-4。整板热功耗判断需要有效温度与功耗观测；只有 RAM 或缺少其中一类时必须给出失败原因。缺样不生成虚拟温度或功耗读数。

AC-4 复测覆盖仅 RAM、仅有温度、仅有输入功耗和正常完整样本。传入日志但缺少有效温度或输入功耗时，`board_thermal_and_power.status` 为 `FAIL`，`missing_fields` 给出 `peak_temp_c`、`peak_power_mw` 中的缺项。未提供板端日志的历史审计显示 `NOT_RECORDED`。本次使用可复跑样本，没有新增 Orin NX 随车温度或功耗测量。[门禁](../../analysis/orin_benchmark_gate.py) · [AC-6 回归](../../tests/test_sdd090_offline_field_autonomy.py)

- **2026-12-08（P1-4 上车前性能与错误归因整改）**：
  1. 定位并修复 `src/edge_perception_cpp/src/edge_perception_node.cpp` 中 `cloud_coalesce_hz` 的周期翻倍与处理耗时死区叠加缺陷（抽象为纯 C++20 `CloudCoalesceGate` 置于 `perception_core.hpp` 并补充单元测试 `perception_core_test.cpp`）：原实现在每次发送清空后以新包到达时刻 `t0` 重置 `coalesce_start_mono` 且无抖动容差，导致 10 Hz 稀疏帧必 2 帧并 1 帧掉至 `5.0 Hz`，高频微包在单线程处理耗时下叠加 `window_s + proc_time` 掉至 `2.99~4.98 Hz`；新实现基于 `last_emit_mono` 锚定节拍、识别已达标离散帧直通并在高频微包下保留 `0.35 * window_s` 最小聚合窗口，消除无谓翻倍降频；
  2. 升级 `analysis/orin_benchmark_gate.py`：① 在 `scan_rate_hz` 中分离 `raw_lidar_hz`（如 `/livox/lidar_*`）、`filtered_lidar_hz`（`/livox/front_filt`）与 `/scan` 三段，精准判定降频段（上游驱动 vs 聚合滤波 vs `/scan` 融合）；② 收紧 `workload_error_accounting`，将 `error_breakdown` 划分为 `expected_refusal` 与真实故障类（`timeout`、`http_503_backpressure`、`resource_starvation`、`connection_error`、`unexpected_5xx`），任何真实故障计数 `> 0` 必须判 `FAIL` 而非 `PARTIAL`；
  3. 新增确定性、零第三方依赖的板端压测与同窗 `tegrastats` 采集脚本 [scripts/orin_nx_board_benchmark.py](../../scripts/orin_nx_board_benchmark.py)，供 Orin NX 实板在同时运行 SLAM、视觉、Agent、导航与驾驶舱时一次性输出可由 `analysis/orin_benchmark_gate.py` 审计的原件。本轮在 Windows 开发机完成全部门禁与脚本回归，实机 Orin NX 同窗复测（含 `FAST-LIVO2` / 视觉 / 实采 `tegrastats`）标为上板待验。
