# SDD-082: 真实外场自主语义建图、自然语言场景图导航与局部动态避障全链路闭环

- **编号**：SDD-082
- **状态**：已验收（AC-1 ～ AC-4 全部通过）
- **关联规格**：[SDD-074](SDD-074-deterministic-skill-workflows.md)、[SDD-077](SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)、[SDD-079](SDD-079-hierarchical-semantic-scene-graph-and-local-obstacle-perception.md)、[SDD-080](SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md)
- **目标读者**：探索建图、语义场景图、自然语言技能规划、仿真验收与实车联调工程师

---

## 背景与价值

1. 既有真实外场 LAS 仿真（[SDD-077](SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)）仅依赖离线几何规则在 `las_field_importer.py` 中静态预置 5 个通用地标（`observations=[]`），**尚未在真实外场环境中执行自主探索语义建图算法**（多视角语义确认、多实例功能分区、动态瞬态目标硬隔离、持久化 `scene_graph.json`）。
2. 虽然 [SDD-079](SDD-079-hierarchical-semantic-scene-graph-and-local-obstacle-perception.md) 已落地 `HierarchicalSceneGraph`、`assess_scene_graph`、`resolve_scene_query`、`/scene-query` 与 `SemanticObservationRouter` / `LocalObstacleLayer`，但 `Survey` 导航会话（`exploration/survey_session.py`）和 `semantic-navigation.skill.json` 尚未将 `scene_graph.json` 接入自然语言导航主路径，导致“帮我去最近的充电桩（含占用切换）”、“巡检外场所有消防栓（批量覆盖）”、“去消防栓（歧义零误动作拦截）”尚未在端到端 ROS 2 导航闭环中打通。
3. 外场导航过程中面对移动行人穿行与临时静态障碍物，需要在实时仿真与 3D/2D 视频证据中完整验证 `LaserClusterTracker` + `LocalObstacleLayer` + `evaluate_local_avoidance`（`YIELD_WAIT` / `REPLAN_AROUND`）与全局语义图零污染的闭环行为。

---

## 设计与契约

- **遵循“确定性优先，调用 LLM 必须具备必要性”（SDD-074）**：
  - 自主语义建图的多视角聚类确认、动态瞬态过滤、分区归属、拓扑距离计算、泛指资源最近选择与占用切换、批量巡检排序、歧义拦截以及局部避障状态机均以 **0-LLM 确定性代码** 执行；
  - 仅在用户发出跨领域复合自然语言任务（命中 `compound_block_pattern` 或未匹配任何确定性 Skill）时才回退 LLM 编排原子工具，降级与安全兜底由 `Survey` / `edge_realtime_node` 持有。
- **Definition（纯标准库契约）**：
  - `edge_contracts/scene_graph.py`：`resolved_set` 补充 `candidates` 与 `entities` 一致视图，扩展外场功能分区提示词（`林荫` / `连廊` / `枢纽` / `广场`）。
  - `edge_contracts/local_perception.py`：`LaserClusterTracker`、`LocalObstacleLayer`、`evaluate_local_avoidance`（严禁全局地图持久化动态瞬态目标）。
- **Provider（提供者）**：
  - `exploration/survey_semantic.py::resolve_place`：当请求携带 `scene_graph`（或 `use_scene_graph=True`）时，优先用 `resolve_scene_query` 执行四阶段确定性消歧（精确匹配 → 泛指拓扑最近 + 占用跳过 → 批量 `resolved_set` → 歧义 `ambiguous`），完全向后兼容不携带 `scene_graph` 的旧消费者。
  - `exploration/survey_providers.py`：`/semantic`（`multi_instance=True` 输出多实例 `candidates`、`rejected_dynamic` 与 `scene_graph`）、`/publish`（强制剔除动态类别并持久化 `scene_graph.json`）、`/load`（随地图返回 `scene_graph`）。
  - `perception/semantic_local_bridge.py::SemanticObservationRouter`：将视觉/语义检测确定性分流至 `static_observations` 与瞬态 `LocalObstacleLayer`。
