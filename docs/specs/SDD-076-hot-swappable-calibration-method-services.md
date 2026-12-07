# SDD-076 自主标定方法服务的在线安装与安全换版

## 背景与价值

2026-12-03 LingAo 实车任务在换位后暴露四孔初猜歧义处理缺陷。原 `Method` 在工位和算法进程中同时导入实现并固定源码摘要，更换算法需要重启工位。这与自主标定能力可热插拔的要求不符。已有 Tool、ServiceSnapshot、draining、物理账本和任务测量阶段可以承担发布、发现与切换，本次沿用这些入口。

本次交付为自主标定插件内部方法服务的独立安装、排空、替换、撤销和回退。Agent、任务工位、传感器驱动和底盘控制器在后续算法换版时保持运行。工位本身首次接入新协议需要一次停稳维护升级；底盘运动中更换控制器、动态下载执行代码及通用进程热更新不在本次范围。完整标定 Tool 的安装仍沿用现有插件目录，标定工位持有自己的状态，不进入 Agent 内核。

## 设计与契约

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 既有 `runtime/*.json` Service；每个不可变方法发布使用唯一服务名，例如 `calibration.method.four_hole_121`。候选进程先启动，健康与字节身份核验后注册。 |
| Definition | `edge_contracts.calibration_method` 只用标准库定义描述和响应校验。首次 `describe` 可省略 SHA。业务请求携带 `schema_version`、`action`、`arguments`、`method_sha256` 和 `expected_description_sha256`。后者覆盖已校验的完整方法描述，含辅助模块源码摘要、可用动作与采样策略。响应为 `schema_version/method_sha256/result`。HTTP 沿用 32 MiB 上限与原算法调用超时。 |
| Provider | `calibration.board_provider` 的 compute 角色提供 `/method`，复用实际 detect、measure、views、fit、verify 与几何评分实现；没有 ROS 驱动和运动发布权限。原 REST 路由兼容。新旧进程独立且可同时运行。 |
| Consumer | `calibration.method_release` 与工位按 ServiceSnapshot 解析唯一服务名、精确绑定，调用前后核验。工位不导入新提供者源码。旧部署继续使用原 Method。 |
| 状态所有者 | 工位原任务账本保存 `method_release`、方法摘要、提供者源码摘要、绑定及每个测量阶段。物理控制器持有维护锁和未结动作；Agent 仍持有任务终态。 |
| 上下文与证据 | 沿用已有 task、operation 及 trace 上下文；升级用原 `/method-upgrade` 幂等操作 ID。所有旧样本及原操作保持原阶段，新阶段不直接混用旧测量。现场原始媒体继续私有保存，公开仅脱敏回执与合成测试。 |
| 宿主变更 | 不改 Agent/kernel、共享服务目录或另建插件框架。工位作为 Consumer 增加纯数据的远程方法绑定，以及同一管理接口的维护锁和候选选择。 |

新方法必须具备当前任务所需全部动作，目标、几何字段、板尺寸、采样与拟合/留出策略兼容。方法实现摘要与目录 binding 分开记录，binding 本身不等于二进制校验。描述非法、缺失能力、源身份不匹配、依赖冲突或网络不可用均拒绝升级，不改写已有采样。

提供者在计算前核对预期描述摘要，并在返回结果前复核当前源码。即使算法指纹、服务名和端点相同，替换辅助模块仍会拒绝原绑定的业务调用。注册方法在拟合或留出阶段仅将已识别的几何失败标为 HTTP 422 的 `error` 字段前缀 `geometry_rejected:`。工位据此要求补充板姿，其他 422 包括源码身份变化均将操作标为 BLOCKED。旧 REST 调用保留原有错误处理。

| 生命周期 | 新请求 | 已受理工作与责任方 |
|---|---|---|
| 安装/首次发现 | 注册不自动替换原任务，先通过 describe、源码及独立数据验收 | 原绑定继续运行，候选无运动权限 |
| draining | 新 step 拒绝进入该服务 | 已受理且持有精确 binding 的同一操作可以完成；目录标志不等于已排空 |
| 安全换版 | 原任务暂停、工位无在途操作、所有运动已对账且停稳后才可迁移 | 显式维护锁调用原物理所有者；不自动清停车、不发速度。成功才原子保存新阶段与新绑定 |
| 卸载/故障 | 只阻止依赖此方法的工作 | 不把缺失回执当成功；保留原 operation 和候选，原服务恢复后对账，不能重发物理动作 |
| 重启/回退 | 从持久纯数据恢复原版本身份 | 回退选择保留的原发布，再显式新开测量阶段；旧数据、停止锁和原操作均保留 |

方法来源必须在正式测量和预览中可区分；旧观察器的诊断预览不冒充新方法正式采样。插件本次无新增 LLM 路径，仍用声明式 Skill 和确定性流程。

