# Edge Agent ROS 文档目录

第一次运行从仓库首页的“快速运行”开始。要知道机器人为什么停下，可以依次读任务会话、对应的现场错误码和该版本的故障实测。要新增能力或使用 AI 辅助编码，则从工程治理规范、插件接口、规格和消费者测试开始。[ROAM 风格项目主页](project-page/index.html) · [GitHub Wiki 全景百科](wiki/Home.md) · [代码仓工程规范](engineering-governance.md) · [快速运行](../README.md#快速运行) · [Coding Agent 开发入口](../AGENTS.md)

| 我想做什么 | 从这里读 |
|---|---|
| 浏览项目全景介绍、3D 驾驶舱 UI 升级、ROAM 对比设计、六层交互地图与实测宣传片 | **[ROAM 风格项目展示主页](project-page/index.html)** · **[全景架构技术分享 Deck](architecture/team-sharing.html)** · **[GitHub Wiki 全景百科](wiki/Home.md)** · **[SDD 规格总索引（62 份）](specs/README.md)** · [版本变更记录](../CHANGELOG.md) |
| 了解确定性 Skill Workflow（5 份 0-LLM 技能）、离线外场 LAS 32/32 验收与任意自然语言边界拦截 | [Skill Workflow 规格 (`SDD-074`)](specs/SDD-074-deterministic-skill-workflows.md) · [离线外场闭环 (`SDD-090`)](specs/SDD-090-offline-field-autonomy-closing-gaps.md) · [真实外场 LAS 上线前验收报告](testing/sdd091-prelaunch-field-acceptance.md) |
| 查看 Orin NX 嵌入式运行时收敛、C++20 微包点云聚合/避障加速、实机基准与资源模拟编排 | [Orin NX 实机基准 (`SDD-085`)](specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md) · [双容器收敛 (`SDD-077`)](specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) · [C++20 避障加速 (`SDD-080`)](specs/SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md) · [零-rclpy 桥接 (`SDD-083`)](specs/SDD-083-zero-rclpy-agent-core-bridge-and-cpp-supervisor.md) |
| 了解团队与多 AI Agent 的代码分层规范、分支治理、语义化大版本 Tag（`v1.0.0`）与发版门禁 | **[代码仓工程规范：代码、分支、版本 Tag 与多 AI 协作准则](engineering-governance.md)** · [参与贡献与发版](../CONTRIBUTING.md) |
| 从头精读全系统每个模块、进程端口、ROS 2 话题、关键算法阈值与故障定位速查表 | **[全系统细节精读与故障定位手册](architecture/system-study-and-troubleshooting.md)** · [具身智能导航核心架构（L4 → L0）](architecture/navigation-core.md) |
| 接入异构机器人底层 ROS 控制适配层（轮式/四足/无人机/机械臂/人形），复现三阶段闭环，或将整套自主建图与语言导航部署到实车（LingAo + Orin NX） | [异构 ROS 控制适配指南](../ros_adapter/README.md) · [三阶段全自然语言闭环验收报告](testing/end-to-end-autocal-explore-nav.md) · [SDD-067 规格](specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) · [SDD-069 实车自主就绪与 SLAM 解耦规格](specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) |
| 系统了解 `L4 → L0` 五层具身导航架构、模块边界、坐标链与实测指标 | [具身智能导航核心架构与实现全景](architecture/navigation-core.md) · [导航规划模块](../navigation/README.md) · [探索与长程接力会话](../exploration/README.md) · [感知与双帧融合](../perception/README.md) |
| 执行全校数百米多站巡航、LLM 绕楼/跑圈拓扑推理或 `FAST-LIVO2 + RTK` 室内外导航 | [全校超长程多站导航](testing/campus-long-horizon-navigation.md) · [FAST-LIVO2 + 单天线 RTK 融合](testing/fastlivo2-rtk-semantic-fusion.md) · [LLM 拓扑巡圈闭环](testing/llm-topological-patrol.md) |
| 让机器人在静止或自主换位工位完成相机与雷达标定、时间偏移估计 | [移动四孔板自标定](testing/fixed-rover-calibration.md) · [四孔板与实车采集](testing/four-hole-calibration.md) · [静止棋盘工位](testing/guided-calibration.md) · [软件时间标定](testing/sensor-time-calibration.md) |
| 看教学楼连续轨迹跟踪、行人动态让行与 ROAM 语义空间代价规划 | [校园平滑导航与日用十服务站](testing/campus-smooth-navigation.md) · [语义场景子图契约](specs/SDD-060-semantic-scene-queries.md) · [ROAM 语义空间代价层](specs/SDD-061-semantic-costmap-corridor.md) |
| 查看主栈与 60 个分层 Compose 覆盖文件、内核与公共契约边界 | [Docker Compose 分层索引](../compose/README.md) · [内核与契约边界规格](specs/SDD-049-kernel-plugin-boundaries.md) · [仓库结构与文档同步](engineering-governance.md) |
| 看机器人第一次进入陌生环境怎样选点、在哪儿复查、出故障怎样恢复 | [校园录像与逐步核验](testing/unknown-campus.md) |
| 给仿真、真机或软件任务按需打开和关闭录制，导出时间线与视频 | [通用录制插件](../task_recorder/README.md) |
| 看一条真实仿真任务如何下发、运动、遇错、恢复与停车 | [完整任务录像与可点击章节](../artifacts/verification/rover-long-mission/continuous-02/video/index.html) · [原始观测与复现方法](testing/rover-mission-video.md) |
| 给一台新车交付精简代码、工厂标定，验证第一次进场建图 | [无人车出厂、首次进场与板端交付](rover-commissioning.md) |
| 准备真机首测，复盘多机体故障，判断哪些问题能自动恢复 | [首测预检与只读任务](testing/hardware-first-run.md) · [现场验收与升级记录](testing/edge-field-readiness.md) · [首次上板](board-first-boot.md) |
| 启动校园，查看四种机体、具名任务、关节测量和连通步道 | [校园部署](../scene/campus_large/README.md) · [机器人近景与验收](testing/campus-robot-view.md) · [插件边界](testing/campus-plugin.md) |
| 给工作台加 3D 地图、相机、MID-360 或 RealSense 输入，切换本地 Qwen3 或云端 Claude / GPT-Astra / Gemini / DeepSeek 自修复与直接控车 | [云端智脑自修复与直接控车 (`SDD-070`)](specs/SDD-070-cloud-frontier-escalation-and-direct-control.md) · [Wiki 专题](wiki/Cloud-Frontier-Brain-and-Direct-Control.md) · [全栈快速上手与逐项撤下](perception-model-quickstart.md) · [真实模型选工具记录](evidence/workbench-model-routing.json) |
| 部署仿真、模型或板端，知道哪些平台已有实测 | [部署](deployment.md) · [模型配置](model.md) · [板卡验收](architecture/board-validation.md) |
| 在观测台使用 3D URDF 数字孪生驾驶舱（`#monitor`）、声明式任务展示工作台（`edge.task_presentation.v1`）、前端插件宿主、深浅主题、人机协同中心、一键暂停锁车、独立标定页签（`#calibration`）与六层多模态地图 | [观测台与 3D 驾驶舱手册](console.md) · [声明式任务工作台 (`SDD-092`)](specs/SDD-092-console-query-task-result-workbench.md) · [前端插件宿主 (`SDD-086`)](specs/SDD-086-console-plugin-host.md) · [深浅主题 (`SDD-081`)](specs/SDD-081-console-light-dark-theme-tokens.md) · [仪表与只读守卫 (`SDD-088`/`089`)](specs/SDD-088-console-instrument-readouts.md) · [3D 驾驶舱 (`SDD-071`)](specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) · [人机协同 (`SDD-072`)](specs/SDD-072-universal-human-in-the-loop-interaction.md) · [任务暂停恢复 (`SDD-073`)](specs/SDD-073-task-pause-and-resume.md) · [会话与取证](sessions.md) |
| 看懂任务执行、资源占用、停车与重启 | [ROS 接口](v1/interfaces.md) · [任务内核](v1/core.md) · [执行网关](v1/gateway.md) |
| 给已有系统增加 Tool、Service 或事件消费者 | [插件开发指南](plugin-development.md) · [术语和已实现的扩展点](harness-extensions.md) |
| 让 Agent 提出工具，检查谁能发布、如何续办原任务 | [插件作者](plugin-authoring.md) · [插件管理](plugin-manager.md) |
| 让运行中的 Agent 把能力缺口交给设计与编码插件，查每一步为何继续或停止 | [Compose 安装、暂停与取证](plugin-evolution-operations.md) · [设计与接口快照](specs/SDD-013-plugin-design.md) · [软件编码候选](specs/SDD-014-authored-software-provider.md) |
| 让新插件记录异常和版本变化，按来源追查事实 | [模块事件总线](module-eventbus.md) · [ROS 消息与归档读取](module-events.md) |
| 运行巡检、查看人工介入原因或核对失联后的补收 | [Watchdog 手册](watchdog.md) · [故障窗口的实际记录](evidence/watchdog-acceptance.json) |
| 把 AI 提出的新算法做成可以热装的文本 Tool | [设计草案](specs/SDD-013-plugin-design.md) · [候选、验收和批准发布](specs/SDD-014-authored-software-provider.md) |
| 对照语言模型实际写对、写错、修正、交付和撤回的案例 | [系统验收与积压复现](testing/event-driven-evolution.md) · [模型正反样本](evidence/software-author-acceptance.json) |
| 评估下一步的架构与开发范围 | [单机能力评价、EventBus 与插件演进](architecture/plugin-evolution.md) · [目标架构教材](architecture/index.html) · [首版 PRD](v1/PRD.md) · [SDD 规格总索引（62 份）](specs/README.md) |
| 找到一次测试的输入、运行环境和结论 | [单机故障与选测](testing/single-edge.md) · [Watchdog 与 AI 工具集成实测](testing/plugin-evolution.md) · [实测报告](testing/) · [首版验收](v1/validation.md) · [精选证据](evidence/) |

## 文档与证据放在哪里

仓库根目录的 `evidence/` 是可运行的取证服务源码。`docs/evidence/` 是随代码版本发布的样本，新人可以直接打开。`plugins/derived/` 是 Docker 挂载的现场工具注册目录，清单由受管发布流程写入，空目录也有运行用途。源码目录中的 Python `__pycache__/` 由解释器按需生成，可以清理。

| 内容 | 维护位置 | 何时更新 |
|---|---|---|
| 使用手册、架构和公共契约 | `docs/*.md`、`docs/architecture/`；首版模块手册在 `docs/v1/` | 入口、行为或设计改变时更新对应手册。模块目录的 README 维护实现和安装细节 |
| 开发规格与验收标准 | `docs/specs/SDD-*.md` | 开工前写输入和预期，验收后补实测与变更记录 |
| 对测试结果的解释 | `docs/testing/` | 标出版本、运行号、环境、命令、结果及待验范围，链接对应样本 |
| 随版本交付的证据 | `docs/evidence/` 保存界面、发布证据和验收摘要；独立验收的精选原件保存在 [artifacts/verification/](../artifacts/verification/README.md) 对应运行号下 | 报告直接引用原件。界面截图和数值来自同一次实验时放在一起 |
| 教材插图和示意图 | `docs/assets/` 或所属教材目录 | 图与正文同步维护 |
| 本机的完整日志、轨迹、镜像包 | 系统套件写入 `.ci-results/system/runs/<运行号>/`，独立验收写入 `artifacts/verification/<运行号>/`，手工导出镜像写入 `artifacts/images/` | 运行工具生成，本地默认保留。需要分发独立验收原件时按运行号逐文件纳入 Git |

例如复盘 v0.1 的一次停车回弹，先读[联合验收报告](v1/console-validation.md)，再打开[原失败样本](../artifacts/verification/20261117-031103-3a9cc1/cancel.json)和[修复后的对照](../artifacts/verification/20261117-031532-ae63c8/cancel.json)。同一运行号的其他本机日志就在原件旁边。

早期版本的观测台与发布材料现分别位于 [evidence/console/](evidence/console/) 和 [evidence/releases/](evidence/releases/)。运行号与文件名沿用原记录。查看旧提交时，使用该提交对应的路径。
