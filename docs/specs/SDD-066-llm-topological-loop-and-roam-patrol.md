# SDD-066 基于统一拓扑场景图的 LLM 环路/遍历推理与 ROAM 自主巡检闭环

## 背景与价值

在 `SDD-061`（ROAM 四通道单调语义代价）、`SDD-064`（全校 `776.8 m` 走廊分段接力与双模底盘）与 `SDD-065`（实车 `FAST-LIVO2` + 单天线 `RTK` 室内外统一 `map (ENU)` 建图与在线消漂）落地后，底层已经具备“给定有序航点即可沿 2.5D 语义走廊自主避障到达”的完整能力。但面对诸如 **“绕着教学楼转一圈再回门厅”**、**“逆时针绕八道运动场跑一圈”**、**“把前广场园区所有站点遍历巡检一遍”** 等高层空间关系指令时，系统仍缺少连接自然语言意图与底层 ROAM 走廊接力的**拓扑空间推理层**：

1. **直接让 LLM 生成浮点轨迹坐标不可行**：大语言模型直接输出 `(x, y)` 或 `(lat, lon)` 连续轨迹易产生穿墙、切角撞花坛、忽略底盘 `steppable` 台阶门限及长程首尾不闭合等几何幻觉，且违背本系统 DSH（Deterministic Safety Harness）“AI 负责高层语义/拓扑编排，确定性算法独占几何轨迹与运动安全”的核心架构。
2. **原有路网仅表达树状折线，缺少建筑外围闭合环路与区域归属语义**：原有校园路网尚未声明建筑/设施结构体（`structures`，如 `教学楼`、`八道运动场`、`前广场园区`）及其外围可通行闭环边，规划器无法判别一条节点序列是否真正包围目标建筑（环绕数 / 有向面积）以及顺/逆时针方向是否正确，也无法在环路断开时提前零误动作上报。
3. **需要将云/边大模型（`model-provider` DeepSeek / 本地 Ollama Qwen）与确定性图论校验器深度结合**：既发挥 LLM 对模糊空间指代、方向约束与遍历意图的理解优势，又由确定性拓扑校验器强制验证**节点存在性、`steppable` 地形可达性、环绕闭合性（绕心有向环绕角 `|Δθ| ≥ 1.75π` 与非零包围面积）及断环零误动作拦截**。

