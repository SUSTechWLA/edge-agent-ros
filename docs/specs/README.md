# SDD 规格总索引

按编号查阅行为规格、复测方法与证据。新增规格可从[写作模板](TEMPLATE.md)开始。

## Trek 开放世界长程任务

| 编号 | 研究问题与实验证据 |
|---|---|
| [SDD-165](SDD-165-tro-rua.md) | 公开异步调度组件与原号查询的[同场对照](../testing/tro-rua.md) |
| [SDD-166](SDD-166-tro-language.md) | 合成中文、偏序与故障后的[调度试验](../testing/tro-language.md) |
| [SDD-167](SDD-167-tro-navigation.md) | 重开通道、门牌复观与[巡检析因](../testing/tro-navigation.md) |
| [SDD-168](SDD-168-mission-continuation.md) | 三类工单、真实决策进程恢复及[验收重算](../testing/tro-mission.md) |
| [SDD-169](SDD-169-route-retention.md) | 路线记忆容量、保持与[规划回退](../testing/tro-retention.md) |
| [SDD-170](SDD-170-custody-transfer.md) | 双指抓持、改派和[放置恢复](../testing/tro-custody.md) |
| [SDD-171](SDD-171-matched-rua-orders.md) | 同一任务策略下的[RUA 组件整单比较](../testing/tro-matched.md) |
| [SDD-172](SDD-172-tro-stress.md) | 已查后排除与[一致性错分](../testing/tro-stress.md) |
| [SDD-173](SDD-173-visual-observation.md) | 从相机标牌投影到[整单交付与横移距离](../testing/tro-rgb.md) |
| [SDD-174](SDD-174-live-mission.md) | 未知楼层中的变化、复合义务和[交付前回查](../testing/tro-live.md) |
| [SDD-175](SDD-175-native-rua-loop.md) | [原生代理循环与相同站点预算](../testing/tro-native.md) |
| [SDD-176](SDD-176-tro-buildings.md) | [外部真实楼层几何与复杂阶段依赖](../testing/tro-buildings.md) |
| [SDD-177](SDD-177-human-commands.md) | [独立真人语料和路线复用](../testing/tro-human.md) |

## 活跃核心规格

