# SDD-068 六层多模态地图可视化图谱与交互式前端工作台

## 背景与价值

在完成 [SDD-064](SDD-064-campus-long-horizon-agentic-navigation.md)、[SDD-065](SDD-065-fastlivo2-rtk-semantic-map-fusion.md)、[SDD-066](SDD-066-llm-topological-loop-and-roam-patrol.md) 与 [SDD-067](SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) 后，系统后端已沉淀出支撑自主标定、空白探索与自然语言长程导航的 **六种核心地图表示**：
1. **2D 概率占据栅格地图**（`occupancy.json` / `map.pgm`）
2. **多视角核验语义地标与可停靠入口图**（`metadata.semantic[]` 多视角证据链与 `entrance_pose`）
3. **禁行/暂缓风险掩码、净距包络与标定溯源图**（`metadata.avoid[]`、棋盘净距场与 `calibration_id`）
4. **ROAM 四通道像素级语义空间代价图**（`risk / traversable / preferred / steppable` 轮足异构越障层）
5. **真彩北向正射影像与三维点云层**（`orthophoto.png` / 校园正射纹理 + 局部 RGB-D / 激光三维点）
6. **室内外拓扑路网与建筑轮廓场景图**（`walk_graph + structures` 供大模型拓扑环绕与多站推理）

然而，当前前端工作台（`console/web/exploration-mission.html`）仅暴露了基础栅格与三个语义子模式按钮，存在明显的可观测性与交互短板：
- `Survey.show()` 将 `avoid`、`walk_graph` 等关键图层列入私有过滤集，未向前端投影有界只读摘要，也未暴露阶段一绑定的 `calibration_id` 与多视角采样视线（`viewpoints`）；
- **多视角语义图**仅画圆点，看不见多视角采样射线扇区与物理可停靠入口朝向箭头；
- **安全包络与禁行图**缺少直观的距离变换净空热力场与跟随鼠标的实时车身碰撞包络探针；
- **ROAM 四通道图**缺少独立的 `steppable`（台阶越障层）渲染及“轮式差速 `LingAo` ↔ 四足步态 `Unitree Go1`”实时交互切换器；
- **真彩正射影像图**缺少栅格叠透率连续调节滑块；
- **拓扑路网与建筑环绕图**完全未在画布渲染，用户无法直观看到大模型推理所依赖的节点、路面边与可环绕建筑轮廓，也无法点选节点/建筑直接生成自然语言指令。

**本次解决**：在不改变任何底层运动控制权与任务终态所有者的前提下，由 `Survey.show()` 导出有界只读的 `map_atlas` 六层图谱摘要，并在前端工作台构建**六种地图卡片式一键切换器 + 逐层专属交互控件与画布拾取（Hit-Testing）交互效果**。

**本次不解决**：前端手工编辑或涂改已发布地图栅格（所有地图仍严格只读、由传感器证据与不可变 `map_ref` 生成，点击地图元素仅用于检视证据或填充自然语言任务草稿，不绕过 Agent 直接驱动底盘）。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | `exploration/survey_session.py` 的 `Survey.show()` 只读投影扩展（`mission.map_atlas`）与前端工作台 `console/web/exploration-mission.{html,css,js}`、`console/web/exploration-local.js`、`console/web/exploration-campus.js` |
| Definition | `map_atlas_v1` 只读投影契约，包含六层元数据与有界几何要素：`calibration_id`、`footprint_radius_m`、`clearance_margin_m`、`avoid_regions`（`<= 64`）、`landmarks_detail`（含多视角 `viewpoints` `<= 12`/地标、`entrance_pose`、`aliases`、`environment`）、`orthophoto_available`、`topology`（`nodes <= 96`、`edges <= 192`、`structures <= 32`） |
| Provider | `survey-session`（聚合当前探索会话或已加载发布地图 `MapStore` 中的六层有来源事实） |
| Consumer | `console` 反向代理 `/api/exploration-mission` 与浏览器前端 `exploration-mission.html`（只读渲染与本地交互仿真） |
| 状态所有者 | 地图版本与探索会话归 `MapStore` / `Survey`；语言任务创建归 `Agent`；前端视图模式、构型预览开关（轮式/四足模拟对比）、叠透率滑块与选中图元仅保存在浏览器本地视图状态，零服务端副作用 |
| 上下文与证据 | 保留 `map_ref`（`id` + `revision` SHA-256）、`calibration_id`、`semantic_costmap.source_ref` 与多视角观测计数；前端切换异构构型预览时明确标记“交互仿真预览”而不篡改后端真实执行配置 |
| 宿主变更 | 无内核（`agent/kernel`、`edge_core`、`edge_gateway`）变更 |