本次交付构建**“统一室内外拓扑场景图（`walk_graph + structures`）→ LLM 拓扑环路/遍历规划（`planning.topological_patrol`）→ DSH 几何环绕与地形门禁核验 → ROAM 2.5D 走廊接力自主执行”**全链路能力，并在校园 Gazebo 中接入真实云端大模型（`model-provider` `deepseek-flash`）完成绕教学楼整圈返回室内门厅与绕八道运动场跑圈的实跑闭环验证。多楼层电梯交互不在本次范围。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 新增拓扑环路与区域遍历规划模块 `navigation/topological_patrol.py`，接入既有只读服务进程 `exploration/survey_providers.py`（新增 `planning.topological_patrol` 端点与 `sdd058.topology` `v1.0.0` 描述符），复用 `model_provider`（`SDD-021`）调用云端 `deepseek-flash` 或本地 `qwen`，并在 `exploration/survey_session.py`、`agent/planning.py`（`navigate_survey_place` `v5`）与前端 `console/web/exploration-mission.js` 上做兼容扩展。 |
| Definition | 1) **拓扑场景结构契约（`structures`）**：在 `walk_graph` 之上声明建筑/设施/园区实体（`id`, `name`, `aliases`, `kind`, `center`, `bounds`, `perimeter_nodes` / `coverage_nodes`），与室内外节点、边（含 `surface`, `width_m`, `steppable`）共同处于同一 `map (ENU)` 坐标系。<br>2) **LLM 拓扑推理输入输出契约**：向模型仅提供有界结构化拓扑摘要（建筑中心与外围候选节点、连通边、当前机体最近节点、底盘 `min_steppable`），模型严格按 JSON Schema 输出 `{"intent": "perimeter_loop|zone_coverage|blocked_topology", "target_structure": "...", "winding": "clockwise|counter_clockwise|auto", "ordered_nodes": [...], "return_to_origin": bool, "rationale": "..."}`，**严禁模型直接输出生造坐标**。<br>3) **DSH 环绕闭合与可达性硬校验**：对 `perimeter_loop` 校验所有相邻节点在 `steppable >= min_steppable` 子图上连通、首尾形成闭合环、相对 `target_structure.center` 的累积有向环绕角 `|ΣΔθ| ≥ 1.75π` 且多边形有向面积符号严格匹配 `clockwise`（`< 0`）/ `counter_clockwise`（`> 0`）；若物理路网围绕该建筑存在断头缺口无法成环，则强制输出 `topology_loop_disconnected` 零误动作拦截。<br>4) **ROAM 自主执行契约**：核验通过的拓扑节点序列（支持最多 `24` 个环路/遍历锚点）自动展开为 `survey-session` 的 `relay_queue`，每段实时加载 `0.10–0.15 m` 四通道 ROAM 语义子图（`risk / traversable / preferred / steppable`）与滚动激光避障自主完成闭环。 |
| Provider | `survey-readonly`（提供 `planning.topological_patrol` 服务，内部可选调用 `model-provider` 并在模型离线或返回不合规序列时审计/拦截或按配置启用确定性图论求解器）、`model-provider`（隔离持有云端 DeepSeek 密钥或路由本地 Ollama）、`survey-maps`（提供含教学楼外围环线、八道运动场 400m 椭圆跑道环线及前广场园区的全校拓扑图）。 |
| Consumer | `agent`（识别环绕/巡圈/区域遍历自然语言指令并绑定 `navigate_survey_place` `v5`）、`survey-session`（编排闭环航段、跟踪环绕进度与回执）、`console`（展示模型推理依据 `rationale`、顺/逆时针环绕方向、包围面积与打卡进度）。 |
| 状态所有者 | `edge_core` / `edge_gateway` 独占物理底盘控制权；`survey-session` 持有环路巡检状态机；`model-provider` 独占模型路由与审计日志。 |
| 上下文与证据 | 任务收据与前端状态完整记录 `topology_plan`（含 `engine`: `deepseek-flash` / `deterministic_graph`、`intent`、`winding`、`enclosed_area_m2`、`winding_deg`、`ordered_nodes` 与中文 `rationale`）。严禁泄露 API 密钥。 |
| 宿主变更 | `agent/planning.py` 增加环绕/遍历句式路由至 `navigate_survey_place`（`v5`），旧单点、多站点与经纬度指令 100% 兼容。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 默认未配置 `EDGE_TOPOLOGY_LLM_URL` 时，`planning.topological_patrol` 自动使用确定性有向环绕图论求解器（零网络依赖）；挂载 `model-provider` 后自动优先使用受管 LLM 推理并经同一 DSH 几何环绕核验器把关 | 不影响在途任务 | `sdd058.topology` `v1.0.0` 绑定摘要写入任务 `bindings` |
| 环路断开 / 地形越界（如某侧为高台阶或断头路） | 校验器判定无合法包围闭环（`|ΣΔθ| < 1.75π`），零误动作返回 `BLOCKED`（`topology_loop_disconnected`） | 无关任务正常执行 | 前端 `#boundary-panel` 直观展示缺口原因与折返巡检替代指令 |
| LLM 超时 / 输出违反环绕方向或连通性 | 若 LLM 输出方向相反或漏点，DSH 校验器拒绝未核验序列；可按站点策略回退确定性图论最优环路并在 `engine` 字段如实标注 `fallback_from_llm` | 已核验在途走廊段继续由 `edge_core` 完成 | 杜绝模型幻觉直接驱动车体 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 拓扑环路与遍历推理及 DSH 环绕核验白盒测试（顺时针 vs 逆时针绕教学楼/运动场、区域全覆盖 TSP、LLM 幻觉穿墙/逆向纠偏、断头路塔楼无法成环拦截、轮/足 `steppable` 断环差异） | 顺/逆时针有向面积符号与 `|ΣΔθ| ≥ 315°` 严格成立；LLM 返回非法节点或假往返折线被拦截；断头建筑返回 `topology_loop_disconnected` | `tests/test_topological_patrol.py` | **已通过**（`4/4` 用例全绿，覆盖 JSON Schema 词表兼容、顺/逆时针环绕角 `±360.0°`、往返假环 `0°` 拦截与轮/足 `curb_step` 差异） |
| AC-2 | 真实云端 LLM（`model-provider` `deepseek-flash`）拓扑推理集成契约测试 | 输入自然语言“顺时针绕着教学楼转一圈再回教学楼门厅”与“逆时针绕八道运动场跑一圈”，真实模型返回合法拓扑节点环路并通过 DSH 环绕几何核验，记录 `deepseek-flash` 来源与中文推理说明 | `tests/test_topological_patrol.py` + 实时 `model-provider` 对账 | **已通过**（真实 `deepseek-flash` 完成四类指令规划并全部通过 DSH 环绕核验，见 [`deepseek-topology-contracts.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/deepseek-topology-contracts.json)） |
| AC-3 | 校园 Gazebo 实跑闭环一：**真实 LLM + ROAM 自主绕教学楼整圈并返回室内门厅**（指令：`从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅`，全程约 `186 m`） + **断环建筑零误动作边界拦截**（`绕着东门街区塔楼转一圈`） | 断环请求 `0.00 m` 拦截上报；绕教学楼任务由 `deepseek-flash` 生成闭环节点序列，小车从 `(0,0)` 室内穿门而出，沿东、南、西、北四侧完整包围教学楼一周（`Δθ = -360.0°`）后穿门回到 `(0,0)` 停稳（`SUCCEEDED`，真值误差 `≤ 0.12 m`，零碰撞） | 校园 Gazebo 实跑 + 独立世界真值见证 + 多视角录像 | **已通过**（断环塔楼 `0.00 m` `BLOCKED`；绕教学楼 `10/10` 站 `SUCCEEDED`、实走 `185.82 m`、消除 `4.221 m` 注入漂移、室内 `INDOOR_LIVO_HOLD` 终点世界真值误差 **`0.111 m`**，见 [`teaching-loop-showcase.mp4`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/teaching-loop-showcase.mp4) 与 [`summary.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/summary.json)） |
| AC-4 | 校园 Gazebo 实跑闭环二：**真实 LLM + ROAM 绕八道运动场 400m 跑道巡圈**（指令：`逆时针绕着八道运动场跑一圈`，全程约 `435 m` 椭圆闭环） | `deepseek-flash` 识别运动场结构并输出逆时针跑道节点环，ROAM 走廊接力沿椭圆弯道与直道完成 360° 闭环回到运动场入口（`SUCCEEDED`，零碰撞），前端实时展示 LLM 推理依据与环路进度 | 校园 Gazebo 实跑 + 独立世界真值见证 | **已通过**（`14/14` 站、`80` 段走廊接力、实走 `435.83 m` `SUCCEEDED`，`RTK_FIXED` 在线消除 `8.889 m` 累积漂移，终点世界真值误差 **`0.223 m`**，见 [`stadium-loop-showcase.mp4`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/stadium-loop-showcase.mp4)） |
| AC-5 | 原有消费者与门禁兼容回归 | `repository`、`planner` 套件、前端测试、`check_sdd.py --base main` 与 `git diff --check` 零错误通过，仓库零密钥残留 | `tests/system_suite.py --stages repository planner` | **已通过**（见 [测试报告](../testing/llm-topological-patrol.md)） |

