# SDD-077 面向 Jetson Orin NX 极致嵌入式收敛的双容器零拷贝架构、二进制栅格传输与真实外场 LAS 点云闭环验证

## 背景与价值

> 2026-12-04 独立复审：本规格原 PASS 记录属于所列仿真输入，尚不构成当前双容器版本的实车放行。独立反例发现 C++ 定位来源/安装变换回归、Body Runtime 急停崩溃、部署合并重复服务，以及进程内换版身份和超时缺口。暂不启动该版本的实车自主探索；详见[独立复审与上车判断](../testing/sdd077-independent-review.md)。历史原件保留，不改写为修复后结果。

在 `SDD-075` 跑通三阶段重定位与导航闭环后，对照 **NVIDIA Jetson Orin NX（8 核 Arm Cortex-A78AE，16 GB 共享 LPDDR5）** 的严苛实车嵌入式预算与真实外场扫描数据（`D:\project\外场模型\0.las..3.las`，4 幅共 **`11.29 GB` / `332,019,490` 点** WGS84 横轴墨卡托真彩三维激光点云），当前 `v1.1.0` 部署实现仍存在 **4 项实质工程瓶颈**：

1. **微服务容器拆分过碎（“进程与 DDS 底噪税”）**：`compose/hardware-autonomy.yaml` 启动 9～10 个独立容器，其中 6～7 个独立 `python3 + rclpy` 进程各自加载解释器与 CycloneDDS Participant，仅进程空壳底噪即消耗 `350–450 MB` 物理内存与数十个发现线程。
2. **实时数据链路（`20–50 Hz`）仍夹杂 Python 解释器锁（GIL）与多余跨进程跳数**：`perception/slam_gnss_bridge.py` 用 Python 转发 `50 Hz` `/edge/perception/pose` 并执行扫描配准（导致 `p95` 间隔波动达 `~80 ms`）；C++ `edge_gateway` 算完 `20 Hz` 速度后还需跨进程发往 Python `edge_adapter_wheeled` 限幅再转 `/cmd_vel`，多耗 `75 MB` 内存与一跳 DDS 序列化。
3. **本机内部以纯文本 JSON 编解码数万栅格整数数组**：`survey_session` ↔ `survey_providers` 在 `/route`、`/frontier`、`/semantic`、`/publish`、`/load` 间把 `int8` 占据栅格序列化为几十万字节的 `"cells": [0, 0, 100, ...]` JSON 文本并创建数万个装箱 `PyLongObject`，白耗 Orin NX 单核 CPU 与堆内存。
4. **缺少面向百米级真实外场扫描 `.las` 海量点云的流式高精地图与物理孪生导入管线**：真实外场扫描包含 **`3.32 亿` 点**、地面高程起伏（`Z` 跨度 `4.55–63.35 m`，道路基准约 `15.8 m`）、林荫道高处树冠悬挑（`> 2.2 m`）及开阔草坪弱特征区。若一次性读入内存会瞬间触发 OOM，若简单按固定高度阈值投影会将林荫道树冠和缓坡全部误判为死墙。

**本次解决**：
1. **第一刀（C++20 实时数据面四合一 + 进程内零拷贝）**：
   - 将 `edge_adapter_wheeled` 差速运动学限幅、加速度斜率限制、前向净空急停（`emergency_stop_distance_m`）与 `/stop_cmd_vel` `ZERO_TWIST_LATCH` 仲裁直接内建入 C++20 `edge_gateway`（`enable_wheeled_adapter:=true`）；
   - 在 `src/edge_perception_cpp` 原生实现 C++20 `-O3` 版 **`SlamGnssBridgeNode`**（含 `EpochContinuousOdomFuser` 零阶跃防退化里程计融合、五模态 `GnssSlamFusionEngine`、`SE(2)` EKF 马氏门控及 `< 1 ms` 平坦表相关性扫描配准器）；
   - 新增单进程复合实时执行器 **`edge_realtime_node`**（基于 `rclcpp::NodeOptions().use_intra_process_comms(true)` 与多线程执行器），将 **`edge_core` + `edge_gateway`（含底盘限幅）+ `edge_perception` + `slam_gnss_bridge`** 合成为 **1 个 C++20 实时容器（目标总 RSS `≤ 70 MB`）**，保留各独立节点二进制 100% 兼容。
