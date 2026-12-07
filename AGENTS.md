# Coding agent 的项目入口

工作单位是一条可验证的行为变化。开始前必读 [README](README.md)、**[代码仓工程规范（代码·分支·版本 Tag·多 AI 准则）](docs/engineering-governance.md)**、[插件开发规范](docs/plugin-development.md)、[贡献约定](CONTRIBUTING.md)，以及 [SDD 规格总索引](docs/specs/README.md) 中覆盖相关模块的规格。当前实现以源码和带版本的验收记录为准；目标架构图中的 `PluginHost` 等设计接口不能当作已存在的 SDK。

## 开发约束

在 Windows 上用 PowerShell 7 的 `scripts/project-python.ps1` 运行本项目的 Python 命令。入口核验 python.org 解释器和运行库的 PSF 签名。Windows PowerShell 5.1 如果禁用了脚本文件，可在该环境直接调用已核验的 PSF 基础解释器的绝对路径。保留原有系统执行策略。

1. **“尽量一切皆插件”是项目的长期架构原则，先选择插件入口，再改宿主。** 新模块按插件职责设计，优先使用已有 Tool、Service、事件消费者、观测或配置扩展点；Session、诊断、恢复策略和标定算法同样适用。旧模块在后续设计和改动中逐步梳理并改进插件边界，写清当前耦合、目标接口、迁移和回退，不将历史例外作为新模块继续耦合的理由。复用现有注册路径，不新建平行的插件框架，不要求所有实现继承一个包含全部职责的基类。确实缺少扩展点时，在 SDD 中说明最小宿主变更、旧行为兼容及受影响消费者，再实现它。当前实机任务以稳定运行和可验证闭环优先，不为落实原则而自动扩大为全仓重构；未完成的旧模块改造明确留作后续工作。
2. **明确 Definition / Provider / Consumer。** 先写输入输出、调用方向、状态所有者、权限和依赖；消费者通过公开契约调用。提供者内部可以复用通用库，但不能让消费方导入其私有实现或直接修改它的账本。插件 ID 不应成为核心中硬编码业务分支的依据。
3. **按契约传递上下文。** 保留调用契约已有的 task、trace、operation、request 和父事件关联，按需传递有来源的事实。ID 用于定位，不等于共享全部模型历史。业务策略放在插件内；工具副作用、任务终态和运动控制权仍由相应所有者决定。发布 Event 不等于授权执行。
4. **热插拔必须有明确边界。** 在规格中写安装、首次发现、依赖缺失、draining、换版、卸载、重启、回退对新请求和在途工作的影响。目录 ready 不等于健康，draining 不等于已排空，删清单不等于设备已交接。按实际 Consumer 验证行为；例如 Session 读取期间进入 draining 会拒绝该次结果。当前不能热替换的旧模块应明确标注。
5. **版本和证据不能省略。** 行为变更升级插件版本并保留源码/镜像身份；binding 是清单与依赖摘要，不是服务二进制摘要。带副作用的重试复用 operation ID，按原操作对账；不能因超时或换版直接再做一遍。接入既有事件契约，记录请求、结果、错误、恢复和发布变更；对持久性、缺样、容量、敏感数据及保留期写清限制。
6. **先落 SDD，再落实现。** 将输入、成功/失败判据与兼容约束写成稳定 AC；从[模板](docs/specs/TEMPLATE.md)开始。沿用同一契约的修复可更新已有规格。短期分支完成后，在「变更记录」追加原因、路径、复测命令、结果和待验范围。提交及 PR 引用 SDD 编号。
7. **按消费者回归。** 对待提交改动运行 `python tests/system_suite.py --changed-since HEAD --plan`，对整条 PR 使用目标分支作基点。新增跨模块依赖时，同时更新[测试选择器](tests/test_selection.py)的规则和断言。除新插件测试外，覆盖在途任务、原副作用次数、无关任务、旧数据和事件读取；未知路径、公共执行契约及发布候选扩大回归。纯文档检查与完整发布门槛见[贡献约定](CONTRIBUTING.md)。
8. **术语和交接可追查。** 沿用 [dsh / SuperAgent / ROS 术语](docs/harness-extensions.md#团队共用的术语)。必要的新概念须给出最接近的原词、不同的所有者或生命周期，以及可观察的例子。结束时交付“SDD → 实现 → AC 对应测试 → 实际证据 → 回退入口”，说明未验证项；不能只写“测试通过”。
9. **代码分层、分支投影与语义化 Tag 严守硬红线。** 仓库根目录严格保持 9 个受管文件（Compose 覆盖层统一归入 `compose/`）；严守 `edge_contracts/`（仅标准库）→ `agent/kernel/` → 提供者单向导入边界（`tests/test_package_boundaries.py`）；上层业务与 SLAM 节点名/具体底盘驱动解耦（`BaseSlamAdapter`、`BaseRosControlAdapter`、`INDOOR_ODOM_HOLD`）；纯算法逻辑禁止顶层 `import rclpy`。严禁直接手改 `deploy/robot`（仅由 `scripts/release_robot.py` 单向生成），附注发行标签 `vMAJOR.MINOR.PATCH` 须与全部 `src/**/package.xml` 版本一致（大更新采用 `v1.0.0`、`v2.0.0` 等大 Tag），细则见 [代码仓工程规范](docs/engineering-governance.md)。
10. **确定性优先，调用 LLM 必须具备必要性（`SDD-074`）。** 凡是能通过确定性代码、状态机或声明式 Skill Workflow（`plugins/skills/*.skill.json`）解决的高频标准流程（如传感器标定、自主探索建图、语义与拓扑常规导航、预检/打分/几何校验），严禁在执行环路中每步重复调用 LLM；同时必须保留底层原子工具对 LLM 开放，仅在自由意图解析、跨领域复合任务编排、模糊语义消歧或未覆盖异常诊断等**确有必要**的环节才调用 LLM。每条新增的 LLM 调用路径均须在 SDD 中论证其必要性及降级/回退路径。

## 定位模块与验证入口

新增传感器时先确认标准 ROS 消息、采样时间、坐标系和状态所有者。地图消费点云/TF，相机预览消费 Image 或 CompressedImage，像素测距消费对齐深度和彩色标定。新增模型优先复用现有 Model Adapter 请求和路由，核对谁可以向外发送数据。用插件独立启停、故障时无关任务的实测结果以及来源完整的图像/模型回执验收。[SDD-020 至 SDD-024 的入口与命令](docs/perception-model-quickstart.md) · [隔离验证](docs/testing/map-and-model-plugins.md)

| 需要定位的问题 | 先查什么 | 可用验证 |
|---|---|---|
| 前端任务展示卡片、`edge.task_presentation.v1` JSON 协议、3D/2D 试算路线叠图或无法完成任务拦截呈现 | [SDD-092](docs/specs/SDD-092-console-query-task-result-workbench.md)、`edge_contracts/task_presentation.py`、`console/web/task-result-workbench.{js,css}` 与 `agent/planning.py`（`OUTCOME_TERMS`） | `tests/test_task_presentation.py`、`node --test tests/console_task_result_workbench.test.mjs` 与 `scripts/console_theme_tokens.py check` |
| 离线外场询问/试算/执行分离、地图换版拦截（`map_revision_changed`）、503 防重单或暂停三态见证 | [SDD-090](docs/specs/SDD-090-offline-field-autonomy-closing-gaps.md)、`edge_contracts/scene_graph.py`、`agent/planning.py`、`exploration/survey_session.py` 与 [外场 32/32 验收报告](docs/testing/sdd091-prelaunch-field-acceptance.md) | `tests/test_sdd090_offline_field_autonomy.py`、`tests/planning_contract.py` 与 `tests/system/prelaunch_field_las_site.py` |
| Console 前端插件宿主、深浅语义主题令牌、仪表趋势读数或只读任务弹窗守卫 | [SDD-081](docs/specs/SDD-081-console-light-dark-theme-tokens.md)、[SDD-086](docs/specs/SDD-086-console-plugin-host.md)、[SDD-088](docs/specs/SDD-088-console-instrument-readouts.md)、[SDD-089](docs/specs/SDD-089-console-task-submit-feedback.md)、`console/web/plugin-host.js` 与 `console/web/plugins/manifest.json` | `node --test tests/console_plugin_host.test.mjs`、`node --test tests/map_semantic_workbench.test.mjs` 与 `scripts/console_theme_tokens.py check` |
| Orin NX 运行时收敛、C++20 感知微包聚合/SHM 局部避障或板端负载/热功耗门禁 | [SDD-085](docs/specs/SDD-085-edge-runtime-consolidation-and-orin-nx-benchmark.md)、[SDD-077](docs/specs/SDD-077-orin-nx-two-container-consolidation-and-real-las-field-autonomy.md)、[SDD-080](docs/specs/SDD-080-cpp20-local-obstacle-tracker-shm-grid-and-fast-astar.md)、`src/edge_perception_cpp`、`scripts/embedded_control_plane.py` 与 `analysis/orin_benchmark_gate.py` | `tests/test_sdd085_edge_consolidation.py`、`tests/test_package_boundaries.py` 与 `compose/emulate-orin-nx.yaml` |
| 标定/探索/导航为什么走 Skill 还是回退 LLM，或新增声明式 Skill Workflow | [SDD-074](docs/specs/SDD-074-deterministic-skill-workflows.md)、`edge_contracts/skill_workflow.py`、`agent/skill_workflows.py`、`plugins/skills/*.skill.json` 与 `GET /agent/skills` | `tests/test_skill_workflows.py` 与 `tests/test_feedback_planner.py` |
| 实车（LingAo + Orin NX）上车联调、异构本体适配或切换 SLAM 后端 | [异构 ROS 适配层](ros_adapter/README.md)、[SDD-067](docs/specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) 与 [SDD-069](docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md)。核查 `ros_adapter.graph_inspector`（话题/QoS/服务/TF）、墙钟新鲜度、`attended_hardware` 双重确认及 `/cmd_vel -> vehicle_mode_mux` 仲裁链 | `tests/test_hardware_autonomy_readiness.py`、`tests/test_ros_control_adapter.py` 与板端 `compose/hardware-autonomy.yaml` 预检 |
| 六层交互式语义地图、ROAM 四通道越障或室内外双帧融合异常 | [五层导航核心架构](docs/architecture/navigation-core.md)、[SDD-064](docs/specs/SDD-064-campus-long-horizon-agentic-navigation.md)～[SDD-068](docs/specs/SDD-068-six-layer-interactive-map-workbench.md)。核查 `edge_contracts/semantic_costmap.py`、`slam_gnss_bridge.py`（`INDOOR_ODOM_HOLD`）与 `#six-map-deck` | `tests/test_fastlivo2_rtk_fusion.py`、`tests/test_topological_patrol.py`、`node --test tests/map_semantic_workbench.test.mjs` |
| 能力缺口为什么没有触发设计、编码或发布 | 顺着[运行手册](docs/plugin-evolution-operations.md)查源事件、私有收据、已选接口、独立样本和批准摘要。订阅新事实时复用带持久游标和重试预算的消费者，并由新插件持有自己的状态 | `tests/test_plugin_design_watch.py`、`tests/test_software_author_watch.py` 覆盖中断与重投，`tests/system/software_provider_acceptance.py --automatic` 检验原请求至热装、运行及撤回 |
| 独立巡检报错、观察者重启或归档失联 | [Watchdog 手册](docs/watchdog.md)与 [SDD-015](docs/specs/SDD-015-independent-watchdog.md)。看归档身份、补收区间、原事故和恢复操作身份 | `tests/test_watchdog.py` 覆盖故障窗口，`tests/system/watchdog_acceptance.py` 在 Docker 中核对重启后的真实源事件 |
| AI 编写了新的纯软件 Tool | [SDD-014](docs/specs/SDD-014-authored-software-provider.md)。验明设计来源、批准摘要、独立样本和请求原文字节，再查询受管发布收据 | `tests/test_software_provider.py` 与 `tests/system/software_provider_acceptance.py`。后者支持 `--model-cache` 实测 Ollama 生成的候选 |
| 插件证据有断层，或要开发 AI 提议的软件能力 | [EventBus 缺口与恢复](docs/specs/SDD-007-module-eventbus.md)、[数列工具](docs/specs/SDD-012-authored-software-tools.md)、[插件设计草案](docs/specs/SDD-013-plugin-design.md)。从原生受阻任务查作者、受管发布、续办和原操作，私有草案只作开发输入 | 运行 `tests/test_series_tools.py`、`tests/test_plugin_design.py`。隔离系统入口包括 `module_bus_acceptance.py`、`plugin_manager_acceptance.py` 及 `plugin_design_acceptance.py`，均在 `tests/system/`。 |
| 自然语言目标、工具绑定、插件收据 | `agent/planning.py`、`agent/service.py`、`plugins/README.md` | `python3 tests/planning_contract.py -v`，故障/重试见 `tests/console_resilience.py` |
| 运动授权、结果未知、重复调度 | `src/edge_core`、`src/edge_gateway`、`src/edge_interfaces` | `scripts/verify.ps1` 在独立 Gazebo 实例中用世界真值验收 |
| 原始传感器、融合、不新鲜的状态 | `perception/`、`observations/`、`console/server/observer.py` | 容器内运行 `python3 -m unittest discover -v -s /opt/edge/console/server` |
| 保存、回放、事件导出 | `console/server/history.py`、`docs/console.md` | 以同一任务和操作 ID 核对源事件、重启后记录与回放时间 |
| 值班人员想知道“现在在做什么，哪一步出了问题” | [运行复盘](docs/console.md#从运行复盘读懂一台机器人的工作)、[SDD-009](docs/specs/SDD-009-run-review.md)；任务终态由 Agent 持有，实时观测和归档序号由 Console 提供 | 先跑 `console/server/test_run_review.py` 的 HTTP 契约，在独立仿真运行 `tests/system/console_browser.mjs` 核对桌面和移动端任务、异常与回放 |
| 人和模型需要低噪声会话，或按需查询某个调用 | [SDD-010](docs/specs/SDD-010-session-evidence.md)、[会话与证据手册](docs/sessions.md)，提供者位于 `sessions_plugin/` 和 `evidence/`，Console 通过 `session_service.py` 调用注册服务 | 两个插件目录的契约测试核对事实、来源和预算；`session_plugin_acceptance.py` 验证独立提供者替换、卸载和恢复；`session_evidence_acceptance.py` 验证自然语言复盘与源值一致 |
| 现场插件失联、版本突变或 AI 候选发布 | 查 [EventBus 读法与接入](docs/module-eventbus.md)、`agent/module_journal.py`、`console/server/journal_ingress.py`；用源身份区分操作、观察及诊断 | 在独立 Docker 运行 `tests/system/module_bus_acceptance.py`；按 [SDD-007](docs/specs/SDD-007-module-eventbus.md) 对照来源、父事件和副作用计数 |
| 自动安装候选后怎样完成原用户工作 | 从[插件管理模块](docs/plugin-manager.md)查候选、现场规则、受管发布版本及绑定到只读工具的后续任务 | `tests/system/plugin_manager_acceptance.py` 验证无人工逐步推动时的完整链路，按 [SDD-008](docs/specs/SDD-008-plugin-manager.md) 复核 |
| 新任务遇到能力缺口，需要开发工具 | 先查注册目录、原任务的终态事件和本机可用的观测。按[插件作者手册](docs/plugin-authoring.md)选择只读声明或独立 HTTP 提供者 | 从独立期望样本开始，执行草案检查和隔离 Docker 热更新测试，再发布到授权目录 |
| 工具报告完成，现场结果未证实，或插件离线 | 先区分 `tool.response`、`verification_pending` 与步骤终态 `verified`。查看 `steps[].verification` 的要求、绑定和已通过回执，再用 `GET /agent/services` 查询所需原版本。[SDD-006](docs/specs/SDD-006-runtime-plugins.md) | 在独立 Docker 运行 `tests/system/runtime_plugin_acceptance.py`，用提供者侧的操作计数核对重启及重试是否重复执行 |

排障从现场版本和任务 ID 开始。用 `git show <sha>:<path>` 读取当时行为，用 `git log --follow -- <规格路径>` 查契约演变。将故障转成可复跑用例，保留修复前后的结果。公开证据使用可分发的测试输入，不复制现场密钥或私有运行数据。

提交前运行 `python scripts/check_sdd.py --base <目标分支>` 和 `git diff --check`。提供者有独立模块目录与 README，规格在 `docs/specs/`，测试报告在 `docs/testing/`，脱敏摘要在 `docs/evidence/`。完整系统套件产物存入 `.ci-results/system/runs/`。独立验收原始记录统一写入 [artifacts/verification/](artifacts/verification/README.md)，从对应运行目录逐文件选择可分发证据，报告直接链接原件。
