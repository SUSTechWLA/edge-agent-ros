# Edge Agent ROS 变更记录

## 2026-12-22　默认本地文本模型升级至 Qwen3.5-2B（SDD-191、SDD-192）

- [默认本地文本模型](docs/testing/sdd191-qwen-orin.md)由 `qwen3:1.7b` 升级至 **Qwen3.5-2B**（`qwen3.5:2b`，保留 `qwen3:1.7b` / `qwen2.5:1.5b` 显式兼容别名）；Orin NX 桌面限额仿真默认由 [llama.cpp 直连 Q8_0 纯文本权重](docs/testing/sdd192-llama.md)（跳过视觉投影器，峰值内存 `2,877 MiB`，支持 `EDGE_ORIN_BACKEND=ollama` 或 `EDGE_OLLAMA_MODEL=qwen3:1.7b` 回退）。
- 完整保留[自主委托独立研究目录](research/trek-194/README.md)的冻结源码与 642 条归档回放字节不变。

## 2026-12-21　自主委托与端云复核（SDD-194、SDD-179）

- 新增[可独立运行的研究目录](research/trek-194/README.md)、[端云实测](docs/testing/sdd194-missions.md)和[逐单记录](research/trek-194/docs/evidence/sdd194/tasks.csv)。保留授权修复前的失败和新版本回放。
- 更新中英文官网、Wiki 和模型手册。保留 Wiki 09 固定手稿。主程序部署与机器人配置不变。

## main 演进记录 (SDD-074 – SDD-094) · 确定性 Skill Workflow、Orin NX 不可变 OCI 零源码交付、C++20 微核加速与声明式任务工作台

- **C++20 数据面收敛、20 Hz SafetyShield 微核、零轮询唤醒与 Orin NX 终态不可变 OCI 零源码交付（`SDD-094`）。** ① 下沉 C++20 `SafetyShieldCpp`（`libedge_safety_shield.so`）、ROAM 四通道准入 / 前沿探索 / 四孔外参微核（`libedge_fast_grid.so`），并通过 `Journal.wait_due()` 消除 `0-LLM` 任务 `200 ms` 双重轮询税；② 修复 Orin NX 实机暴露的 `/api/state` AB-BA 锁序反转、`SafetyShield` 电子围栏前瞻窗口及 `History.prune()` 在大库上全表扫描诱发的 `1.3 s` 卡顿与假性 `source.stale` 抖动死循环（Edge 4 容器稳态 CPU 降至 **`98.9–100.5%`** `-72%`、内存 **`196.6 MiB`** `-75.8%`、整板功耗 **`6.66 W`**、结温 **`57.7 °C`**、`/scan = 9.99 Hz`）；③ 落地两阶段多架构生产镜像 [`docker/Dockerfile.orin-runtime`](docker/Dockerfile.orin-runtime)（Orin NX ARM64 实测 **`779 MB`**，较 `1.90 GB` 缩减 `59.0%`，零编译器/测试/仿真）及 [`scripts/orin_oci_release.py`](scripts/orin_oci_release.py) + [`scripts/orin_site_deploy.sh`](scripts/orin_site_deploy.sh)，完成实机零源码克隆交付并退役 `deploy/robot` 远端源码分支。[规格与验收](docs/specs/SDD-094-cpp20-data-plane-safety-shield-and-orchestration-optimization.md)

