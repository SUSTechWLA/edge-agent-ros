# 远行 Trek 文档

[项目首页](../README.md)　/　[English](README.en.md)　/　[交互官网](https://sustechwla.github.io/edge-agent-ros/)　/　[研究手稿](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper)　/　[更新记录](../CHANGELOG.md)　/　[软件许可](licensing.md)

| 想做什么 | 入口 | 验证范围 |
|---|---|---|
| 运行公开代码 | [Docker 仿真](handbook.md#快速运行) · [庭院往返](semantic-scene.md) | 默认 Gazebo 场景预先标注地名，适合核对试算、执行、拒绝和停稳 |
| 核对跨楼导航 | [从空图到返航](https://sustechwla.github.io/edge-agent-ros/missions/index.html) · [三维地图](https://sustechwla.github.io/edge-agent-ros/explore/index.html) | [34 栋建筑、112 层](testing/sdd133-explore.md)是环境规模，见[任务覆盖范围](testing/sdd141-missions.md) |
| 复核自主委托 | [浏览案例](https://sustechwla.github.io/edge-agent-ros/?lang=zh#adaptive) · [模型分工](wiki/Adaptive-Missions.md) · [离线复核](../research/trek-194/README.md) | [独立研究实验](testing/sdd194-missions.md)使用合成输入，需单独运行 |
| 了解空图探索 | [探索决策图](architecture/exploration-core.svg) · [公开 Survey](../exploration/README.md) | 区分开发版绕行示意、公开前沿选点和实际覆盖 |
| 验证新实验选版 | [调用和复测](architecture/exploration-and-release.md) · [版本绑定图](architecture/experiment-release.svg) · [公开验收摘要](acceptance/SDD-199-experiment-plans.md) | 合成输入验证选版、重试和撤回，不派发实验 |
| 了解定位恢复 | [公开版室外定位](testing/outdoor-gnss-relocalization-and-hd-map.md) · [开发版进展](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Localization-and-Recovery) | 开发版使用独立构建，公开检出的功能以本仓源码和配套测试为准 |

- 想读懂一次任务？[核对实验](#核对实验) · [排查任务](#排查任务) · [查找原始记录](#文档与证据放在哪里)
- 想接入自己的系统？[开发插件](#开发插件) · [导航与感知](#导航与感知) · [接入设备](#接入设备)
- 准备提交改动？[贡献流程](../CONTRIBUTING.md) · [工程规范](engineering-governance.md) · [规格索引](specs/README.md) · [编码助手指引](../AGENTS.md)

## 核对实验

[XLeRobot 任务证据、复核方法与引用方式 →](research.md)

[持续进化与技能撤回](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Evolution) · [跨代能力得失](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Continual-Learning) · [实验补表与复算程序](https://raw.githubusercontent.com/wiki/SUSTechWLA/edge-agent-ros/downloads/Edge-Agent-ROS-Evolution.zip)

### 动作回执齐全，为什么还是失抓？

[早期广场抓取记录](evidence/sdd122/mission.json)中，七个操作都有回执。夹爪在闭合前已接触工件，闭合时两指均未握住。连续四次失抓后，系统在隔离条件下调整接近高度。

在仓库根目录用 Node.js 22+ 运行，无需 ROS、模型或显卡。

```sh
node docs/site-src/inspect.cjs failure
node docs/site-src/inspect.cjs report
node --test tests/site_contract.mjs
```

前两条命令分别读取[原始任务记录](evidence/sdd122/mission.json)的失抓诊断和结果汇总。第三条检查公开数据与站点文件。也可以在[交互时间轴](https://sustechwla.github.io/edge-agent-ros/#mission)按阶段查看证据。

> [!NOTE]
> 路线在自采外场栅格上计算，封路与重启为故障注入。抓放证据来自 XLeRobot 仿真档案。工单将这些记录按任务依赖重放，无法据此估计实机全程耗时或续航。

[受阻与重规划](https://sustechwla.github.io/edge-agent-ros/missions/index.html?at=blocked) · [独立跨工位复验](research.md) · [站点构建](site-src/README.md)

### 其他实验各自验证了什么？

- [外场 LAS 任务与界面检查](testing/sdd091-prelaunch-field-acceptance.md)包括 19 组任务和 13 组界面检查。32 项通过对应该次仿真和浏览器验收，与上方抓放记录分别计数。
- [Nav2 与 ROAM 同图对照](testing/sdd097-nav2-roam-fusion-acceptance.md)区分只读规划、运动输出和阿克曼底盘适配，附成对结果与轨迹。
- [单机故障矩阵](testing/single-edge.md)说明如何选测和定位失败阶段。[测试报告目录](testing/)按实验列出版本、输入、命令与未测范围。

## 排查任务

先找到 `task_id`，再用 `operation_id` 核对同一动作的请求、重试与结果。回执缺失时先核对原操作，避免重复执行。

1. **任务停在哪一步？** 从[观测台运行复盘](console.md#从运行复盘读懂一台机器人的工作)进入[会话与证据](sessions.md)，对照[任务账本](../agent/README.md)检查规划、工具和验收状态。
2. **哪个模块给出这个结论？** 查[事件总线](module-eventbus.md)、[ROS 消息与归档](module-events.md)。事件记录事实，运动授权和任务终态由各自的执行模块决定。
3. **断连后怎样恢复？** 查看[独立巡检](watchdog.md)的持久游标与人工介入原因，对照[故障窗口样本](evidence/watchdog-acceptance.json)和[现场故障清单](testing/edge-field-faults.md)。
4. **如何保留下一次现场？** 按需启用[通用录制插件](../task_recorder/README.md)。可参考[仿真任务录像目录](../artifacts/verification/rover-long-mission/continuous-02/video/index.html)及[从原始观测生成录像](testing/rover-mission-video.md)。

<details>
<summary>观测台、地图与人机交互</summary>

- 查看现场　[操作手册](console.md) · [数字孪生驾驶舱](specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) · [六层地图](specs/SDD-068-six-layer-interactive-map-workbench.md) · [仪表读数](specs/SDD-088-console-instrument-readouts.md)
- 协同操作　[人工协助](specs/SDD-072-universal-human-in-the-loop-interaction.md) · [暂停与恢复](specs/SDD-073-task-pause-and-resume.md) · [只读反馈](specs/SDD-089-console-task-submit-feedback.md)
- 增加组件　[前端插件宿主](specs/SDD-086-console-plugin-host.md) · [任务结果展示协议](specs/SDD-092-console-query-task-result-workbench.md) · [深浅主题](specs/SDD-081-console-light-dark-theme-tokens.md)

</details>

## 开发插件

先看[插件开发指南](plugin-development.md)和[现有扩展点](harness-extensions.md)。由模型选择操作时注册 Tool，模块间共享能力时提供 Service，只观察事实时实现事件消费者。业务逻辑由提供者持有，消费者通过公开契约调用。

- 复用固定流程　[声明式技能](specs/SDD-074-deterministic-skill-workflows.md) · [现有技能清单](../plugins/skills/) · [工具契约](../plugins/README.md)
- 验证插件输出　[独立验收器示例](../examples/result-verifiers/README.md) · [插件管理器](plugin-manager.md) · [共享服务与版本绑定](specs/SDD-006-runtime-plugins.md)
- 接入语言模型　[本地和云端配置](model.md) · [模型路由样本](evidence/workbench-model-routing.json) · [受阻时升级模型的边界](specs/SDD-070-cloud-frontier-escalation-and-direct-control.md) · [历史专题](wiki/Cloud-Frontier-Brain-and-Direct-Control.md)
- 评估可替换性　[软件与设备两条轨道](specs/SDD-045-plugin-tracks.md) · [内核与公共契约](specs/SDD-049-kernel-plugin-boundaries.md) · [软件换版测试](testing/soft-runtime.md)

<details>
<summary>追查一次能力缺口如何产生候选工具</summary>

从[插件作者](plugin-authoring.md)读起，沿[设计草案](specs/SDD-013-plugin-design.md)和[软件候选](specs/SDD-014-authored-software-provider.md)追踪。再按[安装、暂停与取证](plugin-evolution-operations.md)检查独立样本、批准、换版与原任务续办。

[模型生成的正反样本](evidence/software-author-acceptance.json) · [事件积压与复现](testing/event-driven-evolution.md) · [巡检与工具联调](testing/plugin-evolution.md) · [现状与演进方向](architecture/plugin-evolution.md)

</details>

## 导航与感知

从[五层导航架构](architecture/navigation-core.md)查坐标系与模块边界，从[系统排障手册](architecture/system-study-and-troubleshooting.md)查进程、端口、话题和算法阈值。

- 从空白地图到目的地　[探索与长程接力](../exploration/README.md) · [导航规划](../navigation/README.md) · [标定、探索与导航联调](testing/end-to-end-autocal-explore-nav.md)
- 从地点到可执行路线　[场景查询](specs/SDD-060-semantic-scene-queries.md) · [语义代价层](specs/SDD-061-semantic-costmap-corridor.md) · [离线问询、试算与执行](specs/SDD-090-offline-field-autonomy-closing-gaps.md)
- 检查定位与传感器　[感知与双帧融合](../perception/README.md) · [FAST-LIVO2 与 RTK](testing/fastlivo2-rtk-semantic-fusion.md) · [室外重定位](testing/outdoor-gnss-relocalization-and-hd-map.md) · [地图、相机、雷达与模型接入](perception-model-quickstart.md)
- 核对标定方式　[移动四孔板工位](testing/fixed-rover-calibration.md) · [四孔板采集](testing/four-hole-calibration.md) · [静止棋盘工位](testing/guided-calibration.md) · [时间偏移](testing/sensor-time-calibration.md)

[场景范围与历史证据](testing/sdd141-cleanup.md)列出旧版回归夹具的适用范围。

## 接入设备

确认[部署环境](deployment.md)和 [Compose 分层](../compose/README.md)后，先按[首次上板](board-first-boot.md)进行只读检查。控制交接、设备标定和真实工况分别验收。判断实车是否可运行时，请核对目标设备和软件版本的现场验收记录。

- 准备现场　[出厂与首次进场](rover-commissioning.md) · [首测预检](testing/hardware-first-run.md) · [现场验收记录](testing/edge-field-readiness.md) · [板卡验证范围](architecture/board-validation.md)
- 适配机器人　[异构 ROS 适配指南](../ros_adapter/README.md) · [本体控制契约](specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) · [SLAM 解耦与就绪条件](specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md)
- 评估 Orin NX　[资源基准](specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md) · [运行时与外场 LAS](specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) · [C++20 避障](specs/SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md) · [ROS 桥接](specs/SDD-083-zero-rclpy-agent-core-bridge-and-cpp-supervisor.md) · [不可变镜像交付](specs/SDD-094-cpp20-data-plane-safety-shield-and-orchestration-optimization.md)

## 文档与证据放在哪里

一次可复核的改动要能从[规格](specs/README.md)找到实现、验收条件和[测试报告](testing/)，再从报告回到对应版本的原件。比如早期一次停车回弹，可对读[联合验收报告](v1/console-validation.md)、[失败样本](../artifacts/verification/20261117-031103-3a9cc1/cancel.json)与[修复后对照](../artifacts/verification/20261117-031532-ae63c8/cancel.json)。

- 使用手册和架构在 `docs/`、[架构目录](architecture/)及各模块 README。改动时同步维护正文、插图和[规格变更记录](specs/TEMPLATE.md)。
- [精选样本](evidence/)随版本发布。[独立验收原件](../artifacts/verification/README.md)按运行号逐文件选入 Git。报告应标明环境、复测命令、结果和未验证范围。完整日志保留在本地，公开前移除现场身份、凭据和私有数据。
- [项目站](https://sustechwla.github.io/edge-agent-ros/)只发布[站点目录](site/)。[在线 Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki)独立维护研究手稿和下载。发现差异可[提交资料勘误](https://github.com/SUSTechWLA/edge-agent-ros/issues/new?template=evidence.yml)。

<details>
<summary>本地目录、旧版文档与历史材料</summary>

- 根目录的 [evidence/](../evidence/README.md) 是取证服务源码。`plugins/derived/` 是现场工具注册挂载目录，即使为空也有运行用途。`__pycache__/` 由 Python 自动生成。
- 系统套件写入 `.ci-results/system/runs/<运行号>/`，独立验收写入 `artifacts/verification/<运行号>/`，手工镜像导出到 `artifacts/images/`。截图与数值使用同一运行号，历史路径按当时提交查阅。
- 首版资料　[需求](v1/PRD.md) · [ROS 接口](v1/interfaces.md) · [内核](v1/core.md) · [网关](v1/gateway.md) · [验收](v1/validation.md)
- 历史归档　[观测台](evidence/console/) · [发布记录](evidence/releases/) · [旧版 Wiki 源稿](wiki/Home.md) · [旧项目页](project-page/index.html)
- 本地 HTML 教材　[目标架构](architecture/index.html) · [团队分享](architecture/team-sharing.html)。在本地浏览器中打开，按当前代码和对应验收记录判断实现范围。

</details>