2. **第二刀（Python 低频控制面单解释器合一）**：
   - 保持各插件公开契约与端口（`8090 / 8134 / 8138 / 8139`）不变，新增部署层单进程宿主 **`scripts/embedded_control_plane.py`** 与 **`compose/orin-nx-embedded.yaml`**，将低频编排层的 **`agent` + `model_provider` + `survey_session` + `survey_providers`** 合并进 **1 个共享解释器与单 `rclpy` 上下文的 Python 控制面容器（目标总 RSS `≤ 120 MB`）**。
3. **第三刀（栅格全链路二进制 `bytes` / 共享内存零拷贝传输）**：
   - 升级 `edge_contracts/occupancy.py`（`Grid` 底层改为 `1 byte/cell` 的 `array('b')`，原生支持 `cells_bin`、`shm_grid` POSIX `/dev/shm` 共享内存段与 `cells_b64` 紧凑帧），升级 `survey_ros.py`、`survey_session.py` 与 `survey_providers.py`：同进程控制面直接传递内存 `bytes/memoryview` 零拷贝引用，跨进程优先走 `/dev/shm` 共享内存或二进制帧，彻底消灭内部大数组 JSON 编解码，同时向后兼容旧测试 `cells: list[int]`。
4. **真实外场 `.las` 流式导入与双容器闭环仿真验证**：
   - 新增 `perception/las_field_importer.py`，以固定 `4 MB` 流式缓冲解析 ASPRS `.las` 1.2–1.4 与 GeoTIFF 横轴墨卡托参数（`120°E` 中央子午线 → WGS84 `origin_lla`），执行 **2.5D 局部地面布料高程估计 + 林荫树冠悬挑滤除（`dz > 2.05 m` 透空通行并标记树荫 `RTK_FLOAT` 区）+ 坡度/路缘 `steppable` 分级 + 连通道路拓扑骨架提取**，编译入库真实外场高精地图并导出紧凑 2.5D 物理仿真孪生体；
   - 在严格限制资源的 Orin NX 双容器环境（总预算 `≤ 2.0 核 CPU / 768 MB RAM` 零 Swap）中，基于真实外场扫描模型跑通开机重定位、自然语言多站导航、林荫树冠 GPS 降级与建筑遮挡穿行全链路闭环。

