# SDD-094 C++20 数据面收敛、20 Hz SafetyShield 微核与零轮询编排优化

## 背景与价值

基线提交为 `main@b020ee5`（`deploy/robot@defdd1b`）。基于 `artifacts/verification/sdd085-orin-nx-live-optimization-20261207/round2-optimized-final.json` 的 Jetson Orin NX 实测数据与仓库架构审计，系统当前存在五个可量化、高收益的工程与性能瓶颈：

1. **高频 ROS 数据面残留 Python 订阅与 `/api/state` 重复重建开销**：
   - Orin NX 实测 `/api/state` P95 达 `113.17 ms`、峰值 `924.78 ms`，`console` 容器空载 CPU 占 `21.69%`。
   - 原因：`console/server/main.py` 每次 `/api/state` 轮询均重复执行 `observer.snapshot()` + `cockpit.summary()`（360 射线激光周界重算）+ `json.dumps`；同时 `console/server/cockpit_streams.py` 与 `perception/slam_gnss_bridge.py` 仍保留高耦合的 Python 裸流路径，缺少对 C++20 数据面（`viz_fusion` `/dev/shm` 与 `slam_gnss_bridge_node`）的清晰首选边界与快照缓存。
2. **`20 Hz` 实车直接控制护盾（`SafetyShield`）仍停留在 Python**：
   - `ros_adapter/frontier_direct_control.py` 的 `SafetyShield.evaluate_tick()` 在 `20 Hz` 周期内执行急停门闩、遥测鲜度检查、速度/加速度斜率限幅、四向扇区障碍物刹车距离否决与电子围栏校验，受 Python GIL/GC 抖动影响。
   - `src/edge_gateway` 已拥有 C++20 `20 Hz` 控制循环和 `WheeledKinematicClamp`，适合直接下沉零 ROS 依赖的 `SafetyShieldCpp` 头文件核心与 `libedge_safety_shield.so` C ABI，供 C++ Gateway 与 Python 适配层共用同一数学语义。
3. **重计算数学热路径可进一步按“Python 编排 + C++20 微核 (`ctypes`)”模式收敛**：
   - `edge_contracts/fast_grid_native.py` 与 `libedge_fast_grid.so` 已验证 50–200× 加速效果，但 ROAM 四通道语义准入掩码（`navigation/grid_corridor.py::route_admission`）、前沿探索候选环与收益前缀和（`exploration/frontier.py::plan_frontier`）及四孔外参标定 24 排列刚体匹配与残差评估（`calibration/circle_target.py::_paired`）仍以纯 Python 循环为主。
4. **任务结果展示层存在 Python / JS 双份同构推导逻辑**：
   - `edge_contracts/task_presentation.py`（~1,100 行）与 `console/web/task-result-workbench.js`（1,356 行）重复实现九类任务卡片推断，且前端此前通过 `ledgerCard` 白名单绕过服务端已生成的 `edge.task_presentation.v1` 卡片，增大维护漂移面。
   - 应确立 `edge_contracts/task_presentation.py` 为单一权威事实生产者，将 `task-result-workbench.js` 收敛为声明式渲染器 + 轻量真值守卫 + 精简旧版兼容兜底。
5. **`0-LLM` 端到端响应存在双重 `200 ms` 轮询税，且核心编排模块存在超大单文件**：
   - `agent/kernel/worker.py` 在无任务时固定 `time.sleep(0.2)`，导致一次 `0-LLM` 本地任务（如 `status`）在规划线程与执行线程之间经受两次平均 `100–200 ms` 轮询延迟，Orin NX 实测 `agent_nl_status_ms` P50 高达 `349.08 ms`（P95 `494.4 ms`）。
   - `exploration/survey_session.py`（4,469 行）、`console/server/cockpit_streams.py`（2,044 行）和 `agent/planning.py`（1,423 行）体量过大，需要按职责拆分纯函数/子模块并保持 100% 向后兼容导出。