| 编号 | 主题 |
|---|---|
| [SDD-001](SDD-001-runtime-trace.md) | 可以追问原因的端侧运行时 |
| [SDD-002](SDD-002-semantic-scene.md) | 从门内工位到室外庭院 |
| [SDD-003](SDD-003-simulation-system-tests.md) | 单机器人系统与故障回归 |
| [SDD-004](SDD-004-single-edge-lifecycle.md) | 单台 Edge 的持续任务、自动恢复与人工介入 |
| [SDD-006](SDD-006-runtime-plugins.md) | 可热插拔的共享服务与独立结果验收 |
| [SDD-007](SDD-007-module-eventbus.md) | 单 Edge 的模块事件总线与插件变更证据 |
| [SDD-008](SDD-008-plugin-manager.md) | 可独立部署的插件管理器与自主能力恢复 |
| [SDD-009](SDD-009-run-review.md) | 面向值班人员的运行复盘 |
| [SDD-010](SDD-010-session-evidence.md) | 可读任务会话与按需证据查询插件 |
| [SDD-012](SDD-012-authored-software-tools.md) | 从软件任务的能力缺口起草并热装只读工具 |
| [SDD-013](SDD-013-plugin-design.md) | 从作者拒绝记录生成可交付的插件设计草案 |
| [SDD-014](SDD-014-authored-software-provider.md) | 从插件设计生成可运行的纯软件 HTTP Tool |
| [SDD-015](SDD-015-independent-watchdog.md) | 独立 Watchdog 进程巡检与恢复 |
| [SDD-020](SDD-020-3d-map-plugin.md) | 可独立启停的三维地图 |
| [SDD-021](SDD-021-model-provider.md) | 可独立启停的本地与云端 Model Adapter |
| [SDD-022](SDD-022-camera-plugin.md) | 可热装的多路相机观测插件 |
| [SDD-023](SDD-023-lidar-input-plugins.md) | 可热装的三维雷达输入与 MID-360 契约 |
| [SDD-024](SDD-024-realsense-rgbd.md) | 对齐深度图与 RealSense D4xx 像素测量 |
| [SDD-025](SDD-025-large-campus-world.md) | 可独立安装的大型校园仿真场景 |
| [SDD-031](SDD-031-campus-workbench-replay.md) | 从校园地图回到可读任务记录 |
| [SDD-033](SDD-033-invalid-body-feedback.md) | 机体反馈失效时撤销观测与控制依据 |
| [SDD-035](SDD-035-sensor-health.md) | 端侧传感器质量巡检与恢复确认 |
| [SDD-038](SDD-038-rover-factory-calibration.md) | 无人车工厂标定验收与发布 |
| [SDD-039](SDD-039-frontier-mapping.md) | 无人车的已知自由空间探索与初始地图交付 |
| [SDD-044](SDD-044-task-recorder.md) | 默认关闭的通用任务录制插件 |
| [SDD-045](SDD-045-plugin-tracks.md) | 插件描述符 v2 与 soft / physical 双轨工作流 |
| [SDD-047](SDD-047-bounded-self-extension.md) | 从能力边界到可部署提供者的受控自进化 |
| [SDD-048](SDD-048-exploration-map.md) | 从实时探索到离线查看累计地图 |
| [SDD-049](SDD-049-kernel-plugin-boundaries.md) | 单仓内核与插件的运行边界 |
| [SDD-050](SDD-050-body-runtime.md) | Body Runtime 单底盘交接 |
| [SDD-051](SDD-051-unified-navigation.md) | 多机体导航插件与控制交接 |
| [SDD-055](SDD-055-extensible-perception-planning.md) | 可组合感知与多构型机器人规划 |
| [SDD-058](SDD-058-rover-indoor-mapping-navigation.md) | 轮式机器人室内外建图与语义导航 |
| [SDD-059](SDD-059-guided-sensor-calibration.md) | 静止机器人的自主外参标定 |
| [SDD-060](SDD-060-semantic-scene-queries.md) | 给端侧模型的空间查询 |
| [SDD-061](SDD-061-semantic-costmap-corridor.md) | 语义-空间解耦先验、单调安全代价与标定取景走廊升级 |
| [SDD-064](SDD-064-campus-long-horizon-agentic-navigation.md) | 大型校园长程多站 Agentic 导航、LingAo/四足双模语义代价与全链路前端诊断工作台 |
| [SDD-065](SDD-065-fastlivo2-rtk-semantic-map-fusion.md) | 面向实机双 MID-360 + D435 + 单天线 RTK 的 FAST-LIVO2 室内外超长程语义地图与导航融合 |
| [SDD-066](SDD-066-llm-topological-loop-and-roam-patrol.md) | 基于统一拓扑场景图的 LLM 环路/遍历推理与 ROAM 自主巡检闭环 |
| [SDD-067](SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) | 异构 ROS 控制适配层封装（`edge_adapter_wheeled`）与全自然语言三阶段自主闭环 |
| [SDD-068](SDD-068-six-layer-interactive-map-workbench.md) | 六层多模态地图可视化图谱与交互式前端工作台 |
| [SDD-069](SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) | 实车自主闭环就绪（LingAo + Orin NX）、无预建图在线滚动导航与 SLAM 解耦 ROS 图巡检 |
| [SDD-070](SDD-070-cloud-frontier-escalation-and-direct-control.md) | 云端前沿大模型协同：多厂商路由、边缘受阻自主修复与有界直接控制安全护盾 |
| [SDD-071](SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) | 交互式机器人本体数字孪生驾驶舱、可拖拽传感器浮窗与未精标定默认局部感知融合 |
| [SDD-072](SDD-072-universal-human-in-the-loop-interaction.md) | 通用人机协同交互与操作引导中心（Universal Human-in-the-Loop Interaction） |
| [SDD-073](SDD-073-task-pause-and-resume.md) | 通用任务暂停与恢复（Universal Task Pause & Resume） |
| [SDD-074](SDD-074-deterministic-skill-workflows.md) | 声明式 Skill Workflow 沉淀与原子工具双轨编排 |
| [SDD-075](SDD-075-outdoor-gnss-relocalization-and-manual-hd-map.md) | 面向室内外与 Jetson Orin NX 预算的 FAST-LIVO2 + GPS 位姿层融合、重定位与手动高精地图 |
| [SDD-076](SDD-076-hot-swappable-calibration-method-services.md) | 自主标定方法服务的在线安装与安全换版 |
| [SDD-077](SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md) | 面向 Jetson Orin NX 极致嵌入式收敛的双容器零拷贝架构、二进制栅格传输与真实外场 LAS 点云闭环验证 |
| [SDD-078](SDD-078-cpp-viz-fusion-and-zero-high-freq-python.md) | C++20 高频感知外参融合下沉与 Python 零高频裸流数据面 |
| [SDD-079](SDD-079-hierarchical-semantic-scene-graph-and-local-obstacle-perception.md) | 全局层级语义场景图与局部实时避障感知双层解耦架构 |
| [SDD-080](SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md) | C++20 局部动态避障追踪、/dev/shm 紧凑栅格与局部 A\* 加速核 |
| [SDD-081](SDD-081-console-light-dark-theme-tokens.md) | 控制台深浅双主题与语义配色令牌 |
| [SDD-082](SDD-082-outdoor-semantic-mapping-and-nl-scene-navigation.md) | 真实外场自主语义建图、自然语言场景图导航与局部动态避障全链路闭环 |
| [SDD-083](SDD-083-zero-rclpy-agent-core-bridge-and-cpp-supervisor.md) | 顶层 Agent 零-rclpy ROS 解耦桥接、有界并发加固与 C++20 轻量化边缘守护内核 |
| [SDD-085](SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md) | 边缘运行时收口优化、微包点云聚合与 Orin NX 实机负载基准验收 |
| [SDD-086](SDD-086-console-plugin-host.md) | 控制台前端插件宿主与声明式组件清单 |
| [SDD-088](SDD-088-console-instrument-readouts.md) | 控制台仪表读数与链路健康展示 |
| [SDD-089](SDD-089-console-task-submit-feedback.md) | 控制台任务弹窗的只读反馈 |
| [SDD-090](SDD-090-offline-field-autonomy-closing-gaps.md) | 真实场地离线自主导航闭环补齐（询问/试算/执行分离、自建图多实例重用、运动停稳回执、叠图与换版容错） |
| [SDD-092](SDD-092-console-query-task-result-workbench.md) | Console 声明式任务响应展示协议（`edge.task_presentation.v1`）与可热插拔交互工作台 |
| [SDD-094](SDD-094-cpp20-data-plane-safety-shield-and-orchestration-optimization.md) | C++20 数据面收敛、20 Hz SafetyShield 微核与零轮询编排优化 |
| [SDD-095](SDD-095-prelaunch-safety-parity-oci-hardening-and-console-concurrency.md) | 上车放行前安全准入等价、OCI 发布原子加固与工作台时效并发治理 |
| [SDD-096](SDD-096-multi-model-collaboration-evaluation-plugin.md) | 多模型协作评测指标插件：事前故障分层、配对证据归因与离线介入策略复算 |
| [SDD-097](SDD-097-nav2-roam-readonly-planner-fusion-and-ackermann-validation.md) | 第一阶段 Nav2 与 ROAM 只读规划融合及阿克曼异构底盘验证 |
| [SDD-143](SDD-143-sensor-closed-survey.md) | 感知闭环与回桩续扫 |
| [SDD-142](SDD-142-continuous-field-survey.md) | 全园连续探索与三维点云回放 |
| [SDD-141](SDD-141-sensor-missions.md) | 自主探索、室内外导航与连续感知回放 |
| [SDD-100](SDD-100-staged-skill-consolidation-and-site-overlays.md) | 阶段化可挂起技能、轨迹自动固化与冻结核站点覆盖层 |
| [SDD-117](SDD-117-project-site.md) | 公开项目站与三维仿真任务回放 |
| [SDD-150](SDD-150-site-bilingual.md) | 官网中英文双语与按访问者默认语言 |
| [SDD-156](SDD-156-trek-pages.md) | 远行 Trek 官网与三栋楼的巡检回放 |
| [SDD-157](SDD-157-building-replay.md) | 楼栋巡检仿真逐帧回放 |
| [SDD-118](SDD-118-public-handbook.md) | 公开文档、可复核演示与社区协作入口 |
| [SDD-130](SDD-130-field-interactions.md) | XLeRobot 按压开门与桌面推箱回放 |
| [SDD-133](SDD-133-explore.md) | 三维全景地图与楼栋室内漫游 |
| [SDD-137](SDD-137-interactive-harness.md) | 在公开回放中试算局部择路、重启和技能复用 |
| [SDD-126](SDD-126-survey-cameras.md) | 外场真彩点云、相机空间一致性与来源验证 |
| [SDD-125](SDD-125-manipulation-tool.md) | 统一操作工具、策略对照与感知回放来源 |
| [SDD-124](SDD-124-xlerobot-perception.md) | XLeRobot 外场点云感知、模型编排与任务复用 |
| [SDD-123](SDD-123-xlerobot-continuous.md) | XLeRobot 连续四站任务与同一物理时钟回放 |
| [SDD-120](SDD-120-approach-transfer.md) | 216 窗 XLeRobot 多视角回放、原记录分离与接近策略实验 |
| [SDD-119](SDD-119-simulation-replay.md) | 任务画面与传感器回放、XLeRobot 仿真对照、论文排版与许可 |
| [SDD-122](SDD-122-xlerobot-mission.md) | XLeRobot 四站巡检、按证据改道、抓放复核与断点续办 |

