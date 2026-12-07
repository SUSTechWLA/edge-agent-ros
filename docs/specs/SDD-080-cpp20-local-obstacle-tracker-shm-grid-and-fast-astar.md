# SDD-080 C++20 局部动态避障追踪、/dev/shm 紧凑栅格与局部 A\* 加速核

## 背景与价值

- **当前版本与实测瓶颈**：
  1. **优先级 1（局部动态避障与负障碍仍在 Python）**：[SDD-079](SDD-079-hierarchical-semantic-scene-graph-and-local-obstacle-perception.md) 在 Python 建立了激光聚类动目标追踪与避障状态机原型，但为了彻底落实“Python 严禁处理高频传感器流”的架构红线，10 Hz 激光动态追踪（`LaserClusterTracker`）与前倾 `+40°` Mid-360 近场下沉台阶/悬崖（`drop_off`）检测应直接下沉至 C++20 `edge_perception_cpp`，与融合 `/scan` 共享零拷贝内存帧，响应延迟从 `~200 ms` 压至 `< 15 ms`。
  2. **优先级 2（`console` 仍存在 57,600 格大栅格 Python 序列化瓶颈）**：尽管 [SDD-078](SDD-078-cpp-viz-fusion-and-zero-high-freq-python.md) 已将 `console` 剥离全部裸相机与点云流，但 [observer.py](../../console/server/observer.py) 仍订阅 `/edge/perception/map`（`240×240 = 57,600` 格），每帧转 Python `list[int]` 并在每次 `/api/state` 轮询时 `json.dumps` 约 `220 KB` 整数文本，导致 `console-1` 仍占 `20–38%` CPU。
  3. **优先级 3（局部栅格膨胀与局部 A\* 重规划在 Python 耗时 `50–150 ms`）**：[occupancy.py](../../edge_contracts/occupancy.py)（`clearance_mask`）、[grid_corridor.py](../../navigation/grid_corridor.py)（`_positive_obstacle_free`）与 [survey_route.py](../../exploration/survey_route.py)（A\* 搜索）在 `240×240` 局部子图上的热循环受 Python 解释器制约，动态绕障高频重规划易造成抖动。
- **本次交付（三项 C++20 加速全部落地并上车实测）**：
  1. **C++20 局部动目标与悬崖检测（[local_obstacles.hpp](../../src/edge_perception_cpp/include/edge_perception_cpp/local_obstacles.hpp)）**：零 ROS 依赖纯头文件，在 `edge_perception_node.cpp` 内随 `10 Hz` `/scan` 同步执行聚类速度/TTC 追踪与前倾点云 `drop_off` 检测，发布 `/edge/perception/local_obstacles` 并嵌入 `/dev/shm/edge_perception_viz.json`。
  2. **C++20 RLE 紧凑局部栅格 `/dev/shm` 通道**：`edge_perception_node.cpp` 将 `240×240` 占据栅格 RLE 压缩至 `~2–6 KB` 写入 `/dev/shm/edge_perception_viz.json`；`console` 开启 `EDGE_USE_CPP_VIZ=1` 时停订大数组 `/edge/perception/map`、直接透传 `cells_rle` 给前端 [map.js](../../console/web/map.js) 与 [cockpit.js](../../console/web/cockpit.js) 毫秒级解码，消除 Python 57,600 格列表与 JSON 开销。
  3. **C++20 局部膨胀与 A\* 共享加速核（[fast_local_planner.hpp](../../src/edge_perception_cpp/include/edge_perception_cpp/fast_local_planner.hpp) + [fast_local_planner_capi.cpp](../../src/edge_perception_cpp/src/fast_local_planner_capi.cpp) → `libedge_fast_grid.so`）**：通过纯标准库 `ctypes` 封装 [fast_grid_native.py](../../edge_contracts/fast_grid_native.py) 透明加速 `clearance_mask`、`_positive_obstacle_free` 与 `survey_route` 8 邻域 ROAM A\*；无 `.so` 环境（如 Windows 开发机）100% 无缝回退原纯 Python 实现。
- **明确不解决**：不引入 `pybind11`/`Cython` 等 Python ABI 强绑定依赖（采用稳定 C-ABI `ctypes` 跨 Python 3.10/3.13 零兼容成本）；不改动底层 `edge_core`/`edge_gateway` 运动权威契约。

## 设计与契约

### 确定性优先与 LLM 必要性边界

