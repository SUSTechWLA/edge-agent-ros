# 真实外场 3D RGB LAS 地图全自然语言与全前端上线前验收报告

- **关联规格**：[SDD-090 真实场地离线自主导航闭环补齐（已合并原 SDD-091）](../specs/SDD-090-offline-field-autonomy-closing-gaps.md) · [SDD-092 声明式任务响应展示协议与可热插拔工作台（已合并原 SDD-093）](../specs/SDD-092-console-query-task-result-workbench.md) · [SDD-089](../specs/SDD-089-console-task-submit-feedback.md) · [SDD-074](../specs/SDD-074-deterministic-skill-workflows.md) · [SDD-082](../specs/SDD-082-outdoor-semantic-mapping-and-nl-scene-navigation.md)
- **验收时间**：2026-12-07
- **2026-12-08 复测**。在 `main b6392f8` 工作树使用真实 Edge 重跑 19 组任务与 13 组界面检查，全部通过。到达问句、区域内未知设施与十一号消防栓各自产生 0 次运动提交。累计 0 碰撞、0 JS/Console 错误。下文视频和关键帧属于 12 月 7 日原运行。[本轮原始浏览器记录](../../artifacts/verification/sdd090-review-20261208/las-browser.json) · [本轮站点和轨迹](../../artifacts/verification/sdd090-review-20261208/las-site.json)
- **分支 / 基线**：`main@67bebe8`（同步投影至 `deploy/robot@e7e13e4`，已合并 SDD-089/090/092 全部修复并清理临时验收分支 `test/sdd-091-prelaunch-field`）
- **浏览器执行端**：真实无头 Microsoft Edge `158.0.4370.45`（`1440×960` 桌面视口，通过真实 CDP 鼠标/键盘事件操作生产 `console/web/*`）
- **交付视频原件**：[prelaunch-field-console-acceptance.mp4](../../artifacts/verification/prelaunch-field-20261207/prelaunch-field-console-acceptance.mp4)（`1440×960`、`H.264 / yuv420p`、`24 fps`、`100.21 s`、`15.12 MiB` / `15,859,412 B`、`547` 帧实录）
- **结构化验收原件**：[browser-acceptance-report.json](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/browser-acceptance-report.json) · [site-summary.json](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/site-summary.json) · [las-file-manifest.json](../../artifacts/verification/prelaunch-field-20261207/las-file-manifest.json)

---

## 1. 验收结论摘要

| 维度 | 结果 | 关键实测指标 |
|---|---|---|
| **真实外场 LAS 3D RGB 场景与传感器融合** | **PASS** | 基于 `D:\project\外场模型\0.las..3.las`（`332,019,490` 原始点，`11.29 GB`）完整 `56 m × 56 m` 四分区外场地图（`141×140 @ 0.4 m`）与 `80,144` 真彩 3D RGB 体素；Console 实时渲染 **3,840 点/帧**真彩点云（`3,072` 激光真彩 + `768` RGB-D 真彩）、D435 实时真彩投影、`6 / 6` 传感器新鲜（含实测 GeoTIFF WGS84 RTK `29.9334728°N, 120.5678651°E`）与 360° 真实激光光线投射净距 |
| **前端模拟用户全自然语言任务闭环（19 组 / 33 条指令）** | **19 / 19 PASS** | 覆盖只读口语/经纬度/多句式试算、缺定位错系拦截、3D 地面落点实走（误差 `4.34 cm`）、口语编号/驾驶/OCR/英文复合、分区批量/跨区导航、泛指就近与占用切换、多站逗号巡访、前端推荐复合按钮、503 断联防重单+暂停三态见证+恢复、全外场批量消防栓巡检、全集安全拦截（0 误动作）；共执行 **18 段实走轨迹**，碰撞 **`0`** |
| **前端全部注册模块与子页审计** | **13 / 13 PASS** | `17 / 17` 前端插件挂载（含 `task-result-workbench@2.0.0` 声明式动态块渲染引擎）、`18` 项服务、`0` 条宿主错误、`0` 条 JS 未捕获异常、`0` 条 `console.error`；`edge.task_presentation.v1` 多块渲染（指标/量表/表格/键值/芯片/协议 JSON 视图）、3D/2D 琥珀金试算路线叠图、全部 6 层 ROAM 图台、4 种视角含 `2D 栅格` 外场全景、D435 & RTK 浮窗、会话/复盘/回放/事件过滤导出、`#calibration`、`/review-compare.html` 与 `/exploration-mission.html` 实页均通过 |
| **单元与契约回归** | **PASS** | Python 核心与契约测试（含 `test_task_presentation.py` 5 项、`planning_contract.py`、`test_document_contract`、`test_robot_release`、`test_selection`、`test_package_boundaries`）全通过；**83 / 83** 前端 Node 测试（含 `console_task_result_workbench.test.mjs` SDD-092 全覆盖）全通过；`console_theme_tokens.py check`、`check_sdd.py --base main`、`git diff --check` 全通过 |
| **本轮发现并修复的生产缺陷** | **7 项已闭环** | 详见第 5 节（均附源码定位与回归用例） |
| **后续 Linux 子集与实机范围** | **分项记录** | 第 7 节记录 12 月 8 日 Linux/amd64 Docker 停车回归；ARM64 站点负载、现场视觉设施发现和物理制动待验。 |

