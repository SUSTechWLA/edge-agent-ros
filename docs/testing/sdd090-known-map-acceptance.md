# 第一阶段签收 · 已知地图上的自然语言导航

范围为 Linux x86_64 ROS 2 仿真和桌面浏览器。地图、障碍物和底盘运动学是合成输入。Agent、Console 的任务与发布图接口、Survey、地图与路线提供者、SQLite 账本、Core 和 Gateway 均使用项目实现。[SDD-090 签收契约](../specs/SDD-090-offline-field-autonomy-closing-gaps.md) · [SDD-089 人机交互](../specs/SDD-089-console-task-submit-feedback.md) · [SDD-085 板端基准](../specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md)

## 复测

Windows 使用 PowerShell 7、项目 Python 入口、Node、桌面 Chromium 和本地 ROS 镜像。可通过 `CHROME_PATH` 指定 Chromium。正式入口默认从当前工作树重新编译 Core 与 Gateway，使用回环 HTTP 端口和容器内的私有 ROS 域。每次复测创建一个新站点，五个阶段共享同一组账本。

```powershell
pwsh -NoProfile -File scripts/project-python.ps1 -B tests/system/known_map_acceptance.py --output .ci-results/known-map-rerun/acceptance.json
pwsh -NoProfile -File scripts/project-python.ps1 -B tests/system/prelaunch_field_las_site.py artifacts/verification/sdd082-outdoor-semantic-nl-20261204/twin_render .ci-results/known-map-rerun/las
node --test tests/*.test.mjs
pwsh -NoProfile -File scripts/project-python.ps1 -B -m unittest -v tests.test_outdoor_semantic_scene_navigation tests.test_skill_workflows tests.test_sdd090_offline_field_autonomy
pwsh -NoProfile -File scripts/project-python.ps1 -B tests/test_package_boundaries.py -v
pwsh -NoProfile -File scripts/project-python.ps1 -B tests/test_selection.py -v
pwsh -NoProfile -File scripts/project-python.ps1 -B tests/system_suite.py --stages repository planner
pwsh -NoProfile -File scripts/project-python.ps1 -B scripts/check_sdd.py --base main
git diff --check
```

## AC 与证据

| AC | 观测方法 | 原件 |
|---|---|---|
| K1、K2 | 从非零实测位姿询问最近消防栓的距离。核对只读工具、路线、模型事件与 Core 建单数。停发定位，再注入无关坐标系，分别检查 Agent 拒绝原因。 | [阶段 1、2](../../artifacts/verification/sdd090-known-map/acceptance.json) · [35 条问询语料](../../tests/fixtures/sdd090-route-questions.json) |
| K3、K4 | 浏览器在 R1 真正点选第二扇门，R2 拦截旧修订。再点选 R2 第二个消防栓，在真实 POST 被接纳后丢弃响应，刷新遭遇 503，重提时核对 HTTP 次数、持久化任务 ID 和地图绑定。R1、R2 是场景内简称，原件保存两版完整摘要。 | [阶段 3](../../artifacts/verification/sdd090-known-map/acceptance.json) · [浏览器断连接重传](../../artifacts/verification/sdd090-known-map/browser-k4.json) |
| K4、K6 | 行驶中暂停并向 Console 界面注入双分量速度、单帧零速、缺项和过期样本。原件包含三行可见文本。单帧零速时另查实际 Gateway 尚无该段终态事件。解除显示注入后，使用正常 ROS 里程计与独立停稳回执。恢复后以同一任务的第二个运动段自然到点。 | [阶段 4、5、物理积分轨迹和 Gateway 原始事件](../../artifacts/verification/sdd090-known-map/acceptance.json) |
| K5 | 同帧多目标和重放、缺源图摘要或时间、提供者身份变化、慢请求挂起、温度或功耗缺测分别有回归。可选 C++ Supervisor 在三个不同预览清单下独立运行。 | [故障测试](../../tests/test_sdd090_offline_field_autonomy.py) · [八路并发原件](../../artifacts/verification/sdd090-known-map/query-isolation.json) · [C++ 原生运行记录](../../artifacts/verification/sdd090-known-map/native.json) |