- **声明式任务响应展示协议与可热插拔任务工作台（`SDD-092`，已合并原 `SDD-093`）。** 新增零外部依赖标准库契约 [`edge_contracts/task_presentation.py`](edge_contracts/task_presentation.py)（协议 `edge.task_presentation.v1`，支持 10 类安全展示块、未知工具 `evidence` 自动内省、`actions` 安全白名单与 `map_overlay`），在 [`agent/service.py`](agent/service.py) HTTP 响应边界纯派生附加（不改动 SQLite 任务账本）；交付可热插拔前端 ES 模块插件 `task-result-workbench@2.0.0`（挂载于 `data-slot="task-result"`，提供 `ui.task-result-workbench` 与 `registerBlockRenderer` 自定义块扩展、右上角 `JSON` 实时协议视图、3D/2D 琥珀金色只读试算路线叠图，以及优雅的「任务无法完成」2 步安全护栏 + 3 列诊断说明 + 本机就绪能力示例芯片卡片，并抑制规划期零运动拒绝的冗余顶部 HIL 告警条）。[规格与验收](docs/specs/SDD-092-console-query-task-result-workbench.md)
- **真实外场 3D RGB LAS 离线自主闭环与任意自然语言安全守卫（`SDD-082` · `SDD-090`，已合并原 `SDD-091`）。** 打通离线只读状态/路线试算与物理执行分离、自建图 `entity_id + map_revision` 服务端强绑定与地图换版拦截、503 断联刷新防重单、长程行驶暂停三态正交见证与任意自然语言无法完成拦截（`agent/planning.py` 扩展至 `12` 类可插件覆盖 `OUTCOME_TERMS` 与否定禁行 `planner.negated_motion`），新增 `analysis/orin_benchmark_gate.py` 板端基准与 `tegrastats` 自动门禁；在真实外场扫描 `332,019,490` 点 LAS 地图（`80,144` 真彩体素）完成无头 Edge 158 全自然语言与全前端 **32 / 32 PASS**（19/19 自然语言 + 13/13 前端模块，0 碰撞，0 JS/Console 错误）端到端验收。[外场验收报告](docs/testing/sdd091-prelaunch-field-acceptance.md) · [SDD-090 规格](docs/specs/SDD-090-offline-field-autonomy-closing-gaps.md)
- **Console 深浅双主题、前端插件宿主、仪表读数与只读提交守卫（`SDD-081` · `SDD-086` · `SDD-088` · `SDD-089`，已合并原 `SDD-087`）。** 建立 `console/web/theme.css` 语义令牌与 WCAG 2.1 AA 对比度门禁；交付轻量前端插件宿主 `console/web/plugin-host.js` 与声明式 `console/web/plugins/manifest.json`（纳管 `17` 个前端插件：`15` 个 legacy 大模块 + `external-views@1.0.0` / `task-result-workbench@2.0.0` 2 个 ES 模块）；实时监控页升级趋势微图仪表读数、风险排序链路健康条与只读模块状态弹窗；补齐只读观测台/历史回放/断联状态下的任务提交禁写反馈与 3D 地面落点预填提交。[观测台手册](docs/console.md) · [插件宿主规格](docs/specs/SDD-086-console-plugin-host.md)
- **Orin NX 嵌入式运行时收敛、C++20 感知/避障加速与实机负载基准（`SDD-075` – `SDD-080` · `SDD-083` · `SDD-085`）。** 新增 `edge_perception_cpp` 高频微包整帧聚合、C++20 局部动态避障追踪、`/dev/shm` RLE 紧凑栅格与 `libedge_fast_grid.so` A\* 加速核；顶层 Agent 通过 `CoreHttpBridge`（`:8129`）实现零 `rclpy` 解耦；通过 `scripts/embedded_control_plane.py`、`compose/orin-nx-embedded.yaml` 与 `SessionWalStore` 将 Orin NX 实机容器由 `15 -> 4`、线程 `220 -> 78`、空载总 CPU 由 `354.51% -> 120.03%`（`-66.1%`）、常驻内存由 `785.90 MiB -> 208.87 MiB`（`-73.4%`），`400×400` 路径规划 P50 收敛至 `19.56 ms`（P95 `32.08 ms`），并提供 `compose/emulate-orin-nx.yaml` 与 `compose/emulate-rk3588.yaml` 零 Swap 资源受限模拟编排。[实机基准规格](docs/specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md) · [双容器收敛规格](docs/specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)
- **确定性 Skill Workflow 双轨沉淀与 SDD 规格目录治理（`SDD-074` · `docs/specs/README.md`）。** 新增 `edge_contracts/skill_workflow.py`、`agent/skill_workflows.py`、`GET /agent/skills` 与 `5` 份内置声明式技能（`autonomous_exploration@1.0.0`、`outdoor_relocalization@1.0.0`、`scan_session@1.0.0`、`semantic_navigation@1.5.0`、`sensor_calibration@1.0.0`），实现高频标准流程 `0-LLM` 稳定闭环同时保持原子工具向 LLM 开放；同步将 `docs/specs/` 由 90 份收敛整理为 **62 份核心权威规格**（附 28 份合并与清理映射表）。[Skill Workflow 规格](docs/specs/SDD-074-deterministic-skill-workflows.md) · [SDD 规格总索引](docs/specs/README.md)