## 迁移与回退

- **启用 LLM 拓扑环路推理**：通过 `compose/campus-llm-patrol.yaml` 叠加挂载 `model-provider`（可选接入 `compose/model-provider-cloud.yaml` 使用宿主私有 DeepSeek 密钥，或使用本地 Ollama，或无模型时自动运行确定性图论环路求解器）。
- **回退入口**：撤下 `compose/campus-llm-patrol.yaml` 即可退回 `SDD-064`/`SDD-065` 模式，既有单点、多站点及经纬度契约完全不变。

## 变更记录

- **2026-11-27（设计立项）**：结合用户“绕公司/大楼转一圈、全区域遍历巡检”场景与已完成的 ROAM 四通道走廊接力底座，确立“统一室内外拓扑场景图 + LLM 节点序列推理 + DSH 有向环绕几何核验 + ROAM 自主执行”的 `SDD-066` 规格与 `AC-1`–`AC-5`。
- **2026-11-27（实现与校园 Gazebo 全闭环验收）**：
  - **路径**：新增 `navigation/topological_patrol.py`、`scene/campus_large/navigation/runtime/sdd058.topology.json`、`compose/campus-llm-patrol.yaml`、`tests/test_topological_patrol.py`、`docs/testing/llm-topological-patrol.md`；扩展 `exploration/survey_providers.py`、`exploration/survey_session.py`、`agent/planning.py`、`scene/campus_large/navigation/tools/navigate-survey-place.json`（`v5`）、`scene/campus_large/navigation/campus-full-tour.json`、`scene/campus_large/navigation/campus-full-site.yaml`、`tests/system/campus_walk_grid.py`、`tests/system/campus_dynamic_map.py`、`tests/system/campus_dynamic_fixture.py`、`console/web/exploration-mission.js`、`compose/campus-core.yaml`、`compose/README.md` 与 `tests/test_selection.py`。
  - **复测命令**：`python -m unittest -v tests/test_topological_patrol.py`、`python tests/system_suite.py --stages repository planner`、`node --test tests/map_semantic_workbench.test.mjs`、`python scripts/check_sdd.py --base main`、`git diff --check`，以及 `campus-sdd066` 隔离 Gazebo + `FAST-LIVO2/RTK` + `deepseek-flash` 全栈实跑录制。
  - **结果**：全部测试通过；Gazebo 实跑验证了东门街区塔楼断环 `0.00 m` 拦截、顺时针绕教学楼 `185.82 m` 返回室内门厅（世界真值误差 `0.111 m`）与逆时针绕八道运动场 `435.83 m` 椭圆跑圈（消除 `8.889 m` 漂移，世界真值误差 `0.223 m`），原件归档于 `artifacts/verification/sdd066-llm-topological-patrol-20261127/`。
  - **待验范围**：实车 `LingAo Vehicle-1`（Jetson Orin NX `192.168.0.144`）户外园区 `FAST-LIVO2` 建图后的现场跑圈部署，以及跨楼层电梯交互（不在本次规格范围）。
- **2026-11-28（全仓架构图与导航核心文档同步）**：
  - **路径**：更新 [`README.md`](../../README.md)、[`docs/README.md`](../README.md)、[`docs/architecture/core-architecture.svg`](../architecture/core-architecture.svg)、[`navigation/README.md`](../../navigation/README.md)、[`perception/README.md`](../../perception/README.md)、[`scene/campus_large/README.md`](../../scene/campus_large/README.md)；新增 [`docs/architecture/navigation-architecture.svg`](../architecture/navigation-architecture.svg)、[`docs/architecture/navigation-core.md`](../architecture/navigation-core.md) 与 [`exploration/README.md`](../../exploration/README.md)，无运行代码变更。
  - **复测命令**：`python tests/document_contract.py -v`、`python tests/repository_contract.py -v`、`python scripts/check_sdd.py --base main`、`git diff --check`。
