# LLM 拓扑场景图环路/遍历推理与 ROAM 自主巡检实测报告（SDD-066）

本报告记录 [SDD-066](../specs/SDD-066-llm-topological-loop-and-roam-patrol.md) 在单元测试、真实云端 `deepseek-flash` 模型契约核验以及大型校园 Gazebo（叠加 `FAST-LIVO2 + 单天线 RTK` 双帧在线消漂与四通道 `ROAM` 走廊接力）全链路闭环实测结果。

## 1. 架构分工（为什么不让 LLM 直接画浮点坐标轨迹）

| 层级 | 负责模块 | 输入 | 输出与硬门禁 |
|---|---|---|---|
| **高层拓扑空间推理层** | `navigation/topological_patrol.py` + `model-provider` (`deepseek-flash` / 本地 `qwen`) | 自然语言指令 + 统一室内外拓扑场景图（`walk_graph + structures`） | 仅允许输出已登记拓扑节点 ID 序列（`ordered_nodes`）与环绕意图（`perimeter_loop / zone_coverage / blocked_topology`），**严禁生造连续 `(x, y)` 坐标** |
| **DSH 几何环绕与地形核验层** | `verify_topological_plan` | 候选节点序列 + 底盘 `min_steppable` + 建筑中心 `center` | 强制核验相邻节点在 `steppable >= min_steppable` 子图连通、提取简单闭合环并验证有向环绕角 `|ΣΔθ| ≥ 315°` 与有向面积符号（顺时针 `< 0`，逆时针 `> 0`）；断环建筑强制 `0.00 m` 零误动作上报 `topology_loop_disconnected` |
| **ROAM 语义走廊接力与运动控制层** | `exploration/survey_session.py` + `survey-route` + `rtk-livo-bridge` + C++ `edge_core / edge_gateway` | 已核验拓扑锚点序列 + `T_map_odom` 实时对齐 + 滚动激光 | 按 `≤ 17 m` 分段动态加载 `0.10–0.15 m` 四通道 ROAM 语义子图（`risk / traversable / preferred / steppable`），经包络扫掠与 TTC 门禁连续跟踪到达 |

## 2. 验收项与实测证据总览

| AC | 验证场景 | 实测关键指标 | 归档原件链接 |
|---|---|---|---|
| **AC-1** | 白盒拓扑环路、区域覆盖、幻觉拦截与轮/足 `steppable` 差异测试 | 顺/逆时针有向环绕角 `±360.0°` 严格区分；往返折线（`0°` / `0 m²`）、虚构节点与反向序列 100% 拦截；北侧 `curb_step` 对轮式（`0.70`）阻断、对四足（`0.35`）放行 | [`tests/test_topological_patrol.py`](../../tests/test_topological_patrol.py) |
| **AC-2** | 真实云端 `deepseek-flash` 四类拓扑指令契约核验 | 断头塔楼返回 `blocked_topology`；顺时针绕教学楼返回 `-360.0°`（`1,426.45 m²`）；逆时针绕八道运动场返回 `+360.0°`（`11,828.05 m²`）；前广场园区返回 5 站覆盖，`llm_verified=true` | [`deepseek-topology-contracts.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/deepseek-topology-contracts.json) |
| **AC-3a** | Gazebo 断环建筑零误动作拦截：`绕着东门街区塔楼转一圈` | `status=BLOCKED`，`boundary_kind=topology_loop_disconnected`，车体实走 **`0.00 m`**，前端 `#boundary-panel` 直观展示断环原因与替代巡检指令 | [`01-deadend-tower-boundary.png`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/01-deadend-tower-boundary.png) · [`promo-manifest-teaching.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/promo-manifest-teaching.json) |
| **AC-3b** | Gazebo 室内外闭环：`从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅` | `status=SUCCEEDED`，`10/10` 锚点核验到点，`34` 段 ROAM 走廊接力，实走 **`185.82 m`**；在线消除 **`4.221 m`** 注入里程计漂移，重返无 GPS 室内门厅切换 `INDOOR_LIVO_HOLD`，终点世界真值 `(-0.0740, 0.0826) m`（误差 **`0.111 m`**，零碰撞） | [`teaching-loop-showcase.mp4`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/teaching-loop-showcase.mp4) · [`04-teaching-loop-arrived.png`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/04-teaching-loop-arrived.png) · [`truth-witness-summary.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/truth-witness-summary.json) |
| **AC-4** | Gazebo 运动场跑圈闭环：`逆时针绕着八道运动场跑一圈` | `status=SUCCEEDED`，`14/14` 跑道弯/直道锚点核验到点，`80` 段 ROAM 走廊接力，实走 **`435.83 m`**；`RTK_FIXED` 在线消除 **`8.889 m`** 累积漂移，终点回到运动场入口 `(-218.2586, 17.3121) m`（世界真值误差 **`0.223 m`**，消漂率 **`97.5%`**，零碰撞） | [`stadium-loop-showcase.mp4`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/stadium-loop-showcase.mp4) · [`05-stadium-loop-arrived.png`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/05-stadium-loop-arrived.png) · [`promo-manifest-stadium.json`](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/promo-manifest-stadium.json) |

## 3. 实跑过程中的真实物理发现与安全见证

在首轮绕教学楼测试行驶至北侧 `(-29.76, 12.53) m`（已完成 6/10 站、实走 `118.45 m`）时，车载仿真三维激光实时探测到 `delft_surveyed_site`（荷兰代尔夫特 `3DBAG` 实测三维建筑网格 `buildings.obj`）在 `x ∈ [-26.5, -21.2], y ∈ [10.4, 14.6]` 处存在一座附属小楼，DSH 局部走廊安全门禁立即在 `3.2 m` 安全距离处触发零碰撞刹停并上报边界面板。随后对全图 `2,780` 个 `buildings.obj` 建筑三角面与 `303` 个碰撞体完成净空扫描，将教学楼北侧步道对齐至 `y = 17.5 m` 真实开阔走廊后，二次实跑一次性完成 `185.82 m` 室内外 360° 闭环。

## 4. 复现命令

```powershell
# 1. 运行拓扑环路推理与契约单元测试
.\scripts\project-python.ps1 -m unittest -v tests/test_topological_patrol.py

# 2. 启动校园 Gazebo + FAST-LIVO2/RTK + DeepSeek LLM 拓扑巡检栈
$env:EDGE_SDD058_DOMAIN = "195"
$env:EDGE_SDD058_PARTITION = "sdd058_patrol01"
$env:EDGE_SDD058_CASE = "phase1"   # 或 "stadium" 直接在八道运动场入口起跑
$env:EDGE_SDD058_PORT = "8916"
$env:EDGE_DEEPSEEK_KEY_FILE = "$env:LOCALAPPDATA\edge-agent-ros\secrets\deepseek-api-key"

docker compose -p campus-sdd066 -f compose.yaml -f compose/campus-dynamic.yaml `
  -f compose/campus-core.yaml -f compose/campus-long-horizon.yaml `
  -f compose/campus-fastlivo2-rtk.yaml -f compose/model-provider.yaml `
  -f compose/model-provider-cloud.yaml -f compose/campus-llm-patrol.yaml `
  --profile sdd058-check run --rm campus-seed
```