**本次不解决**：车载 `llama-server` 第三方 C++ 源码编译改造（由 `model_provider` 通过 HTTP 限流与上下文预算治理）、四足楼梯步态控制器底层关节力控。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用 `src/edge_core`、`src/edge_gateway`、`src/edge_perception_cpp` C++20 组件化构造接口（`NodeOptions`）、`edge_contracts/occupancy.py` 栅格协议、`exploration/survey_*` 提供者契约、`perception/las_field_importer.py` 地图导入工具及 `compose/orin-nx-embedded.yaml` 编排覆盖层 |
| Definition | 1) **`edge_realtime_node`（C++20 进程内零拷贝实时核）**：统一加载 `edge_core`、`edge_gateway`（`enable_wheeled_adapter=true`）、`edge_perception` 与 `slam_gnss_bridge_cpp`，内部话题（`/edge/perception/pose`、`/scan`、`/edge/perception/map`、`/edge/active_operation`）启用 `use_intra_process_comms(true)`；对外完全兼容原 Action/Service/Topic 契约。<br>2) **紧凑二进制/共享内存栅格协议（`Grid` v2 兼容扩展）**：`Grid` 字典除旧版 `cells: list[int]` 外，支持 `cells_bin: bytes | memoryview | array('b')`、`cells_b64: str`（原始 `int8` 字节流 Base64）及 `shm_grid: {name, path, offset, size, sha256}`（`/dev/shm` 只读内存映射）；内部存储统一采用 `array('b')`。<br>3) **真实外场 `.las` 流式编译契约（`las_field_importer.py`）**：流式读取单个或多个 `.las` 瓦片，解算地面数字高程 `z_ground(x, y)`，仅将 `[z_ground + 0.26 m, z_ground + 1.85 m]` 净空带内的持续立面点（`≥ 3` 点）或局部坡度 `> 22°` 判为障碍 `100`，高于 `2.05 m` 的树冠枝叶保留地面可通行性并记入 `canopy_mask` 供 GNSS 遮挡建模。 |
| Provider | `edge_realtime_node`（C++20 实时容器 `realtime`）、`scripts/embedded_control_plane.py`（Python 控制面容器 `control-plane`，内聚 `agent` + `model_provider` + `survey_session` + `survey_providers`）、`perception/las_field_importer.py`（真实 `.las` 外场高精地图与孪生编译器） |
| Consumer | 操作员与 Web 控制台、`Watchdog`、声明式 Skill 工作流、C++ 运动控制闭环与外场实机/仿真验证套件 |
| 状态所有者 | `edge_core` + `edge_gateway`（C++）独占物理底盘控制权、限幅锁存与停稳见证；`slam_gnss_bridge_cpp`（C++）持有 `T_map_odom` 与 `50 Hz` 融合位姿；`MapStore` 持有不可变高精瓦片地图；`agent` 持有语言任务终态；`scripts/embedded_control_plane.py` 仅作为进程宿主，不改变各子模块状态所有权 |
| 上下文与证据 | 保留完整 `task_id`、`operation_id`、`calibration_id`、`map_ref`（含真实 `.las` 源摘要与 WGS84 原点）、`relocalization_receipt` 及双容器独立进程级 RSS / CPU / 话题 `p50/p95` 帧率遥测 |
| 宿主变更 | `agent/` 与 `console/` 核心代码零侵入（严守 `test_package_boundaries.py` 单向导入红线）；多合一启动器置于部署层 `scripts/embedded_control_plane.py` |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 传统多容器独立部署模式（`compose.yaml` / 旧验收套件） | 原 `edge_core_node`、`edge_gateway_node`、`edge_perception_node`、`slam_gnss_bridge.py`、`edge_adapter_wheeled` 与 JSON `cells` 全部保留 100% 兼容 | 不受影响 | 既有单元与系统测试零改动通过 |
| Orin NX 双容器嵌入式模式（`compose/orin-nx-embedded.yaml`） | 仅启动 `realtime`（1 个 C++20 进程）+ `control-plane`（1 个 Python 进程），共享单解释器与进程内零拷贝栅格路由 | `draining` 某个 `runtime/*.json` 清单时，进程内路由器同样实时核验 `ServiceSnapshot` 版本绑定并拒绝已排空服务 | 进程总 RSS 压降至 `< 190 MB`（较 10 容器模式下降 `> 55%`） |
| `/stop_cmd_vel` 急停锁存与近距周界越界 | C++ `edge_gateway` 内置轮式限幅器毫秒级置位 `ZERO_TWIST_LATCH` 并强制输出 `0.0 m/s` | 正在执行的导航航段因超时/净空触发受控刹停并记录 `action.result` | `/edge/adapter/status` 与 `/edge/events` 同步可查 |
| 导入 `11.29 GB` 真实外场 `.las` 点云期间内存受限 | `las_field_importer` 以 `4 MB` 定长块流式扫描，峰值内存 `< 120 MB`，自动剔除高空噪点与树冠悬挑假障碍 | 离线/启动前生成不可变 `MapStore` 归档与紧凑孪生体 | 编译收据记录点数、CRS 原点、地面高程区间与连通道路面积 |

## 验收与证据

**2026-12-04 修订 · 公共探索及 LAS 输入**（R5、R6、R7）