- **Consumer（消费者）**：
  - `exploration/survey_session.py`：在 `register_hd_map` / 导航加载阶段保留 `scene_graph`；向 `map.semantic_resolve` 传入 `scene_graph`、`walk_graph`、`robot_pose` 与运行时 `unavailable_entity_ids`；原生展开 `resolved_set` 为按拓扑路网贪心优化排序的多站 `resolved_stops`；将 `ambiguous` / `all_unavailable` 安全置为 `BLOCKED`（0.00 m 零误动作）。
  - `plugins/skills/semantic-navigation.skill.json`（v1.2.0）：新增批量设施巡检规则（`巡检|检查|巡视` + `所有|全部|每个`），保持 `compound_block_pattern` 不变。
  - `exploration/survey_service.py`：提供轻量级运行态占用标记端点 `POST /scene-availability`（仅修改运行态占用集合，绝不篡改不可变地图或 `scene_graph.json`），用于动态模拟/上报充电桩占用并触发 0-LLM 切换。

---

## 验收与证据

- **AC-1**：生产级场景图自然语言解析与 Skill 路由（单元测试覆盖单实例、泛指最近、占用跳过、批量 `resolved_set`、歧义拦截、复合任务放行 LLM 及旧消费者兼容）。
- **AC-2**：真实 11.29 GB 外场 LAS 仿真自主语义建图闭环（Docker C++20 `edge_realtime_node` + Python `embedded_control_plane.py` + 真实 `.las` 2.5D 物理传感孪生，确认静态实体 `>= 10` 个覆盖 `4` 个分区，动态目标入全局图 `= 0`）。
- **AC-3**：基于自建外场语义图的自然语言多任务导航与局部动态避障全链路闭环（0-LLM 泛指就近+占用切换、穿行行人 `YIELD_WAIT` 零碰撞让行与全局图零污染、批量消防栓覆盖巡检、歧义 `0.000 m` 安全拦截与 OCR 精确消歧）。
- **AC-4**：完整仿真过程 3D 真彩点云视频与 2D 语义拓扑视频录制及抽帧目视核验。

| AC | 验证场景与边界条件 | 通过判据 | 对应测试 / 脚本 | 实测状态 |
|---|---|---|---|---|
| AC-1 | **生产级场景图自然语言解析与 Skill 路由**（单元测试覆盖单实例、泛指最近、占用跳过、批量 `resolved_set`、歧义拦截、复合任务放行 LLM 及旧消费者兼容） | `resolve_place` 在携带/不携带 `scene_graph` 时均符合契约；`semantic-navigation@1.2.0` 对“帮我去最近的充电桩”“巡检外场所有消防栓”实现 **0-LLM 直达**，对含“标定/重定位/自主探索”复合任务保持回退 LLM | `tests/test_outdoor_semantic_scene_navigation.py`、`tests/test_scene_graph_and_local_perception.py`、`tests/test_skill_workflows.py` | **已通过**（12/12 单元与包边界测试全绿） |
| AC-2 | **真实 11.29 GB 外场 LAS 仿真自主语义建图闭环**（Docker `--cpus=2.0 --memory=768m --memory-swap=768m --pids-limit=256`，C++20 `edge_realtime_node` + Python `embedded_control_plane.py` + 真实 `.las` 2.5D 物理传感孪生） | 机器人在 `semantic=[]` 无先验语义标注条件下完成 `74.42 m` 四分区自主语义建图巡航：`SemanticObservationRouter` 分流 `44` 条多视角静态观测与 `141` 次动态目标观测，`POST :8138/semantic` 确认 **`11 / 11` 静态设施**（覆盖 `4` 个功能分区，全部具多视角证据与 BFS 可达 `entrance_pose`），服务端额外拦截 **`2`** 条恶意动态注入，持久化 `scene_graph.json` 中动态目标 **`= 0`** | `tests/system/real_field_las_semantic_nl_sim.py` | **已通过** · [summary.json](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/summary.json) · [scene_graph.json](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/scene_graph.json) |
| AC-3 | **基于自建外场语义图的自然语言多任务导航 + 局部动态避障全链路闭环** | 全部经真实 `POST :8090/agent/tasks`（**`llm_calls = 0`**）驱动 C++20 `edge_realtime_node` 执行：<br>1) `"帮我去最近的充电桩"`（验证最近为 `CH-02` 后标记占用 → 0-LLM 自动切换至次近 `1号充电桩 CH-01`，`39.02 m` 误差 **`0.0785 m`**）；<br>2) 行进中注入穿行行人，触发 **`3` 次 `YIELD_WAIT` 让行（累计 `2.2 s`，最小安全净距 `2.052 m`，零碰撞）** 并自动恢复，且 `scene_graph.json` 零污染；<br>3) `"巡检外场所有消防栓"`（`resolved_set` 拓扑排序 `37.65 m` 巡检三座消防栓，误差 **`0.0199 m / 0.0502 m / 0.1425 m`**）；<br>4) `"去消防栓"` 歧义零误动作拦截（`BLOCKED`，位移 **`0.0000 m`**）；<br>5) `"前往CH-02充电桩"` OCR 精确消歧（`12.78 m` 误差 **`0.0721 m`**）；双进程全栈峰值 RSS 仅 **`142.59 MiB`**（C++ `36.27 MiB` + Python `106.32 MiB`） | `tests/system/real_field_las_semantic_nl_sim.py` | **已通过** · [summary.json](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/summary.json) |
| AC-4 | **完整仿真过程 3D 真彩点云视频与 2D 语义拓扑视频录制及目视核验** | 生成 1600×900 H.264 20fps 双视频：`3D 真彩点云视频`（`sdd082-outdoor-semantic-mapping-and-nl-nav-3d-rgb.mp4`，`96.5 s / 1,930 帧 / 73.88 MB`，`3,062,077` 真实 LAS 点，含实时 3D 语义浮标、穿行行人 3D 模型、局部避障小地图与 0-LLM 解析 HUD）与 `2D 语义拓扑视频`（`95.5 s / 1,910 帧 / 4.14 MB`），并完成 4 张关键帧目视核查 | `tests/system/render_sdd082_semantic_videos.py` | **已通过** · [3D RGB 全景关键帧](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/sdd082-3d-rgb-cover.png) · [3D 行人让行关键帧](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/sdd082-3d-rgb-phase2-yield.png) · [2D 语义视频](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/sdd082-outdoor-semantic-mapping-and-nl-nav-2d.mp4) · [video-manifest.json](../../artifacts/verification/sdd082-outdoor-semantic-nl-20261204/video-manifest.json) |

