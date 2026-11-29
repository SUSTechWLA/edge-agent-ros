# 探索建图与长程走廊接力会话（`exploration/`）

本目录实现未知环境自主前沿探索（`survey_area` `v2`）与基于已发布语义/拓扑地图的长程自主导航会话（`navigate_survey_place` `v6`），支持多步大模型任务绑定（`<task_id>/step/1..16`）、阶段一标定外参回执注入、刚扫新图自动晋升活跃导航底图（`promoted_navigation_map`）以及前端 `map_atlas` 六层交互图谱投影（`SDD-067` / `SDD-068`）。作为无执行权的规划与状态编排提供者运行在 DSH 架构之上：**所有底盘运动委托与物理停稳确认均由 C++20 `edge_core` + `edge_gateway` 与 `ros_adapter` 独占**。完整五层导航架构见 [具身智能导航核心架构与模块实现](../docs/architecture/navigation-core.md) 与 [全系统精读与排障手册](../docs/architecture/system-study-and-troubleshooting.md)。

## 模块组成与职责边界

| 文件 | 角色 | 核心实现职责 |
|---|---|---|
| [`survey_session.py`](survey_session.py) | 长程状态机（`survey-session :8139`） | 持久化维护建图与导航任务账本；支持单点、多站点串联（`≤ 24` 站）、WGS84 经纬度路网吸附（`snap_enu_to_walk_graph`）及高层拓扑环绕/区域遍历；结合 `rtk-livo-bridge` 发布的 `T_map_odom` 动态加载并旋转 `0.10–0.15 m` 四通道 ROAM 走廊子图；驱动动态行人驻车复查（`RECHECKING_CLEARANCE`）与 `#boundary-panel` 零误动作边界诊断。 |
| [`survey_providers.py`](survey_providers.py) | 只读计算与地图仓（`survey-maps` / `survey-readonly :8138`） | `MapStore` 负责带 SHA-256 清单与操作幂等锁的不可变地图发布（`/publish`）、按需加载（`/load`）与有界语义场景子图查询（`/scene`）；`readonly` 角色聚合无状态计算端点 `/frontier`、`/semantic`、`/resolve`、`/route`、`/corridor-review` 与 `/topological-patrol`。 |
| [`survey_route.py`](survey_route.py) | 走廊路线生成（`planning.survey_route`） | 在发布底图（或局部高清走廊子图）与实时滚动激光栅格（`live_grid`）的交集准入域上调用 [`navigation/grid_corridor.py`](../navigation/grid_corridor.py)，支持四通道 ROAM 语义代价（`risk / traversable / preferred / steppable`）、门口中心线吸引势场以及 `observed_prefix` 已观测安全前缀截断。 |
| [`corridor_review.py`](corridor_review.py) | 驻车净空证明（`planning.corridor_review`） | 当局部激光跟踪到行人横穿或通道受阻刹停后，独立核验同一网关 `boot_id` 下连续多帧（`≥ 5` 帧、跨度 `≥ 650 ms`）扫掠走廊净距 `≥ 0.55 m` 且原动态轨迹清空，方可放行原运动续跑或静态绕行。 |
| [`survey_semantic.py`](survey_semantic.py) | 语义门牌核验与解析（`map.semantic_*`） | 要求至少两个空间分离视角观测一致且入口停靠点满足车身净距才将地标晋升为 `confirmed`；地点解析严格区分唯一命中（`resolved`）、同名歧义（`ambiguous`）与未知（`unknown`）。 |
| [`survey_strategy.py`](survey_strategy.py) | 未知环境前沿选择（`exploration.frontier`） | 在已知空闲与未知边界处筛选满足车身包络净距的可达观察点，并在覆盖停滞或单视角门牌待确认时生成不同视角的 `refocus` 补扫目标。 |
| [`site_config.py`](site_config.py) | 站点扩展与标定溯源合并 | 在基础室内场景配置之上安全叠加室外校园扩展（如 [`campus-full-tour.json`](../scene/campus_large/navigation/campus-full-tour.json)），并支持通过 `EDGE_SURVEY_CALIBRATION_RECEIPT` 注入阶段一已核验 `calibration_id` 及 `EDGE_SURVEY_AUTONOMOUS_SKIP=1` 实心墙芯自动收敛。 |
| [`survey_signs.py`](survey_signs.py) · [`campus_semantic_signs.py`](campus_semantic_signs.py) | 实时语义路牌观测源 | 同步相机内参、RGB-D 深度或三束激光无遮挡视线校验（防隔墙透视），向 `/sdd058/semantic/observation` 发布带原始证据摘要的候选语义观测。 |

## 复测入口

```powershell
# 运行探索与长程走廊接力全套单元与契约测试
.\scripts\project-python.ps1 -m unittest -v `
  tests/test_survey_providers.py `
  tests/test_survey_session.py `
  tests/test_survey_recovery.py `
  tests/test_campus_long_horizon.py `
  tests/test_topological_patrol.py
```