标准 Python Agent 支持将桌面选中的实体和地图修订传到 Survey。可选 C++ Supervisor 接受自然语言预览和明确导航，向它提交结构化地图选取会被明确拒绝。其 116 个原生意图用例覆盖三种站点清单，使用测试提供的传感与到达结果。K6 中的实际停车和到达由原生 Core、Gateway 与仿真底盘共同产生。

## 2026-12-08 复审

本轮使用 `main b6392f8` 加本地升级和修复。源文件摘要随原件保存。五阶段运行使用 Chromium、Python Agent、Survey、由工作树重新编译的 C++ Core/Gateway 和积分底盘。试验启用与 Orin 嵌入式配方相同的空闲账本心跳。仿真制动减速度为 0.18 m/s²，让浏览器能够采样减速过程。任务终态、停车事件和积分终点均由相应运行时产生。

| 验收项 | 实测 | 原件 |
|---|---|---|
| 默认规划门禁 | 到达询问、等待确认、区域内未知设施、十一号消防栓各派发 0 次。明确要求驶向已入图大门派发 1 次。原生 Supervisor 在三种站点清单下执行 146 例。 | [逐项计数](../../artifacts/verification/sdd090-review-20261208/planner.json) · [原生回执](../../artifacts/verification/sdd090-review-20261208/native.json) |
| 只读问路与故障 | 最近消防栓路线 0.566 m。起点定位缺失、无关坐标系、旧修订选取均受阻。四次请求对 Core 的运动提交合计为 0。 | [阶段 1–3](../../artifacts/verification/sdd090-review-20261208/known-map.json) |
| 同名目标和弱网 | 用户从歧义结果卡点选第二个消防栓 `poi-ad2ddfd8fe752739`。地图修订 `ea6176e5d70a…`、请求、账本和已到达入口一致。POST 已受理后丢失响应、刷新 GET 503、重新输入后的接管仅发 GET。账本保留 6 个任务，其中 1 个真正派发导航。 | [点击、请求与账本](../../artifacts/verification/sdd090-review-20261208/known-map.json) |
| 暂停、恢复与独立停车 | 同一任务暂停时显示 0.350 m/s、0.080 rad/s，单帧双零后见证仍待定。恢复后独立 Gateway 在 300 ms 内记录 13 个静止样本。末端距选定入口 0.0426 m。两段运动关联同一任务，第一段 CANCELED，第二段 SUCCEEDED。 | [阶段 4–5 的可见读数和原事件](../../artifacts/verification/sdd090-review-20261208/known-map.json) |
| 外场 LAS 浏览器矩阵 | Edge 158 执行 19 组任务和 13 组界面检查。站点包含 11 处设施，累计 18 次运动提交、0 碰撞。三个指定反例的提交计数各为 18 → 18。浏览器 JS、Console 和插件宿主错误均为 0。 | [32 项逐项结果](../../artifacts/verification/sdd090-review-20261208/las-browser.json) · [地图、轨迹与源文件摘要](../../artifacts/verification/sdd090-review-20261208/las-site.json) |

Node 全套 87/87。指定的场景、Skill、SDD-090 三组共 20 项，另加展示与 Core 桥接契约共 31 项通过。包边界 2/2，选择器 30/30。Ubuntu 24.04.5 x86_64 的四个新增默认 planner 模块 27/27，部署契约 2/2。LAS 输入是已有扫描的栅格与 RGB 体素缓存，车辆、相机投影和 GNSS 遥测由仿真生成。[Linux 逐例日志与运行身份](../../artifacts/verification/sdd090-review-20261208/linux-ci.json)