## 已合并与清理的过渡规格映射（28 份）

历史上体量较小、高度重叠或已被工程规范/后续大版本吸收的规格已收敛，原链接均已指向现行权威文档：

| 原编号 | 现行归属 | 处理说明 |
|---|---|---|
| `SDD-005` | [SDD-012-authored-software-tools](SDD-012-authored-software-tools.md) | 小步迭代已合并至主规格 |
| `SDD-011` | [SDD-007-module-eventbus](SDD-007-module-eventbus.md) | 小步迭代已合并至主规格 |
| `SDD-016` | [SDD-007-module-eventbus](SDD-007-module-eventbus.md) | 小步迭代已合并至主规格 |
| `SDD-017` | [SDD-013-plugin-design](SDD-013-plugin-design.md) | 小步迭代已合并至主规格 |
| `SDD-018` | [SDD-013-plugin-design](SDD-013-plugin-design.md) | 小步迭代已合并至主规格 |
| `SDD-019` | [SDD-014-authored-software-provider](SDD-014-authored-software-provider.md) | 小步迭代已合并至主规格 |
| `SDD-026` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-027` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-028` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-029` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-030` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-032` | [SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter](SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) | 工程规范已吸收 / 已被后续架构取代 |
| `SDD-034` | [SDD-025-large-campus-world](SDD-025-large-campus-world.md) | 小步迭代已合并至主规格 |
| `SDD-036` | [SDD-035-sensor-health](SDD-035-sensor-health.md) | 小步迭代已合并至主规格 |
| `SDD-037` | [SDD-035-sensor-health](SDD-035-sensor-health.md) | 小步迭代已合并至主规格 |
| `SDD-040` | [SDD-038-rover-factory-calibration](SDD-038-rover-factory-calibration.md) | 小步迭代已合并至主规格 |
| `SDD-041` | [docs/engineering-governance.md](../engineering-governance.md) | 工程规范已吸收 / 已被后续架构取代 |
| `SDD-042` | [SDD-044-task-recorder](SDD-044-task-recorder.md) | 小步迭代已合并至主规格 |
| `SDD-043` | [SDD-039-frontier-mapping](SDD-039-frontier-mapping.md) | 小步迭代已合并至主规格 |
| `SDD-046` | [SDD-044-task-recorder](SDD-044-task-recorder.md) | 小步迭代已合并至主规格 |
| `SDD-052` | [SDD-055-extensible-perception-planning](SDD-055-extensible-perception-planning.md) | 小步迭代已合并至主规格 |
| `SDD-053` | [SDD-055-extensible-perception-planning](SDD-055-extensible-perception-planning.md) | 小步迭代已合并至主规格 |
| `SDD-054` | [SDD-055-extensible-perception-planning](SDD-055-extensible-perception-planning.md) | 小步迭代已合并至主规格 |
| `SDD-062` | [docs/engineering-governance.md](../engineering-governance.md) | 工程规范已吸收 / 已被后续架构取代 |
| `SDD-063` | [SDD-068-six-layer-interactive-map-workbench](SDD-068-six-layer-interactive-map-workbench.md) | 小步迭代已合并至主规格 |
| `SDD-087` | [SDD-086-console-plugin-host](SDD-086-console-plugin-host.md) | 小步迭代已合并至主规格 |
| `SDD-091` | [SDD-090-offline-field-autonomy-closing-gaps](SDD-090-offline-field-autonomy-closing-gaps.md) | 小步迭代已合并至主规格 |
| `SDD-093` | [SDD-092-console-query-task-result-workbench](SDD-092-console-query-task-result-workbench.md) | 小步迭代已合并至主规格 |