* AC-R5：Survey 热发现的服务一律调用当前目录给出的有界 HTTP 端点；同地址完成交接后，新请求必须取得新实现的结果。派发前后核对绑定，draining 拒绝采信并保留原操作身份。慢服务须按原 HTTP 超时报错。宿主版本为 1.1.0，运行中的旧工位换宿主须停稳交接；现有任务账本与地图修订沿用原引用。
* AC-R6：室内公共区域任务须实际安装 3.1 公共区工具、扫描会话工具和相应工作流，解析规划、地图和公共区服务，核实本次任务和新鲜位姿来源所需的站点配置以及有来源的车辆标定。部署检查列出缺项。通用站点保持阻塞；检查不颁发运动许可、不写站点或任务、不改变扫描状态。
* AC-R7：LAS 导入 2.0.0 仅在细格有实测地面支持时记空闲；树冠、只有相邻格的观测、地标锚点和补洞算法都不提供本格地面证据。粗格优先保留障碍，含未知的混合格维持未知。按地形选择的位置仅是待复核候选，无真实视觉观测时禁止生成相机身份、置信度、时间、位姿和已确认入口。旧地图作为历史修订保留；修复版导入使用新的发布操作身份。本次探测不替代物理现场验收。

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | **第一刀验证**：C++20 `WheeledKinematicClamp`（速度/倒车/角速度/加速度限幅、前向周界急停、`/stop_cmd_vel` 锁存与复位）、C++20 `SlamGnssBridgeCore`（五模态 GPS/LIVO 重定位、`EpochContinuousOdomFuser` 抗跳变、`< 1 ms` 双线性平坦表相关性扫描配准、`SE(2)` EKF 马氏门控与 L 角点自适应搜索拉回）及 `edge_realtime_node` 四合一组件化构建 | C++ 原生单测与 ROS 2 进程内零拷贝运行通过：5 套 CTest 100% 通过（`filter_20k_pts = 0.27 ms`，`scan_fusion_plus_240x240_grid = 0.19 ms`），`edge_realtime_node` 单进程峰值 RSS **`30.52 MiB`**（远低于 `70 MB` 上限） | `src/edge_core`、`src/edge_gateway` & `src/edge_perception_cpp` CTest + `tests/test_orin_nx_consolidation_and_las_field.py` | **已通过** · [summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json) |
| AC-2 | **第二刀与第三刀验证**：`Grid` 二进制 `cells_bin` / `/dev/shm` `shm_grid` / `cells_b64` 零大数组 JSON 传输（兼容旧 `cells: list[int]`）+ 单解释器 `scripts/embedded_control_plane.py`（内聚 `agent + model_provider + survey_session + survey_providers`，遵守 `ServiceSnapshot` 绑定与 `draining` 契约）+ `compose/orin-nx-embedded.yaml` 双容器预算核验 | `pack_grid_wire` 序列化后的 JSON 载荷零整数列表且体积压缩 `> 65%`；`embedded_control_plane` 单进程同时服务 `8090/8134/8138/8139`，峰值 RSS **`91.79 MiB`**（低于 `120 MB` 上限） | `tests/test_orin_nx_consolidation_and_las_field.py` | **已通过** · [summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json) |
| AC-3 | **真实外场 `.las` 模型流式导入验证**：读取外场扫描 4 幅 `.las`（`332,019,490` 点 / `11.29 GB`，WGS84 横轴墨卡托 `120°E`），验证地面起伏分离、林荫树冠悬挑透空滤除、连续建筑立面与独立树干区分、道路扫描盲区闭合、连通拓扑路网（`71` 节点 / `218` 边）与稀疏 `hd_tiles` 生成 | 宿主机编译耗时 `1.33 s`（受限 2 核容器内 `6.60 s`），内存增量 `< 8 MB`；准确解算 `origin_lla = [29.9330272, 120.5680267, 15.985]`；准确分离 `11,637` 个林荫可通行栅格（`RTK_FLOAT`）与 `35,505` 个楼宇遮挡栅格（`NO_FIX`） | `tests/test_orin_nx_consolidation_and_las_field.py` & `perception/las_field_importer.py` | **已通过** · [测试报告](../testing/orin-nx-consolidation-and-real-las-field.md) |
| AC-4 | **真实外场扫描模型 + Orin NX 双容器严苛限额全链路 ROS 2 闭环仿真**（Docker `--cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256`，仅运行 **1 个 `edge_realtime_node` C++20 进程 + 1 个 `embedded_control_plane.py` Python 进程** + 真实外场 `.las` 2.5D 物理传感器孪生）：覆盖 ① 开阔广场冷启动 GPS+激光重定位；② 无 GPS 楼宇遮挡区 `0.00 m` 结构扫描重定位；③ 中文自然语言跨开阔广场（`RTK_FIXED`）、林荫主干道（`RTK_FLOAT`）与 33m 楼宇遮挡区（`NO_FIX`）多站自主巡航（注入 3% 轮速漂移、4.5m 多径尖峰与 2.6m LIVO 跳变）；④ `/stop_cmd_vel` 急停拦截 | 1) 全部任务 `100%` `SUCCEEDED`：林荫主干道误差 **`0.0556 m`**，建筑连廊入口（33m `NO_FIX` 后）误差 **`0.1038 m`**，零位移结构重定位误差 **`0.0600 m`**（位移 **`0.0 m`**），返回中心开阔广场误差 **`0.0766 m`**，`/stop_cmd_vel` 急停锁存 **`0.0 m/s`**；<br>2) **极致嵌入式资源与帧率**：`edge_realtime` 峰值 **`30.52 MiB`**，`embedded_control_plane` 峰值 **`91.79 MiB`**，**双进程全栈合计峰值 RSS 仅 `122.31 MiB`**（均值 CPU **`0.349` 核** / 峰值 **`0.469` 核**）；`/edge/perception/pose`（`32,863` 帧）均值 **`50.0 Hz`**、**`p95_dt = 22.90 ms`** | `tests/system/real_field_las_orin_nx_sim.py` | **已通过** · [summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json) |
| AC-5 | 包导入单向边界、C++ 包版本一致性、`deploy/robot` 投影清单、消费者选测矩阵、六层地图前端工作台与仓库文档契约全量回归 | `test_package_boundaries.py`、`test_selection.py`、`test_outdoor_gnss_relocalization.py`、`test_hardware_autonomy_readiness.py`、`test_survey_session.py`、`test_survey_providers.py`、`test_skill_workflows.py`、`map_semantic_workbench.test.mjs`、`check_sdd.py --base main` 与 `git diff --check` 零错误通过 | 全量本地契约与回归门禁 | **已通过** · [测试报告](../testing/orin-nx-consolidation-and-real-las-field.md) |