### 六种地图的直观视觉表达与交互设计

| 地图模式 | 直观视觉渲染 | 专属交互效果 |
|---|---|---|
| **① 2D 占据几何图 (`occupancy`)** | 未知/自由/障碍三态栅格 + 实时激光点 + 规划与实走轨迹 | 悬停高亮当前栅格框，动态绘制到最近障碍物的**最短净距探针线**并实时读出米级净距 |
| **② 多视角语义地标图 (`landmarks`)** | 区分 `confirmed` / `proposed` 地标徽章、室内外色环、**多视角相机采样视线扇区（Sighting Rays）**及**入口停靠位朝向箭头 `entrance_pose`** | 悬停/点击地标或入口箭头高亮其多视角基线扇区、展示别名与置信详情，支持**一键填入 `前往<地标>` 指令** |
| **③ 禁行掩码与安全包络图 (`safety_envelope`)** | 棋盘距离变换净空热力场（碰撞红 / 窄门橙 / 畅通绿）+ `avoid` 斜纹警戒禁行圆 + 顶部 `calibration_id` 标定溯源徽章 | **交互式车身碰撞包络探针**：鼠标移动时实时跟随真实比例 `LingAo` 双环安全包络（`0.30 m` 硬半径 + `0.55 m` 走廊净距），触障即时变红告警；支持拖动净距裕度滑块观察门洞可通行性变化 |
| **④ ROAM 四通道语义代价图 (`roam` / `steppable` / `admitted` / `risk` / `preferred`)** | 支持 `单调准入 / 越障台阶 (steppable) / 语义风险 / 通行偏好` 四子图切换，高对比标出路缘台阶、砾石与优选步道 | **交互式「轮式 `LingAo (≥0.70)` ↔ 四足 `Go1 (≥0.35)`」实时越障对比开关**：一键切换即可在画布上实时看到台阶/路缘从轮式禁入（橙红）变为四足可通行（翠绿），实时重算准入格数与光标处条件代价倍率 |
| **⑤ 真彩正射与三维点云图 (`orthophoto`)** | 100% 真彩北向正射影像底图（或测绘纹理底图）+ 局部 RGB-D 按高度着色三维点云 | **交互式「栅格叠透率滑块（`0%–100%`）」** 丝滑比对真彩地表与语义占据配准精度 + 一键切入三维场景漫游 |
| **⑥ 拓扑路网与建筑环绕图 (`topology`)** | 绘制 `walk_graph` 节点与按路面材质（铺装/砾石/室内/台阶）分色的拓扑边、建筑物轮廓多边形（标注可闭环 vs 断头建筑）及有向环绕箭头 | **拓扑图元拾取与一键指令生成**：悬停/点击任意拓扑节点或建筑多边形，高亮邻接通行边与越障属性，并弹出 `前往<节点>` 或 `顺时针绕<建筑>转一圈` 快捷指令按钮 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 旧任务 / 纯几何任务回放 | 若任务无预置 `walk_graph` 或 `orthophoto`，`map_atlas` 自动从已确认 `markers` 与门洞过渡区派生局部连通拓扑，正射模式自动启用测绘底纹并标明来源 | 不影响任何在途探索或导航循环 | `Survey.show()` 单次 JSON 体积仍严格受限于 `< 512 KB`（`test_semantic_map_workbench.py` 强校验） |
| 保留旧测试选择器与按钮契约 | 原有 `#layer-mode-occupancy`、`#layer-mode-risk`、`#layer-mode-preferred`、`#layer-mode-admitted` 与 `#map-cell-inspect` ID 全部保留并与六层图谱联动 | 前端 `PromoStudio` 导播脚本与 `console_browser.mjs` 完全兼容 | `tests/map_semantic_workbench.test.mjs` 与 `tests/test_semantic_map_workbench.py` |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `Survey.show()` 对探索会话（含阶段一 `calibration_id`、多视角 `candidates`、`avoid`）与园区导航会话（含 `walk_graph`、`structures`）投影 `map_atlas` | `mission.map_atlas` 完整导出六层元数据、多视角采样位姿、`avoid` 禁行圆与拓扑图节点/边/建筑，不含内部可变句柄，且整包体积 `< 512 KB` | `python tests/test_semantic_map_workbench.py -v` | **通过**：`map_atlas` 完整投影六层元数据、多视角采样位姿、`calibration_id`、`avoid_regions`、`roam_profiles` 与 `topology`，整包体积远低于 `512 KB` |
| AC-2 | 前端像素合成与交互计算契约：`steppable` 通道着色、轮式 `LingAo` vs 四足 `Go1` 实时构型预览切换、车身包络净距探针与拓扑/地标图元拾取（Hit-Testing） | 切换 `quadruped_legged` 预览时 `steppable=0.45` 路缘格由禁入色翻转为准入色；包络探针在墙边返回碰撞告警、在空旷处返回放行；点击地标与拓扑建筑准确命中对应实体并返回快捷自然语言指令 | `node --test tests/map_semantic_workbench.test.mjs` | **通过（`5/5`）**：校验净距变换场、`safety_envelope` 三段式颜色、`steppable` 轮/足实时翻转（`[226,124,54] -> [88,164,148]`）及按当前图层优先级的地标/禁区/建筑拾取 |
| AC-3 | 真实浏览器交互实测：加载空白探索新图与全园区语义拓扑图，依次切换全部 **6 种地图模式** 并触发各自的交互动作（悬停净距探针、点选多视角地标、拖动包络裕度、切换轮/足越障、调节正射叠透率、点选拓扑建筑生成绕楼指令） | 6 种地图在桌面/窄屏均无重叠、零控制台报错（`page_errors = []`），交互状态实时反映在画布、图例与检视栏，并导出直观实拍截图归档 | Headless Chrome CDP 实测 + `artifacts/verification/sdd068-six-map-workbench-20261128/` | **通过**：`pageErrors = []`，全部 6 种地图与交互控件实测核验并归档 8 张高清截图，见 [browser-verification.json](../../artifacts/verification/sdd068-six-map-workbench-20261128/browser-verification.json) |
| AC-4 | 原有回归门禁 | `system_suite.py --stages repository planner`、`check_sdd.py --base main`、`document_contract.py` 与 `git diff --check` 全部通过 | `python tests/system_suite.py --stages repository planner` | **通过**：`repository` 与 `planner` 阶段、`document_contract.py`、`check_sdd.py --base main`、`git diff --check` 全绿 |