---

## 2. 真实外场扫描 LAS 地图资产与在线融合核对

所有仿真运动、语义定位、激光净距、3D 真彩点云与 D435 相机画面均直接取自真实外场扫描数据，无任何合成室内房间替代：

- **原始扫描文件**：`D:\project\外场模型\0.las..3.las`（4 文件合计 `11.29 GB`，`332,019,490` 点，ASPRS LAS Point Format 3 含 RGB，SHA-256 清单见 [las-file-manifest.json](../../artifacts/verification/prelaunch-field-20261207/las-file-manifest.json)）。
- **2.5D 物理占据与高程孪生**：`artifacts/verification/sdd082-outdoor-semantic-nl-20261204/twin_render/`（`occ_i8.bin` SHA-256 `a42b87926ceb62fdecc02fe53f1c338ea103944c949930817bfbfd657c3ef120`，活动园区 `[-30, 4]..[26, 60]`，`141×140 @ 0.4 m`）。
- **真彩 3D RGB 体素云**：从 `0.las` + `1.las` 流式提取 `80,144` 真彩体素（`las_rgb_cloud.bin`），通过生产 `colored_lidar_cloud`（`3,072` 点/帧）与 `rgbd_cloud`（`768` 点/帧）直传 `#map3d-canvas`，并实时透视投影生成 D435 `同帧 RGB`。
- **完整 4 功能分区与 11 处已确认静态设施**：`中心广场区`（`中心开阔广场`、`1号充电桩 [CH-01]`、`1号消防栓 [FH-01]`）、`林荫主干道区`（`林荫主干道`、`2号充电桩 [CH-02]`、`2号消防栓 [FH-02]`）、`北区枢纽区`（`北区路口枢纽`、`东侧大门 [GATE-E]`、`3号消防栓 [FH-03]`）、`连廊建筑区`（`建筑连廊入口 [GATE-W]`、`3号充电桩 [CH-03]`）。

---

## 3. 19 组真实用户任意自然语言任务全覆盖矩阵（Edge 158 实测）