默认 CI 命令 `tests/system_suite.py --stages repository planner` 的本机运行 ID 为 `20261208T032020Z-47a19173`。两个阶段均通过。Windows 运行共发现 749 项 unittest，44 项因 POSIX、ROS 域或媒体依赖等条件跳过。另在断网的 Ubuntu x86_64 环境完整执行 planner，运行 ID 为 `20261208T032346Z-f58a126d`，共 599 项，30 项按环境条件跳过，阶段通过。完整 Gazebo 手动工作流及 GitHub 托管任务留待发布流程。

板端现状以 SDD-085 的原始采样复算。扫描频率 4.98 Hz、空载 CPU 降幅 66.19%、并发错误 150 个，温度和功耗未采集。上车前仍须完成 ARM64 镜像核对、现场视觉和定位配准、真实制动以及整板负载验收。回退使用现场原镜像、配置和原卷，先按原操作核对停车与账本，并完成控制权交接。[复算结果](../../artifacts/verification/sdd090-review-20261208/orin-gate.json) · [部署与回退入口](../board-first-boot.md)

## 2026-12-07 实测

桌面 Edge 158 经 Agent HTTP 执行五个连续阶段。任务账本保留五个 ID，分别对应成功的问距、两次故障试算、旧图拒单与唯一生效的导航。站点起点为 `(-0.25, 0.125) m`。第一个消防栓的可行路线长 0.566 m，问距、无定位、异帧、旧图四次提交合计运动数为零，全程模型调用为零。

R1 点选的第二扇门在 R2 被拒。R2 中第二个消防栓的 ID 为 `poi-ad2ddfd8fe752739`，地图修订以 `219dd26d0f4b` 开头。浏览器重新键入原指令后经 GET 接回已入库任务 `79461a69-17b5-4cb1-ac2b-7e1d6b6bdee1`，接管阶段 POST 次数为零。原任务的第一运动段以停车取消结算，第二段恢复并完成到达。原操作 `/step/1` 的终点见证指向第二段 `/leg/2/waypoint/1`。入口为 `(2.3125, 0.3125) m`，底盘积分终点为 `(2.2613, 0.3086) m`，相差 0.05135 m。最后 14 个静止样本跨越 325 ms。原始记录保留坐标、采样时刻、速度、Core 终态和 Gateway 事件 ID。[五阶段完整记录](../../artifacts/verification/sdd090-known-map/acceptance.json)

Node 前端 74/74，指定三个 Python 模块 17/17，分层 2/2，测试选择器 30/30。系统套件 `20261207T054224Z-1708e744` 的 repository 与 planner 均通过；本地记录在 `.ci-results/system/runs/20261207T054224Z-1708e744/summary.json`。文档契约 3/3，`check_sdd.py --base main`、工作树及暂存区的 `git diff --check` 均通过。签收记录中的 26 份源码及原生意图记录中的 9 份源码摘要均与工作树一致。

8 个慢请求已全部进入执行槽时，健康接口耗时 1.479 ms，诊断耗时 1.223 ms。负载测量来自开发机回环。板端审计的缺温度和缺功耗场景分别返回 FAIL。

## 回退与待验

在途任务先停止派发，按原 task、tool operation 和 leg 核对 Core 终态及 Gateway 停稳事件。浏览器保留待对账 ID，使用现有 Agent 完成接管或明确核销，再切回上一套匹配的 Console、Agent、Skill 和 Survey 提供者。保留任务、地图和会话账本；新绑定版本的在途操作由原版本完成交接。未发布的工作树基线为 `d61e09a`，实机使用已验证的发行版本和配套配置回退。[仓库发行与投影规范](../engineering-governance.md)

本次没有驱动 LingAo 实车，也没有采集 Orin NX 随车热功耗。真实地图配准误差、GNSS 可用性、场地视觉识别率、制动距离、导航精度和持续负载需要独立上车验收。
