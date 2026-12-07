# SDD-079 全局层级语义场景图与局部实时避障感知双层解耦架构

## 背景与价值

- **当前版本与瓶颈**：
  1. **全局地图语义层大场地受限**：现行 [survey_semantic.py](../../exploration/survey_semantic.py) 对同名 `label` 只要在不同位置聚出 `len(clusters) != 1` 即直接判 `ambiguous_location`（停留在 `proposed` 无法入图），且 [survey_providers.py](../../exploration/survey_providers.py) 硬限制单张地图 `markers ≤ 128`；面对大园区/厂房内大量同类重复语义（如 20 个充电桩、30 间会议室、50 个消防栓），系统无法按“楼宇 → 楼层 → 区域 → 实例（OCR/属性）”组织，也无法区分**可替代资源（自动选拓扑最近）**、**唯一指代目标（Top-K 消歧）**与**批量巡检目标（集合输出）**。
  2. **全局持久化语义与局部实时避障感知缺少硬隔离边界**：自主建图与巡航期间，实时感知到的动态目标（行人、推车、临时箱子）与非几何/高风险局部危险（玻璃门、湿滑地面、低矮近距移动簇）需要**毫秒/秒级局部避障响应**（礼让驻车 `YIELD_WAIT`、绕行 `REPLAN_AROUND` 或紧急制动 `EMERGENCY_STOP`），但**严禁写入全局持久化地图**污染长期资产；反之，静态设施（充电桩、门牌、消防栓、出入口）才应经多视角核验写入全局场景图。
  3. **低频语义感知必须严守 SDD-078 零高频 Python 红线**：新增局部语义/动态避障感知插件不得订阅 `30 Hz` 原始 RGB/Depth 或 `519 KB` 原始点云，仅消费低频 `/dev/shm` 预览快照或 `/scan` 摘要。
- **本次交付**：
  1. 在 `edge_contracts/`（纯标准库，严守单向导入红线）新增 [scene_graph.py](../../edge_contracts/scene_graph.py) 与 [local_perception.py](../../edge_contracts/local_perception.py)，建立 **全局层级语义场景图（`Zone → Entity Instance`）** 与 **短 TTL 局部避障感知层（`LocalDynamicObstacleLayer` + 确定性激光聚类动目标追踪 + 单调风险融合）** 的标准契约。
  2. 升级 [survey_semantic.py](../../exploration/survey_semantic.py) 与 [survey_providers.py](../../exploration/survey_providers.py)：100% 兼容既有 `assess_semantics` / `resolve_place` / `MapStore` 契约，新增多实例静态场景图构建（硬拦截动态瞬态类别）、`≤ 2048` 实体容量、`scene_graph.json` 伴随落盘、以及四级漏斗确定性自然语言检索器（`resolve_scene_query`：0-LLM 覆盖绝大多数查询，仅在复杂口语约束抽取或 Top-8 模糊重排时才允许可选接入 LLM）。
  3. 新增可热插拔低频感知与语义分流插件 [perception/semantic_local_bridge.py](../../perception/semantic_local_bridge.py)：只读低频 `/dev/shm` 预览 + `/scan` 摘要，自带零外部依赖的确定性激光动目标追踪器，同时开放 `VisualDetectorBackend` 扩展口用于热挂载本地 ONNX/TensorRT 检测、OCR 或关键帧 VLM 后端；输出严格分流为短 TTL 局部避障话题 `/edge/perception/local_obstacles` 与静态全局语义观测 `/edge/semantic/observation`。
- **明确不解决**：本次不在车端预装大型神经网络权重或训练流程（检测/OCR/VLM 权重通过 `VisualDetectorBackend` 插件按现场算力热挂载），也不替代底层 C++20 `edge_gateway` 的物理碰撞硬防线。

## 设计与契约

### 确定性优先与 LLM 必要性边界