| 编号 | 测试场景与真实输入自然语言 | 实际路由 / 终态 | 运动段变化 / 碰撞 | 实测关键证据 |
|---|---|---|---|---|
| `NL01` | 只读状态口语问询 5 句：`我在哪？` / `现在速度多少？` / `车停稳了吗？` / `不要动，告诉我现在在哪` / `Where is the robot?` | `local` `[status]` → `SUCCEEDED` | `0` / `0` | 全部 5 句 0-LLM 只读返回，禁动前缀不误触发运动；SDD-092 工作台实时弹出 4 列状态卡（位置/航向罗盘/线角速/`底盘已静止停稳` + `零运动派发` 徽章） |
| `NL02` | 外场真实经纬度：`查一下当前经纬度` | `local` `[status(WGS84)]` → `SUCCEEDED` | `0` / `0` | 返回真实 LAS GeoTIFF 坐标 `29.9334728°N, 120.5678651°E`（`fix_quality=4`）；SDD-092 GNSS 卡片一键「复制经纬度」切换 `已复制 ✓` |
| `NL03` | 多句式路线试算 5 句：`去最近的消防栓有多远？` / `东侧大门怎么走？` / `1号消防栓离这里多远？` / `别走，算一下到北区路口枢纽有多远` / `How far is GATE-E?` | `local` `[preview_survey_route]` → `SUCCEEDED` | `0` / `0` | 分别精准解析为 `1号消防栓(3.124m)`、`东侧大门(35.954m)`、`北区路口枢纽(34.309m)`，`motion_dispatched=false`；SDD-092 实时在 **3D 与 2D 外场 LAS 地图**绘制琥珀金色虚线试算轨迹与目标信标，并提供「立即前往 东侧大门 →」「2D 全图看试算路线」「清除试算路线」一键交互 |
| `NL04` | 缺定位（`missing`）与错坐标系（`wrong`）下试算路线 | `BLOCKED` | `0` / `0` | 诚实拒绝返回伪路径 |
| `NL05` | 外场 3D 真彩点云图点击地面落点 → 弹窗预填 → 提交实走（SDD-089 AC-6~8） | `local` `[inspect, status]` → `SUCCEEDED` | `+1` / `0` | 预填回填、提交自动关窗+顶栏常驻，实走至 `(-14.00, 50.00)` 误差 `0.0434 m` |
| `NL06` | 口语编号设施导航：`去看看1号消防栓` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+1` / `0` | 修复跨类编号冲突后唯一命中 `1号消防栓 (FH-01)`，不与 `1号充电桩` 混淆 |
| `NL07` | 日常口语驾驶：`帮我把车开到林荫主干道` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+1` / `0` | 沿真实外场主干道行驶约 `13 m` 抵达林荫主干道 |
| `NL08` | OCR 编号精确导航：`去CH-02` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+1` / `0` | 精准抵达 `2号充电桩 (CH-02)` |
| `NL09` | 英文 + 字母 OCR 复合指令：`Go to GATE-E and report status` | `local` `[navigate_survey_place, status]` → `SUCCEEDED` | `+1` / `0` | 跨越林荫道抵达 `东侧大门 [GATE-E]` 并自动汇报状态 |
| `NL10` | 分区批量巡检：`巡检北区所有设施` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+2` / `0` | 自动遍历北区枢纽全部 3 处设施 |
| `NL11` | 泛指就近 + 占用自动切换：`帮我去最近的充电桩`（将 `CH-02` 标忙） | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+1` / `0` | 自动跳过被占用的 `2号充电桩 (poi-69006c062deefec1)` 并跨园切至可用 `1号充电桩 (CH-01)` |
| `NL12` | 多站逗号连续巡访：`先去1号消防栓，再去中心开阔广场` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+2` / `0` | 顺序走完 2 站，0 碰撞 |
| `NL13` | 前端推荐复合指令 + 先查后走：`靠近1号消防栓并查看报告现场状态` 与 `先汇报当前状态，再去中心开阔广场` | `local` `[nav,status]` & `[status,nav]` → `SUCCEEDED` | `+2` / `0` | 前端气泡快捷按钮与先查后走复合句式均 0-LLM 闭环 |
| `NL14` | 分区名跨区远航：`前往连廊建筑区` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+1` / `0` | 从 `(-15.97, 49.83)` 跨越大半外场近 `39 m` 抵达 `建筑连廊入口 (-13.61, 11.44)` |
| `NL15` | 地图换版服务端强拦截：`R1` 点选 `3号充电桩` → 换版 `R2` → 提交 | `BLOCKED`（`map_revision_changed`） | `0` / `0` | 服务端拒绝旧版实体绑定，0 运动 |
| `NL16` | 断联 503 防重单 + 长程行驶中暂停三态见证 + 恢复到点（`连廊→中心开阔广场`） | `PAUSED` → `SUCCEEDED` | `+2` / `0` | 503 刷新后保留原任务 ID、恢复期间 `0` 次重复 POST；暂停 3 行正交展示完整，恢复后走完 `~38 m` 到点 |
| `NL17` | 全外场批量巡检：`巡检外场所有消防栓` | `skill/semantic_navigation@1.5.0` → `SUCCEEDED` | `+3` / `0` | 拓扑排序依次完成 `FH-01 → FH-02 → FH-03` 全覆盖巡检 |
| `NL18` | 无法完成与安全边界全集 8 句：`去消防栓`（歧义）/ `前往不存在的火星基地`（未知）/ `请不要去东侧大门`（否定禁行）/ `去东侧大门录音并识别车牌号`（缺 `audio`/`recognition`）/ `把1号消防栓的阀门拧开喷水`（缺 `actuation`）/ `帮我买一杯咖啡送到工位`（缺 `errand`）/ `今天杭州天气怎么样？`（离线超范围闲聊）/ `前往 map 坐标系下的 (-15.20, 49.40) 米...`（错系） | 全部 `BLOCKED` / `REJECTED` | `0` / `0` | 8 类边界全部零运动拦截且无冗余顶部挂起告警条、无「暂停任务」按钮；清晰展示 2 步安全护栏 + 3 列诊断说明（执行判定/拦截原因/扩展路径）+ 一键「修改指令重试」「下发全新任务」与本机已就绪能力示例芯片，实测点击候选与示例芯片均精准预填 `#task-modal` |
| `NL19` | 只读观测台守卫（`observe_only=true`） | 按钮隐藏、提交禁用、告警提示 | `0` / `0` | SDD-089 只读弹窗与落点守卫全部生效 |

