# SDD-064 大型校园长程多站 Agentic 导航、LingAo/四足双模语义代价与全链路前端诊断工作台

## 背景与价值

当前 `edge-agent-ros` 在 `SDD-058`、`SDD-061` 与 `SDD-063` 中已完成代尔夫特理工大学（3DBAG / PDOK，`565 × 1,190 m`）仿真场景的门厅出入与前广场露台单段导航（约 `22.24 m`），但向**数百米至公里级超长距离、超长运行时间、多站点连续巡航（Agentic Navigation）**推进并准备迁移至 **深圳灵遨科技（LingAo LAUGV-50C）四轮差速底盘**（同时保留对 **Unitree Go1 等四足机器人** RL 运动控制层的可扩展性）时，现存实现暴露出以下阻塞性工程缺陷：

1. **地图与感知栅格尺寸墙**：`scene/campus_large/navigation/forecourt.json` 仅开放 `[-4, -16, 15, 4]`（`21 × 20 m`）子区；`tests/system/campus_walk_grid.py` 硬编码拒绝 `gravel`（林带砾石道）与 `survey_footpath`（测绘街网步道）路面，锁死了 `776.823 m` 校园步道网中的 14 条路段；同时 `perception/node.py` 仅支持固定原点的静态局部栅格，长距离行驶驶出初始栅格边界后实时占用观测即失效；若直接将整座校园栅格化为单一 `0.1 m` 稠密 JSON 数组则会突破 `2 MiB` HTTP 上限并拖垮 A* 与前端渲染。
2. **单段超时与点数硬截断**：`exploration/survey_session.py` 第 `1230` 行硬编码连续路径单段运动超时为 `75 s`（忽略站点配置的 `motion_deadline_s`），小车行驶约 `22–26 m` 即被误判超时取消；`exploration/survey_route.py` 将连续路径点数硬限制在 `256` 点以内；`survey_session.py` `urlopen` 超时仅 `1.2 s`。
3. **长程轨迹被中途抹除**：`survey_session.py`（`del trail[:-600]`，约 `15 m`）与前端 `console/web/exploration-mission.js`（`trail.length > 500`）均采用固定窗口截断，导致百米级行驶中起点与前半程实测轨迹在地图上凭空消失。
4. **缺少轮式/四足双模地形契约与多站巡航能力**：`edge_contracts/semantic_costmap.py` 仅有 `risk / traversable / preferred` 三通道，尚未表达轮式底盘（如 `LingAo LAUGV-50C`，离地间隙 `57 mm`）与四足机器人（`quadruped_legged`）在台阶/路缘/砾石地形上的**可落脚/越障层（`steppable`）**差异；`navigate_survey_place` 仅支持单终点，不支持多地标连续巡航或云边协同模型规划回退标注。
5. **前端工作台缺少长程态势与边界诊断直观展示**：`console/web/exploration-mission.html` 与 `exploration-mission.js` 在大场景长程运行中存在地标与目标文字重叠、全校视图缺少自动跟车开关、无累计里程/耗时/多站进度条，且任务受阻时缺少面向值班人的“当前机体状态 + 触碰任务边界 + 处置建议”一体化诊断面板。
6. **缺少通用多视角宣传与全链路录像导播插件**：现有 `task_recorder/render.py` 仅支持离线拼接静态双栏图表，而旧测试脚本硬编码于特定单场景，缺少可复用于任意未来任务的**宣传级实时多视角导播录像插件**（自动同步录制机器人运动过程、全局正射/跟车/局部三维/三维数字孪生/ROAM 四模式画面切换、任务与事件状态流转，并自动输出完整归档片与变速精剪宣传片）。