## v1.1.1 (SDD-071 – SDD-073) · 新一代 3D 数字孪生驾驶舱、C++20 四层稳态感知、通用人机协同与全视图任务暂停恢复

- **3D 交互式机器人本体数字孪生驾驶舱与 C++20 稳态感知（`SDD-071`）。** 将主观测台 `#monitor` 升级为零构建原生 Canvas 3D 工作台：按真实 `lingao_mid360.urdf.xacro` / DAE 建模渲染四轮车体与 6 处传感器引线热点（点击弹出可拖拽实时 RGB/深度/高密 3D Mid-360 点云/RTK/IMU/底盘浮窗），支持 `3D 跟随 / 第一视角 / 3D 俯视 / 2D 栅格`、`↻ 旋转 / ✥ 移动`、三模式点云着色（未标定默认 RViz 20 段高程色谱，标定后经 `active_calibration.json` 零重启热刷新激光真彩投色）与统一规划路径/ROAM 扫掠走廊叠加；同步交付 `src/edge_perception_cpp` C++20 `-O3` 四层静止稳态去抖管线（Orin NX 实机滤噪 `0.42 ms`、`/scan` 闪烁 `-95.0%`、地图闪烁栅格 `-94.6%`）；消除顶栏重复的「现场感知」入口（旧书签 `#field/#live` 自动重定向 `#monitor`），新增按需隔离的独立 `#calibration` 标定页签（切离即停 JPEG/预检轮询），`field-review.html` 专注归档复核且无历史包时返回 `HTTP 200`。[规格与实机验收](docs/specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) · [桌面 1440 真彩截图](artifacts/verification/monitor-desktop-20261130/desktop-1440x900.png)
- **通用人机协同交互与操作引导中心（`SDD-072`）。** 新增纯标准库契约 `edge_contracts/human_interaction.py`、`console/server/interaction_hub.py` 与前端 `interaction-center.{js,css}`，支持 `physical_action / confirm / choice / text_answer / form_input` 5 类通用人机请求与 `/edge/human_interaction/{request,response}` ROS 2 桥接；无待处理时零布局侵入，需人工协助时自动触发顶栏角标、全局提醒条、可选中文语音与右侧无裁切 SVG 动作指引抽屉，全程记录 `human.interaction.*` 审计事件。[规格与实机验收](docs/specs/SDD-072-universal-human-in-the-loop-interaction.md)
- **通用任务暂停与恢复（`SDD-073`）。** 在 `agent/kernel/ledger.py` 新增持久权威状态 `PAUSED` 与 `POST /agent/pause` / `POST /agent/resume` 幂等端点，内置在途工作线程并发竞态护盾（保留已完成步骤与游标且不派发后续步骤），联动标定工位即时锁车与 HIL 待介入静默，并在 `#sessions`、`#monitor`、`#review`、`#calibration` 与 HIL 横幅提供统一的一键暂停与恢复控制。[规格与实机验收](docs/specs/SDD-073-task-pause-and-resume.md)

## v1.1.0 (SDD-070) · 双路径云边具身架构：GPT-Astra / Claude 自主编程接管引擎与 20Hz 底层安全兜底