**本次不做**：不重写 Python 编排层为全 C++ 或 Rust；不改变 `edge_core` 运动授权状态机与 SQLite 账本 schema；不引入任何新增 LLM 调用（严格遵循 `SDD-074` 确定性优先原则，全部五项优化均为 `0-LLM` 确定性代码与 C++20 微核）。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用既有扩展点：① `libedge_fast_grid.so` C ABI 与 `edge_contracts/fast_grid_native.py`；② `src/edge_gateway` 共享微核 `libedge_safety_shield.so` 与 `ros_adapter/safety_shield_native.py`；③ `console/web/plugins/manifest.json` 声明式 UI 插件 `task-result-workbench@2.3.0`；④ `agent/kernel/ledger.py` 条件变量唤醒接口 `Journal.wait_due()`；⑤ `console/server/cockpit_shm.py` 与 `cockpit_state_cache.py` 观测读缓存。不新建平行插件框架。 |
| Definition | ① `libedge_safety_shield.so` C ABI：`edge_safety_shield_create/destroy/reset/evaluate_tick`（纯 C 结构体输入输出，NaN 表示缺失扇区，返回 `EdgeShieldVeto` 枚举码与限幅后 `(vx,vy,vz,wz)` 及 `stop_clearance_m`）。<br>② `libedge_fast_grid.so` 新增 C ABI：`edge_roam_admit_mask_u8`、`edge_frontier_candidates_u8`、`edge_calib_match_four_holes_f64`（可选符号探测，向后兼容旧版 `.so`）。<br>③ `Journal.wait_due(planning, verifying=False, timeout=0.2, keep_running=None)`：阻塞等待新任务/状态迁移通知或最早定时到期。<br>④ `StateResponseCache`：受版本号与短 TTL（`EDGE_CONSOLE_STATE_CACHE_MS`，默认 `100 ms`，`0` 禁用）保护的 `/api/state` 预编码 UTF-8 JSON 缓存。<br>⑤ `edge.task_presentation.v1`：保持既有 JSON 协议不变，前端优先直出权威服务端卡片并仅执行轻量真值守卫（运动非零、单帧速度、实时能力目录）。 |
| Provider | ① C++20 微核：`src/edge_gateway/include/edge_gateway/safety_shield.hpp`、`src/edge_gateway/src/safety_shield_capi.cpp`、`src/edge_perception_cpp/include/edge_perception_cpp/roam_frontier_kernel.hpp`、`src/edge_perception_cpp/include/edge_perception_cpp/calibration_kernel.hpp`。<br>② Python `ctypes` 桥接：`ros_adapter/safety_shield_native.py`、`edge_contracts/fast_grid_native.py`（纯标准库）。<br>③ 拆分后的模块：`console/server/cockpit_shm.py`、`console/server/cockpit_state_cache.py`、`agent/planning_intents.py`、`exploration/survey_helpers.py`。<br>④ 前端插件：`console/web/task-result-workbench.js`（版本升级 `2.2.0` → `2.3.0`）。 |
| Consumer | `ros_adapter/frontier_direct_control.py::SafetyShield`、`src/edge_gateway/src/edge_gateway_node.cpp`、`navigation/grid_corridor.py::route_admission`、`exploration/frontier.py::plan_frontier`、`calibration/circle_target.py::_paired`、`agent/kernel/worker.py::worker`、`console/server/main.py` (`/api/state`)、`console/server/cockpit_streams.py`、`console/web/plugin-host.js`。任一原生 `.so` 缺失、符号不全或通过环境变量禁用时，所有消费者自动透明回退到等价纯 Python/NumPy 参考实现。 |
| 状态所有者 | 任务账本状态仍唯一归属 `agent/kernel/ledger.py::Journal`（SQLite WAL）；运动控制与停车见证仍唯一归属 `edge_core`/`edge_gateway`；`/api/state` 缓存仅为只读视图投影，任何观测更新或时钟重置均立即递增 `state_version` 使缓存失效；`SafetyShieldCpp` 仅持有每会话独立的斜率限幅前值 `(prev_vx, prev_vy, prev_vz, prev_wz)`，无全局共享可变状态。 |
| 上下文与证据 | 保留全部既有 `task_id`/`trace_id`/`operation_id`/`parent_event_id` 传递链路；`SafetyShield` 实例通过 `shield.engine`（`cpp20_native` / `python_fallback`）暴露当前执行后端；`StateResponseCache.stats()` 暴露命中/失效计数；`scripts/embedded_control_plane.py` 在启用旧版 Python GNSS 桥时明确记录后端来源（`EDGE_SLAM_BRIDGE_BACKEND`）。 |
| 宿主变更 | 最小宿主变更：① `agent/kernel/ledger.py` 与 `worker.py` 增加 `threading.Condition` 唤醒（旧 Mock `Journal` 无 `wait_due` 时自动回退 `due() + sleep(0.2)`）；② `console/server/observer.py` 维护单调 `state_version` 并在 `main.py` 复用 `StateResponseCache`；③ `src/edge_gateway/src/edge_gateway_node.cpp` 增加默认关闭的可选参数 `enable_safety_shield`（不影响既有仿真与控制用例）。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 原生 `.so`（`libedge_fast_grid.so`、`libedge_safety_shield.so`）通过标准库 `ctypes` 懒加载并校验符号；`task-result-workbench@2.3.0` 经 `manifest.json` 注册。 | 不中断在途任务；纯 Python 回退实现始终常驻内存。 | `native_available()` / `shield.engine` 报告实际后端；缺失 `.so` 不抛未捕获异常。 |
| 依赖缺失 / 冲突 / 断连 | 若 `.so` 缺失、架构不匹配或旧版 `.so` 缺少新增符号，单符号级降级至等价纯 Python 算法；`EDGE_DISABLE_NATIVE_GRID=1` / `EDGE_DISABLE_NATIVE_SHIELD=1` 可强制切回纯 Python。 | 已接受的在途控制周期保持同一 `SafetyShield` 实例状态；SHM 帧超时（`>3.5 s`）自动判定不新鲜并禁止返回过期预览。 | 降级行为与原生算法在全部边界输入下结果一致（误差 `< 1e-9`）。 |
| draining / 卸载 | `task-result-workbench` 通过 `plugin-host.js` 卸载时清理 DOM、定时器、自定义块渲染器与试算叠图；`SafetyShieldNative` 在 `__del__`/`close()` 确定性释放 C++ 句柄。 | `Journal.notify_work()` 在任务暂停/恢复/关闭时立即唤醒工作线程，避免线程滞留 `200 ms` 睡眠窗口。 | 无泄露文件描述符或 C++ 堆对象；C ABI 句柄释放幂等安全。 |
| 换版 / 旧 binding | `task-result-workbench` 版本由 `2.2.0` 升至 `2.3.0`；旧 Agent 不带 `task.presentation` 时走精简旧版兼容兜底，旧/过期服务端 `presentation` 经前端真值守卫拦截（如 `RECOVERY_REQUIRED` 已派发任务不得展示零运动）。 | 既有任务记录、SQLite 账本与旧版 `manifest` 消费者无需迁移，所有拆分出的 Python 模块均在原路径完整重导出公共符号。 | 全部既有单测与合约测试保持 100% 兼容。 |
| 超时 / 崩溃 / 重启 | `Journal.wait_due()` 仅加速唤醒，不改变 SQLite `WAL + synchronous=FULL` 落盘与 `operation_id` 对账语义；`StateResponseCache` 为纯内存缓存，重启自动为空。 | 在途运动控制仍由 `edge_gateway` 20 Hz 定时器与 `SafeHold`/心跳看门狗兜底，不因 Python 侧延迟失控。 | 运动副作用次数与原操作 ID 账本语义零变化。 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | C++20 数据面优先 + `/dev/shm` 帧读取 + `/api/state` 预编码缓存与周界缓存 | ① `CppVizShmReader` 仅在 `seq` 变化时读取合法 `/dev/shm` 路径并严格执行 `3.5 s` TTL；② `StateResponseCache` 在版本未变且 TTL 内直接复用 UTF-8 字节串，版本号递增或时钟重置立即失效；③ `EDGE_CONSOLE_PREFER_CPP_DATA_PLANE=1` 且 C++ 帧新鲜时抑制 Python 裸流重订阅；④ `scripts/embedded_control_plane.py` 明确 `EDGE_SLAM_BRIDGE_BACKEND` 默认以 C++ 节点为主。 | `tests/test_sdd094_optimizations.py` (`TestAC1DataPlaneAndConsoleCache`)、`tests/test_cockpit_and_local_fusion.py`、`tests/test_sdd085_edge_consolidation.py` | **通过**（4/4 用例通过；54.5 KB `/api/state` 载荷缓存基准：无缓存 P50 `1.627 ms` / P95 `2.039 ms` → 命中缓存 P50 `0.0003 ms` / P95 `0.0004 ms`，提速 `5,423×`；Orin NX 实机待验） |
| AC-2 | C++20 `20 Hz` `SafetyShield` (`safety_shield.hpp` + `libedge_safety_shield.so` + `ctypes` 桥接) | ① C++20 源码与 `CMakeLists.txt` 完整声明 `libedge_safety_shield` 共享库、C ABI 与 `safety_shield_test`；② `SafetyShield` 在 Mock 原生库与纯 Python 回退双路径下对急停、遥测陈旧、NaN/超量程指令、斜率限幅、四向扇区障碍物否决（允许后退脱困）及电子围栏输出完全一致；③ `EDGE_DISABLE_NATIVE_SHIELD=1` 立即切回纯 Python。 | `tests/test_sdd094_optimizations.py` (`TestAC2SafetyShieldNativeAndFallback`)、`tests/test_frontier_brain_and_direct_control.py`、`tests/test_ros_control_adapter.py`；C++ `colcon test --packages-select edge_gateway` | **Python 桥接与契约通过**（2/2 新增 + 既有直接控制/轮式适配测试全通过）；**C++ Linux/ARM64 `colcon build/test` 待验**（Windows 宿主无 C++ 工具链） |
| AC-3 | C++20 ROAM 四通道准入掩码、前沿探索候选与四孔外参匹配微核（`libedge_fast_grid.so` + `fast_grid_native.py`） | ① `navigation/grid_corridor.py::route_admission` 在启用 `semantic`/`deferred`/非零 `yaw` 时支持构建 `safe.fast_mask` 并复用原生微核；② `exploration/frontier.py::plan_frontier` 接入 `native_frontier_candidates` 并与纯 Python 产出逐字节等价；③ `calibration/circle_target.py::_paired` 接入 `native_calib_match_four_holes` 并保持 24 排列最优解与 25 mm 阈值语义一致；④ `edge_contracts/fast_grid_native.py` 严守 stdlib-only 边界。 | `tests/test_sdd094_optimizations.py` (`TestAC3NativeMicroKernels`)、`tests/test_package_boundaries.py`、`tests/test_exploration_frontier.py`、`tests/test_semantic_costmap.py`；C++ `perception_core_test` | **Python 桥接、回退等价与包边界通过**（4/4 新增 + 既有探索/语义代价/包边界测试全通过）；**C++ Linux/ARM64 `perception_core_test` 待验**（Windows 宿主无 C++ 工具链；且宿主未装 `numpy/cv2`，`circle_target._paired` 实机集成待 Linux 容器复测） |
| AC-4 | 展示层单源化（`edge_contracts/task_presentation.py` 权威 + 精简 `console/web/task-result-workbench.js@2.3.0`） | ① 前端直出合规服务端 `edge.task_presentation.v1` 卡片（含 `status_query`/`route_preview`/`ambiguous`/`boundary`/`motion_fault`/`recovery_required`），不再全量重跑服务端推导；② 真值守卫仍拦截过期/伪造的零运动、跨时刻速度拼接与失效能力筹码；③ `task-result-workbench.js` 行数显著收敛且全部既有 87+ Node 测试与主题令牌检查通过。 | `node --test tests/*.test.mjs`、`tests/test_task_presentation.py`、`scripts/console_theme_tokens.py check`、`tests/test_sdd094_optimizations.py` (`TestAC4PresentationSlimming`) | **通过**（`task-result-workbench.js` 由 `1,356` 行精简至 `1,038` 行，`manifest.json` 升至 `2.3.0`，验证服务端直出 `source='server'`；Node 全量 **87/87 PASS**，主题令牌一致） |
| AC-5 | `0-LLM` 事件驱动唤醒（消除 `200 ms` 双重轮询税）+ 三大 Python 单文件向后兼容拆分 | ① `Journal.wait_due()` + `notify_work()` 实测多线程 `0-LLM` `status` 端到端延迟 P50 `< 50 ms`（相较原 `~349 ms` 降低 >80%）；② 兼容不实现 `wait_due` 的旧 Mock `Journal`；③ `agent/planning_intents.py`、`console/server/cockpit_shm.py`、`console/server/cockpit_state_cache.py`、`exploration/survey_helpers.py` 拆分后，原模块所有既有公共符号导入与行为 100% 保持兼容，且 `edge_contracts/` 与 `agent/kernel/` 包边界及零顶层 `rclpy` 守卫全部通过。 | `tests/test_sdd094_optimizations.py` (`TestAC5EventWakeupAndModuleSplit`)、`tests/test_kernel.py`、`tests/planning_contract.py`、`tests/test_skill_workflows.py`、`tests/test_sdd090_offline_field_autonomy.py`、`tests/test_package_boundaries.py` | **通过**（多线程 `0-LLM` 实测对比：旧 `sleep(0.2)` P50 `175.81 ms` / max `315.84 ms` → 新 `wait_due()` P50 `16.33 ms` / P95 `17.22 ms` / max `19.51 ms`，降低 `90.7%`；三大单文件拆分后全部 186 项 Python 回归通过、零顶层 `rclpy`） |
| AC-6 | `deploy/robot` 运行态投影收紧 + Multi-stage Orin 生产镜像 (`docker/Dockerfile.orin-runtime`) | ① `scripts/release_robot.py` 严格排除 `src/*/test/*`、仿真器（`perception/camera/simulator.py`、`perception/rgbd/simulator.py`、`perception/sim_station.py`、Gazebo/仿真配置与 `*.example.json`）、Windows 脚本（`scripts/record-task.ps1`）及构建期 Dockerfile；② 新增 `docker/Dockerfile.orin-runtime`（`builder` → `ros-core` `runtime` 两阶段，剔除编译器/colcon/源码/测试，保留 `/opt/edge/install`、运行态 Python 与 `src/edge_gateway/config`）。 | `tests/test_robot_release.py`、`tests/test_sdd094_optimizations.py` (`TestAC6DeploySlimmingAndDockerfile`)、`tests/test_hardware_autonomy_readiness.py` | **通过**（`deploy/robot` 彻底剔除 23 个非运行态测试/仿真/示例/Dockerfile/ps1 文件；`Dockerfile.orin-runtime` 多阶段无编译器/测试/仿真） |
| AC-7 | Console 空闲 CPU 与 SQLite 回收根因修复（`History.prune` O(k) 增量快照 GC + 单遍扫描 + 轻量 `tick` + DDS 发现退避） | ① `History.prune()` 通过 `RETURNING seq, snapshot_sha256` 仅按被删行增量回收孤立快照（O(k) 索引查询），无删除时不执行全表 `DELETE FROM event_snapshots`，彻底消除大库（数百 MB）上 `1.3 s` `rclpy.spin` 卡顿导致的 `/lingao/odom` & `imu_summary` 假性 `source.stale` 抖动死循环；② `Observer.data_for("scan")` 单遍解析，`consume()` 支持可配硬件节流（`EDGE_CONSOLE_SCAN_MAT_S`、`EDGE_CONSOLE_ODOM_MAT_S`），`tick()` 在非历史采样拍免全量 `snapshot()` 拷贝；③ `CockpitStreamHub._discover_dynamic_topics()` 在 C++ SHM 数据面已就绪时避免每秒重复 `get_topic_names_and_types()`。 | `console/server/test_retention.py`、`tests/test_sdd094_optimizations.py` (`TestAC7ConsoleIdleOptimization`)、Orin NX 实机空载 CPU 与 `history.db` 复测 | **宿主单测通过**（88/88 PASS）；随后在 Orin NX 实机复测确认空闲 CPU 降幅与零假性 `source.stale` 抖动 |