**Producer → Consumer → 测试阶段映射**：
- `exploration/survey_session.py`、`console/web/exploration-*.{html,css,js}` → `Console` / `PromoStudio` → `repository`、`planner`、`ui`、`campus-world`、`rover-commissioning`

## 迁移与回退

- 纯只读投影与前端交互升级，无需迁移历史 `MapStore` 数据或重启底层 ROS 控制节点；旧会话自动按现有 `grid`、`markers`、`avoid` 补齐 `map_atlas` 视图。
- 如需回退，对本次提交执行 `git revert` 并刷新浏览器即可恢复原四按钮图层栏。

## 变更记录

- **2026-11-28（设计立项与实现验收）**：
  - **原因**：让用户在前端直观看到并交互体验自主建图与 ROAM 导航沉淀的全部六种多模态地图。
  - **变更路径**：`exploration/survey_session.py`（新增 `_build_map_atlas` 有界只读投影）、`tests/system/campus_dynamic_map.py`、`console/web/exploration-mission.html`、`console/web/exploration-mission.css`、`console/web/exploration-local.js`、`console/web/exploration-campus.js`、`console/web/exploration-mission.js`、`tests/test_semantic_map_workbench.py`、`tests/map_semantic_workbench.test.mjs` 及归档证据 `artifacts/verification/sdd068-six-map-workbench-20261128/`。
  - **复测命令与结果**：`node --test tests/map_semantic_workbench.test.mjs`（`5/5`）、`python tests/system_suite.py --stages repository planner`、`python scripts/check_sdd.py --base main`、`git diff --check` 及浏览器 CDP 实测全部通过（`pageErrors = []`）。
  - **待验范围**：实车 `Jetson Orin NX` 在线运行 `FAST-LIVO2` 真彩点云流时的前端远程高帧率预览带宽压测。