- **独立第二执行路径：云端超强模型自主写脚本接管与 MCP 服务（`frontier_harness/`）。** 在保留默认高速边缘路径（`EDGE_NATIVE_PATH`：`edge-agent` + 本地 `Qwen3` + 六层 ROAM 栈）处理常规任务的基础上，新增独立的第二条接管路径（`FRONTIER_AGENTIC_TAKEOVER_PATH`）：当边缘端判定能力超纲或执行卡死受阻时，由 `DualPathTaskRouter` 自动切换至 `FrontierTakeoverAgent`，允许 GPT-Astra / Claude 在受限 AST 与计步沙箱（`SandboxedSkillRunner`）内**现场自主编写 Python 感知与闭环控制脚本**（`def run_skill(obs, robot)`，如死胡同倒车寻隙、视觉对准伺服），失败后根据物理回执当场改写代码重试，验证通过后沉淀至 `SkillExperienceStore`；同时提供标准 JSON-RPC 2.0 `EdgeRobotMCPServer`，支持外部 OpenAI Codex CLI 与 Claude Code 直接挂载控车。[模块说明](frontier_harness/README.md) · [规格说明](docs/specs/SDD-070-cloud-frontier-escalation-and-direct-control.md) · [Wiki 专题](docs/wiki/Cloud-Frontier-Brain-and-Direct-Control.md)
- **底层绝对安全兜底护盾（`ros_adapter/frontier_direct_control.py`）。** 针对模型编写脚本可能产生的不合理指令或高延迟空窗，`20 Hz` `SafetyShield` 在最底层无条件拦截 `NaN/Inf` 与超界失控速度（`SHIELD_VETO_UNREASONABLE_COMMAND`）、按运动方向扇区实时硬否决近距障碍碰撞（`SHIELD_VETO_OBSTACLE`，同时允许向后方安全空旷扇区倒车脱困！）、拦截传感器失鲜与急停锁死，并在每次脉冲结束或脚本退出时自动归零进入 `SafeHold`，配合 AST 死循环截断与 `:7070` 原厂物理遥控器最高抢占权形成闭环铁笼。
- **多云前沿模型统一接入与边缘受阻自修复（`model_provider/` · `agent/cloud_escalation.py`）。** 原生支持 **Anthropic Claude（`claude-*`）、OpenAI / GPT-Astra（`gpt-*` / `astra-*`）、Google Gemini（`gemini-*`）与 DeepSeek（`deepseek-*`）** 官方协议转换、Schema 二次强校验与独立 `/run/secrets/*-api-key` 零泄漏隔离。[模型适配手册](model_provider/README.md)

## v1.0.0 (SDD-064 – SDD-069) · 全栈具身自主闭环、异构 ROS/SLAM 适配与实车就绪里程碑

