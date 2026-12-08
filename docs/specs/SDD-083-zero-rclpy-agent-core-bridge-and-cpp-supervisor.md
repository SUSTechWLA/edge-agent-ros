# SDD-083: 顶层 Agent 零-rclpy ROS 解耦桥接、有界并发加固与 C++20 轻量化边缘守护内核

- **编号**：SDD-083
- **状态**：已验收（AC-1 ～ AC-4 全部通过）
- **关联规格**：[SDD-074](SDD-074-deterministic-skill-workflows.md)、[SDD-077](SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)、[SDD-082](SDD-082-outdoor-semantic-mapping-and-nl-scene-navigation.md)
- **目标读者**：边缘端架构师、ROS 2 内核工程师、Agent 编排与实车稳定性工程师

---

## 背景与价值

1. **当前全 Python + 直连 `rclpy` 顶层 Agent 的边缘端痛点**：
   - `agent/`（43 个文件、约 500 KB）承担低频（0.1–2 Hz）任务账本、自然语言 Skill/LLM 规划与插件编排，但为了读取 1 个 `/odom` 话题和调用 2 个 ROS Service（`/edge/submit_mission`、`/edge/get_mission`），`agent/service.py` 必须在进程顶层 `import rclpy` 并维护完整的 CycloneDDS Participant 与 50 Hz `/odom` Python 回调线程，白耗数十 MiB 内存与 GIL/DDS 资源。
   - `agent/service.py` 使用标准库无界 `ThreadingHTTPServer`，高并发轮询或慢客户端下存在线程膨胀风险；同时 `rclpy` 异常/重启会直接连坐任务状态机与 HTTP 控制面。
   - 顶层 Agent 与 ROS 2 Python ABI 强耦合，无法在不依赖 ROS 2 运行时的情况下独立热升级，也阻碍未来向极简 C++20 / Go / Rust 静态二进制演进。
2. **核心价值**：
   - 将 ROS 2 边界完全收口至已有的 C++20 `edge_core` 进程（零新增 DDS 节点、零新增容器），通过轻量本地 HTTP 契约（`CoreHttpBridge`）对外提供同构、幂等、原子共享同一账本的里程计与任务执行接口；
   - 让现有 Python Agent 立刻支持 **零-`rclpy` 模式** + 有界线程池 + SQLite `busy_timeout` 加固，100% 兼容 43 个既有模块与历史契约；
   - 新增可独立运行的 **C++20 轻量化顶层 Agent 守护内核（`edge_agent_supervisor`）**，以 `< 10 MiB` 常驻 RSS、零 Python 解释器、零 GC 停顿原生承载 95%+ 确定性 Skill / 状态 / 巡检任务与 SQLite WAL 持久化账本，仅在遇到开放复杂自然语言任务时按需通过 HTTP 委托给可热插拔的外部 LLM Planner 插件。

---

## 设计与契约

### 1. Definition / Provider / Consumer 边界

- **Definition（纯标准库契约，零 `rclpy`）**：[edge_contracts/core_bridge.py](../../edge_contracts/core_bridge.py)
  - 规范 `CoreHttpBridge` 的 HTTP JSON 协议、字段校验与客户端 `CoreBridgeClient`：
    - `GET /v1/health` → `{"status":"ok","node":"edge_core","odom_fresh":bool,"owner":str|null,"uptime_s":float}`
    - `GET /v1/odometry` → `{"source":str,"frame":str,"stamp_ns":int,"stamp":{"sec":int,"nanosec":int},"x":float,"y":float,"yaw":float,"speed":float}`（超过 2.0 s 新鲜度阈值返回 `503 {"code":"tool.odom_stale"}`）
    - `POST /v1/missions/submit` → 请求 `{"mission_id":str,"waypoints":[[x,y],...],"continuous":bool}`，响应 `{"accepted":bool,"state":str,"detail":str}`（与 `/edge/submit_mission` 100% 共享 `Core::submit()` 原子围栏/幂等/占用仲裁）
    - `GET /v1/missions/<mission_id>` → 响应 `{"found":bool,"state":str,"detail":str,"verified_count":int,"points":[[x,y],...]}`（与 `/edge/get_mission` 100% 同构）
    - `POST /v1/missions/<mission_id>/cancel` → 响应 `{"accepted":bool,"state":str,"detail":str}`（与 `/edge/cancel_mission` 同构）