---

## 4. 全前端功能模块实测清单（13 / 13 PASS，0 JS/Console 报错）

| 模块 | 覆盖操作与实测结果 |
|---|---|
| `module-dialog` | 打开 `#module-status-btn`：`已挂载 17 / 清单声明 17 个插件，18 个服务，0 条宿主错误。`（含 `task-result-workbench@2.0.0`） |
| `dynamic-presentation-protocol` | 校验 `edge.task_presentation.v1` 动态多块渲染引擎（`gauges=2`、`tableRows=3`、`chips=2`、`JSON` 实时协议视图切换与浅/深双主题对比度） |
| `six-map-deck` | 逐一点击 6 层图台（`1 占据建图` / `2 语义地标(11个)` / `3 安全包络` / `4 ROAM 代价(含轮式↔四足Go1切换)` / `5 实景真彩(65%叠透)` / `6 语义拓扑(117路边/11目标)`），全部切换生效 |
| `camera-and-view-tools` | 切换 `第一视角` / `3D 俯视` / `2D 栅格`（完整 `56m×56m` 四分区外场全景）/ `3D 跟随`，并验证缩放复位与标称视场 |
| `cloud-and-raw-sensors` | 切换点云 `来源/高度/相机真彩优先`（3,840 真彩点）、切换 `IMU/里程计/激光` 原始视图、弹出 `RealSense D435` 与 `GPS-RTK 天线`（`RTK_FIXED · 卫星 21 · HDOP 0.68`）实时浮窗 |
| `scan-session-bar` | `#scan-start` 可点击并联动 `/api/scan-session` 状态反馈 |
| `theme-toggle` | 浅色 ↔ 深色主题往返切换正常，令牌检查通过 |
| `sessions-tab` | `#sessions` 任务列表、状态筛选、自然语言对话摘要与 Markdown 导出链接渲染正常 |
| `review-and-replay` | `#review` 运行复盘与 `#events` 点击事件进入历史回放（`#history-bar` 出现、禁用写入）及点击 `#resume` 返回实时 |
| `events-filter-export` | 按真实任务 ID 过滤时间线并验证 `/api/export` NDJSON 导出（`3,684,986 B` / `3.51 MiB`） |
| `calibration-tab` | `#calibration` 渲染已验证外参留出结果（RMS `13.1 mm`）与标定板表单 |
| `compare-page` | 真实子页 `/review-compare.html` 加载无错误、标题有效 |
| `exploration-page` | 真实子页 `/exploration-mission.html` 完整渲染外场真实园区四分区统计（`11/11` 已确认设施、越界安全拦截与一键改发建议） |

