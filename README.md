# Edge Agent ROS

**让机器人通过自然语言接受任务，通过插件扩展能力，通过证据解释执行结果。**

**[交互式项目官网](https://sustechwla.github.io/edge-agent-ros/)**　·　[三维任务回放](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-4)　·　[研究手稿与附录](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper)　·　[实验边界](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

> **[历史项目页](docs/project-page/index.html)** · **[全景架构技术分享 Deck](docs/architecture/team-sharing.html)** · **[GitHub Wiki 全景百科](docs/wiki/Home.md)** · **[代码仓工程规范（代码·分支·Tag·多 AI 准则）](docs/engineering-governance.md)** · **[实车自主部署手册](deploy/robot/README.md)** · **[SDD 规格总索引（62 份核心）](docs/specs/README.md)** · **[版本变更记录](CHANGELOG.md)**

项目面向部署在机器人计算单元上的单机具身智能 Agent。用户目标转成受契约约束的确定性 Skill Workflow 或工具调用，由 ROS 2 执行与后置见证核验，遇到故障或能力边界诚实保留原因、执行状态与恢复依据。当前主干（基于 `v1.1.1` / ROS 包 `1.1.0` 持续演进至 `SDD-094`）已完成**确定性 Skill Workflow 与原子工具双轨编排（`SDD-074`）、传感器移动自动标定、零预置空白地图探索与六层交互语义图谱、ROAM 四通道长程/拓扑自然语言导航、异构底盘与 SLAM 无关适配层（`ros_adapter/`）、面向 `Jetson Orin NX` 的 C++20 感知/避障/20 Hz SafetyShield 微核加速与 `779 MB` 多阶段不可变 OCI 零源码交付（`SDD-077` ~ `SDD-085` / `SDD-094`）、云端前沿智脑受阻自修复（`SDD-070`），以及新一代零构建 3D 数字孪生驾驶舱（`#monitor`）、可热插拔前端插件宿主（`SDD-086`）、`edge.task_presentation.v1` 声明式任务交互工作台与真实外场 LAS 32/32 端到端离线闭环验收（`SDD-090` / `SDD-092`）**。

不同于多数将大模型 Prompt 直连 ROS 话题或把所有职责塞进单一 Tool 列表的 Agentic Robot，本系统融合了 **ROAM（*Science Robotics*）的“语义-空间解耦委托”思想**与 **dsh（DeepSeek Harness）/ Cordis 的工程范式**，针对物理机器人安全约束落地了**三元能力解耦（`Plugin / Service / Tool`）、软硬件双轨宿主（`Context/Fiber` vs `Physical Lease`）、后置独立见证（`Post-Execute Witness`）以及事实流与运动控制权正交分离**，并保留未来与 **SuperAgent 的 `Router / Worker` 角色**跨机协作的演进空间（当前实现为 Python 与 C++20/ROS 2 原生工程落地，并非上游 TypeScript SDK 兼容层，也尚未实现跨机器人调度）。

[ROAM 项目展示页](docs/project-page/index.html) · [GitHub Wiki](docs/wiki/Home.md) · [系统核心架构与 DSH 优势](#系统核心架构) · [全系统精读与排障定位手册](docs/architecture/system-study-and-troubleshooting.md) · [五层具身导航架构](docs/architecture/navigation-core.md) · [异构 ROS 与 SLAM 适配层](ros_adapter/README.md) · [三阶段自主闭环报告](docs/testing/end-to-end-autocal-explore-nav.md) · [快速运行](#快速运行) · [插件双轨与装卸边界](#插件升级的两条轨道) · [代码仓工程规范](docs/engineering-governance.md) · [Coding Agent 入口](AGENTS.md) · [Compose 分层索引](compose/README.md)

## 现在可以做什么

在大型校园、室内外园区或首次进场的实车环境下发高层空间关系、无预建图局部/GPS 坐标或连续多站指令——例如 **「从教学楼门厅出发，顺时针绕着教学楼转一圈再回教学楼门厅」**、**「逆时针绕着八道运动场跑一圈」**、**「依次前往校园前广场、西侧大草坪、林带西侧砾石口…」** 或 **「前往 GPS(52.00201, 4.37195)」**。云端 `deepseek-flash` 或本地 `Qwen3` 模型在统一室内外拓扑场景图（`walk_graph + structures`）上推理节点序列，经 DSH 有向环绕核验（`|ΣΔθ| ≥ 315°`、防生造坐标与断环零误动作拦截）后，交由四通道 **ROAM 语义走廊**（`risk / traversable / preferred / steppable`，解耦 `LingAo` 轮式硬否决与 `Unitree Go1` 四足台阶准入）与 **SLAM 无关双帧在线消漂**（`BaseSlamAdapter` 兼容 `FAST-LIVO2 / LIO-SAM / RTAB-Map / slam_toolbox` + 单天线 RTK `map ↔ odom` 平滑纠偏，室内无 GPS 自动切换 `INDOOR_ODOM_HOLD`）分段自主执行：Gazebo 实测单次不重启完成 **414.61 米**跨区巡航、**185.82 米**绕教学楼整圈重返无 GPS 室内门厅（消除 `4.22 m` 注入漂移，终点世界真值误差 **0.111 米**）以及 **435.83 米**八道运动场跑圈（消除 `8.89 m` 漂移，消漂率 **97.5%**），全程可在 **`#six-map-deck` 六层交互式地图图谱**实时联动拾取，并由零控制权 `PromoStudio` 插件自动多视角导播成片。[五层导航核心架构](docs/architecture/navigation-core.md) · [绕教学楼宣传片](artifacts/verification/sdd066-llm-topological-patrol-20261127/teaching-loop-showcase.mp4) · [运动场跑圈宣传片](artifacts/verification/sdd066-llm-topological-patrol-20261127/stadium-loop-showcase.mp4) · [长程巡航实录](artifacts/verification/sdd064-campus-long-horizon-20261127/campus-long-horizon-showcase.mp4) · [SLAM+RTK 融合报告](docs/testing/fastlivo2-rtk-semantic-fusion.md) · [SDD-069 实车就绪规格](docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md)

在移动四孔板标定工位输入「请帮我标定当前传感器」。本地 Qwen3 模型基于有来源的语义场景子图（`semantic_scene`）与 ROAM 语义空间代价走廊（`plan_capture_views` v6），驱动灵遨差速车围绕固定靶板自主换位、采样、去重、求解并完成留出孔心核验（Gazebo 实测 8 次换位全部停稳，留出孔心 RMS 5.80 mm，相对 SDF 安装真值误差 5.25 mm / 0.132°）。静止工位同样支持棋盘与四孔板人工出示标定及软件时间偏移估计。[移动自标定工位](docs/testing/fixed-rover-calibration.md) · [ROAM 标定实测回执](artifacts/verification/sdd061-roam-autocal-20261127/summary.json) · [静止工位与实车方法](docs/testing/guided-calibration.md)

在校园 Gazebo 任务台输入「前往校园前广场南侧露台」，轮式车可以从教学楼门厅出发，穿过门廊，沿广场步道到达露台。全校地图标出任务位置，放大图显示全程规划和实走轨迹。本次出发规划 22.24 米，Gazebo 实测行驶 21.79 米，到点误差 5.96 厘米。[观看完整导航演示](artifacts/verification/campus-long-navigation-20261124/campus-terrace-navigation.mp4) · [打开本次任务](http://127.0.0.1:8910/exploration-mission.html?task_id=campus-terrace-film-20261124-01) · [启动与真值验证](docs/testing/campus-smooth-navigation.md)

导航试算可按机体、地图和算法组合。Agent 能独立读取空间观测、查询融合定位、解析地点及生成路线，并支持在二值障碍硬否决之上叠加有界语义通行/偏好代价层（`SDD-061`）。Jetson 只读站点使用实时里程计，四种机体的路线和地面执行交接另有隔离夹具。[导航插件边界](navigation/README.md) · [板端接入与复测](docs/testing/navigation-plugins.md)

**看一次有人能读懂的运行录像。** 在校园门厅给无人车一句没有坐标的中文任务，点击“内核确认已停车”，同时观察地图帧龄、现场画面、激光回波、IMU 角速度和下发线速度；再看它在哪一刻取得新观测并重新选点。视频由已封存的十路数据离线生成。纯软件任务也能用同一插件。[分章回放](artifacts/verification/recording-showcase/mission-01/index.html) · [独立观测与原始归档](artifacts/verification/recording-showcase/mission-01/README.md) · [录制自己的任务](task_recorder/README.md)

仓库采用**单一常驻主干分支（`main`）+ 不可变多阶段 ARM64 OCI 镜像制品**交付模式。`main` 保存完整源码、文档、仿真、测试和验收记录；实机端通过 [`docker/Dockerfile.orin-runtime`](docker/Dockerfile.orin-runtime)（实测 **`779 MB`**，零编译器/测试/仿真）配合 [`scripts/orin_oci_release.py`](scripts/orin_oci_release.py) 与 [`scripts/orin_site_deploy.sh`](scripts/orin_site_deploy.sh) 按镜像摘要（`@sha256`）原子升级与一键回退，板端仅保留站点配置与 8 个持久化数据卷（不再克隆源码仓或依赖已退役的 `deploy/robot` 源码分支；`scripts/release_robot.py` 仅保留作离线源码投影兼容工具）。[快速部署与不可变发布](docs/deployment.md) · [板端操作手册](deploy/robot/README.md) · [无人车出厂与首次进场](docs/rover-commissioning.md)

大型校园实验采用代尔夫特理工大学的测绘建筑和正射影像。教学训练楼、机器人广场、八道运动场、草地和林带通过一条约 777 米的步道接入校园街网。打开日用任务台可看完整的 565 × 1,190 米校园，点「校园三维」浏览原模型，点「聚焦任务」查看教学楼门口的规划路线与实测轨迹。十个常驻容器共用一个校园世界。轮式车、无人机、四足和双足另有按需启动的专项仿真。[校园任务台](http://127.0.0.1:8910/exploration-mission.html) · [日用容器职责](docs/testing/campus-smooth-navigation.md#日用校园站) · [四种机体的查看与复测](docs/testing/campus-robot-view.md)

可选的三维点云地图、多相机预览、RGB-D 像素测距和模型适配器可以按需安装。同一规划入口支持本地 Ollama（针对 Qwen3 混合模型自动注入 `think=false` 与 `keep_alive` 常驻加速）与云端 DeepSeek 切换。用工作台观察各插件的状态、输入和装卸边界，可以从[感知与模型插件快速上手](docs/perception-model-quickstart.md)开始。

准备上机时，先在校园工作台下发“检查导航传感器”。打开任务会话，在“当前结果”中选择“查看证据”，即可从原始工具回执核对当时的传感器读数和采样时间。[四种机体的故障演练、恢复范围与上板顺序](docs/testing/edge-field-readiness.md)

| 能力 | 可以亲自验证的行为 | 入口 |
|---|---|---|
| 确定性 Skill 与已知地图自然语言导航 | 5 份内置声明式 Skill（`autonomous_exploration`、`outdoor_relocalization`、`scan_session`、`semantic_navigation`、`sensor_calibration`）实现高频流程 `0-LLM` 闭环；支持离线只读问询/路线试算/物理执行分离、`entity_id + map_revision` 地图换版拦截、503 断联防重单，以及 `12` 类可插件覆盖能力缺口与否定禁行零误动作诚实拒绝；基于外场 `3.32e8` 点 LAS 的仿真验收 **32 / 32 PASS** | [Skill Workflow 规格 (`SDD-074`)](docs/specs/SDD-074-deterministic-skill-workflows.md) · [离线外场闭环 (`SDD-090`)](docs/specs/SDD-090-offline-field-autonomy-closing-gaps.md) · [外场 32/32 验收报告](docs/testing/sdd091-prelaunch-field-acceptance.md) |
| 声明式任务展示工作台与前端插件宿主 | 基于 `console/web/plugin-host.js` 纳管 `17` 个声明式前端插件与浅/深语义主题令牌（`SDD-081/086/088/089`）；`task-result-workbench` 按 `edge.task_presentation.v1` JSON 动态渲染 10 类安全块（含未知工具自动证据内省、`registerBlockRenderer` 扩展、`JSON` 协议视图、3D/2D 琥珀金色只读试算路线叠图与优雅的「任务无法完成」诊断引导卡片） | [任务展示协议与工作台 (`SDD-092`)](docs/specs/SDD-092-console-query-task-result-workbench.md) · [前端插件宿主 (`SDD-086`)](docs/specs/SDD-086-console-plugin-host.md) · [观测台手册](docs/console.md) |
| Orin NX 嵌入式收敛、C++20 微核与不可变 OCI 零源码交付 | Orin NX Edge 容器组由 15 降至 4，经 `SDD-094` C++20 `SafetyShield`/ROAM 微核、`Journal.wait_due()` 零轮询与 `History.prune` O(k) 回收修复后，在 **`779 MB`** 多阶段零源码镜像上实测空载 CPU **`98.9–100.5%`**（`-72%`）、内存 **`196.6 MiB`**（`-75.8%`）、整板功耗 **`6.66 W`** / 结温 **`57.7 °C`**、`/scan = 9.99 Hz` | [C++20 微核与不可变交付 (`SDD-094`)](docs/specs/SDD-094-cpp20-data-plane-safety-shield-and-orchestration-optimization.md) · [Orin NX 实机基准 (`SDD-085`)](docs/specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md) · [双容器收敛 (`SDD-077`)](docs/specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) |
| 自然语言与拓扑巡检 | 单点/多站巡访、WGS84 经纬度路网吸附、“顺时针绕教学楼转一圈回门厅”闭环巡检；断头路建筑、偏离路网 GPS 或轮式遇台阶均 `0.00 m` 零误动作上报 | [导航核心架构](docs/architecture/navigation-core.md) · [LLM 拓扑巡检报告](docs/testing/llm-topological-patrol.md) |
| 室内外双帧定位与闭环规划 | SLAM 无关双帧融合（`FAST-LIVO2 / LIO-SAM / RTAB-Map` + 单天线 RTK）在线消除数米漂移、室内无 GPS 切换 `INDOOR_ODOM_HOLD`，无预建图下支持 `live-rolling-window` 在线坐标/GPS 导航；传感器自标定与四通道 ROAM 语义走廊按步闭环推进 | [实车就绪与 SLAM 适配](docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) · [RTK+SLAM 规格](docs/specs/SDD-065-fastlivo2-rtk-semantic-map-fusion.md) · [标定规格](docs/specs/SDD-059-guided-sensor-calibration.md) |
| 六层交互地图、3D 数字孪生驾驶舱与多视角录制 | 主观测台 `#monitor` 升级为零构建 **3D URDF 数字孪生驾驶舱**（4 视角切换、6 传感器热点拖拽浮窗、相机真彩/来源/RViz 高程三色点云、统一规划路径与 ROAM 走廊、`C++20 -O3` 静止闪烁 `-95%`）；园区工作台保留 `#six-map-deck` 六层图谱与 `#boundary-panel` 诊断，`PromoStudio` 自动多视角导播成片 | [3D 驾驶舱规格 (`SDD-071`)](docs/specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) · [观测台手册](docs/console.md) · [六层地图规格 (`SDD-068`)](docs/specs/SDD-068-six-layer-interactive-map-workbench.md) |
| 人机协同引导、任务暂停恢复与独立标定页签 | 通用人机协同中心（`SDD-072`：顶栏角标 + 全局提醒条 + 可选中文语音 + 右侧 SVG 动作指引抽屉，5 类交互与完整 `human.interaction.*` 审计）；全视图可暂停派发和恢复原任务，停车须核对原操作回执与新鲜里程计（`SDD-073`）；按需隔离的 `#calibration` 独立标定页签，切离自动停轮询省板端算力 | [人机协同规格 (`SDD-072`)](docs/specs/SDD-072-universal-human-in-the-loop-interaction.md) · [暂停恢复规格 (`SDD-073`)](docs/specs/SDD-073-task-pause-and-resume.md) · [全景技术分享 Deck](docs/architecture/team-sharing.html) |
| 插件扩展 | 注册 HTTP Tool；添加不暴露 Tool 的共享 Service，例如独立结果验收器或 Session 提供者 | [插件开发规范](docs/plugin-development.md) |
| 有界恢复 | 暂态错误退避重试；候选结果已保存时可续办验收；对未知物理结果保留待核查状态 | [任务账本与恢复](agent/README.md) |
| 模型路由、云端自修复与直接控车 | 本地 `Qwen3` 快脑 + 云端 `Claude / GPT-Astra / Gemini / DeepSeek` 慢脑分层协同：边缘受阻自动升级云端生成有界绕行/重观测修复方案（硬安全故障零绕过），并通过 `20 Hz` `SafetyShield` + 微步脉冲自动驻留支持前沿大模型安全直接控制五类机器人；软件缺口支持 0-Tool 受管演进 | [云端前沿协同规格 (`SDD-070`)](docs/specs/SDD-070-cloud-frontier-escalation-and-direct-control.md) · [Wiki 专题](docs/wiki/Cloud-Frontier-Brain-and-Direct-Control.md) · [插件作者](docs/plugin-authoring.md) |
| 运行巡检 | 可选的独立 Watchdog 直接读取 Agent 与 Console。归档失联期间保存事故，恢复后从持久游标补收任务受阻证据。重试预算耗尽时给出原因与人工步骤。 | [Watchdog 运行手册](docs/watchdog.md) · [架构评价与演进计划](docs/architecture/plugin-evolution.md) |

具名地点任务有不依赖模型的解析路径；自由表述的能力取决于模型及已注册工具。当前 Agent 同时支持一次性持久化步骤计划与受站点策略约束的多步闭环反馈计划（`feedback_plan`），尚不是无边界的通用开放世界自主循环。模型自写查询的实验也保留了失败记录，见 [Session 验收报告](docs/testing/session-evidence.md)。

## 快速运行

需要 Git、可运行 **Linux 容器**的 Docker Engine / Docker Desktop，以及 Docker Compose v2。ROS 2 Jazzy 和 Gazebo Harmonic 在容器内运行。

单底盘的 Body Runtime 可通过 `compose/body-runtime.yaml` 在隔离 Gazebo 中启用。使用原导航入口即可验证控制权交接、网关掉线停车和旧指令重放。[运行步骤与验收条件](docs/specs/SDD-050-body-runtime.md)

```sh
git clone https://github.com/ChaosOrderAI/dsh-edge-agent-ros.git
cd dsh-edge-agent-ros
```

| 环境 | 在项目根目录运行 |
|---|---|
| Windows PowerShell | `.\scripts\start.ps1` |
| Linux / Ubuntu / macOS，启动仿真 | `sh scripts/deploy.sh sim up` |
| 移动四孔板自标定仿真工位 | `python3 scripts/calibration_station.py up --mode sim-mobile` |
| Linux 实机，只读上板预检 | 按[首次上板](docs/board-first-boot.md)设置机体身份与话题，运行 `sh scripts/deploy.sh hardware observe`、`sh scripts/deploy.sh hardware preflight` |
| Linux 实车自主站点（LingAo + Orin NX，ROS 2 Humble） | 先按[上板手册](docs/board-first-boot.md)选择只读观察、基础独立服务或已交接站点的 `sh scripts/robot.sh orin` 双容器入口。现场语义设施发现需独立视觉来源与入图见证。 |

启动脚本检查服务和仿真观测是否就绪。首次构建需要访问 Docker Hub、Ubuntu 和 ROS 软件源；使用 Docker Desktop 配置的 VPN / 代理。可通过 `EDGE_BASE_IMAGE` 选择含相同 SDK 的预装[基础镜像](docker/Dockerfile.base)。服务器访问、ARM64 与板卡验收条件见[部署矩阵](docs/deployment.md)；以上命令不表示所有平台都完成了实机验证。

1. 打开[观测台](http://127.0.0.1:8765/)，下发 `去庭院巡检`。默认起点为工位，机器人沿标注路线经过门口。
2. 在[任务会话](http://127.0.0.1:8765/#sessions)查看 `navigate_place` 的目标、反馈和结果；成功记录中可追查地图版本、路线和 `observed_xy`。
3. 下发 `回到工位`，再试 `去维修区巡检`。后者应为 `BLOCKED`，原因是 `scene.place_inaccessible`。
4. 在[运行复盘](http://127.0.0.1:8765/#review)或事件页按任务 ID 查看原始证据，区分规划失败、工具失败和结果尚未证实。

以上默认 `:8765` 入门场景采用预标注庭院语义图快速验证最小闭环；若需验证**零预置空白地图自主探索（`survey_area` v2）、多视角语义地标确认、ROAM 四通道轮/足越障及六种交互式地图工作台**，请使用 `:8910` 探索与园区任务台（详见 [三阶段全自然语言闭环验收](docs/testing/end-to-end-autocal-explore-nav.md) 与 [场景设计](docs/semantic-scene.md)）。

<details>
<summary>直接使用 ROS 委托、取消任务与停止容器</summary>

```powershell
.\scripts\mission.ps1 run my-first-inspection "0.8,0.0" "0.8,0.7" --wait
.\scripts\mission.ps1 status my-first-inspection
.\scripts\mission.ps1 run cancel-example "-2,1" "0,0"
.\scripts\mission.ps1 cancel cancel-example --wait
docker compose ps
docker compose logs --tail 30 core gateway
docker compose stop
docker compose start
```

委托支持 1–8 个点，默认 x、y 均在 [-4,4] 米内（大型校园日用站通过场地配置放宽至授权区域），须给出可行路段；具名地点工具可以选择门口路径。同 ID、同目标重投返回原任务。客户端等待超时不会取消机器人动作，明确取消需调用 `cancel`。

账本保存在 Compose 命名卷 `state`，普通 stop/start 或 down/up 保留历史。重新创建仿真会复位场地，历史位置仍代表过去的运行。`SUCCEEDED` 要求相应契约的结果证据；运动取消需要核实停止。ROS 内核的 `RECOVERY_REQUIRED` 可能仍保留底盘占用，应按原操作 ID 对账；语言任务的同名状态也可能只是只读观测过期。查看诊断、`can_retry` 和[恢复边界](agent/README.md)，不要仅按状态名称重发运动。

</details>

## 系统核心架构

当前开源与学术界的多数 Agentic Robot 采用「LLM Prompt 直连 ROS 节点 / 万物皆 Tool」的扁平脚本结构，一旦进入真实物理闭环，极易出现上下文膨胀、运行期升级串扰、“接口返回 200 误判为物理到位”以及告警风暴越权驱动底盘等问题。本系统将 **dsh（DeepSeek Harness）** 的可组合运行时哲学引入具身机器人，形成了如下源码级核心架构：

![Edge Agent ROS 基于 DSH 范式的具身智能核心架构](docs/architecture/core-architecture.svg)

### 为什么采用 DSH（DeepSeek Harness）具身架构？

| 架构维度 | 传统 Agentic Robot 常见痛点 | 本系统的 DSH 具身工程设计 | 源码落点与可验证不变量 |
|---|---|---|---|
| **① 能力模型解耦** | 把日志查询、结果校验、代码修复全部塞进 LLM Tool 列表，上下文迅速膨胀且依赖模型“自觉调用” | **`Plugin ≠ Tool` 三元解耦**：`Plugin` 是装卸单元；模型只看精简 `Tool`；模块间共享 `Service`（`Definition / Provider / Consumer`）；独立验收与能力演进对模型暴露 **0 个 Tool** | [`edge_contracts/`](edge_contracts/) · [`examples/result-verifiers/`](examples/result-verifiers/README.md) · [`docs/harness-extensions.md`](docs/harness-extensions.md) |
| **② 生命周期与热插拔** | 直接覆盖 Python 函数或整机重启，升级时在途任务参数错位、订阅与连接句柄泄漏 | **Cordis 风格 `Context + Fiber` 双轨分治**：纯软件走 `SoftRuntime`（`apply(ctx)` 六原语、版本冻结预约、`draining` 排空、逆序 `await dispose`）；物理设备与运动走 `physical-controller`（独占租约、`epoch` 围栏、停稳交接，严禁热换代码） | [`agent/soft_runtime.py`](agent/soft_runtime.py) · [`agent/physical_controller.py`](agent/physical_controller.py) · [`SDD-045`](docs/specs/SDD-045-plugin-tracks.md) |
| **③ 副作用幂等与结果确认** | 把 HTTP 200 或模型文本当成物理完成；网络超时直接重发导致重复移动或二次采样 | **唯一 `operation_id` 账本 + 后置独立见证（`tools/post-execute` 映射）**：跨重试与重启复用原 `operation_id` 对账；提供者回执仅落为 `candidate`，须经 0-Tool `verify.*` 或 C++20 `edge_core`（`0.12 m` 到点 + `3` 帧静止）独立核验才写 `SUCCEEDED` | [`agent/kernel/verification.py`](agent/kernel/verification.py) · [`src/edge_core/`](src/edge_core/) · [`SDD-006`](docs/specs/SDD-006-runtime-plugins.md) |
| **④ 事实流与控制权边界** | 监听到话题告警即直接下发 `/cmd_vel`；跨任务共享全量对话历史导致幻觉污染 | **持久事实（`SessionEvent / EventBus`）与控制权严格正交**：仅幂等 `Source / Trigger` 三元组可建单；源端 `ModuleJournal` 先落盘再投递、消费方按游标续读；**发布事件绝不授予运动控制权**，`session.read` 按需提供带引用低噪投影 | [`agent/module_journal.py`](agent/module_journal.py) · [`sessions_plugin/`](sessions_plugin/README.md) · [`SDD-010`](docs/specs/SDD-010-session-evidence.md) |
| **⑤ 能力缺口自演进** | 遇到未知算子直接失败停摆，或允许大模型无隔离修改宿主代码破坏系统安全 | **证据驱动的受管能力演进闭环**：`capability_missing` 受阻事实唤醒 0-Tool `plugin-author / design / software-author` → 独立样本沙箱核验 → CAS 策略批准后热装至 `soft` 轨 → 凭 `parent_event_id` 续办原任务 | [`client/plugin_manager_watch.py`](client/plugin_manager_watch.py) · [`client/software_provider.py`](client/software_provider.py) · [`SDD-014`](docs/specs/SDD-014-authored-software-provider.md) |

### 控制流、双轨 Harness 与事实流拓扑

```mermaid
flowchart TB
    subgraph S1["1. DSH 触发源、模型适配与 0-Tool 巡检层"]
        TR["Source / Trigger 入口 · 三元组幂等受理"]
        MA["Model Adapter · 本地 Ollama Qwen3 / 云端 DeepSeek"]
        WD["Watchdog 独立消费者 (0-Tool) · 持久游标与断流补收"]
    end

    subgraph S2["2. DSH 任务内核 (agent/kernel/ · 语言任务终态唯一所有者)"]
        TK["Task / Ticket 事务账本 (tasks.db · SQLite WAL)"]
        PL["有界规划器 (planning.py) · 步级冻结计划 + feedback_plan 闭环"]
        AU["授权与绑定冻结 (catalog / authorization) · ServiceSnapshot.pin"]
        PV["Post-Execute 独立验收拦截 (verification.py) · 映射 dsh tools/post-execute"]
    end

    subgraph S3["3. Cordis 风格双轨插件 Harness (SDD-045 · edge_contracts/ 零依赖契约)"]
        SH["Soft 轨 (SoftRuntime · Context 六原语 + Fiber 逆序清理) · 预约排空热换版"]
        PH["Physical 轨 (physical_controller · PhysicalLedger) · 独占租约 / epoch 围栏 / 停稳交接"]
        SV["三元供给面 · Tool / Service (session.read・verify.*・route・topological_patrol) / 0-Tool Consumer"]
    end

    subgraph S4["4. C++20 物理运动权威、双帧融合与四通道 ROAM 层 (ROS 2 Jazzy)"]
        EC["edge_core + edge_gateway (C++20) · 单一底盘控制权 / 包络扫掠 / TTC 制动 / 0.12m + 3帧停稳证明"]
        PC["FAST-LIVO2+RTK 双帧融合与四通道 ROAM (SDD-061~066) · 滚动栅格 / steppable 轮足解耦 / 几何障碍单调否决"]
        RB["Gazebo 多机体仿真 (LingAo 差速・四足・双足・无人机) / Jetson Orin NX・RK3588 实机驱动"]
    end

    subgraph S5["5. DSH 持久事实脊柱、长程工作台、导播录制与受管演进闭环"]
        EB["ModuleJournal + Console history.db · 源端先落盘后投递 / 逐源游标去重"]
        WB["实时工作台与 PromoStudio (:8765 / :8910 · SDD-063~066) · 2D/3D 四通道语义地图 / 边界诊断 / 多视角录制"]
        EV["受管能力演进 (0-Tool Consumers) · 受阻事实 → 草案与受限代码 → 独立样本核验 → CAS 批准"]
    end

    TR -->|"POST /agent/tasks"| TK
    WB -->|"只读渲染 + 任务反向代理"| TR
    WD -->|"只读游标巡检"| TK
    TK <-->|"目录快照 + 语义子图 / 冻结步骤"| PL
    PL <-->|"结构化 JSON"| MA
    TK --> AU
    AU -->|"freeze_plan + 原 operation_id"| SH
    AU -->|"设备租约 + 原 operation_id"| PH
    SH --> SV
    PH -->|"NavigateTo / 物理采样"| EC
    EC <-->|"cmd_vel / odom / scan"| RB
    RB -->|"Image / Depth / PointCloud2 / IMU"| PC
    PC -->|"有来源空间事实与语义走廊"| SV
    PC -->|"只读语义地图与走廊投影"| WB
    SV -.->|"candidate 候选回执"| PV
    EC -.->|"独立到点与停稳见证"| PV
    PV -->|"verified 或 RECOVERY_REQUIRED"| TK
    TK & SH & PH & EC -->|"持久事件信封 (不授执行权)"| EB
    EB -->|"session.read / query_evidence"| WB
    EB -->|"capability_missing 游标触发"| EV
    EV -.->|"批准后热装至 Soft 轨并沿因果链续办"| SH
```

- **四个互不越权的状态所有者**：`Agent Kernel` 持有语言任务与步骤终态；`edge_core` + `edge_gateway` 持有物理运动控制权与停稳确认；`soft-host` / `physical-controller` 分别持有软件 `Fiber` 引用计数与硬件独占租约；`EventBus / history.db`、`Session` 与前端地图工作台只记录和投影已发生的事实，**发布事件不授予执行权，观测摘要也不改写任务终态**。[事件通路](docs/module-eventbus.md) · [DSH 术语与上下文映射](docs/harness-extensions.md) · [Cordis 运行时映射](docs/plugin-runtime-mapping.md)

### 插件升级的两条轨道

SDD-045 给两类插件提供了不同的升级入口。查询、会话和计算由 Python soft 宿主管理；直接读取原始相机的进程由部署控制器授予租约，必须有独立验收。板端通过 profile 选择插件与版本。第一次上板从只读 observe 开始。[现场快速启动](deploy/robot/README.md) · [版本与回退](CHANGELOG.md)

| 维度 | soft（纯软件） | physical（设备与物理作用） |
|---|---|---|
| 运行位置 | 第一方受信代码可在隔离的软插件进程内 inproc，第三方走 HTTP sidecar | 独立进程或容器 |
| 安装 | 受管运行时安装 | 部署期安装与现场授权 |
| 代码热更 | 关闭新准入，排空旧引用，显式 dispose 后加载新版 | 禁止运行时热替换代码 |
| 配置热更 | 通过 schema，仅影响获准范围 | 仅限不改变设备语义的白名单配置 |
| 依赖 | inject 等待；依赖失去后保留实例，拒绝依赖它的调用 | 设备 lease、健康检查、末端控制权和交接 |
| 效果 | read 或 idempotent | 允许 actuation；读取原始设备即使只读也走此轨 |
| 验收 | 契约与独立样例，保留原操作与回执 | 仿真、台架、独立验收及停稳／停采证据 |
| 版本 | SemVer、内容摘要、冻结 binding | 镜像摘要、部署提交和不可变版本 |
| 回退 | 排空后卸载或恢复原版 | 交接后重新部署原版本与已验镜像 |
| 权限 | 无设备与执行器网络，只开放批准的事实与软件服务 | 最小设备挂载、网络白名单和可信准入 |

P1 的三个试点可用一个实验理解。给 Agent 下发“求输入数列的平均值 [2,4,6]”，它冻结派生工具的版本和操作号，隔离的 soft-host 返回数值 4。通过 `session.read` 追查这次任务，再用 Evidence 的三项工具按需查询公开事实。一项已经冻结的操作会占住旧版本的引用，管理器等它排空后才能发布新代码。原始雷达订阅和底盘导航属于 physical。目标设计、实际 Python 接口和分阶段验收分别见[总规格](docs/specs/SDD-045-plugin-tracks.md)、[Cordis 运行时](docs/plugin-runtime-mapping.md)及[验收计划](docs/testing/plugin-tracks.md)。

在仓库根目录执行 `python tests/test_plugin_descriptor.py -v` 和 `python tests/test_soft_runtime.py -v` 可以先观察清单准入、换版与依赖失联。已有带完整源码提交标签的本地 P1 镜像时，执行 `python tests/system/soft_runtime_acceptance.py --image <本地镜像> --out artifacts/verification/plugin-tracks/<新运行号>/soft.json`。脚本建立独立 Compose 项目，注册真实提供者并保存验收记录。[现场安装命令与目录](docs/plugin-descriptor-v2.md#p1-现场安装) · [测试范围与记录](docs/testing/soft-runtime.md)

从一个实际案例开始，追查模型如何提出新工具、一次错误表达式如何进入下一次推理，以及哪个进程有权批准安装。[单机验收与故障对照](docs/testing/event-driven-evolution.md)

一次用户请求引出的功能缺口可以触发独立设计插件。它校验作者收据，再让模型按当时已安装的接口设计 Tool、Service 或事件消费者。对于可用受限文本操作表示的目标，独立编码作者能继续交付代码和工具清单。设备动作、新软件依赖、正式发布分别需要它们自己的验收与授权。[运行手册](docs/plugin-evolution-operations.md) · [模块间事件和授权](docs/module-eventbus.md) · [实测能力、瓶颈与迭代计划](docs/architecture/plugin-evolution.md)

**Plugin 是扩展单元，Tool 是供模型选择的操作，Service 是模块间使用的接口。** 一个插件可以提供多个 Tool / Service，也可以只消费事件。增加 Session、诊断或验收能力，不需要把它伪装成模型每次都要调用的工具。“一切皆插件”是扩展原则：新业务优先使用已有接口，必要时才新增最小的通用扩展点。保持接口、状态归属和资源交接可检验，比把所有类改名为 Plugin 更重要。

| 扩展对象 | 当前装卸边界 |
|---|---|
| HTTP Tool、共享 Service、Session 提供者、事件消费者 | 可在约定的查找/调用边界注册或撤回。Service 支持依赖解析、版本绑定和 `draining`；进程由部署方单独启动、停止。 |
| 提示、诊断文案、已安装 ROS 消息类型的观测清单 | 按各自读取周期更新；不会自动改变已保存计划、融合算法或执行策略。 |
| 导航场景、感知算法、运动内核和设备驱动 | 可以按现有协议替换实现，但当前需要协调重启或交接；尚无通用的有状态在线迁移。 |

`ready` 只表示服务声明及依赖可解析，不代表进程健康。目录层的 `draining` 拒绝新绑定、允许匹配的旧绑定继续；具体消费者仍有自己的检查，例如 Session 在读取期间遇到 draining 会拒绝该次结果。**当前没有同一 Service 多版本自动路由，也不能保证任意插件更换都零停顿。** [完整扩展矩阵](docs/harness-extensions.md#扩展矩阵)

## 为项目增加能力

开发者和 Coding Agent 使用同一套流程：[AGENTS.md](AGENTS.md) → [插件开发规范](docs/plugin-development.md) → [SDD 模板](docs/specs/TEMPLATE.md) → 实现与证据 → [PR 模板](.github/PULL_REQUEST_TEMPLATE.md)。

1. **先选择扩展点。** 模型需要主动选择的操作用 Tool；多个模块复用的能力用 Service；观察既有事实用事件消费者。先查已有接口，明确当前是否支持所需装卸行为。
2. **先落契约和验收。** 定义输入输出、上下文 ID、状态所有者、版本、失败与重试语义。列清安装、排空、卸载、旧任务和回退的预期。
3. **隔离实现。** 业务逻辑放在提供者中，消费者按公开契约调用；新增插件不直接修改其他模块的私有账本。需要新扩展点时，单独说明宿主改动的必要性。
4. **证明兼容。** 除新增功能成功外，测试依赖缺失、断连、换版、重复请求与在途任务；同时证明无关任务仍可用、原副作用没有重复执行。
5. **留可复查的证据。** 将 SDD、实现、测试、版本和运行结果关联。更新测试选择器的消费者依赖，使后续小改动可准确选测。

可从两个已有例子开始：**零 Tool 的结果验收插件**见 [result-verifiers](examples/result-verifiers/README.md)；**可替换的会话阅读服务**见 [sessions_plugin](sessions_plugin/README.md)。命名沿用 dsh / SuperAgent / ROS；新概念须说明与已有概念的可观察差别，不为同一职责另起名称。

## 目录与阅读路线

| 目录 | 职责 / 阅读后应能回答的问题 |
|---|---|
| [edge_contracts/](edge_contracts/) | 零外部依赖的公共契约层（33 个模块）：事件信封、v2 描述符、Skill Workflow、人机协同、声明式任务展示协议（`edge.task_presentation.v1`）、WGS84 ENU 与单天线 RTK 对齐、空间事实、语义场景子图、四通道语义空间代价图。 |
| [agent/](agent/README.md)（含 `agent/kernel/`） | 自然语言如何匹配声明式 Skill 或转为冻结步骤计划？任务账本、授权、独立验收、零 `rclpy` 桥接与软物理宿主如何分层？ |
| [plugins/](plugins/README.md)、[capabilities/](capabilities/)、[profiles/](profiles/)、[contracts/](contracts/)、[policies/](policies/) | 能力清单、5 份确定性 Skill Workflow（`plugins/skills/`）、v2 站点包与锁、提示/诊断目录及现场恢复策略在哪里配置？ |
| [src/](src/)、[ros_adapter/](ros_adapter/README.md)、[navigation/](navigation/README.md)、[exploration/](exploration/README.md)、[calibration/](calibration/README.md)、[perception/](perception/README.md)、[scene/](scene/)、[sim/](sim/) | C++20 运动内核/网关/高频感知与局部避障加速核（`edge_core`、`edge_gateway`、`edge_interfaces`、`edge_perception_cpp`，均为 `1.1.0`）、标准化异构 ROS 控制适配层（`edge_adapter_wheeled` 及五类机体清单）、LLM 拓扑环路与四通道 ROAM 走廊规划、长程子走廊接力与空白地图探索、多传感器标定、`FAST-LIVO2 + RTK` 融合与 Gazebo 仿真如何协作？（详见 [五层导航核心架构](docs/architecture/navigation-core.md) 与 [三阶段闭环验收](docs/testing/end-to-end-autocal-explore-nav.md)） |
| [model_provider/](model_provider/README.md)、[sessions_plugin/](sessions_plugin/README.md)、[evidence/](evidence/README.md)、[task_recorder/](task_recorder/README.md)、[console/](console/)、[analysis/](analysis/README.md) | 本地 Qwen3 / 云端多模型路由、可读 Session、按需取证、按任务录制与 `PromoStudio` 多视角宣传片导播、17 插件驱动 3D 驾驶舱与任务展示工作台、板端负载门禁与离线分析各自承担什么？ |
| [observations/](observations/README.md)、[examples/](examples/)、[client/](client/) | 如何接入额外 ROS 观测、独立 HTTP 提供者、插件管理器与 Watchdog 消费者？ |
| [scripts/](scripts/)、[docker/](docker/)、[compose.yaml](compose.yaml)、[compose.hardware.yaml](compose.hardware.yaml)、[compose/](compose/README.md) | 仿真主栈、板端主栈、60 个分层 Compose overlay、`deploy/robot` 纯净投影与运维脚本如何组织？ |
| [文档总目录](docs/README.md)、[SDD 总索引](docs/specs/README.md)、[GitHub Wiki](docs/wiki/Home.md)、[项目主页](docs/project-page/index.html) | 按任务查部署、代码与版本治理规范、架构、62 份核心规格（`SDD-001`–`SDD-092`）、验收报告、Wiki 百科及精选证据。 |
| [tests/](tests/) | 复跑契约、包边界与隔离仿真。系统套件写入 `.ci-results/system/runs/`；独立验收原件按运行号保存在 [artifacts/verification/](artifacts/verification/README.md)。 |

[代码仓工程规范（代码·分支·Tag·AI 准则）](docs/engineering-governance.md) 与 [贡献流程](CONTRIBUTING.md) 说明代码分层、双分支模型、语义化大版本 Tag（`v1.0.0`）和发布规范；[目标架构教材](docs/architecture/index.html) 用于学习后续方向。判断当前能力时，以实现、相应 SDD 的验收记录及其版本为准，不能把目标图当作已交付能力。

## 验证与能力边界

```sh
# 先查看改动会影响哪些消费者，再运行选中的测试
python tests/system_suite.py --changed-since origin/main --plan
python tests/system_suite.py --changed-since origin/main
# 云端 CI 默认执行的确定性契约与规划器阶段
python tests/system_suite.py --stages repository planner
# 发布候选在高配仿真机运行完整 Gazebo 回归
python tests/system_suite.py
```

测试使用隔离 Compose 项目；每次运行单独保存摘要、阶段日志和证据。真实模型推理需显式配置，可用 `--ollama-cache-volume edge-agent-ros_models` 复用本机模型卷；未执行的项目须标为跳过。[系统测试与选测规则](docs/testing/single-edge.md) · [插件验收记录](docs/evidence/runtime-plugins-sample.json) · [Session 验收](docs/testing/session-evidence.md)

仅改文档可运行 `python tests/document_contract.py -v`、`python tests/repository_contract.py -v`、`python scripts/check_sdd.py --base <开发基线>` 和 `git diff --check`。功能改动按依赖选测，执行内核、公共契约与发布候选遵守完整回归门槛。可用 `.\scripts\verify.ps1` 单独验证 C++ 执行和停车链路；长期运行与故障注入见 [SDD-004](docs/specs/SDD-004-single-edge-lifecycle.md)。

已验证的主要环境为工作站 Docker Linux 容器（含 Gazebo Harmonic 多传感器仿真与 Linux/ARM64 指令模拟）及部分 Jetson 只读感知与底盘短程台架试验。跨场地复杂导航、极端光照/反光环境下的标定精度及高速实机制动距离仍需按目标机型逐项现场验收。跨域 Brain / Edge 协作、通用有状态插件在线热迁移属于后续工作。能力扩展应逐项交付契约与证据，不能由一次仿真成功推断任意任务或无限运行已得到保证。