- **实车硬件自主闭环就绪与 SLAM 无关标准适配（`SDD-069`）。** 新增 `ros_adapter/slam_adapter.py`（`BaseSlamAdapter` + `fast_livo2`、`lio_sam`、`rtabmap`、`slam_toolbox`、`wheel_imu_local` 五份内置后端清单）与 `ros_adapter/graph_inspector.py`（话题/QoS/服务/TF 自省及 `:8137` 只读探针），将 `INDOOR_ODOM_HOLD`、`perception/slam_map_builder.py` 与 `perception/slam_gnss_bridge.py` 全面解耦为 SLAM 无关契约；补齐实车墙钟新鲜度与跨源偏斜拦截、`attended_hardware` 双重确认、无预建图在线滚动窗口坐标/GPS 导航（`live-rolling-window`）、双 Livox MID-360 `PointCloud2` / `CustomMsg -> /scan` 实时切片、C++ `edge_core`/`edge_gateway` 参数化场地范围与 `base_foot` 兼容，以及面向 `LingAo 4WD + Jetson Orin NX`（Ubuntu 22.04 + ROS 2 Humble，`ROS_LOCALHOST_ONLY=1`，接入原厂 `/cmd_vel -> vehicle_mode_mux -> vehicle_web_remote` 遥控优先仲裁链）的 `compose/hardware-autonomy.yaml` 与 `capabilities/hardware-autonomy/`；完成 6 节点 ROS 2 容器闭环预演与板端 C++ 停稳契约核验，全部 ROS 包升级至 `1.0.0`。[规格与验收](docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) · [6 节点实车预演回执](artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/rehearsal-summary.json) · [板端停稳契约](artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/navigation-contract.json)
- **六层多模态地图交互式图谱工作台（`SDD-068`）。** 在探索与园区任务台（`console/web/exploration-mission.*`）交付 `#six-map-deck` 六卡联动图谱：支持 ① 二维占据净距探针、② 多视角核验语义地标视线扇区、③ 膨胀安全包络与传感器标定外参溯源、④ ROAM 四通道轮式（`LingAo` 硬否决台阶）与四足（`Unitree Go1` 绿松石准入台阶）实时切换对比、⑤ 真彩正射混叠与局部 3D RGB-D 点云联动、⑥ 室内外拓扑路网与建筑有向环绕点击规划。[规格与验收](docs/specs/SDD-068-six-layer-interactive-map-workbench.md) · [浏览器交互核验](artifacts/verification/sdd068-six-map-workbench-20261128/browser-verification.json) · [ROAM 风格项目展示页](docs/project-page/index.html) · [GitHub Wiki 百科](docs/wiki/Home.md)
- **异构机器人 ROS 控制适配层与三阶段全自然语言自主闭环（`SDD-067`）。** 新增 `ros_adapter/`（`BaseRosControlAdapter`、`SafeHoldStateMachine`、`LingAoWheeledAdapter` 及轮式/四足/双足/无人机/机械臂五类机体清单），统一封装看门狗急停、速度/加减速平滑与紧急驻留；在 Gazebo 完整跑通「阶段一：移动四孔板自动标定 → 阶段二：零预置空白地图前沿探索与多视角地标晋升发布 → 阶段三：新建语义地图与口语化园区多站自然语言导航」端到端闭环。[规格说明](docs/specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) · [三阶段闭环报告](docs/testing/end-to-end-autocal-explore-nav.md) · [全流程宣传片](artifacts/verification/sdd067-autocal-explore-nav-20261128/autonomy-closed-loop-promo.mp4)
- **LLM 拓扑环路推理与绕楼/跑圈闭环巡检（`SDD-066`）。** 新增 `navigation/topological_patrol.py`，支持云端 DeepSeek 或本地 Qwen3 在统一室内外拓扑图上推理「顺时针绕教学楼一圈回门厅」（实测 `185.82 m`，世界真值误差 `0.111 m`）与「逆时针绕八道运动场跑一圈」（实测 `435.83 m`），经有向环绕角校验（`|ΣΔθ| ≥ 315°`）拦截断头路建筑实现 `0.00 m` 零误动作上报。[规格说明](docs/specs/SDD-066-llm-topological-loop-and-roam-patrol.md) · [拓扑巡检报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/llm-topological-patrol.md) · [绕楼实录](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd066-llm-topological-patrol-20261127/teaching-loop-showcase.mp4) · [运动场跑圈实录](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd066-llm-topological-patrol-20261127/stadium-loop-showcase.mp4)
- **室内外 SLAM + 单天线 RTK 双帧在线消漂融合（`SDD-065`）。** 在 `edge_contracts/gnss_enu.py` 与融合桥中实现轨迹运动航向对齐、平滑 `map -> odom` 在线纠偏与无 GPS 室内自动切换 `INDOOR_ODOM_HOLD` 零跳变保持（消除 `8.89 m` 注入漂移，消漂率 `97.5%`），支持 WGS84 经纬度目标吸附与偏离路网拦截。[规格说明](docs/specs/SDD-065-fastlivo2-rtk-semantic-map-fusion.md) · [双帧融合报告](docs/testing/fastlivo2-rtk-semantic-fusion.md) · [融合导航实录](artifacts/verification/sdd065-fastlivo2-rtk-20261127/fastlivo2-rtk-showcase.mp4)
- **园区超长程子走廊接力、四通道 ROAM 语义代价与自动导播录制（`SDD-064`）。** 扩展四通道 `semantic_costmap`（含 `steppable` 轮足解耦）、滚动局部子走廊接力（Gazebo 单次不重启自主完成 `414.61 m` 跨地形多站巡航）、`#boundary-panel` 边界诊断面板与零控制权 `PromoStudio` 自动多视角导播成片；配套建立代码、分支、语义化 Tag 与多 AI 协作总纲。[规格说明](docs/specs/SDD-064-campus-long-horizon-agentic-navigation.md) · [超长程导航报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/campus-long-horizon-navigation.md) · [长程巡航实录](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/artifacts/verification/sdd064-campus-long-horizon-20261127/campus-long-horizon-showcase.mp4) · [代码仓工程规范](docs/engineering-governance.md)