- **Provider（C++20 零新增 DDS 节点提供者）**：
  - [src/edge_core/src/core_http_bridge.hpp](../../src/edge_core/src/core_http_bridge.hpp) 与 [src/edge_core/src/core_node.cpp](../../src/edge_core/src/core_node.cpp)：
    - 在 `edge_core` 节点内通过参数 `core_http_port`（默认 `0` 保持旧行为关闭；配置如 `8129` 开启）与 `core_http_bind`（默认 `127.0.0.1`）启动轻量 POSIX Socket HTTP 桥接线程（零第三方库）；
    - `Core` 内部以轻量 `std::mutex` 保护 `observation_`、`active_` 与 `db_`，确保 ROS 2 回调与本地 HTTP 桥接严格线程安全且共享唯一权威账本与运动租约。
- **Consumer A（零-`rclpy` 轻量 Python Agent + 有界并发加固）**：
  - [agent/service.py](../../agent/service.py) 与 [agent/kernel/ledger.py](../../agent/kernel/ledger.py)：
    - 配置 `EDGE_CORE_BRIDGE_URL`（如 `http://127.0.0.1:8129`）时启用 `HttpCoreRobot`，**全程不 `import rclpy`**、不启动任何 CycloneDDS 线程；未配置时自动沿用原 `rclpy` `Robot` 实现；
    - 用 `BoundedThreadingHTTPServer`（可配置 `EDGE_AGENT_MAX_HTTP_WORKERS`，默认 `16`，队列满直接 `503` 背压保护 + socket 超时 `10 s`）替代无界 `ThreadingHTTPServer`，新增 `GET /agent/health`；
    - `Journal` SQLite 启用 `PRAGMA busy_timeout=5000;` 防高并发读锁超时。
- **Consumer B（C++20 原生轻量化顶层 Agent 守护内核）**：
  - [src/edge_core/src/agent_supervisor.hpp](../../src/edge_core/src/agent_supervisor.hpp) 与 [src/edge_core/src/agent_supervisor_main.cpp](../../src/edge_core/src/agent_supervisor_main.cpp)：
    - 独立编译为 `edge_agent_supervisor`（仅依赖 C++20 标准库 + `SQLite::SQLite3` + POSIX Socket，**零 `rclcpp`、零 Python**）；
    - 内置 SQLite WAL 持久化账本（启动自动恢复未完结 `RUNNING` 任务）、声明式 `plugins/skills/*.skill.json` 0-LLM 规则路由、内置 `status`/`inspect` 直连 `CoreHttpBridge`、HTTP 工具插件异步执行与轮询，以及面向复杂自然语言任务的可选 `--fallback-planner-url` HTTP 委托与离线安全降级（遵循 SDD-074）；
    - 对外暴露兼容契约：`GET /agent/health`、`GET /agent/skills`、`POST /agent/tasks`、`GET /agent/tasks?id=...`、`POST /agent/pause`、`POST /agent/resume`、`POST /agent/retry`。

### 2. LLM 调用必要性与降级路径（SDD-074）

- 95%+ 标准化任务（位姿状态查询、多点巡检、自主探索建图、语义导航、开机重定位、传感器标定）在 `edge_agent_supervisor` 与零-`rclpy` Agent 中均通过 **0-LLM 确定性路由** 执行；
- 仅在指令命中复合任务屏障或未匹配任何声明式 Skill 时，才调用外部 LLM Planner 插件；当 LLM 插件离线、超时或崩溃时，核心任务账本与所有确定性 Skill 不受影响，未匹配任务安全返回 `BLOCKED` 诊断而非盲动。

