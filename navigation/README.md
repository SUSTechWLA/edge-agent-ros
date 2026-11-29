# Edge Agent 导航与拓扑走廊规划模块（`navigation/`）

本目录提供无底盘控制权的**纯软件导航规划、四通道 ROAM 语义走廊搜索与高层拓扑环路/遍历推理能力**。导航模块回答四个核心问题：「主体当前在哪里」「自然语言目标在统一地图上对应哪个可达锚点或闭合环路」「按当前底盘形态（轮式/四足）能否安全通行」「局部已观测走廊内的最优连续路径是什么」。物理运动执行与停稳确认由 C++20 `edge_core` + `edge_gateway` 或机体本地 `physical` 插件独占。

完整五层架构图与端到端实现见 **[具身智能导航核心架构与模块实现全景（L4 → L0）](../docs/architecture/navigation-core.md)**。

## 核心源码模块一览

| 模块文件 | 公开能力 / 服务 | 核心职责与安全不变量 |
|---|---|---|
| [`topological_patrol.py`](topological_patrol.py) | `planning.topological_patrol`（`/topological-patrol`） | **LLM 拓扑环路与区域遍历推理 + DSH 几何环绕门禁（`SDD-066`）**：在统一室内外拓扑图（`walk_graph + structures`）上调用 `model-provider`（`deepseek-flash` / 本地 `qwen`）或内置角度提升图最短环求解器输出有序节点 ID 序列（严禁生造坐标）；强制核验 `steppable >= min_steppable` 连通性、简单闭环有向环绕角 `|ΣΔθ| ≥ 315°` 与有向包围面积符号（顺时针 `< 0`、逆时针 `> 0`），断环建筑零误动作返回 `topology_loop_disconnected`。 |
| [`grid_corridor.py`](grid_corridor.py) | 走廊准入与 A\* 搜索内核 | **四通道 ROAM 语义走廊搜索（`SDD-061` / `SDD-064`）**：保守膨胀障碍、未知与地图边界，在空闲走廊上融合 `risk / traversable / preferred / steppable` 四通道代价；几何障碍与 `risk ≥ 0.85` 单调硬否决，支持 `allow_live_window`（远端由发布高清走廊子图引导、近端由滚动激光栅格核验 `observed_prefix`），保证有效步代价下界 `≥ 0.35 * step_len`。 |
| [`tools.py`](tools.py) · [`route_service.py`](route_service.py) | `read_spatial_observations` · `nav_locate` · `nav_resolve` · `nav_plan` | **统一多主体导航只读工具集（`SDD-051`）**：支持轮式、四足、双足、无人机与人端 `guidance` 路线试算，所有返回路线附带绑定地图、主体、定位代次与 profile 的 SHA-256 摘要，由 `validate_route` 独立复核。 |
| [`target_tracking.py`](target_tracking.py) · [`view_motion_site.py`](view_motion_site.py) | 受限取景跟踪与微动换位 | 服务于移动自标定工位（`SDD-059`），计算面向靶板的受限换位走廊、横向视差基线与偏航对准指令。 |
| [`local_preview.py`](local_preview.py) | `campus.local_preview` | 为校园工作台生成最长 `1.25 m` 的实时局部避障预览虚线（纯观测投影，无运动执行权）。 |

## 公开 Tool 契约（统一导航包）

| Tool | 标量参数 | 成功证据 |
| --- | --- | --- |
| `read_spatial_observations` | `actor_ref` | 主体的观测批次，附原始来源、时钟、标定及数据类型 |
| `nav_locate` | `actor_ref` | 融合位置、方差、来源、地图、时效、定位代次 |
| `nav_resolve` | `actor_ref`、`destination_ref` | 当前地图和机体 profile 允许的唯一地点入口及其坐标 |
| `nav_plan` | `actor_ref`、`destination_ref` | `evidence.route` 和 `evidence.localization`（含 `route_ref`、有序路点与总长） |

大型校园与园区长程自主导航通过 [`exploration/survey_session.py`](../exploration/README.md) 暴露 `navigate_survey_place`（`v6`），串联 `planning.topological_patrol`、`map.load`（动态高清走廊子图）、`planning.survey_route` 与 `planning.corridor_review` 完成数百米级多站、经纬度及绕楼/运动场跑圈闭环；底层物理执行通过 [`ros_adapter/`](../ros_adapter/README.md)（如 `edge_adapter_wheeled`）完成异构机体速度钳位与 `SafeHold` 断联保护。

## 接入地图、底盘形态与算法

1. **登记地图与建筑拓扑（`walk_graph + structures`）**：二维占据栅格保留 ROS 行优先布局、原点和偏航角；拓扑路网用 `nodes` 声明 `map (ENU)` 米制坐标，用 `edges` 声明连通关系、路面材质（`paved / gravel / survey_footpath / curb_step`）与路宽，用 `structures` 声明建筑/运动场/园区中心、边界及外围候选环道节点。
2. **解耦底盘越障形态（`LOCOMOTION_PROFILES`）**：在 [`edge_contracts/semantic_costmap.py`](../edge_contracts/semantic_costmap.py) 中参数化底盘越障能力——例如灵遨四轮差速车 `lingao_wheeled`（离地 `57 mm`，`min_steppable = 0.70`）自动拦截台阶路段，而四足机器人 `quadruped_legged`（`min_steppable = 0.35`）在同一张 2.5D 地图上自动放行可跨越路缘，上层规划器零代码改动。
3. **切换路线或拓扑推理引擎**：路线服务内置 `astar` / `dijkstra`，支持按软插件协议热换 `navigation.route_planner/call@1`；拓扑环路服务在配置 `EDGE_TOPOLOGY_LLM_URL`（对接 `model-provider` 的 `deepseek-flash` 或本地 `qwen`）时启用大模型空间推理并经 DSH 环绕门禁把关，未配置时自动运行零网络依赖的确定性图论环路求解器。
4. **交接物理控制器**：物理执行方独立核对路线/走廊净距、地图修订、坐标系与 `operation_id` 幂等锁，详见 [`agent/physical_navigation.py`](../agent/physical_navigation.py) 与 C++20 `src/edge_core`、`src/edge_gateway`。

## 本地复测

以下命令均使用纯 Python 确定性夹具与模拟服务，无需启动物理硬件或 GPU 即可在开发机快速验证：

```powershell
.\scripts\project-python.ps1 -m unittest -v `
  tests/test_navigation_planner.py `
  tests/test_semantic_costmap.py `
  tests/test_topological_patrol.py `
  tests/test_campus_long_horizon.py `
  tests/test_fastlivo2_rtk_fusion.py `
  tests/test_spatial_facts.py `
  tests/test_navigation_pack.py `
  tests/test_navigation_physical.py
```