**Producer → Consumer → 测试阶段映射**：
- `edge_contracts/occupancy.py` → 全仓栅格消费者 → `STAGES`
- `src/edge_core/**`、`src/edge_gateway/**`、`src/edge_perception_cpp/**` → C++20 实时执行栈 → `core`、`motion-sensors`、`motion-world`、`campus-world`、`rover-commissioning`
- `perception/las_field_importer.py`、`exploration/survey_ros.py`、`exploration/survey_session.py`、`exploration/survey_providers.py`、`scripts/embedded_control_plane.py`、`compose/orin-nx-embedded.yaml` → `Agent` / `Survey` / `Board` → `planner`、`observations`、`board`、`ui`、`campus-world`、`rover-commissioning`

## 迁移与回退

**部署契约 AC-R4a（2026-12-08）**。经交接的站点独立渲染 `compose/orin-nx-embedded.yaml`，服务集合须严格为 `realtime`、`control-plane`。实际配置须保留原 Core、Agent、Survey、地图与模型账本的外部卷和站点标定，且每个端口与运动出口仅有一个所有者。默认未授予运动许可时使用既有只读观察配置。切换和回退均先验原操作的停稳与交接，再使用同一份站点环境与原卷。部署契约检查在开发机渲染，不连接设备。

隔离停车验收须在 Fast DDS 与 Cyclone DDS 均可产生错类型对照，然后用正确类型产生真实停车见证。夹具依次注册两个不同类型的发送端，避免同一 DDS Participant 同时注册同名异型话题；保持原生 Gateway 的停止订阅、底盘模式及运动前后判据。

**AC-R1/R4（2026-12-04，实车运动交接）**。实车 Gateway 只向 Body Runtime 提交带原 operation、boot、epoch 的命令，独立 guard、原厂 mux、HMI 和驱动继续拥有各自出口。停车必须使用原厂 `std_msgs/String stop`。隔离试验先见证真实 ROS 非零线速度及角速度，再验证停车、持续双轴零速、锁内拒新目标、原动作终止和四组件存活，复位不会复播旧动作。错误消息类型和空闲零速不足以通过。实车启动保留原任务、Core 与 Survey 账本卷，要求现场来源、标定和额定限速，使用唯一已交接的控制与定位发布者。缺少现场接线不能获得底盘租约。宿主合并与 GNSS/感知/控制权的接管分别验收，回退复用原账本与停车锁。

1. **Jetson Orin NX 双容器极简启动命令**：
   ```bash
   # 1. 将外场扫描 .las 点云编译为高精瓦片地图并注册入库（可在 PC 工作站或板端离线执行一次）
   python3 -B -m perception.las_field_importer compile \
     --las-dir /path/to/field_las \
     --output-dir /var/lib/edge-survey-maps/real-field-hd-map

   # 2. 使用本站已核验的镜像、标定及原卷，检查服务集合
   sh scripts/robot.sh orin config --services
   # 3. 完成外部驱动、观测、控制权与任务账本交接后，有人值守启动
   EDGE_ROS_DOMAIN_ID=61 EDGE_HARDWARE_AUTONOMY_ACK=1 sh scripts/robot.sh orin start
   ```
2. **回退入口**：
   - 原控制器停稳并核对原 operation 后，以同一环境运行 `sh scripts/robot.sh orin stop`。恢复原镜像、配置和外部卷，核对原任务、停车锁以及端口和控制权唯一归属。[部署与回退手册](../board-first-boot.md)
   - 原站点环境设置 `EDGE_DISABLE_INPROCESS_PROVIDERS=1` 或 `EDGE_DISABLE_BINARY_GRID=1` 后按交接流程重建控制面，分别切换回 HTTP 或 JSON 栅格传输。

## 变更记录

- 2026-12-08 · 修正双容器公开启动入口与回退说明，发布投影内的 `scripts/robot.sh orin` 直接使用独立 Compose。AC-R4a 用 `python tests/system/orin_deployment_contract.py -v` 渲染服务集、核对既有外部卷与开关并验证启动拒绝条件。板端物理停稳、设备交接及负载仍需在同版 ARM64 站点验收。