---

## 验收与证据

- **AC-1（契约与零-`rclpy` 解耦单元测试）**：`edge_contracts/core_bridge.py` 仅使用 Python 标准库（通过 `test_package_boundaries.py`）；`agent/service.py` 在设置 `EDGE_CORE_BRIDGE_URL` 时可在**完全不导入 `rclpy`**（`sys.modules` 禁止加载 `rclpy`）的条件下通过 `HttpCoreRobot` 完成 `/v1/odometry` 状态查询、`inspect` 幂等提交与终态验收、`BoundedThreadingHTTPServer` 并发背压与 `/agent/health` 探针。
- **AC-2（C++20 `edge_core` 内建 `CoreHttpBridge` 与 ROS 2 同构原子性实测）**：在 Docker ROS 2 环境中编译 `edge_core` 并启用 `core_http_port:=8129`，实测 `/v1/health`、`/v1/odometry`（与 `/odom` 位姿一致）、`/v1/missions/submit`（重复幂等与围栏拒收）、`/v1/missions/<id>`、`/v1/missions/<id>/cancel` 与原 ROS Service 100% 共享唯一账本，且零新增 DDS 节点。
- **AC-3（C++20 原生 `edge_agent_supervisor` 端到端闭环实测）**：在 Docker 中运行无 ROS/无 Python 依赖的 `edge_agent_supervisor`，实测通过 `CoreHttpBridge` 完成自然语言状态查询（`0-LLM`）、声明式 Skill 路由（`"前往中心开阔广场"` / `"巡检外场所有消防栓"`，对接 HTTP 工具插件）、重启后 SQLite WAL 账本恢复、以及无 LLM 时的复合任务安全 `BLOCKED` 降级。
- **AC-4（三种顶层 Agent 架构真实资源与延迟对比基准）**：在同机 Docker 容器内实测并记录 ① 旧版 Python `rclpy` Agent、② 零-`rclpy` Python Agent（经 `CoreHttpBridge`）、③ C++20 原生 `edge_agent_supervisor`（经 `CoreHttpBridge`）的真实常驻 RSS（MiB）、启动耗时（ms）、OS 线程数、以及高并发 `GET /agent/health` & `POST /agent/tasks` P99 延迟对比证据。

| AC | 对应测试 / 脚本 | 实测状态 |
|---|---|---|
| AC-1 | `tests/test_zero_rclpy_agent_and_core_bridge.py`、`tests/test_package_boundaries.py` | **已通过**（`sys.modules["rclpy"]=None` 严苛禁导条件下 4/4 全绿） |
| AC-2 | `src/edge_core` 编译（`-Wall -Wextra -Wpedantic` 零警告、`colcon test` 2/2）与 `tests/system/sdd083_agent_architecture_benchmark.py` | **已通过** · `edge_core` 含桥接仅 `20.44 MiB` RSS，`/v1/odometry` 与 `/odom` 精确一致，幂等重复/冲突/越界/取消全部对齐，零新增 DDS 节点 · [summary.json](../../artifacts/verification/sdd083-agent-architecture-20261204/summary.json) |
| AC-3 | `tests/system/sdd083_agent_architecture_benchmark.py` | **已通过** · C++20 `edge_agent_supervisor` 零 ROS/零 Python 完成状态读取、Skill 路由（`skill/semantic_navigation@1.2.0`）、复合任务 `BLOCKED` 屏障拦截与 SQLite WAL 重启自动恢复 · [summary.json](../../artifacts/verification/sdd083-agent-architecture-20261204/summary.json) |
| AC-4 | `tests/system/sdd083_agent_architecture_benchmark.py` | **已通过** · 同机三架构实测对比：旧版 Python+`rclpy`（`68.42 MiB` / `33` 线程 / `390.1 ms` / P99 `1010.6 ms`）→ 零-`rclpy` Python（`34.47 MiB` / `21` 线程 / `185.1 ms` / `0` DDS 节点）→ C++20 `edge_agent_supervisor`（**`6.00 MiB`** / **`8` 线程** / **`42.1 ms`** / **P99 `11.71 ms`**） · [summary.json](../../artifacts/verification/sdd083-agent-architecture-20261204/summary.json) |