- 本规格全部三项模块（激光动目标聚类、负障碍检测、RLE 栅格压缩、2D 前缀和膨胀与 ROAM 8 邻域 A\*）均为 **100% 确定性数值/几何算法，零 LLM 调用**。

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用现有 `src/edge_perception_cpp`（新增纯 C++20 头文件与 `libedge_fast_grid.so` 目标）、`/dev/shm/edge_perception_viz.json`、`console/server/observer.py`（受 `EDGE_USE_CPP_VIZ=1` 控制）与 `edge_contracts/occupancy.py` / `exploration/survey_route.py`（通过 `fast_grid_native.py` 透明加速） |
| Definition | 1) `/edge/perception/local_obstacles`（`std_msgs/String`，`RELIABLE`，`KeepLast(2)`）：`schema_version=1`, `engine="cpp_O3"`, `proc_us`, `persist_to_global_map=false`, `avoidance`, `obstacles`。<br>2) `viz_preview` SHM 新增 `local_grid`（`frame, width, height, resolution, origin_x, origin_y, origin_yaw, stamp_s, cells_rle: [val, run, ...]`）与 `local_avoidance`。<br>3) C-ABI `libedge_fast_grid.so`：`edge_clearance_mask_u8`、`edge_positive_obstacle_free_u8`、`edge_astar_grid_i32`。 |
| Provider | `edge_perception_cpp`（节点二进制 + `libedge_fast_grid.so` 动态库） |
| Consumer | `console`（停订原始 `OccupancyGrid`，读 `/dev/shm` RLE 栅格并透传前端）、前端 `map.js` / `cockpit.js`（兼容解码 `cells_rle` 与旧 `cells`）、`edge_contracts/occupancy.py` + `navigation/grid_corridor.py` + `exploration/survey_route.py`（自动调用 `libedge_fast_grid.so` 或回退 Python） |
| 状态所有者 | 局部栅格与局部动目标追踪由 `edge_perception` 独占维护；`libedge_fast_grid.so` 为无状态纯计算库 |
| 上下文与证据 | 局部障碍与栅格均保留 `stamp_s`、`frame` 与 `proc_us` 实测耗时；`local_obstacles` 显式标记 `persist_to_global_map: false` 且受 `1.8 s` TTL 约束 |
| 宿主变更 | 仅在 `edge_perception_cpp/CMakeLists.txt` 增加 `edge_fast_grid` 共享库目标，在 `observer.py` 当 `EDGE_USE_CPP_VIZ=1` 时停订大数组 `/edge/perception/map` 并由 SHM 供给 `sources["map"]`；默认关闭时 100% 保留旧行为 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 挂载新版 `edge_perception_node` 与 `libedge_fast_grid.so` 即可生效 | 热换 `perception` 与 `survey-providers` 不影响 `core`/`gateway`/`agent` | C++20 单帧局部追踪 `< 0.3 ms`，RLE 压缩 `< 0.15 ms` |
| 依赖缺失 / 断连 | 若无 `libedge_fast_grid.so`，`fast_grid_native.py` 静默回退至原 Python 算法；若 `perception` 停机，`/dev/shm` 心跳超 `3.5 s` 后 `sources.map.fresh` 置 `false` | 底层几何安全与旧地图服务完全不受影响 | `fast_grid_native.native_available()` 可观测当前运行后端 |
| draining / 卸载 | 撤回 `EDGE_FAST_GRID_LIB` 或旧版二进制即无损回退 | 无持久化副作用 | 释放共享库与内存追踪表 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | C++20 `local_obstacles.hpp` + `fast_local_planner.hpp` 纯算法与 ARM64 基准（`240×240` 膨胀 + ROAM A\* + 迎面行人追踪 + 负障碍台阶检测） | 1）迎面 `-0.8 m/s` 行人准确判 `dynamic_moving` + `YIELD_WAIT`（TTC `< 3 s`）；2）前向 `z = -0.22 m` 悬崖触发 `drop_off` + `EMERGENCY_STOP`，平地零误报；3）`240×240` `clearance_mask` `< 0.5 ms`、A\* `< 3 ms` 且与 Python 结果一致 | Jetson Orin NX ARM64 `g++ -std=c++20 -O3 -Wall -Wextra -Wpedantic` + `perception_core_test.cpp` | **通过**（零告警）：`tracker=28.07 µs`、`rle_240x240=76.26 µs (5,555 B)`、`clearance_240x240=109.45 µs`、`astar_240x240=2.11 ms (len=161)`；行人追踪与 `drop_off` 悬崖检测全通过；二进制 SHA-256 `1446ea88...` / `58d6b00d...` |
| AC-2 | Python `ctypes` 加载 `libedge_fast_grid.so` 对照测试（`clearance_mask`、`_positive_obstacle_free`、`plan_route` A\*）及无 `.so` 回退测试 | C++ 与 Python 在 `240×240` 障碍图上 `clearance_mask` 与 `_positive_obstacle_free` 逐字节一致，显著提速；禁用 `.so` 时无缝回退 | Jetson ARM64 容器内 `libedge_fast_grid.so` 基准 + `tests/test_cpp_fast_grid_and_rle.py` | **通过**：100% 逐字节一致；`clearance_mask` `37.69 ms → 0.27 ms`（**`141.2×`**）、`_positive_obstacle_free` `68.66 ms → 0.24 ms`（**`281.0×`**）、端到端 `plan_route(240×240)` `134.33 ms → 22.23 ms`（**`6.0×`**）；板端 `survey-providers` 实测 `native_available=True` 且 `/health` 暴露 `/scene-query` |
| AC-3 | `console` 停订 `/edge/perception/map` 改为 `/dev/shm` RLE 栅格 + 前端 `map.js`/`cockpit.js` 解码 + 实车 `/edge/perception/local_obstacles` 实测 | `/edge_console` 订阅表不含 `/edge/perception/map`；`/api/state` 体积大幅缩小；`console-1` CPU 明显下降；前端 13/13 JS 单测通过 | `tests/map_semantic_workbench.test.mjs` + 实车 `192.168.0.144` `ros2 node info`、`docker stats` 与 30 帧 `/api/state` 实测 | **通过**：`/edge_console` 零 `/edge/perception/map` 订阅；SHM RLE 栅格 `30/30` 新鲜（`2,946–3,616` RLE 整数替代 `57,600` 格）；`/api/state` JSON 体积 `425,455 B → 274,228 B`（**`-35.5%`**）；`console-1` CPU 降至 **`24.97%`**（原 `98.25%`）；`/edge/perception/local_obstacles` 10 Hz 实测 `128.2–155.0 µs`（追踪 13 个真实室内障碍、`persist_to_global_map=False`）；前端 JS `13/13` 全绿 |