## 验收与证据

| AC | 输入/故障 | 独立预期 | 测试入口 | 结果 |
|---|---|---|---|---|
| AC-1 | 新旧方法独立启动并注册 | 原任务绑定不变，候选 describe 可验，无主进程重启 | `tests/system/calibration_hot_swap.py` | 通过。两个真实 HTTP 提供者与一个工位进程持续在线 |
| AC-2 | 工位在途、运动未结、异任务锁、错误方法或辅助源码 SHA、不兼容采样策略 | 拒绝切换，旧样本和锁可核对 | `tests/test_lingao_autonomous_calibration.py`、`tests/test_calibration_method_provider.py`、独立系统验收 | 通过，含首次物理锁响应丢失后的原操作对账 |
| AC-3 | 安全点换版、同 ID 重投、工位恢复、回退 | 新阶段与原档可追查，不重复动作 | 工位定向测试及独立系统验收 | 通过。黑盒逐件校验旧样本的 21 个媒体文件，新阶段从 0 计数，回退后的请求由原进程完成 |
| AC-4 | draining、调用中换绑定、卸载 | 新 step 拒绝，已受理调用在 draining 可返回，解绑后不采用返回值，无关服务可用 | 工位定向测试及独立系统验收 | 通过，撤下方法后仍可从无关相机服务获取预览 |
| AC-5 | 原方法、旧任务及旧 HTTP 请求 | 保留原标定、独立留出和规划语义 | 工位、采样、摆板、反馈规划、Skill 五个测试模块 | 通过，59 项联合回归，另验方法提供者的兼容路由 |
| AC-6 | 实机从 1.2.0 切至独立 1.2.1 方法提供者 | Agent/工位 PID 不变，四孔原始采样、换位停稳、最终独立留出分别有实证 | 同一原任务的现场操作及独立停稳回执 | 通过。在线切换期间 Agent、工位和七个运动控制角色的进程身份保持一致。9 个实测姿态中 5 个拟合、4 个独立留出。step 53 发布前 MID-360 到 D435 彩色光学坐标系的已验证外参 |
| AC-7 | 标定页轮询到带有方法来源的实时雷达预览 | 工位标明预览独立且未核实与正式测量同源时，孔数旁显示工位给出的采样回执指引；同源、旧响应、预览离线时不显示该提示 | `node --test tests/calibration_studio.test.mjs` | 本地轮询渲染通过 |
| AC-8 | 已验证外参发布给不同 UID 的 Linux 消费者 | 工位读取 `EDGE_ACTIVE_CALIBRATION_READER_GID`，向原子写入接口传可选 `reader_gid`。指定组以 0640 只读取得完整的新版本；已设置 0640 的正式文件在后续替换时保留读组。首次未配置仍为私有。仅改变活动标定记录，权限设置失败保留此前版本及读取权限 | 发布契约、真实 Linux UID/GID 读端与下游版本回执 | 通过。隔离容器实际换 UID/GID 核对连续发布；现场既有记录修权后，Console 真彩投影与定位状态都返回新版本 |

## 迁移与回退

先停稳并暂停原任务，保留工位与运动卷。部署支持新协议的工位一次，同时继续挂载旧版算法；独立启动新版 compute 到新端点并注册其唯一 Service。通过 `/method-upgrade` 的预览获取旧、新摘要，再以原任务和唯一升级 operation 提交已核验候选。工位只在安全点切换。恢复运动仍走原人员清场、原厂停车、guard 独立重臂及新鲜视角授权，不由方法服务决定。

原发布的进程、源码、清单与镜像保留到相关操作全部对账。撤下新服务时任务停止推进，原样本不删除。可重新注册原发布并通过相同升级接口回退，不能靠替换清单伪造历史版本。具体安装回执、镜像和回退入口随本次现场记录补齐。

## 变更记录

2026-12-03，依据用户关于“一切皆插件、热插拔自主标定”的架构要求，在现有 SDD-006 服务目录、SDD-059 工位和 SDD-074 确定性工作流上定义 AC-1 至 AC-6。实现前登记，实测结果待后续填入。

2026-12-03，`console/web/calibration-studio.js` 在双传感器实时诊断旁展示工位返回的正式采样指引。`node --test tests/calibration_studio.test.mjs tests/human_interaction.test.mjs` 通过 11 项，覆盖异源预览、切回同源、来源字段缺失和雷达离线后的提示清除。实机网页显示待部署复核。

2026-12-03，AC-1 至 AC-5，`calibration/method_provider.py` 和 `edge_contracts/calibration_method.py` 实现来源描述、完整摘要与显式几何拒绝。`calibration/method_release.py`、`calibration/board_session.py` 从已有目录选择已注册服务，保留在途操作绑定、维护锁收据、原样本归档及新阶段身份。隔离进程使用合成图像和点云经 HTTP 运行 `python3 tests/system/calibration_hot_swap.py`，完成安装、换版、排空、在途换绑定、卸载及保留原发布的回退。[独立黑盒验收摘要](../../artifacts/verification/sdd076-calibration-hot-swap-20261203/summary.json)