- **2026-12-04（独立复审及实车准入判据补充）**：
  - **原因**：用户要求在大更新后重新评价，再决定是否上电开展当前环境自主探索建图。
  - **范围**：只读核查当前源码、配置、原验收与隔离反例；本次不部署、不连接实车、不改业务实现。
  - **AC-1 补充**：移植后的 C++ 跟踪必须保留时间、输入来源、安装变换、代次与缺测拒绝契约；轮速不能冒充 LIO 或相机健康；正确类型急停在实际 Body Runtime 配置下不得崩溃，需从运动中验证锁存、取消与停稳。
  - **AC-2 补充**：按文档实际合并 Compose 后核验唯一所有者、端口、账本和旧卷交接；同 URL 提供者换版需拒绝旧进程内函数，不得将旧实现回执归到新版；进程内调用必须保持有界失败语义。
  - **AC-3 补充**：无回波区域、树冠或推断地面不能独立标作已观测自由空间；推断语义不得伪装为两次真实相机观测或已确认地标。
  - **AC-4 补充**：真实 LAS 输入的孪生仿真与物理传感器实验分开；预建地图导航不能替代空图起步、公共区域准入、回到起点和用户扫描会话的验收。
  - **结果与复跑**：原新增 5 项、SDD-075 10 项及包边界 2 项复跑通过，但独立隔离反例未满足上述条件。源码摘要、执行命令与原件在 `artifacts/verification/sdd077-independent-review-20261204/`，详见对应报告。待修复后按相同输入复验；保持旧现场版本及账本，不执行本规格原一键上车命令。

- **2026-12-03（SDD-077 立项）**：针对 Jetson Orin NX 嵌入式极致减负需求与真实外场 `.las` 点云（`11.29 GB`）实测需求，立项实施 C++20 四合一零拷贝实时容器、Python 单解释器控制面容器、二进制/共享内存栅格传输与真实外场 `.las` 闭环仿真验证。
- **2026-12-04（SDD-077 实现与受限 Docker 外场全闭环验收通过）**：
  - **原因与路径**：落地 `src/edge_core`、`src/edge_gateway`（含 `wheeled_clamp.hpp` 与 `edge_realtime_main.cpp`）、`src/edge_perception_cpp`（含 `slam_gnss_bridge_core.hpp` 与 `slam_gnss_bridge_node.cpp`）、`scripts/embedded_control_plane.py`、`compose/orin-nx-embedded.yaml`、`edge_contracts/occupancy.py`、`exploration/survey_*`、`perception/las_field_importer.py` 及 `tests/system/real_field_las_orin_nx_sim.py`；并修复真实外场 `.las` 测试中暴露的 5 项实景边界问题（空间八叉树块跳跃采样偏差、路旁独立树干误判楼宇遮挡阴影、平坦路面移动测绘扫描盲区 `-1` 窄条、单面直墙走廊一维扫描滑移退化与 33m `NO_FIX` 后 L 角点搜索半径自适应缩放、单线程回调排空竞态）。
  - **复测命令与结果**：运行 `tests/test_orin_nx_consolidation_and_las_field.py`、全套消费者单元回归与受限容器闭环 `docker run --cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256 ... real_field_las_orin_nx_sim.py`，退出码 `0`：全栈严格收敛为 **2 个进程**（`edge_realtime_node` 峰值 **`30.52 MiB`** + `embedded_control_plane` 峰值 **`91.79 MiB`** = 合计 **`122.31 MiB`**，均值 CPU **`0.349` 核**），`50 Hz` 位姿 `p95` 抖动降至 **`22.90 ms`**，三类 GNSS 工况（`RTK_FIXED / RTK_FLOAT / NO_FIX`）重定位与多站自然语言导航到点误差 **`0.056–0.104 m`**；原始证据归档于 [summary.json](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json)。
  - **待验范围**：当前闭环在 `x86_64` ROS 2 Jazzy 受限 cgroup v2 容器（挂载真实 `11.29 GB` 外场 `.las` 2.5D 物理传感器孪生）中完成；Orin NX `arm64`（Ubuntu 22.04 + ROS 2 Humble 实车驱动 + 物理 Livox Mid-360 / RTK 电台 / `llama-server` TensorRT 并发长跑）留待上车实测验收。