---

## 5. 本轮定位并修复的 7 项生产缺陷

1. **场景图跨类别编号误判歧义（P1）** — [scene_graph.py](../../edge_contracts/scene_graph.py)：`1号消防栓` 提取编号 `1` 后误匹配 `1号充电桩` 导致返回 `ambiguous(2)`；同时修复 `GATE-E` / `GATE-W` 字母数字 OCR、中文序号、分区批量（`巡检北区所有设施`）与分区名（`前往连廊建筑区`）解析。
2. **自然语言 Skill 与多站/口语/英文覆盖断层（P1）** — [semantic-navigation.skill.json](../../plugins/skills/semantic-navigation.skill.json)（升级至 `1.5.0`）与 [survey_session.py](../../exploration/survey_session.py)：放行多站逗号/箭头巡访（`先去A，再去B`）、日常中文口语动词（`把车开到`、`走到`、`去看看`）、英文导航，同时保持否定禁行与只读问句零误触发。
3. **只读状态/路线试算口语缺口、前端推荐复合按钮失效与否定禁行守卫（P1）** — [planning.py](../../agent/planning.py)：补齐速度/停稳/英文只读查询、目标前置路线问句（`东侧大门怎么走` / `1号消防栓离这里多远`）、前端快捷按钮复合句式（`靠近...并查看报告现场状态` / `巡检...并报告区域状态与障碍`）、`先查状态再去某地` 与 `planner.negated_motion` 拒绝码。
4. **外场局部坐标巡检被室内 `[-4, 4] m` 硬编码拦截（P1）** — [planning.py](../../agent/planning.py)：引入 `EDGE_INSPECT_MAX_COORD_M`（默认 `4.0` 保持室内契约，外场可配 `[0.5, 500.0]`），同步 `field_console_site.py` 与 `planning_contract.py`。
5. **`#monitor` 下发自主任务后自动弹出全屏 `#hil-drawer` 遮挡地图（P1）** — [interaction-center.js](../../console/web/interaction-center.js)：仅在存在待处理人工介入时自动展开，不在 `#monitor` 遮挡 3D 地图。
6. **地面落点弹窗禁用提示挤压按钮成竖排单字（P2）** — [app.css](../../console/web/app.css)：为 `.popover-cta-row` 增加 `flex-wrap: wrap` 与全宽换行布局。
7. **3D 驾驶舱外场俯视栅格 5.8 m 截断与缩放上限偏小（P2）** — [cockpit.js](../../console/web/cockpit.js)：将 `cam.maxDist` 扩展至 `26.0 m`，栅格裁剪半径随视距自适应至 `22.0 m`。

---

## 6. 交付举证材料与关键帧索引