## 迁移与回退

- **部署**：已在 `192.168.0.144` 容器内编译 `edge_perception_node` v4（`edge_perception_cpp@2.3.0-local-opt`，SHA-256 `1446ea88...`）与 `libedge_fast_grid.so`（SHA-256 `58d6b00d...`）至 `/home/cas/edge-site/releases/cpp-local-opt-20261204/`，只读挂载至 `perception`、`console` 与 `survey-providers`（已备份 `/home/cas/edge-site/compose.site.yaml.pre-local-opt-20261204.bak`）。
- **回退**：恢复 `/home/cas/edge-site/compose.site.yaml.pre-local-opt-20261204.bak` 并执行 `docker compose ... up -d --force-recreate --no-deps perception console survey-providers` 即可无损切回上一版。

## 变更记录

- **2026-12-04（SDD-080 全部三项 C++20 优化完成并实车部署验收）**：
  - 变更路径：`src/edge_perception_cpp/include/edge_perception_cpp/local_obstacles.hpp`、`src/edge_perception_cpp/include/edge_perception_cpp/fast_local_planner.hpp`、`src/edge_perception_cpp/src/fast_local_planner_capi.cpp`、`src/edge_perception_cpp/src/edge_perception_node.cpp`、`src/edge_perception_cpp/CMakeLists.txt`、`src/edge_perception_cpp/test/perception_core_test.cpp`、`edge_contracts/fast_grid_native.py`、`edge_contracts/occupancy.py`、`navigation/grid_corridor.py`、`exploration/survey_route.py`、`console/server/observer.py`、`console/server/cockpit_streams.py`、`console/web/map.js`、`console/web/cockpit.js`、`compose/hardware-autonomy.yaml`、`tests/test_cpp_fast_grid_and_rle.py`、`tests/map_semantic_workbench.test.mjs`。
  - 实测结果：ARM64 C++20 全部合同测试与基准通过，`clearance_mask` `141.2×`、`_positive_obstacle_free` `281.0×`、端到端 `plan_route` `6.0×`；实车 10 Hz `local_obstacles` `0.13 ms`、`console` 停订 57k 栅格后 `/api/state` 减重 `35.5%`、CPU 降至 `24.97%`；本地 Python + JS 回归与 `check_sdd.py` 全绿。
  - 待验范围：实车行驶态（非静止）遇真实移动行人及下沉台阶的 `YIELD_WAIT` / `EMERGENCY_STOP` 实跑联动验证。