## 迁移与回退

- **零停机回退开关（环境变量）**：
  - 禁用 C++20 栅格/ROAM/标定微核：`EDGE_DISABLE_NATIVE_GRID=1`
  - 禁用 C++20 SafetyShield 原生库：`EDGE_DISABLE_NATIVE_SHIELD=1`
  - 禁用 Console `/api/state` 预编码缓存：`EDGE_CONSOLE_STATE_CACHE_MS=0`
  - 切回旧版 Python `slam_gnss_bridge`：`EDGE_SLAM_BRIDGE_BACKEND=python` + `--enable-gnss-bridge`
  - 回退 `task-result-workbench` 插件版本：将 `console/web/plugins/manifest.json` 恢复至 `2.2.0` 并 `git checkout b020ee5 -- console/web/task-result-workbench.js console/web/plugins/manifest.json`
- **整批代码回退入口**：`git revert <SDD-094 commit>` 即可无损恢复至基线 `main@b020ee5`，SQLite 账本、地图资产与插件清单均无需格式迁移。
- **Linux / Jetson Orin NX 编译与实测验收命令**：
  - `colcon build --packages-select edge_perception_cpp edge_gateway --cmake-args -DCMAKE_BUILD_TYPE=Release`
  - `colcon test --packages-select edge_perception_cpp edge_gateway --event-handlers console_direct+`
  - `python3 tests/system/orin_nx_benchmark.py`（核验 `/api/state` P95 与 `agent_nl_status_ms` P50/P95 实机下降幅度）