工位回归在隔离容器从项目根执行 `PYTHONPATH=.:tests python3 -m unittest -q test_lingao_autonomous_calibration test_calibration_capture test_front_placement test_feedback_planner test_skill_workflows`，59 项通过。实车原任务新阶段首个规划回执为 step 24 的 0/5，step 25、27、30、33 各新增一个正式样本。四份回执的测量阶段、方法和目录绑定相同。step 33 时两侧观测基线为左 0.209 m、右 0 m，现场阈值为两侧各 0.14 m。后续拟合和最终留出依据当前阶段实测判定。

实车 step 39 收到第 5 个姿态时右侧基线为 0 m，step 42 收到第 6 个时增至 0.047 m。此时 `enough_distinct_poses_for_fit=false`，`candidate_ready=false`，原任务 42 个操作已结算，Agent 因决策预算耗尽进入 BLOCKED。当前阶段保留六份样本。

现场运维沿用已有目标级决策预算。在原任务全部 42 步对账后，仅将车端 `goals.sensor_calibration.max_steps` 显式设为 62，再通过原任务标准重试请求续办。`agent/planning.py` 的 `feedback_plan` 每轮重读配置，按整条任务的历史计数，所有目标上限为 64。仓库默认值、现场全局默认值均为 42，内参目标为 60。结束维护时可在所有提案已对账的安全点撤下外参目标的现场覆盖。

重试沿用 `agent/kernel/ledger.py` 的 `retry`，保留原 task ID、六个样本、原操作与已消费的决策数。`agent/kernel/authorization.py` 的 `station_motion_grant` 单独校验运动授权文件，`agent/kernel/feedback_admission.py` 的 `policy_snapshot` 同时摘要当前策略和运动授权。配置更换后新的物理提案使用新摘要；在途提案始终按原身份对账。运维前应观察工位空闲、所有原操作已结算及无待发物理预约。

隔离回归 `test_goal_budget_reload_keeps_complete_history_and_hard_ceiling` 在同一配置路径依次验证默认 42 步受阻、外参目标覆盖后保留全历史续办、第 62 步后的有界停止，以及误配 99 时仍在 64 截止。该用例连同 `test_feedback_admission`、`test_feedback_planner`、`test_skill_workflows` 共 38 项通过。

2026-12-03，AC-6，原任务续办后 step 51 实收第 9 姿，左右基线分别达到 0.209 m、0.288 m。工位以 step 25、27、30、42、48 的 5 姿拟合，留出 step 33、39、45、51 的 4 姿。step 53 实测最大孔心误差 24.503 mm，低于 25 mm 门槛，孔心 RMS 为 13.108 mm。留出板面最大法向偏差 1.308°，最大面距 17.730 mm。任务终态为 SUCCEEDED，发布 `cal.rev.670b16481eb53c82`。验收范围为 `front_mid360 → camera_color_optical_frame`。D435 内参来自现场 CameraInfo，未单独求解或验收。IMU、底盘及后雷达外参各自待验。[终态、样本分组、留出与下游回执](../../artifacts/verification/sdd076-calibration-hot-swap-20261203/field-publication-and-consumers.json)

2026-12-03，AC-8，现场既有记录由 root 写入为 0600，独立 Console 读端 UID 1000 取不到文件，工作台已经能读到已发布版本。修复单个活动记录的读组后，`/api/state` 在两次采样中均报告同一外参版本及 `calibrated_extrinsic`，分别输出 456、225 个带时间戳的真彩点。独立 ROS 订阅在 `/edge/localization/status` 收到定位桥发布的 10 条同版本状态。四秒 `/tf_static` 观察仅见 D435 内部坐标关系，未取得此新外参作为独立 TF 边的广播证据。[各消费者的独立观测](../../artifacts/verification/sdd076-calibration-hot-swap-20261203/field-publication-and-consumers.json)

`edge_contracts/calibration_registry.py` 在临时文件写完后、原子替换之前设置读组与文件模式。`calibration/board_session.py` 从站点环境解析读组，仅传给活动标定发布接口。`test_cockpit_and_local_fusion.CockpitAndLocalFusionTests.test_active_calibration_atomic_publication_to_distinct_reader_group` 在 Linux 容器内以 UID 1001、GID 1000 连续读取两个版本，另以 GID 1002 确认可见性边界，并注入更改文件组失败，复核此前版本仍可读、私有任务文件未开放。与 Cockpit、工位、LingAo、采样、初始摆板及方法提供者联合执行，共 60 项通过。回退时恢复写入者的上一版本；已发布文件的读权限可由现场维护者独立保留或撤销。