## SDD-063 · 实时状态感知与多层语义代价地图前端工作台

- **标定空间走廊工作台。** `calibration/board_session.py` 向 `/status` 输出有界 `view_plan` 与 `scene_slice`；`console/web/calibration-map.js` 实时绘制 6 阶段闭环进度、8 扇区激光周界净空、靶板法向、`guards` 安全走廊、ROAM 候选视点评分、RGB 九宫格与左右视差基线仪表。[规格与验收](docs/specs/SDD-068-six-layer-interactive-map-workbench.md) · [标定与主监控画面](artifacts/verification/sdd063-semantic-map-ui-20261127/console-calibration-and-monitor.png)
- **探索四模式语义地图与主监控净空层。** `exploration/survey_session.py` 输出经校验的 `semantic_costmap` 与 `semantic_scene`；探索观测台支持二维/三维切换「占据几何 / 语义风险 / 通行偏好 / 单调安全准入」四类地图、TTL 过期自动降级提示及游标栅格拾取；主观测台新增安全净空热力层、世界坐标净距拾取与多源新鲜度横条。[探索准入画面](artifacts/verification/sdd063-semantic-map-ui-20261127/exploration-semantic-admitted.png) · [浏览器核验记录](artifacts/verification/sdd063-semantic-map-ui-20261127/browser-verification.json)

## SDD-062 · 仓库根目录收敛、Compose 分层与全仓文档同步

- **Compose 拓扑收敛。** 仓库根目录仅保留 `compose.yaml`（仿真默认主栈）与 `compose.hardware.yaml`（板端硬件主栈），其余 43 个特性与实验台站覆盖配置统一归入 [`compose/`](compose/README.md)，根目录受管文件由 52 个精简为 9 个；`scripts/release_robot.py`、`scripts/calibration_station.py`、`tests/test_selection.py` 与 CI 同步更新。[规格与回退契约](docs/engineering-governance.md)
- **核心文档对齐。** 同步 `README.md`、`CONTRIBUTING.md`、`docs/` 及各模块 `README.md` 至 `SDD-062` 代码状态，更新仓库地址为 `ChaosOrderAI/dsh-edge-agent-ros.git`。

## SDD-061 · ROAM 语义空间代价图与边缘端 Qwen3 推理加速

- **语义空间代价走廊。** `edge_contracts/semantic_costmap.py` 定义带来源、坐标系与 TTL 的 `risk`、`traversable`、`preferred` 栅格契约；`navigation/grid_corridor.py` 与 `exploration/survey_route.py` 在保持物理障碍单调硬否决的前提下引入条件虚拟偏好代价，超时自动降级回纯几何 A\*（`semantic_prior_stale`）；`calibration/view_planner.py` 升级至 `v6`（`board.view-plan` `v1.5.0`）。[设计与实测](docs/specs/SDD-061-semantic-costmap-corridor.md) · [Gazebo 自标定回执](artifacts/verification/sdd061-roam-autocal-20261127/summary.json)
- **边缘端 Ollama / Qwen3 低延迟推理。** `agent/planning.py` 与 `model_provider/` 对 Qwen3 混合模型（`qwen3`、`qwen3:8b`、`qwen3:4b`）默认注入 `"think": false` 并支持 `keep_alive` 常驻、紧凑 `reason` schema 与 Flash Attention / KV Cache `q8_0` 配置，`scripts/calibration_station.py` 增加 `--ollama-model` 与在线模型标签预检。[模型适配规格](docs/specs/SDD-021-model-provider.md)

## SDD-059 & SDD-060 · 传感器闭环自标定工位与语义场景子图