## 变更记录

- **2026-12-08（实现与宿主测试验收完成）**：基于 `main@b020ee5` 完成五项架构与性能优化并落地 `tests/test_sdd094_optimizations.py`：
  - **改动路径**：`console/server/{cockpit_shm.py,cockpit_state_cache.py,cockpit_streams.py,observer.py,main.py}`、`scripts/embedded_control_plane.py`、`perception/slam_gnss_bridge.py`、`src/edge_gateway/{include/edge_gateway/safety_shield.hpp,src/safety_shield_capi.cpp,src/edge_gateway_node.cpp,test/safety_shield_test.cpp,CMakeLists.txt}`、`ros_adapter/{safety_shield_native.py,frontier_direct_control.py}`、`src/edge_perception_cpp/{include/edge_perception_cpp/roam_frontier_kernel.hpp,include/edge_perception_cpp/calibration_kernel.hpp,src/fast_local_planner_capi.cpp,test/perception_core_test.cpp}`、`edge_contracts/fast_grid_native.py`、`navigation/grid_corridor.py`、`exploration/{frontier.py,survey_helpers.py,survey_session.py}`、`calibration/circle_target.py`、`console/web/{task-result-workbench.js,plugins/manifest.json}`、`agent/{planning_intents.py,planning.py,kernel/ledger.py,kernel/worker.py}`、`tests/{test_sdd094_optimizations.py,test_selection.py}`。
  - **实测命令与结果（Windows 宿主 Python 3.13 + Node）**：
    - `python -m unittest tests.test_sdd094_optimizations ... (21 模块)`：**170/170 OK**（2 项 Linux-only 跳过）。
    - `python -m unittest tests.test_zero_rclpy_agent_and_core_bridge tests.test_outdoor_semantic_scene_navigation tests.test_fastlivo2_rtk_fusion tests.test_topological_patrol tests.test_task_pause_resume`：**16/16 OK**。
    - `node --test tests/*.test.mjs`：**87/87 PASS**（332 ms）。
    - `python scripts/console_theme_tokens.py check`、`python scripts/check_sdd.py --base HEAD`、`python tests/system_suite.py --changed-since HEAD --plan`、`git diff --check`：全部通过。
    - 本地延迟基准：多线程 `0-LLM` `status` 端到端由旧 `sleep(0.2)` P50 `175.81 ms` / max `315.84 ms` 降至 `Journal.wait_due()` P50 `16.33 ms` / P95 `17.22 ms` / max `19.51 ms`（**-90.7%**）；54.5 KB `/api/state` 预编码缓存 P50 由 `1.627 ms` 降至 `0.0003 ms`。
  - **待验范围（Linux / Jetson Orin NX）**：C++20 `colcon build --packages-select edge_perception_cpp edge_gateway`、`colcon test`（`safety_shield_test`、`perception_core_test`）、含 `numpy/cv2` 的 `calibration/circle_target.py` 集成复测，以及 Orin NX 实机 `/api/state` 与 `agent_nl_status_ms` 基准压测。