---

## 迁移与回退

- **默认向后兼容**：`edge_core` 参数 `core_http_port` 默认为 `0`（不监听端口）；`agent/service.py` 未设置 `EDGE_CORE_BRIDGE_URL` 时自动保持原有 `rclpy` 模式；既有 `compose.hardware.yaml` 与 `compose/orin-nx-embedded.yaml` 零破坏。
- **渐进切换与一键回退**：
  - 阶段一（零风险立即可上车）：在实车 `compose` 中为 `core` 增加 `-p core_http_port:=8129`，为 `agent` 增加 `EDGE_CORE_BRIDGE_URL=http://127.0.0.1:8129`，即刻卸载 `agent` 的 `rclpy`/DDS 负载；移除这两个配置即可秒级回退。
  - 阶段二（极致轻量边缘模式）：在确定性巡检/导航为主的边缘机型上以 `edge_agent_supervisor` 替代常驻 Python `agent`，保留可选按需 LLM Planner 插件。

---

## 变更记录

- **2026-12-04（初稿）**：立项 SDD-083，设计并落地 C++20 `edge_core` 内建 HTTP 桥接、零-`rclpy` 加固 Python Agent 与 C++20 轻量化顶层 Agent 守护内核。
- **2026-12-04（验收通过）**：
  - **路径**：`edge_contracts/core_bridge.py`、`src/edge_core/src/core_http_bridge.hpp`、`src/edge_core/src/core_node.cpp`、`src/edge_core/src/agent_supervisor.hpp`、`src/edge_core/src/agent_supervisor_main.cpp`、`src/edge_core/CMakeLists.txt`、`agent/service.py`、`agent/kernel/ledger.py`、`scripts/embedded_control_plane.py`、`tests/test_zero_rclpy_agent_and_core_bridge.py`、`tests/system/sdd083_agent_architecture_benchmark.py`；
  - **复测与结果**：`edge_core` 零警告编译且 `colcon test` 2/2 通过；AC-1 单元与边界回归全绿；Docker 同机三架构实测 `edge_agent_supervisor` 较旧版 Python+`rclpy` 内存下降 **91.2%**（`68.42 → 6.00 MiB`）、启动提速 **9.3x**（`390.1 → 42.1 ms`）、12 并发 P99 延迟下降 **86.3x**（`1010.6 → 11.71 ms`），零-`rclpy` Python 模式亦即刻节省 **49.6%** 内存（`68.42 → 34.47 MiB`）且零新增 DDS 节点；证据归档于 [summary.json](../../artifacts/verification/sdd083-agent-architecture-20261204/summary.json)；
  - **待验范围**：在物理 `arm64` Jetson Orin NX 板端编译部署 `edge_core_node`（开启 `core_http_port:=8129`）与 `edge_agent_supervisor` 执行 24h 长跑拷机，并按需补齐 `edge_agent_supervisor` 与既有 `soft_runtime`/多轮反馈标定工位的 HTTP 委托衔接。

### 2026-12-08 · 同帧角速度兼容

`GET /v1/odometry` 与 Python HTTP 客户端透传同一条 Odometry 的有限 `angular.z` 为 `yaw_rate`（rad/s）。旧版来源的响应可以缺失该字段，缺失或非有限时保留未知。消费者不能用另一帧补齐速度对。原有 `speed`、采样时间和任务提交契约继续适用。回退到旧提供者时，客户端仍能显示有来源的线速度。