- **0-LLM 确定性主路径**：静态/动态语义分流、多视角 3D 聚类核验、可达停靠位 BFS 反推、激光聚类动目标速度/TTC 估计、局部避障动作决策（`CLEAR`/`YIELD_WAIT`/`REPLAN_AROUND`/`EMERGENCY_STOP`）、局部单调代价融合、全局场景图倒排索引/空间范围/OCR 编号/拓扑最短路重排以及可替代目标最近选择/被占自动回退，**100% 由确定性代码实现，执行环路零 LLM 调用**。
- **仅在必要时允许 LLM 介入及降级路径**：仅当用户输入自由口语包含复杂属性/历史模糊描述（如“上次有绿植旁边那个靠窗会议室”）时，可将确定性索引剪枝后的 **Top-8 候选摘要**送 LLM 做语义重排或意图槽位抽取；若 LLM 离线/超时，确定性检索器直接按规则返回唯一命中或带区域/距离/证据摘要的消歧候选卡片（零误动作）。

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用现有 `edge_contracts/` 公共契约、`exploration/survey_providers.py`（`/semantic`、`/resolve`、`/publish`、`/load` 及新增 `/scene-query`）与 ROS 2 话题 `/edge/semantic/observation`、`/edge/perception/local_obstacles`；不新建平行插件框架 |
| Definition | 1) `edge_contracts/scene_graph.py`：`ZoneNode`、`EntityInstance`、`HierarchicalSceneGraph`、`SceneQuery`、`DYNAMIC_TRANSIENT_CATEGORIES`、`FUNGIBLE_CATEGORIES`、`resolve_scene_query()`。<br>2) `edge_contracts/local_perception.py`：`LocalObstacle`、`LaserClusterTracker`、`LocalObstacleLayer`（短 TTL 默认 `2.0 s`）、`evaluate_local_avoidance()`、`apply_local_obstacles_to_risk_grid()`（单调只增不减）。<br>3) `perception/semantic_local_bridge.py`：`VisualDetectorBackend` 插件协议与 `SemanticObservationRouter`（确定性分流动态避障 vs 静态入图）。 |
| Provider | `exploration/survey_semantic.py`、`exploration/survey_providers.py`（`survey-providers` 语义与地图存储服务）与独立可热插拔节点 `perception/semantic_local_bridge.py` |
| Consumer | `agent` / `exploration/survey_session.py`（消费 `/resolve` 与 `/scene-query` 获取唯一目标、自动回退备选或巡检集合）、`exploration/survey_route.py` / 局部控制器（消费 `/edge/perception/local_obstacles` 的单调风险增量与避障建议）、`console`（展示实时局部动态障碍与全局层级地标消歧卡片） |
| 状态所有者 | 全局 `scene_graph.json` 与 `semantic` 由 `MapStore` 在发布不可变地图版本时独占写入；短 TTL 局部障碍状态由 `LocalObstacleLayer` 在内存中独占维护，绝不持久化进全局地图 |
| 上下文与证据 | 全局每个 `EntityInstance` 保留 `observations`、`evidence_ref`（SHA-256）、`stamp_s`、`parent_zone_id` 与可达 `entrance_pose`；局部每个 `LocalObstacle` 保留 `track_id`、`stamp_s`、`ttl_s`、`velocity_mps`、`source_kind`，超 TTL 自动失效清零 |
| 宿主变更 | 仅在 `exploration/survey_providers.py` 增加可选 `/scene-query` 端点与 `scene_graph` 伴随文件支持，并将单图语义上限由 `128` 放宽至 `2048`；所有旧参数与旧请求格式 100% 向后兼容 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 启动 `semantic_local_bridge` 后按 `1–2 Hz` 只读消费 `/dev/shm` 预览与 `/scan` 摘要，向 `/edge/perception/local_obstacles` 与 `/edge/semantic/observation` 输出 | 不影响 `core`/`gateway`/`edge_perception` 在途运动与建图 | 零 30 Hz 裸流订阅；内存跟踪表有界（`≤ 64` 局部目标） |
| 依赖缺失 / 冲突 / 断连 | 若无视觉后端（`VisualDetectorBackend` 未挂载），仍由纯确定性 `LaserClusterTracker` 提供 100% 本地动/静态障碍跟踪；若 `/dev/shm` 预览缺失，局部避障自动退化至纯几何 `/scan` | 底层 C++20 `edge_perception` + `edge_gateway` 几何避障全程独立保底 | 明确记录 `visual_backend: "none"` 与缺失原因，不伪造识别结果 |
| draining / 卸载 | 停掉 `semantic_local_bridge` 后，下游消费方在 `ttl_s = 2.0 s` 后自动清空全部局部动态语义，退回纯几何占据栅格 | 在途导航保持几何安全不中断 | 无持久化写操作，零残留幽灵障碍 |
| 换版 / 旧 binding | 旧版地图无 `scene_graph.json` 时，`resolve_scene_query` 自动从扁平 `semantic` 列表即时投影为兼容场景图，旧版 `/resolve` 与 `/semantic` 契约零破坏 | 已发布不可变地图版本哈希不变 | 版本摘要与 `map_ref.revision` 全程绑定 |
| 现场目标被占用 / 动态突变 | 若首选可替代目标（如最近充电桩）现场被占用，调用方将其 `entity_id` 加入 `unavailable_entity_ids` 重查，确定性 0-LLM 秒切拓扑第 2 近目标 | 局部动态障碍触发 `YIELD_WAIT` / `REPLAN_AROUND` 时不向全局图写障碍 | 返回完整 `fallback_candidates` 与被跳过的 `skipped_unavailable_ids` 审计轨迹 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 大场地含 `> 150` 实体（20 个充电桩、30 间会议室、20 个消防栓、85 个货架，分布在多楼层/多区域）+ 混入行人/推车/临时箱子动态观测 | 动态瞬态观测被全局建图 **100% 硬拦截**（零污染全局图）；同类静态多实例全部合法晋升 `confirmed` 并按 `zone → entity` 层级建立场景图与独立 `entrance_pose` | `tests/test_scene_graph_and_local_perception.py::test_ac1_large_facility_multi_instance_and_dynamic_hard_rejection` | **通过**：155 个静态实例全部 `confirmed` 并自动按多边形归属至 `A栋-1F` / `B栋-2F`，8 条动态瞬态观测（4 类 × 2 视角）100% 写入 `rejected_dynamic`、零渗入全局场景图 |
| AC-2 | 自然语言检索四类场景：1）可替代资源“帮我去充电桩”（含首选被占回退第 2 近）；2）唯一指代“去会议室”（多候选消歧 vs `去A302会议室` / `去三楼靠窗的会议室` 精准命中）；3）批量任务“巡检二楼所有消防栓”；4）拓扑距离（5 m）与隔墙直线距离（2 m，拓扑 40+ m）相反时的选点 | 1）自动按 `walk_graph` 真实拓扑距离选最近可用桩，首选不可用时 0-LLM 自动切换第 2 近；2）多候选返回 `ambiguous` + Top-8 带区域/距离摘要，加编号或属性唯一命中；3）返回完整 `resolved_set`；4）严格按拓扑路网距离而非直线距离排序 | `tests/test_scene_graph_and_local_perception.py::test_ac2_four_stage_nl_resolution_topo_distance_fallback_and_disambiguation` | **通过**：`llm_used=False`，隔墙假近点（直线 2 m / 拓扑 >40 m）被正确排后；`poi-dock-a` 被占后 0-LLM 秒切 `poi-dock-b`；`去会议室` 返回 `ambiguous`（2 候选）；`去A302会议室` 与 `去三楼靠窗的会议室` 唯一命中；`巡检二楼所有消防栓` 返回 `resolved_set`（2 个） |
| AC-3 | 局部避障感知：1）激光连续 4 帧迎面行人（`-0.8 m/s`）+ 静止箱子；2）视觉插件上报玻璃门 `glass_door`（`risk=0.98`）；3）超 TTL 后断流；4）尝试用 `risk=0.0` 覆盖几何占据格（`cells=100`） | 1）准确区分 `dynamic_moving`（给 `YIELD_WAIT` 与 TTC `< 3 s`）和 `static_obstacle`；2）玻璃门单调抬高局部 `risk`；3）超 TTL 自动归零为 `CLEAR` 不留幽灵障碍；4）几何占据格无条件维持 `risk=1.0`（单调安全铁律） | `tests/test_scene_graph_and_local_perception.py::test_ac3_local_obstacle_tracking_glass_hazard_ttl_and_monotonic_safety` | **通过**：动/静态簇分离准确（实测 `vx < -0.50 m/s`）、输出 `YIELD_WAIT` 与 `min_ttc_s < 3.0`、`persist_to_global_map=False`；玻璃门单调抬高至 `0.98`；几何墙格锁死 `1.0`；超 TTL 后清零恢复 `CLEAR` |
| AC-4 | 语义分流路由 + `MapStore` 伴随发布/加载 + 旧契约回归 | `SemanticObservationRouter` 将行人/玻璃门仅路由至局部层、将静态设施路由至全局图；`MapStore.publish/load` 持久化校验 `scene_graph.json` 且拒绝直接发布动态实体；既有契约与包边界 100% 通过 | `tests/test_scene_graph_and_local_perception.py` + `tests/test_package_boundaries.py` + `tests/test_selection.py` + `tests/test_cockpit_and_local_fusion.py` + `tests/test_topological_patrol.py` + `tests/test_fastlivo2_rtk_fusion.py` + `tests/repository_contract.py` | **通过**：51/51 单元测试 + 6/6 仓库契约全绿，`SDD check passed.`、`git diff --check` 退出码 0 |