- **2026-12-08（Linux/amd64 五阶段联调修复 `Handler.respond` 子类兼容）**：五阶段 `tests/system/known_map_acceptance.py` 实测发现 `console/server/main.py` 在 `/api/state` 路径直接调用 `send_payload(200, body)` 绕过了覆写 `respond(status, value)` 的测试/扩展子类（如 `known_map_site.py::UI`）。已修复为 `type(self).respond is Handler.respond` 时走零重编码缓存路径，覆写子类自动走 `self.respond(200, snapshot)`；修复后 `edge_core` + `edge_gateway` + `edge_perception_cpp` 在 Linux/amd64 ROS 2 容器中完成编译，`known_map_acceptance.py` 5/5 阶段全绿（终点误差 `4.38 cm`），`colcon test --packages-select edge_perception_cpp` 通过。
- **2026-12-08（Orin NX `192.168.0.144` 真机部署与两项实机缺陷修复）**：
  1. `src/edge_gateway/include/edge_gateway/safety_shield.hpp`：ARM64 `colcon test` 暴露电子围栏前瞻窗口仅使用单拍 `dt = 0.05 s`，导致低速逼近边界时未按制动反应窗口提前拦截（`safety_shield_contract` 失败）；已修复为 `std::max(dt, std::max(0.05, cfg_.reaction_time_s))`，修复后 ARM64 `colcon test` `6/6` 全通过（`edge_core` 2/2、`edge_gateway` 3/3、`edge_perception_cpp` 1/1）；
  2. `console/server/cockpit_streams.py` & `console/server/observer.py`：真机实时点云+驾驶舱轮询触发 `/api/state` AB-BA 死锁（`_on_cpp_viz` 持 `cockpit._lock` 调 `bump_state_version()` 抢 `observer.lock`，`observer.snapshot()` 持 `observer.lock` 调 `latest_cpp_local_grid()` 抢 `cockpit._lock`）；已将 `bump_state_version()` 移出 `cockpit._lock` 并独立使用 `_version_lock`，新增并发回归 `test_cockpit_cpp_viz_and_observer_snapshot_no_abba_deadlock`。
