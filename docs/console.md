# 从一句话到机器人执行证据

首页已提供[任务会话](sessions.md)，先阅读中文任务经过，再展开证据。升级后的观测台顶栏统一提供 **「任务会话 (`#sessions`)」「实时监控 (`#monitor`)」「运行复盘 (`#review`)」「事件记录 (`#events`)」** 及按需出现的 **「传感器标定 (`#calibration`)」** 与归档复核页（`field-review.html`，旧书签 `#field` / `#live` 自动跳转 `#monitor`）。

第一次使用时，先打开[本机观测台](http://127.0.0.1:8765/)，点击「下发任务」，选择示例并提交。切到「实时监控 (`#monitor`)」可在 **3D 数字孪生驾驶舱**中看到真实 URDF 车体、实时多源三维点云、规划路径走廊与四向净空，再从任务卡点击「查看事件」。这一个例子可以看懂三件事：系统接收了什么目标，机器人实际感知到了什么，以及为什么系统认为目标已经达成。

![升级后的 3D 数字孪生驾驶舱（1440×900）：真实灵遨 URDF 车体、6 传感器引线热点、相机真彩投色 3D 激光点云、空间语义标签与右侧四向净空/同帧 RGB 仪器栏](../artifacts/verification/monitor-desktop-20261130/desktop-1440x900.png)

## 3D 数字孪生驾驶舱、人机协同与全局任务暂停（SDD-071 ~ 073）

- **3D 交互式数字孪生驾驶舱（`#monitor` · [SDD-071](specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md)）**：支持 `3D 跟随 / 第一视角 / 3D 俯视 / 2D 栅格` 四视角与 `↻ 旋转 / ✥ 移动`（含右键/中键/`Shift+左键`拖拽、双指缩放与 `WASD`/方向键）。点击车体上的 6 处传感器热点（`D435 相机`、`前 Mid-360`、`后 Mid-360`、`GPS-RTK`、`Orin · IMU`、`四驱底盘`）或三维障碍/周界弧即可弹出可多开拖拽的实时详情浮窗。点云支持 **相机真彩优先 / 传感器来源 / RViz 20 段高程** 三种着色（未标定态自动采用高程色谱并提示定期复标定，完成标定后经 `active_calibration.json` 零重启热刷新激光真彩融合），并统一叠加 `nav_msgs/Path`、活动导航航点与标定 ROAM 扫掠走廊图层（`规划路径与走廊`）。
- **通用人机协同交互中心（[SDD-072](specs/SDD-072-universal-human-in-the-loop-interaction.md)）**：无待处理请求时页面零布局侵入；当自主标定需要清场/调整靶板角度，或任意 Agent/工具/ROS 节点通过 `/api/interactions/request` 或 `/edge/human_interaction/request` 发起协助时，自动在全页签弹出顶栏角标、高辨识度提醒条（支持可选中文语音播报与页面标题提示）以及右侧含内置无裁切 SVG 动作示意图的分步引导抽屉，提交回复后自动归档 `human.interaction.*` 审计事件并收起。
- **全视图一键暂停与恢复（[SDD-073](specs/SDD-073-task-pause-and-resume.md)）**：在 `#sessions`、`#monitor`、`#review`、`#calibration` 与人机协同横幅统一提供「暂停任务 / 恢复任务」入口（调用幂等 `POST /agent/pause` 与 `POST /agent/resume`）。暂停时原子保留在途步骤与已采集样本、联动标定工位锁止底盘并静默待介入提醒，重启进程后仍保持 `PAUSED` 不误动，随时可从原游标无损恢复（只读观测模式 `EDGE_CONSOLE_OBSERVE_ONLY=1` 与回放模式严格禁写）。
- **独立标定页签与零 404 归档复核**：标定工位面板收纳至按需显示的顶栏 `#calibration` 页签，切离即停相机 JPEG 与预检轮询以节省板端算力，后台继续为 `#monitor` 规划走廊与 HIL 供数；`field-review.html` 专注归档任务与签名 RGB-D 回执复核，无历史录制包时返回 `HTTP 200` 实时引导而非 `404`。

## 从运行复盘读懂一台机器人的工作

接班时打开[运行复盘](http://127.0.0.1:8765/#review)。先看机器人最近上报的状态和活动操作，再从任务列表打开一条用户请求。机器人可以静止而 Agent 仍在规划、等工具回执或验收结果，所以运动状态、执行中的操作和任务终态需要分别读。

![独立 Gazebo 测试中的运行复盘。上方显示实时速度，左列列出任务及结果，右列展示系统变化和历史问题](evidence/console/run-review-desktop.png)

| 想了解什么 | 读哪个区域 | 判断依据 |
|---|---|---|
| 现在系统在做什么？ | 实时状态、活动任务，以及最近的状态变化 | 最新观测有时间与新鲜度。看不到活动操作，只表示本次观测没有报告在途动作。 |
| 今天接手前已经做成哪些事？ | 成功任务，打开目标和步骤 | 目录来自 Agent 任务账本。按实际完成状态筛选后，再用步骤回执或独立验收检查产物。 |
| 哪个任务需要关注？ | 异常任务，看终态说明及相关事件 | 一条受阻任务可能产生网关制动、工具报错、任务阻塞三条记录；它们可以描述同一次停止。 |
| 系统本身发生过什么？ | 历史问题与状态变化 | 传感器失联、恢复和插件变化也可能发生在没有任务时。判断某故障此刻是否持续，还要看后续恢复记录和实时状态。 |

**跟读一次真实的仿真任务。** 本机任务 `campus-19ee1d1543-wall` 的目标是“巡检 (2.2,2.1)”。归档中 `#1786` 表示已受理，`#1788` 表示计划已通过检查。网关在 `#1850 action.braking` 记录前方净空约 0.395 m（字段 `front_range_m`），低于 0.42 m 的制动阈值，`#1853 action.result` 记录里程计确认停稳，工具随后在 `#1858` 返回错误，Agent 在 `#1859` 保存 `BLOCKED` 和 `navigation.path_blocked`。这样可以把停下的原因定位到导航执行，并检查停车证据。传感器能证明当时正前方的净空，无从单凭这条记录辨认障碍物种类。这些编号属于本机已有档案；新部署可以用自己的任务走同一条阅读路径。[打开本机示例](http://127.0.0.1:8765/#review?task=campus-19ee1d1543-wall)

**复盘与原始档案怎样对照？** 任务详情围绕 `task_id` 组织；同一 `trace_id` 可以包含后续恢复任务；`operation_id` 对应一次执行操作。事件里的 `session_id` 属于一次观测台进程生命周期。重启观测台不会把进行中的任务拆成两项。归档编号表示接收先后；阅读跨模块事件时同时看源发生时间与父事件。

任务步骤显示该步骤最后一次入账的状态。如果步骤记录还写着“执行中”、任务终态已经“受阻”，先读终态诊断，再从执行时间线核对制动和停车事件。点击事件可以回放当时可用的传感器快照，并从回放横幅返回本次复盘。[手机端受阻任务实测截图](evidence/console/run-review-mobile-task.png)

**定时快照存了什么？** `telemetry.sample` 保存当时可观察的传感器、轨迹、活动操作等投影。例如本机的 `#2639` 可回放，事件自身的 `data` 是 `{}`。任务受理、模型或工具交换、传感器变化和插件诊断各有独立的事件。AI 可以用不加 `view` 的 `/api/events` 或 `/api/export` 获取已经归档的公开事实，需要当时的状态时加 `snapshot=1` 导出。持久事件源在 Console 重连后可补收；瞬时 ROS 发布如果未采集、现场策略隐藏的内容、已清理的普通快照和两次采样之间的变化，无法从这份档案完整重建。[模块事件总线](module-eventbus.md)

## 跟踪一次巡检

| 环节 | 这个例子中的输入与输出 | 去哪里核对 |
|---|---|---|
| 受理 | 浏览器提交文本和唯一任务 ID。HTTP 202 表示已持久受理。用同 ID 重投相同文本会返回同一任务。 | 事件 `agent.accepted` |
| 规划 | “依次巡检 (0.8,0) 和 (0.8,0.7)，然后报告状态”生成两步。第一步是 `inspect`，参数包含两个有序坐标；第二步是 `status`。 | 展开 `agent.planned` 可查看提供者、能力版本、参数。 |
| 执行 | 第一步取得操作 ID `<任务ID>/step/1`。巡检内核为两个观测点分别建立 ROS Action，第二个操作 ID 以 `/waypoint/2` 结尾。 | `agent.dispatch → mission.created → step.dispatch`。以操作 ID 对齐网关日志。 |
| 验收 | 网关用新鲜里程计判断到达和停稳，内核再采集位置，写入该点证据。第二步从最新里程计读取位置、航向和速度。 | `step.result → step.verified → mission.transition`，任务末尾 `agent.verified`。点开任务卡的「参数与证据」。 |
| 独立对照 | 仿真通过独立桥提供 Gazebo 物理模型的世界位姿。测试比较实际落点与委托坐标。 | 勾选地图的「仿真真值」，或读[验收记录](evidence/console/missions.json)的 `world_error_m`。 |

如果点击某个早期事件后看不到地图，先检查当时是否有观测。控制台离线期间，Agent 和内核仍可留下事实；重新上线会补录它们。回放将缺少的历史遥测标出来。事件编号表示进入观察档案的顺序，源事件时间、来源序号、操作 ID 和前因编号可用于还原两个独立账本上的动作。

自然语言还有一层验收。开发时出现过真实反例：用户要拍照，模型连续查询了 16 次位置并报告成功。现在先根据请求核对必需产物，再校验模型是否选择了能交付这些产物的步骤，最后向提供者索取对应的证据字段。复测拍照和“报告位置并拍照”都在派发前发现缺少图像能力。模型方案被拒绝时，任务事件可记录失败层、模型标识、候选能力和有限长度的原提案。新领域仍应为其结果定义验收规则。[模型实验](model.md) · [产物契约](../plugins/README.md)

## 如何读传感器和地图

| 页面区域 | 数据从哪里来 | 可以据此判断什么 |
|---|---|---|
| 3D 数字孪生局部感知地图（`#monitor`） | C++20 `-O3` 预处理后的双 Mid-360 点云、D435 RGB/深度、`/scan`、`/edge/perception/map`、空间语义标签与 `nav_msgs/Path` 规划走廊。支持 `3D 跟随 / 第一视角 / 3D 俯视 / 2D 栅格` 与三模式着色。 | 一屏核查车体周边 3D 障碍几何、四向净空、传感器来源与标定真彩对齐状态、规划走廊安全余量以及 C++20 引擎延迟与帧率。 |
| 传感器原始输入与可拖拽浮窗 | 点击车体 6 处传感器热点或展开「传感器原始输入」读取 `/scan`、双 Mid-360 高密 3D 点云、D435 RGB/深度、`/imu`、`/odom` 与 RTK；标签显示采样时效、坐标系与频率。 | 雷达无回波、采样停更、空 topic、未标定偏移或坐标系配置错误；机器人静止时位置不变仍可持续产生新样本。 |
| 融合感知 | 轮式里程计提供位移，陀螺测量帮助估计航向，双帧融合桥（`FAST-LIVO2 / LIO-SAM / wheel_imu_local` + RTK）与 C++20 四层静止稳态滤波（`/scan` 闪烁 `-95%`）共同维护局部占据栅格与四向净空。 | 比较原始里程、融合位姿、标定生命周期（`active_calibration.json`）及轨迹。IMU 失效可退化到轮式观测，里程中断则融合位姿会变旧。 |

实时监控页每 `360 ms` 轮询轻量只读快照（静态资源禁用跨版本缓存错配，其余非活动页签自动降频停轮询）。原始观测由 ROS 节点按传感器频率接收。历史保存状态变化和周期快照，逐帧设备数据集可另接 ROS 录包节点。真机按同一标准消息接入，可在 Compose 中设置 topic、frame 和传感器安装参数。[感知算法与标定](../perception/README.md) · [早期 2D 观测台对比截图](evidence/console/console-desktop.png)

要看另一台设备上的超声测距、温度或自定义 ROS 消息，可在 `observations/` 增加包含话题、已安装的消息类型和时效阈值的清单。运行中的页面会出现新的传感器入口。移除清单后停止订阅，已归档的样本还可以回放。大数组按明示的上限预览。要使新量测参与融合、执行动作或显示专用图像，需要分别接入对应模块。[新传感器配置示例](../observations/README.md)

## 为什么允许重试，以及什么时候会停

任务表保存原始文本、计划、提供者、步骤游标、重试次数、下次可运行时间与证据。派发前先提交操作 ID。代理重启后按这个 ID 向 ROS 内核查询在途或已完成的委托。外接写操作插件同样须支持按 ID 持久化幂等，包含插件自身重启的情况。

| 发生什么 | 系统会怎么做 | 开发怎么处理 |
|---|---|---|
| 底盘正忙、依赖暂不可达、HTTP 429/5xx | 保持操作 ID，按 1、2、4、8 秒递增，单次最多等 30 秒；默认允许 7 次自动重试。 | 观察 `agent.retry` 的次数和错误。可配置 `EDGE_RETRY_LIMIT`。 |
| 临时故障持续到耗尽重试 | 保存进度并停止自动尝试。环境恢复后，最近任务卡可出现「故障已处理，续办原步骤」。 | 使用该按钮，或 `POST /agent/retry` 提交原任务 ID。续办留下 `agent.retry_requested`，已验证的步骤不会重跑。 |
| 任务不具备所需能力、参数越界或规划缺失坐标 | 进入 `BLOCKED`，保留原因。 | 检查能力目录及原请求，补齐插件或调整请求。 |
| 物理动作结果未知、回执身份错误、操作长期没有终态 | 进入 `RECOVERY_REQUIRED`。待核查的底盘动作由内核保留占用。默认每次等待同一在途步骤最多 1800 秒，可通过 `EDGE_STEP_TIMEOUT` 设置。 | 先用原操作 ID 对账，核对传感器、执行器与停止状态。续办按钮仅对耗尽暂时故障重试的任务开放。 |

## 把现场交给下一位开发或诊断 Agent

1. 在「事件记录」按自然语言任务 ID 筛选，展开第一个异常，查看源模块、步骤参数、操作 ID、返回原因和前因。
2. 点击「回放」检查当时的传感器新鲜度、位姿、地图与任务状态，切回实时可以观察某个依赖是否已经恢复。
3. 导出当前筛选的 NDJSON。若需要逐事件的状态快照，使用 `GET /api/export?task_id=<任务ID>&snapshot=1`。把这份文件、镜像摘要和部署配置交给开发或诊断程序，可离线复核。诊断输入和回归入口已提供，自动修改代码和部署修复仍由开发流程决定。

三个 Docker 命名卷分别保存巡检内核 SQLite、语言任务 SQLite、控制台观察档案。常规 `down` 和 `up` 保留卷。周期遥测默认运动期间每 3 秒、空闲每 60 秒保存一次；普通样本默认保留最近 7 天且最多 10,080 条。可在 `/api/history` 查看计数、配置和 SQLite 空间。任务、健康变化、错误等重要证据持续积累；现场应按磁盘容量备份卷或定期导出任务。归档时保留来源和序号。

## 如何替换模块

| 替换目标 | 对接契约 | 替换后如何验收 |
|---|---|---|
| 任务规划器 | 已知指令先用本地快速路径。其他输入可接 Ollama，或配置 `EDGE_PLANNER_URL` 指向自己的 HTTP 规划服务。POST 输入有 `schema_version`、`request`、`capabilities` 和 `output_schema`，输出 `{"steps":[{"tool":"status","args":{}}],"reason":""}`。 | 固定请求集比较工具选择、参数、任务完整性和拒绝情况，再比较独立执行结果。模型产生的计划仍需本地验参。 |
| 机器人技能或纯软件能力 | 动态添加版本化 JSON 清单与独立 HTTP 提供者。可给内置的 `inspect`、`status` 提供相同语义和参数的新实现。计划写入能力绑定摘要，避免在途步骤被转给另一提供者。 | 在服务运行期间挂载/移除，注入 503，核对重试操作 ID、证据，以及老计划能否继续使用原提供者。 |
| 传感器驱动、感知、执行网关 | ROS 2 的消息类型、坐标系、采样时间、QoS，以及导航 Action 的目标、心跳、取消与结果契约。用 Compose 单独选启或换进程。 | 接入真实输入并复测缺测、恢复、制动和位置精度。飞行或足式运动需要各自的底层安全控制与成功证据。 |
| 观测台或外部 Brain | HTTP 状态/事件接口和任务入口；结构化巡检可直接走 ROS 服务。 | 用同 ID 重投、模拟断线恢复、比较事件导出与内核终态。默认监听本机，跨网络认证和机队协作需要独立的连接层。 |

语言入口可接收开放文本，执行范围取决于该机已注册且能验收的能力。当前自带平面巡检与状态读取，单次计划上限 16 步，巡检每步上限 8 个点。识别物体、抓取、拍照或操作某个软件，都需要相应提供者与可检查的完成条件。[插件开发契约](../plugins/README.md) · [跨平台部署](deployment.md)

## 深浅主题与控制台配色（SDD-081）

控制台默认浅色，顶部导航右侧的圆形按钮可在浅色与深色之间切换，选择记在浏览器 localStorage 的 edge-theme 里，刷新和跨标签都保持。默认不跟随系统外观：现场户外需要浅色的可读性。

配色由 console/web/theme.css 的语义令牌统一提供，页面样式表只引用令牌，不各自定义主题色；画布、导航条底色和图例色块在两套主题下保持一致，避免地图与图例读数变色。改动配色时改令牌，不要改单个页面。

校验入口：python scripts/console_theme_tokens.py check 确认没有样式表重新引入原始色值；node scripts/console_theme_screenshots.mjs artifacts/verification/console-theme/v7 --theme both --strict 重新出图并检查可见文本对比度（WCAG 2.1 AA）。规格见 [SDD-081](specs/SDD-081-console-light-dark-theme-tokens.md)。

## 前端组件插件化与热插拔（SDD-086）

控制台页面由一个很小的插件宿主 `console/web/plugin-host.js` 装载组件插件：宿主读取 `console/web/plugins/manifest.json`，把插件模块挂到页面声明的槽位（`data-slot`）上，解析插件之间的服务，并在卸载时撤销该插件的全部注册。

新增或替换组件时改清单条目，不改其他组件。行为变更要提升条目的 `version`；binding 覆盖清单条目与其依赖版本，不计算代码摘要。卸载一个插件只移除它自己的根节点、样式、服务与事件订阅；清单读不到时宿主保持已挂载插件不变，避免抖动。

插件边界由 `tests/console_plugin_host.test.mjs` 守护：插件不得写 `window` 全局、不得用 `document.getElementById`、不得 import 其他模块，样式选择器必须以 `[data-plugin="<id>"]` 开头。规格见 [SDD-086](specs/SDD-086-console-plugin-host.md)。

## 大模块清单化装载（SDD-086）

`cockpit.js`、`map.js`、`sessions.js`、`review.js`、`interaction-center.js`、`calibration*.js` 等 `15` 个既有大模块与 `external-views@1.0.0`、`task-result-workbench` `2` 个 ES 模块插件（合计 `17` 个声明插件）统一由 `console/web/plugins/manifest.json` 声明并由宿主按 `after` 顺序装载，`index.html` 只保留 `theme.js`、宿主与外壳 `app.js`。每个 legacy 模块在文件末尾用 `window.edgeModules?.register('<服务名>', <值>)` 登记自己的服务，ES 模块通过 `ctx.provide()` 注册服务；外壳经 `window.edgePlugins.service(name)` 调用，模块缺失时跳过该面板而不是让整页报错。

排障入口：控制台里执行 `edgePlugins.status()` 查看每个模块的 `kind`、`version`、`binding` 与 `source`，`edgePlugins.errors()` 查看 `ui.script_unavailable`、`ui.service_unregistered`、`ui.legacy_reload` 等稳定错误码。

限制：legacy 模块**不支持运行时换版**（classic script 顶层 `const` 重复声明会抛错），换版需要刷新页面；模块之间的全局调用（如 `calibration.js` 调用 `SessionView`）仍是既有耦合，尚未清理。规格见 [SDD-086](specs/SDD-086-console-plugin-host.md)（已合并原 `SDD-087`）。

## 仪表读数、链路健康与模块状态（SDD-088）

实时监控页顶部的指标带改为仪表读数：融合位置拆成带 `X`、`Y` 标签的两个数值，单位跟在数值后面；位置、航向、速度各带一条**趋势微图**——无坐标轴、无刻度、不可交互，只表达变化方向与幅度，数值始终由旁边的读数承担。趋势历史只在页面内存里保留最近 48 个采样点，刷新即清空，回放模式下不追加。

右侧链路健康条为每个来源加了一条年龄进度条（宽度 = 年龄 ÷ 有效期），并按风险排序：已过期的排最前，其次等待中，最后新鲜。

顶部「模块 n/m」按钮（或按 `m`）打开只读的模块状态对话框，列出插件表、服务表与宿主错误；对话框不提供装载、卸载或换版。键盘快捷键：`1`–`4` 切换任务会话 / 实时监控 / 运行复盘 / 事件记录，`t` 切换主题，`m` 开关模块对话框；焦点在输入框内时不触发。

任务弹窗在不能下发时（只读观测台、历史回放、连接中断）会直接说明原因并禁用提交按钮，不再点了没反应；规格见 [SDD-089](specs/SDD-089-console-task-submit-feedback.md)。

校验入口：`node --test tests/map_semantic_workbench.test.mjs`；对运行中的控制台执行 `node scripts/console_instrument_probe.mjs http://127.0.0.1:8921/ artifacts/verification/console-instruments` 重新采集读数、双主题截图、对话框与回放占位。规格见 [SDD-088](specs/SDD-088-console-instrument-readouts.md)。

## 声明式任务响应工作台与试算路线叠图（SDD-092）

在 `#monitor` 实时监控页新增可热插拔 ES 模块插件 `task-result-workbench`（挂载于 `data-slot="task-result"`，注册服务 `ui.task-result-workbench`），基于零外部依赖标准库协议 **`edge.task_presentation.v1`**（[`edge_contracts/task_presentation.py`](../edge_contracts/task_presentation.py)，由 `agent/service.py` 在 HTTP 响应边界纯派生附加，不改动任务账本）动态展示各类自然语言任务的过程与结果：

- **10 类安全声明式块与未知工具自动内省**：支持 `stepper`、`callout`、`metrics`（含内联 `compass` 航向罗盘）、`gauge_list`、`table`、`kv_list`、`choice_chips`、`media`（仅允许同源相对路径或受限图像 DataURL）、`text` 与 `json_fallback`。后端工具、Skill 或未来 AI 编写插件可在 `step.evidence.presentation` 直出协议 JSON；未提供 `presentation` 的未知新工具也会自动内省 `evidence` 生成结构化指标/量表/表格块；卡片右上角支持一键切换实时 `JSON` 协议视图。
- **3D / 2D 琥珀金色只读试算路线叠图**：只读路线试算任务（如“东侧大门怎么走？”“去最近的消防栓有多远？”）通过 `map_overlay` 调用 `cockpit.js` 与 `map.js` 的 `setPreviewRoute()` 在 3D 驾驶舱与 2D 栅格图绘制琥珀金色虚线试算轨迹与目标信标（优先级低于实时 ROS、标定与运行中路径，零运动派发），并提供一键「立即前往」「2D 全图看试算路线」「清除试算路线」按钮。
- **无法完成任务的优雅呈现与安全守卫**：当任务因歧义、未知地标、否定禁行、缺失物理/软件能力或超范围问询被规划期拦截时，卡片清晰展示 2 步安全护栏、3 列诊断说明（执行判定 / 拦截原因 / 扩展路径）、可点选消歧或本机就绪能力示例芯片，以及「修改指令重试」「下发全新任务」按钮（移除规划期拒绝任务的误导性「暂停任务」按钮，并抑制冗余顶部 HIL 告警条）。写操作动作在只读观测台与历史回放模式自动禁用，且 `prefill` 仅预填 `#task-modal` 交由人工确认。
- **回执与地图点选**。工作台分别显示调度、同帧线速与角速、原操作停稳见证。操作回执失联时显示待核对，先按原单读取。歧义候选须具备已确认的实体 ID、名称、地图 ID 和修订；点选会把四项带入提交，地图换版后须重新选择。
- **前端扩展与热卸载**：`ui.task-result-workbench` 暴露 `registerBlockRenderer(type, renderFn)` 支持第三方插件注册自定义块并隔离异常；从 `manifest.json` 移除该条目即可热卸载并无损回退至原 `#monitor-task-banner` 单行提示。

校验入口：`python -m unittest tests.test_task_presentation -v`、`node --test tests/console_task_result_workbench.test.mjs`、`python scripts/console_theme_tokens.py check`。规格见 [SDD-092](specs/SDD-092-console-query-task-result-workbench.md)。