- **2026-12-04 补充全场景 7 项任务实验报告与完整实录视频**：
  - **原因**：扩展真实外场受限容器仿真覆盖全部 7 项工况（`T0` 11.29 GB LAS 流式编译、`T1` 室外三态 `RTK_FIXED→RTK_FLOAT→NO_FIX` + 4.5m 多径 + 2.6m LIVO 跳变、`T2` 室内强制 `NO_FIX` 零位移 `INDOOR_LIVO_MAP_LOCK`、`T3` 室内无 RTK→室外 `RTK_FIXED` 无缝返程、`T4` 无墙体开阔区单天线 RTK 短基线微动 `GNSS_ACTIVE_SHORT_BASELINE`、`T5` `NO_FIX` + 无特征双失效零位移 `BLOCKED` 安全拦截、`T6` C++20 `/stop_cmd_vel` 急停锁存），新增 `1 Hz` 分任务资源遥测与 `2 Hz` 场景录制渲染器。
  - **路径**：`tests/system/real_field_las_orin_nx_sim.py`、`tests/system/render_sdd077_experiment_video.py`、`tests/system/render_sdd077_3d_rgb_video.py`、`docs/testing/sdd077-real-field-comprehensive-experiment-report.md`、`artifacts/verification/sdd077-orin-nx-real-field-20261203/{summary.json,video-manifest.json,video-3d-rgb-manifest.json,sdd077-real-field-experiment.mp4,sdd077-real-field-3d-rgb-experiment.mp4,sdd077-video-cover.png,sdd077-field-map-overview.png,sdd077-orin-nx-resource-charts.png,sdd077-3d-rgb-aerial.png,sdd077-3d-rgb-cover.png,sdd077-3d-rgb-indoor.png}`。
  - **复测结果**：在 `--cpus="2.0" --memory="768m" --memory-swap="768m" --pids-limit=256` 受限容器下 7 项任务全通过（`exit 0`，总计 `699 s`、`0` 次 LLM 调用）；双核心峰值 RSS `141.21 MiB`（C++ `48.17 MiB` + Python `93.04 MiB`，稳态 `125.7–131.4 MiB`），cgroup 容器峰值 `172.62 MiB`，均值 CPU `0.340 核`（峰 `0.500 核`），`50.0 Hz` 位姿流 `p95 = 22.44 ms`（`34,381` 样本）；2D 双视口遥测视频（`50.0 s` / `8.59 MB`）与 3D 真彩 RGB 点云实景视频（`11,830,782` 点 / `49.5 s` / `35.59 MB`，含局部控制地图画中画）均经 `ffprobe` 与逐图视觉核验通过。
  - **待验范围**：同上，物理 Jetson Orin NX `arm64` 实车长跑留待上车验证。
- **2026-12-04 补充低摩擦丝滑路径与控车优化及实车（`192.168.0.144`）Unicore UM982 RTK 接入**：
  - **原因**：消除外场 A* 网格折线与高角速原地转向（`1.10 rad/s`）造成的物理摩擦误差，并在实车 Orin NX 上完成 Unicore UM982 RTK 串口识别与 `/rtk/gngga` + `/gps/fix` → `slam-gnss-bridge` 实机融合接入。
  - **路径**：`exploration/survey_route.py`（`_smooth_continuous_points`）、`src/edge_gateway/src/{local_planner.hpp,footprint_gap_follow.cpp,edge_gateway_node.cpp}`、`compose/orin-nx-embedded.yaml`、`tests/test_orin_nx_consolidation_and_las_field.py`、`docs/testing/sdd077-real-field-comprehensive-experiment-report.md`；板端 `/etc/udev/rules.d/99-rtk-um982.rules`、`/home/cas/vehicle1_rtk_bringup.sh`、`/etc/systemd/system/vehicle1-rtk.service`、`/home/cas/edge-site/compose.site.yaml`。
  - **复测结果**：C++ `ctest`（2/2）与 `tests/test_orin_nx_consolidation_and_las_field.py`（6/6）全过；7 任务受限仿真全过（`682.9 s`，高滑移急转帧 `54 → 0`，`max |ω| = 0.46 rad/s`，连廊到点误差 `0.1205 → 0.0358 m`，总峰值 RSS 降至 `130.22 MiB` / cgroup `162.87 MiB`）；3D 真彩与 2D 实录视频均已重渲染；实车 `192.168.0.144` 上 `vehicle1-rtk.service` 已自启运行并在 `edge-agent-hardware-slam-gnss-bridge-1` 内实测 5 s 稳定收到 `5/5` 条 `/rtk/gngga` 与 `/gps/fix`（`/edge/localization/status` 由 `WAITING` 切换为实时 `NO_FIX`）。
  - **待验范围**：实车当前处于室内无卫星锁定状态且原 NTRIP 账号 `cxuj8501` 返回 `ERROR - Account Expired`；更换有效 NTRIP 账号并推至室外空旷场验收实车 `RTK_FIXED` 对齐留待室外实测。