- **2026-12-02（主控制台 `#monitor` 三维/二维六层 ROAM 图谱融合）**：
  - **原因**：用户希望直接在主控制台「实时监控」页签的 3D（`EdgeCockpit`）与 2D（`EdgeMap`）局部感知地图中切换并叠加全部六种 ROAM 地图图层，无需跳转暗色独立子页。
  - **变更路径**：新增 `console/web/monitor-roam-atlas.js`（`EdgeMonitorAtlas` 纯计算与三维/二维图层叠加器），更新 `console/web/index.html`（在 `#monitor` 内嵌入浅色 `#monitor-six-map-deck` 六卡切换器、`#monitor-atlas-bar` 上下文控件与 `#monitor-semantic-ribbon` 语义实体快捷自然语言指令条）、`console/web/cockpit.css`、`console/web/cockpit.js`（三维地面热力格着色 + 全模式融合语义区底纹 + 三维语义拓扑分区/设施/材质路边/实时观测目标叠加与 3D 点击拾取）、`console/web/map.js`（二维同源叠图）及 `tests/map_semantic_workbench.test.mjs`。
  - **复测命令与结果**：`node --test tests/calibration_studio.test.mjs tests/human_interaction.test.mjs tests/map_semantic_workbench.test.mjs`、`python -m unittest tests.test_package_boundaries tests.test_selection tests.repository_contract -v`、`python scripts/check_sdd.py --base HEAD`、`git diff --check` 与本地 Gazebo 实跑浏览器实测验证。
  - **待验范围**：待灵遨实车充电上线后同步推送前端静态文件并实测实车点云与六层图谱叠加效果。
- 2026-12-07 文档收敛并入 `SDD-063`（SDD-063 实时状态感知与多层语义代价地图前端工作台同步升级）：在基线 `179f07c45d9f6b1467e1682dc15f4c6f39137df8` 上，`SDD-060` 与 `SDD-061` 已在后端交付受限语义场景子图（`semantic_scene` 含 `attached_to` / `guards` 三维归属边）、多通道语义代价场（`semantic_costmap`：`risk`、`traversable`、`preferred` 与 `valid_until_ns` TT… 核心条款：AC-1: 空间外参及内参主动标定任务执行 `inspect_calibration_view`、`plan_capture_views`（`v6`）、`move_to_pose` 与 `record_board_sample` | `Station.；AC-2: 探索与校园导航会话含区域几何（室内/过渡区/室外）、门牌地标、待复核避让区及新鲜/过期 `semantic_layers` | `Survey.show()` 返回经 `validate_semantic_layers` 与 `compac