- **引导式与移动换位标定。** 统一棋盘与 FAST-Calib 兼容四孔板的观测、稳定录制、外参/联合内参求解与留出核验工具链；提供 `scripts/calibration_station.py` 覆盖 `sim-stationary`、`sim-mobile` 与 `hardware` 三种工位。[移动自标定验收](docs/testing/fixed-rover-calibration.md) · [四孔板指南](docs/testing/four-hole-calibration.md) · [时间偏移标定](docs/testing/sensor-time-calibration.md)
- **有来源的语义场景子图。** `edge_contracts/semantic_scene.py` 为规划器提供带观测帧、定位代次、拓扑附着（`attached_to` / `guards`）的紧凑场景投影，避免模型直接消费原始像素或硬编码坐标。[规格说明](docs/specs/SDD-060-semantic-scene-queries.md)

## SDD-058 · 校园室内外连续轨迹跟踪与动态让行

- **连续路径与局部安全。** 校园导航站点启用 `continuous_path`、车体扫掠净距与移动目标 TTC 制动，支持穿门、行人横穿让行后自动复查续走及持续堵塞安全停车，配套 10 服务日用校园站（`compose/campus-core.yaml`）。[校园平滑导航报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/campus-smooth-navigation.md) · [规格说明](docs/specs/SDD-058-rover-indoor-mapping-navigation.md)

## SDD-052 – SDD-055 · 自主只读感知规划、有界数值算子与多实现切换

- **只读感知与算子演进。** 支持在只读站点上由模型组合单帧 RGB-D 区域统计、按契约生成并复用纯数值区域算子，以及在同一语义契约下对内置插件、站点工作流与模型组合图进行优先级选择和 DSH 原生 `drain` 故障切换。[RGB-D 复核实验](docs/testing/rgbd-review-comparison.md) · [只读导航与物体测距](docs/testing/navigation-plugins.md)

## SDD-048 – SDD-051 · 探索地图、内核契约分层、机体运行时与统一导航

- **架构边界固化。** `SDD-049` 抽出零依赖 `edge_contracts/` 与 `agent/kernel/`，通过 `tests/test_package_boundaries.py` 静态守护模块导入方向；`SDD-048` 交付分段时间线累计探索地图；`SDD-050` 交付单底盘控制权仲裁与掉线停车的 Body Runtime；`SDD-051` 统一多机体只读空间观测、逆方差融合定位与路线规划契约。[内核边界规格](docs/specs/SDD-049-kernel-plugin-boundaries.md) · [统一导航插件](navigation/README.md)

## SDD-046 · 任务现场、传感器和决策的同步录像

按任务开启录制，归档完成后可选择 `--layout showcase`。观众可在同一时间轴观察现场、地图、实测传感器与任务事件，点击章节回看停车和恢复。仿真通过显式选项读取激光与 IMU；实机接收经批准的设备插件提交的摘要。旧归档可用原先的命令回放。[录制与导出](task_recorder/README.md) · [设计与验收](docs/specs/SDD-044-task-recorder.md)

## SDD-045 · 插件双轨与板端组合

- **软件插件。** 三类试点覆盖经 HTTP 查询任务证据、提供 Session 服务、在隔离宿主内执行 Python 数列工具。Context 管理注册与清理，Fiber 记录每次装载和卸载。部署管理员可按版本和内容摘要查在途引用；既有计划持有原操作与配置的快照。[运行时接口](docs/plugin-runtime-mapping.md)
- **物理插件。** 相机采集在私有传感域运行。一个持久操作对应一个设备租约、采样产物与独立见证。操作未知时进入待核查。升级先排空，在源端仍然在线时证明停止订阅，再释放租约并核对原容器退出。底盘的 Core/Gateway 继续控制运动。[相机验收与现场契约](docs/testing/physical-camera.md)
- **部署。** 现场 profile 选取插件组合，站点锁固定制品和策略。部署分支由已提交的研发源码生成，`ROBOT_SOURCE` 可追到来源。首次启动用 observe 检查设备与时间域。[板端手册](deploy/robot/README.md)
- **回滚。** 软件先排空旧引用，再恢复通过验收的插件版本。对设备按原操作完成交接后，使用对应部署提交、已批准站点锁及镜像。保留原任务、证据卷和未知结果，具体复测入口见[验收计划](docs/testing/plugin-tracks.md)。