---

## 迁移与回退

- `resolve_place` 仅在请求显式传入 `scene_graph` 或 `use_scene_graph=True` 时启用多实例场景图消歧；旧版本未发布 `scene_graph.json` 的历史地图自动沿用原有平铺精确匹配逻辑，零回归风险。
- `POST /scene-availability` 仅维护内存运行态占用集合，重启或提交空列表即清空；可随时通过 `git revert` 回退至 `SDD-079/080` 基线。

---

## 变更记录

- **2026-12-04（初稿）**：立项 SDD-082，定义真实外场 LAS 自主语义建图、自然语言场景图导航与局部动态避障闭环契约及视频验收标准。
- **2026-12-04（验收通过）**：
  - **路径**：`edge_contracts/scene_graph.py`、`exploration/survey_semantic.py`、`exploration/survey_session.py`、`exploration/survey_service.py`、`plugins/skills/semantic-navigation.skill.json`、`tests/test_outdoor_semantic_scene_navigation.py`、`tests/system/real_field_las_semantic_nl_sim.py`、`tests/system/render_sdd082_semantic_videos.py`；
  - **复测与结果**：单元测试 `12/12` 通过；受限 Docker 真实外场 `11.29 GB` LAS 5 阶段闭环仿真退出码 `0`（自主语义建图 `11/11` 静态设施 / `4` 分区 / `0` 动态污染，自然语言泛指切换误差 `0.0785 m`、穿行行人 `YIELD_WAIT` 让行 `3` 次最小净距 `2.052 m`、批量 3 消防栓巡检误差 `0.020–0.143 m`、歧义拦截 `0.000 m`、OCR 精确导航误差 `0.0721 m`，全栈峰值 RSS `142.59 MiB`）；3D 真彩点云（`96.5 s`）与 2D 语义拓扑（`95.5 s`）双视频录制并抽帧核查通过；
  - **待验范围**：在物理 Jetson Orin NX 实车外场实跑物理 Livox + D435 + 视觉检测器接入真实相机帧完成实景语义建图。