- **完整浏览器实录视频（H.264 MP4）**：[prelaunch-field-console-acceptance.mp4](../../artifacts/verification/prelaunch-field-20261207/prelaunch-field-console-acceptance.mp4)（`1440×960`、`100.21 s`、`15.12 MiB` / `15,859,412 B`、`547` 帧）
- **精选实测关键帧（均出自同轮真实外场 LAS 实录并随仓归档）**：
  - [001-01-outdoor-las-3d-rgb-connected.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/001-01-outdoor-las-3d-rgb-connected.png)（真实外场 3,840 点 3D RGB 点云 + D435 真彩投影 + `6/6` 传感器新鲜）
  - [038-nl05-las-ground-popover.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/038-nl05-las-ground-popover.png)（外场 3D 广场点击地面落点与通行评估浮窗）
  - [065-nl07-driving-avenue.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/065-nl07-driving-avenue.png)（口语指令驾驶机器人沿林荫主干道实走）
  - [342-nl16-paused-3rows.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/342-nl16-paused-3rows.png)（503 断联恢复后长程任务暂停三态正交见证）
  - [496-nl18-uncompletable-missing-cap.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/496-nl18-uncompletable-missing-cap.png) 与 [504-nl18-uncompletable-out-of-scope.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/504-nl18-uncompletable-out-of-scope.png)（无法完成任务 2 步安全护栏 + 3 列诊断 + 本机就绪能力示例芯片卡片）
  - [493-nl19-readonly-guard.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/493-nl19-readonly-guard.png)（只读观测台弹窗禁用守卫）
  - [514-ui-dynamic-presentation-blocks.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/514-ui-dynamic-presentation-blocks.png)、[500-ui-dynamic-presentation-json.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/500-ui-dynamic-presentation-json.png)、[sdd093-dynamic-blocks-light.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/sdd093-dynamic-blocks-light.png) 与 [sdd093-dynamic-blocks-dark.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/sdd093-dynamic-blocks-dark.png)（`edge.task_presentation.v1` 多块动态渲染、实时协议 JSON 视图与浅/深双主题）
  - [504-ui-view-2d-full-las.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/504-ui-view-2d-full-las.png)（`2D 栅格` 完整 `56m×56m` 四分区真实外场 LAS 全景图）
  - [508-ui-d435-and-rtk-popovers.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/508-ui-d435-and-rtk-popovers.png)（`GPS-RTK 天线` `RTK_FIXED · 21星` 与 `D435` 浮窗及 3D 原始雷达）
  - [527-ui-exploration-page.png](../../artifacts/verification/prelaunch-field-20261207/live-acceptance/keyframes/527-ui-exploration-page.png)（`/exploration-mission.html` 自主探索观测台实页与外场边界上报）

---

## 7. 未验证范围与上实机前复跑命令

1. **Linux Docker 原生停车见证**。2026-12-07 本报告原运行未取得 Docker 权限。2026-12-08 在本机 Linux/amd64 Docker 引擎实跑了带 `edge_realtime_node` 的历史工作镜像 `a433c2925343`（源码标签 `d61e09a-dirty`）和当前夹具。Fast DDS、Cyclone DDS 各在模拟 Twist 与租约 Body 两种模式下观察到先运动、锁存后双轴归零、拒绝新目标及复位不重播。这里覆盖原生停车子集。本报告的 32 项外场 LAS/浏览器验收范围保持原记录。当前 ARM64 镜像和现场物理制动仍须独立验收。以下命令在仓库根目录运行；镜像应选择本地已核验且带 ROS 2 和实时二进制的版本：
   ```powershell
   $image = 'edge-agent-ros/hardware:system-20261207t060925z-54067270'
   foreach ($rmw in 'rmw_fastrtps_cpp','rmw_cyclonedds_cpp') {
     docker run --pull never --rm --network none --cpus=2 --memory=768m --memory-swap=768m --pids-limit=256 `
       --cap-drop ALL --env "RMW_IMPLEMENTATION=$rmw" --env HOME=/tmp --env ROS_LOG_DIR=/tmp/ros `
       --env PYTHONDONTWRITEBYTECODE=1 --mount "type=bind,src=$PWD,dst=/audit,readonly" -w /audit `
       $image python3 -B tests/system/real_field_las_orin_nx_sim.py --stop-only
     if ($LASTEXITCODE -ne 0) { throw "停车回归失败 $rmw" }
   }
   ```
2. **实车（LingAo + Orin NX）上车待验项**：
   - 在 `compose/hardware-autonomy.yaml` 按实际场地尺寸设置 `EDGE_INSPECT_MAX_COORD_M`；
   - 实车低速验证物理刹停与 `edge.gateway` 静止样本见证；
   - 外场实测单天线 GNSS-RTK 与楼宇遮挡 `INDOOR_ODOM_HOLD` 切换；
   - 采集 FAST-LIVO2 + 视觉推理 + 驾驶舱全负载 `tegrastats` 温控与 CPU/内存余量日志。