## 迁移与回退

- **迁移**：新增模块与可选端点默认向后兼容；现有 `survey-providers` 容器升级代码后即可同时服务旧 `/semantic`、`/resolve` 及新 `/scene-query` 与 `scene_graph.json`；独立低频插件 `perception/semantic_local_bridge.py` 按需启停，零影响既有感知与控制容器。
- **回退**：停用 `semantic_local_bridge` 或不传 `multi_instance`/`scene_graph` 字段即可完全退回原有扁平语义与纯几何避障行为，无需迁移已发布历史地图数据。

## 变更记录

- **2026-12-04（SDD-079 立项与首期闭环实现）**：
  - 变更路径：`edge_contracts/scene_graph.py`、`edge_contracts/local_perception.py`、`exploration/survey_semantic.py`、`exploration/survey_providers.py`、`perception/semantic_local_bridge.py`、`tests/test_scene_graph_and_local_perception.py`。
  - 复测命令：`python -m unittest tests/test_scene_graph_and_local_perception.py tests/test_package_boundaries.py tests/test_selection.py tests/test_cockpit_and_local_fusion.py tests/test_topological_patrol.py tests/test_fastlivo2_rtk_fusion.py -v`、`python tests/repository_contract.py`、`python scripts/check_sdd.py --base HEAD`、`git diff --check`。
  - 实测结果：全部 AC-1..AC-4 及回归用例全绿（修复中文语境下 `_OCR_RE` 的 `\b` 边界匹配问题）。
  - 待验范围：板端热插拔部署 `survey-providers`（`/scene-query`）与 `perception/semantic_local_bridge.py`、接入具体本地 TensorRT YOLO/PaddleOCR 权重实现 `VisualDetectorBackend`、以及实车行驶中遇真实行人与玻璃门的局部避障实测。