- **2026-12-04 消除中途接力节点原地大转角（整段走廊合并 + 跨节点宽弧 Bézier 平滑）**：
  - **原因**：上一轮仿真仍残余 3 次中途 `walk_graph` 接力节点（`las_wp_210` `-81.7°`、`las_wp_144` `-122.8°`、`las_wp_177` `-110.5°`）的强制刹停、横向“凑点”与原地重对准自转。
  - **路径**：`exploration/survey_session.py`（`_corridor_box_points`、`_merge_corridor_relay_legs`、`_activate_next_corridor_leg` 固定子图自动回退、`nav_step` 中继点 `relay_pass_through_m=2.2 m` 软通过切换）、`exploration/survey_route.py`（`_smooth_continuous_points` 两轮净距优先宽弧二次 Bézier 平滑：`trim_cap=4.5 m` 5 点主弧 + `1.4 m` 3 点轻抛光）、`tests/test_orin_nx_consolidation_and_las_field.py`（新增 `test_whole_corridor_relay_merging_eliminates_mid_route_pivots`）。
  - **复测结果**：10 项定向单元回归（`test_whole_corridor_relay_merging_eliminates_mid_route_pivots`、`test_continuous_path_smoothing_eliminates_sharp_grid_corners`、`tests/test_campus_long_horizon.py`、`tests/test_topological_patrol.py`）`0.70 s` 全通过；受限 Docker（`--network none --cpus=2.0 --memory=768m`）7 任务（T0–T6）全量跑通（`summary.json` 与 `timeline.jsonl` 已更新）：原地自转次数由 **8 次降至 3 次（`-62.5%`）**，B/C/E 三次中途原地大转角 **100% 消除**（Task 3 返程 `39.93 m` 全程零中途自转、广场到点误差 `0.0535 m`），总任务耗时由 **`682.9 s` 降至 `647.1 s`（`-35.8 s`）**，`max |ω| = 0.450 rad/s`（`0` 帧超过 `0.55 rad/s`）；2D 双视口视频（`44.1 s` / `6.84 MB`）与 3D 真彩点云视频（`43.6 s` / `31.17 MB`）已同步重渲染。
  - **注记与待验范围**：本次复跑采用既有预编译镜像 `edge-rover-local:sdd077-orin` 叠加两份改动 Python 文件（其内建旧脚本对 `edge_realtime` 设 60.0 MiB 阈值，实测为 `60.25 MiB`）；后续与 R1–R7 独立复审修复合并重编镜像后再做整仓准入复核。

### AC-1G · R2/R3 定位提供者和实车准入（2026-12-04）

实车的车体位姿由 SDD-069 FAST-LIVO2 vehicle pose 适配器发布，应用已核验的 IMU 安装外参、原始测量时戳、唯一来源、boot 与 epoch。GNSS 采用 SDD-065 的 Python tracking provider 1.0.1 和显式现场清单。实时进程不再嵌入旧的原始轮速/IMU/GNSS 状态机。独立的 C++ 程序保留为严格 provider 的启动入口 1.1.0；缺清单、旧定位参数和进程内 factory 均明确拒绝。消费方从原有 ROS 接口读取，替换或撤走 GNSS 只影响全局状态，局部定位继续由原 owner 维护。

- 隔离 DDS 注入零时戳、错 frame 轮速与原始 IMU 杆臂绕转时，该入口不发布车姿、LIO 健康或相机新鲜度；仅在车姿提供者交付自身新鲜车姿和状态时输出 tracking。缺测不能与新 GNSS 配对。无人提供已验证的地图注册时，地图引用为空，同名地图换 revision/原点也不能借用旧对齐。原生纯算法实例更换地理原点或地图 matcher 须废弃原注册上下文。
- NavSatFix 的未知精度不能提升为 RTK；单天线旧位置不能恢复航向，交替多径不能靠拒绝计数放行。数值回归覆盖不同频率定位与独立轮证的断流及重合区间，覆盖不足显式撤下连续位姿。
- 独立入口只向同进程 exec 交接只读 ROS Provider。生产装配不得同时启动两个定位状态写者。按原版本停止/恢复单个 Provider；保留相机雷达标定、扫描数据与位姿 owner。旧原生硬件模式没有回退准入。板端逐项验收另计。