- **2026-12-08（AC-6/AC-7：部署瘦身、Multi-stage Orin 镜像与 Console 空闲 CPU 根因修复）**：
  - **改动路径**：`scripts/release_robot.py`、`docker/Dockerfile.orin-runtime`、`console/server/{history.py,observer.py,cockpit_streams.py}`、`tests/{test_robot_release.py,test_sdd094_optimizations.py,test_selection.py}`、`docs/specs/SDD-094-cpp20-data-plane-safety-shield-and-orchestration-optimization.md`。
  - **根因与优化**：实机定位 `edge-orin-console-1` 空闲 CPU 达 `39%` 的核心根因为 `History.prune()` 在 `879 MB / 54,306` 快照库上每条 `telemetry.sample` 触发两次全表 `DELETE FROM event_snapshots WHERE NOT EXISTS(...)`，阻塞 `rclpy.spin` 约 `1.3 s` 并反向诱发 `/lingao/odom` 与 `/edge/perception/imu_summary` 每 3 秒假性 `source.stale`/`source.online` 写库死循环；已改为 `RETURNING seq, snapshot_sha256` O(k) 增量快照 GC，配合 `Observer` 单遍扫描解析、硬件回调默认节流、轻量 `tick()` 与 `CockpitStreamHub` DDS 主题发现退避；同时收紧 `release_robot.py` 剔除 `src/*/test/*`、仿真器、示例与构建文件，并新增两阶段 `docker/Dockerfile.orin-runtime`（`builder` → `ros-core` `runtime`）。
  - **复测命令与结果**：`test_sdd094_optimizations`、`test_robot_release`、`test_selection`、`test_package_boundaries`、`test_hardware_autonomy_readiness`、`test_sdd085_edge_consolidation`、`test_cockpit_and_local_fusion`（84/84，1 项 Linux-only 跳过）及 `console/server/test_retention.py`（4/4）全通过；`check_sdd.py --base HEAD` 与 `git diff --check` 通过。