本次交付在不改动 C++20 `edge_core` / `edge_gateway` 安全权威不变量的前提下，打通**全校 `776.8 m` 路网滚动走廊接力导航、LingAo 轮式与四足可扩展双模语义代价、多站自然语言巡航（支持云端 DeepSeek / 本地 Ollama / 确定性规则三级规划溯源）及长程前端直观监控与边界诊断工作台**，并在真实校园 Gazebo 中完成超长距离、长时间闭环实跑验收。跨机器人多机协同与真实室外 RTK/SLAM 回环重定位不在本次交付范围。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用公共契约层 `edge_contracts/semantic_costmap.py`、感知参数扩展 `perception/node.py`、只读路线与地图提供者 `exploration/survey_route.py` + `tests/system/campus_dynamic_map.py`、任务会话编排 `exploration/survey_session.py`、站点配置 `scene/campus_large/navigation/` 与前端工作台 `console/web/exploration-mission.*`。不新建平行框架。 |
| Definition | 1) `edge_contracts/semantic_costmap.py`：新增可选第四通道 `steppable ∈ [0, 1]`（缺省 `1.0` 保持兼容）及机体运动学档案 `LOCOMOTION_PROFILES`（`lingao_wheeled` 要求 `min_steppable=0.70`；`quadruped_legged` 要求 `min_steppable=0.35`）。<br>2) `perception/node.py`：新增布尔参数 `rolling_grid`（默认 `False`）；开启后当车体偏离局部栅格中心超过 `35%` 边长时按整数栅格步长平移窗口并保留重叠区投票。<br>3) `navigate_survey_place` v3：兼容单地点与多站点巡航表述（如“依次前往 A、B、C”），单次最多 `12` 个站点，单段走廊子图 `≤ 65,536` 格，单任务总预算可配至 `7,200 s`。 |
| Provider | `survey-maps`（提供全校 `campus-full-walk` 拓扑路网、表面语义与按航段裁剪缓存的 `0.10–0.15 m` 走廊子图）、`survey-readonly`（`planning.survey_route` 与 `map.semantic_resolve`）、`survey-session`（管理多站点与长走廊分段接力、里程统计与边界诊断摘要）、`perception`（滚动局部激光栅格与里程计/IMU 融合）。 |
| Consumer | `agent`（支持云端 `model-provider` DeepSeek / 本地 Ollama Qwen3 / 确定性多站规则解析）、`console`（`/api/exploration-mission` 反向代理与 `exploration-mission.html` 实时渲染）及 Gazebo 独立世界真值见证脚本。 |
| 状态所有者 | `Agent` 持有外层语言任务终态；`survey-session` 持有长程巡航航段队列（`tour_stops`、`corridor_legs`）、累计里程与已核验站点证据；C++20 `edge_core` 与 `edge_gateway` 独占物理底盘控制权、扫掠净距（`0.55 m`）、TTC 制动（`0.8 s`）与停稳证明（`0.055 m` / `0.12 m` + `300 ms` 静止）；前端只读渲染。 |
| 上下文与证据 | 每个分段接力动作绑定确定性 `operation_id = <task_id>/leg/<k>`，保留 `task_id`、`trace_id`、`map_ref`、`locomotion_profile`、`planner_source` 及完整自适应抽稀轨迹（起点、各站点停靠点与终点精确保留，总点数有界 `≤ 2,400`）。 |
| 宿主变更 | `agent/planning.py` 最小增量支持多站点巡航句式与云/边规划来源记录，旧单点工具 v1/v2 契约与既有测试完全兼容。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 通过 `compose/campus-long-horizon.yaml` 叠加层与 `campus-full-tour.json` 启用全校站点与 `LingAo LAUGV-50C` 轮廓；原有 `forecourt.json` 与 `teaching-navigation.json` 保持原地图 ID 与行为不变 | 不影响隔离站点既有卷 | `campus-seed` 校验 `world_sha256`、`layout_sha256` 与路网节点可达性后写入版本化导入记录 |
| 依赖缺失 / 冲突 / 断连 | 云端模型不可达时可回退本地模型或确定性多站解析；地图或路线服务不可达时在重试预算后返回 `BLOCKED` 并在前端边界诊断卡写明缺失服务 | 行驶中若激光/位姿过期（`> 900 ms`），`survey-session` 与 `edge_gateway` 立即按原 `operation_id` 制动停车 | 错误码与新鲜度诊断写入任务事件流与前端 `#boundary-panel` |
| draining / 卸载 | `survey-readonly` 进入 `draining` 拒绝新绑定 | `survey-session` 每次调用校验 `ServiceSnapshot.pin` 绑定摘要，突变则安全停止当前段 | 软服务无状态可重启；`physical` 轨 `core` / `gateway` 禁止运行期热换代码 |
| 换版 / 旧 binding | 工具清单升至 `v3`，同时兼容 `v1`/`v2` 参数契约 | 地图 `revision` 变化时在途导航拒绝跨版混跑并明确提示重新解析 | `map_ref` 摘要与 `locomotion_profile` 随每站到点证据持久化 |
| 超时 / 崩溃 / 重启 | 新任务在旧动作未释放底盘前返回占用受阻 | 单段走廊超时读取配置 `leg_timeout_s`（小于 Gateway/Core `motion_deadline_s`），先发 `CancelMission` 并确认停稳证据；未确认停稳则进入 `RECOVERY_REQUIRED` | 严禁跳过停稳核验直接派发下一航段 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 双模语义代价与滚动局部栅格白盒测试：`lingao_wheeled` vs `quadruped_legged` 在铺装步道、砾石林道、台阶越障栅格上的单调准入与条件代价；`perception` 滚动栅格跨百米平移 | 几何障碍一票否决恒成立；`lingao_wheeled` 拦截 `steppable < 0.70` 栅格而 `quadruped_legged` 放行 `steppable >= 0.35`；滚动栅格跨百米移动后中心跟随车体且保留重叠区观测、内存恒定 | `tests/test_campus_long_horizon.py` | **通过**：`tests/test_campus_long_horizon.py`（4/4）与 `tests/test_semantic_costmap.py`（4/4）验证 `steppable` 单调门限与跨百米滚动重锚；Gazebo 实跑中 `perception` 局部栅格连续平滑重锚 **52 次**（`[-12,-12] → [-257,-119.9]`） |
| AC-2 | 大型校园 Gazebo 超长距离、多站点连续 Agentic Navigation 实跑（使用 `LingAo LAUGV-50C` 差速参数，跨室内门厅、前广场、南侧露台、院系步道、球场步道、运动区林荫道至八道运动场入口及多站巡航，累计实走距离 `> 200 m`、连续运行数分钟以上） | 全程零碰撞、经过每处地标/走廊接力段均保持 `operation_id` 可追溯、最终停稳误差 `≤ 0.12 m`，全程起点至终点轨迹无截断丢失，Gazebo 世界真值与里程计一致 | 校园 Gazebo 实跑 + 独立真值计分脚本 | **通过**：单次连续物理仿真运行 **`3,206.90 s`（53.45 分钟）**，Gazebo 真值累计行驶 **`414.612 m`**（`94,320` 样本，`non_ground_contacts = []` **零碰撞**，`75` 个 `<task_id>/leg/<k>/waypoint/1` 动作）；西翼草坪至 `2.8 m` 林带砾石道 3 站巡航（`138.84 m`）终态 `SUCCEEDED / ARRIVED`，终点停稳误差 **`0.046 m`**（`≤ 0.12 m`）。见 [truth-witness-final.json](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/truth-witness-final.json) 与 [测试报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/campus-long-horizon-navigation.md) |
| AC-3 | 任务边界上报与异常诊断验证：下发未知地点、歧义地点、超出轮式底盘地形边界或禁行请求 | 零误动作（零非零速度指令），任务进入 `BLOCKED`，前端 `#boundary-panel` 直观展示当前系统位姿/健康度、触碰的具体边界类型与可操作建议 | `tests/test_campus_long_horizon.py` + 浏览器 CDP 实测 | **通过**：`前往等候点`（`ambiguous_place`）与 `前往量子实验楼顶停机坪`（`unknown_place`）均实现 `0.00 m` 零误动作拦截，`#boundary-panel` 渲染实时位姿/车速/底盘构型与一键消歧改发按钮；行驶中走廊复查超时亦准确上报 `corridor_blocked` 并安全刹停。见 [01-boundary-zero-motion.png](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/01-boundary-zero-motion.png) |
| AC-4 | 前端长程观测工作台全项核验（全局校园正射图、跟车视角、局部三维、校园三维、ROAM 四模式语义图层、多站进度条、不重叠地标标注、累计里程与耗时） | 浏览器零控制台报错，大地图下 ROAM 四模式语义图正常渲染（不被栅格上限静默关闭），画布地标与目标文字零重叠，长程轨迹完整可见 | `node --test tests/map_semantic_workbench.test.mjs` + 无头浏览器实拍截图 | **通过**：前端契约测试 12/12 通过；连续 `3,340` 帧浏览器实录 `page_errors = []`（0 报错），`createLabelPlacer` 消除全校 17 处地标文字重叠，`compactTrailPoints` 完整保留起点至终点轨迹，`跟随车体` 与四通道语义图层实时可切。见 [03-roam-admitted-follow.png](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/03-roam-admitted-follow.png)、[05-gravel-loop-arrived.png](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/05-gravel-loop-arrived.png) |
| AC-5 | 原有消费者与回归套件兼容 | 既有 `SDD-058`/`061`/`063` 规划器、仓库契约与语义地图测试全部通过，`check_sdd.py` 与 `git diff --check` 零告警 | `tests/system_suite.py --stages repository planner` | **通过**：`repository` 与 `planner` 阶段套件、`test_selection.py`、`document_contract.py`、`check_sdd.py --base main` 及 `git diff --check` 全部零错误通过 |
| AC-6 | 通用宣传与全链路导播录像插件（`task_recorder.promo_studio` / `showcase.promo_record`）契约与实录验收 | 作为只读无控制权扩展接入 `task_recorder` 插件族（支持服务注册、`draining` 排空、幂等会话与多预设台本：`campus-tour`、`calibration`、`console`），实时同步捕获运动轨迹、多视图/语义层切换、边界拦截与事件流转，产出带章节索引与 SHA-256 摘要的全程 H.264 `MP4` 及变速精剪宣传 `MP4` | `tests/test_promo_recorder.py` + 校园长程 Gazebo 实录成片校验 | **通过**：`tests/test_promo_recorder.py` 验证服务契约、`draining` 拒绝新会话与幂等复查；实录产出带实时 HUD 遥测与章节字幕的 [campus-long-horizon-showcase.mp4](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/campus-long-horizon-showcase.mp4) 及清单 [promo-manifest-part1.json](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/promo-manifest-part1.json)、[promo-manifest-part2.json](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/promo-manifest-part2.json) |

## 迁移与回退

- **启用长程全校站点**：使用新增的 `compose/campus-long-horizon.yaml`、`scene/campus_large/navigation/campus-full-tour.json`、`campus-full-site.yaml` 与 `lingao-laugv50c-footprint.json` 在独立 Compose 项目（如 `EDGE_CAMPUS_RUN=long01`）导入地图并启动十项常驻服务；云端模型可通过挂载 `model-provider` 或配置 `planner-profile.json` 按需启用。
- **切换到四足机器人扩展配置**：在站点配置将 `locomotion_profile` 设为 `quadruped_legged`（对应 `quadruped-go1-profile.json`），上层语义地图与走廊规划即按四足 `steppable` 门限选路，底层只需接入四足运动网关实现同一 `/edge/navigate_to` / `/edge/submit_path` 契约。
- **回退入口**：停止长程站点容器，切回默认 `compose/campus-core.yaml`（`EDGE_CAMPUS_RUN=r08`），原有 `forecourt.json`、`rover-footprint.json` 与历史任务卷原样保留、不受任何修改影响。

## 变更记录

- **2026-11-27（设计立项）**：针对大型校园 Gazebo 超长距离、长时间多站点 Agentic Navigation 与实机 `LingAo LAUGV-50C` / 四足扩展准备，排查定位固定栅格边界、`75 s` 硬编码超时、`600` 点轨迹抹除、`gravel/survey_footpath` 路面拒绝及前端标签重叠/缺少长程诊断等缺陷，确立 `SDD-064` 架构契约与 `AC-1`–`AC-6` 验收标准。
- **2026-11-27（实现、长程仿真闭环排障与宣传录像验收）**：
  - **原因与解决的 10 项工程缺陷**：
    1. 解锁全校 `776.823 m` 步道网（`paved` + `gravel` + `survey_footpath`），通过 `2.0 m` 全览栅格（`14,520` 格，`330 KB`）+ 按航段裁剪缓存的 `0.10–0.15 m` 走廊子图（`≤ 28,800` 格）消除 `provider_response_too_large`（`> 2 MiB`）与全校稠密 A* 阻塞；
    2. 为 `perception/node.py` 增加 `rolling_grid` 局部栅格动态重锚（偏移 `> 35%` 整数步长平移并保留重叠区投票）；
    3. 在 `edge_contracts/semantic_costmap.py` 增加第四通道 `steppable` 与 `lingao_wheeled` / `quadruped_legged` 双模档案，同时保持旧三通道 `OTHER_FALLBACK` 100% 兼容；
    4. 修复 `exploration/survey_route.py` `clearance_distances` 对 `live_grid` 动态障碍不可见的问题，并将走廊子图 A* `max_nodes` 提升至 `4,096`；
    5. 修复 `exploration/survey_session.py` 连续段硬编码 `75 s` 超时、`1.2 s` HTTP 超时、`600` 点轨迹截断、`_activate_next_corridor_leg` 非原子弹出队列及拓扑节点重合产生零长度航段的问题；
    6. 修复长程实跑在 `(-215.5, 11.6)` 暴露的 `exploration/corridor_review.py` 硬编码 `FOOTPRINT_ID = "office.fixture..."` 拒绝 `lingao.laugv50c.4wd_diff_drive` 与 `unitree.go1.quadruped_legged` 的实机阻塞缺陷（升级 `sdd058.corridor` 至 `v1.5.0`、`sdd058.route` 至 `v1.7.0`）；
    7. 修复 `tests/system/campus_dynamic_map.py` 静态底图语义层在超 10 分钟任务中过期误报“先验已过期”的问题，刷新有效期至 `7,200 s`；
    8. 修复 `console/web/exploration-local.js` `Number(undefined) ?? 1` 导致 `steppable` 显示 `NaN` 及 `exploration-mission.js` 顶层全局符号作用域兼容问题（浏览器错误从 `120` 降至 `0`）；
    9. 升级 `console/web/exploration-mission.*` 增加 `#boundary-panel` 零误动作边界诊断卡、`#long-horizon-panel` 长程态势与多站进度条、`跟随车体` 视角、`createLabelPlacer` 碰撞避让标签与 `2,400` 点保首尾轨迹抽稀；
    10. 新增零控制权导播录像插件 `task_recorder/promo_studio.py` + `task_recorder/promo_director.cjs` + `compose/task-recorder-promo.yaml`。
  - **变更路径**：`edge_contracts/semantic_costmap.py`、`perception/node.py`、`navigation/grid_corridor.py`、`navigation/planner.py`、`exploration/site_config.py`、`exploration/survey_route.py`、`exploration/corridor_review.py`、`exploration/survey_session.py`、`agent/planning.py`、`console/web/exploration-mission.*`、`console/web/exploration-local.js`、`console/web/exploration-campus.js`、`scene/campus_large/navigation/*`、`task_recorder/promo_studio.py`、`task_recorder/promo_director.cjs`、`compose/campus-long-horizon.yaml`、`compose/task-recorder-promo.yaml`、`tests/system/campus_walk_grid.py`、`tests/system/campus_dynamic_map.py`、`tests/test_campus_long_horizon.py`、`tests/test_promo_recorder.py`、`tests/test_selection.py`。
  - **复测命令与结果**：运行 `python tests/system_suite.py --stages repository planner`、`node --test tests/map_semantic_workbench.test.mjs tests/map_planar.test.mjs tests/map_spatial.test.mjs`、`python scripts/check_sdd.py --base main` 及校园 Gazebo 53.45 分钟（`414.612 m`、零碰撞）长程实跑与录像合成，全部通过；证据见 `artifacts/verification/sdd064-campus-long-horizon-20261127/` 与 `docs/testing/campus-long-horizon-navigation.md`。
  - **待验范围**：深圳灵遨 `LingAo LAUGV-50C` 实车底盘串口/CAN 驱动联调、室外真实 RTK/3D-SLAM 回环重定位，以及 `Unitree Go1` 四足实机 RL 步态控制器接入同一 `/edge/submit_path` 契约后的物理台阶越障试验留待实机阶段验证。
