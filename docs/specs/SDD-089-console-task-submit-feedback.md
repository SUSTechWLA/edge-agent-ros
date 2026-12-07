# SDD-089 控制台任务弹窗的只读反馈

<!-- 先读 ../plugin-development.md 与 ../../AGENTS.md。 -->

## 背景与价值

可复现输入：在桌面监控栈（`EDGE_CONSOLE_OBSERVE_ONLY=1`）打开 `http://127.0.0.1:8921/#monitor`，在感知地图上点选地面落点，点「＋ 填入自然语言巡检任务 →」，弹窗出现后点「下发任务」。

实际结果：没有任何反应——弹窗不关、没有提示、按钮不变。根因有两处：

1. `app.js` 的 `task-form` 提交处理写成 `if(submitBusy||!taskWritesEnabled())return;`，在只读、回放或连接中断时**静默返回**，值班人员无法区分「已下发」与「根本没提交」。
2. 驾驶舱 `cockpit.js` 的地面落点预填按钮直接 `document.getElementById('task-modal').showModal()`，绕过了顶栏「＋ 下发任务」按钮的只读守卫（`open-task` 在 `task_proxy_mode==='observe'` 时隐藏），于是只读工作台也能打开一个提交不了的弹窗。

期望结果：不能下发时，弹窗内明确说明原因并禁用提交按钮；能下发时行为不变（提交成功后关闭弹窗）。

本次交付：外壳新增 `taskWriteBlockReason()` 与 `syncTaskDialog()`，提交处理不再静默返回，弹窗状态随实时写模式刷新。

本次不解决：不改驾驶舱预填入口的调用方式（legacy 模块的 `getElementById` 耦合留作后续）；不新增插件或清单条目；不改动服务端 403 契约。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 外壳 `app.js` 的既有任务弹窗与 `render()`；不新增插件，不改清单 |
| Definition | `taskWriteBlockReason()`：把「不能下发」映射成一句可读原因；`syncTaskDialog()`：把原因写进 `#task-feedback` 并同步 `#task-submit` 的禁用态 |
| Provider | `app.js`（外壳）；写模式仍由 `/api/state` 的 `task_proxy_mode` 与 `liveOk`、`replay` 决定 |
| Consumer | 值班人员；`cockpit.js` 的预填入口只是打开弹窗，不承担写能力判断 |
| 状态所有者 | 弹窗状态归外壳；`taskDialogBlockNote` 只记上一次写入的原因，用于恢复可写时清除提示 |
| 上下文与证据 | 不新增请求；仍只读 `/api/state` |
| 宿主变更 | 无 |

原因文案按判定顺序给出，互斥且可区分：

| 判定 | 文案 |
|---|---|
| `replay` | 历史回放模式下不能下发任务，请先点击「返回实时」。 |
| `!liveOk` | 数据连接中断，暂时不能下发任务，页面会自动重试。 |
| `task_proxy_mode==='observe'` | 当前工作台是只读观测台，未连接任务代理，不能下发任务。 |
| 其他 | 当前不能下发任务。 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 可写工作台 | 提交后关闭弹窗、清空输入（不变） | 不变 | 不改 `/agent/tasks` 契约 |
| 只读观测台 | 弹窗保持打开，显示原因，提交按钮禁用 | 无 | 服务端仍返回 403 `console.observe_only` |
| 回放模式 | 同上，提示先返回实时 | 无 | 历史缓冲不写入 |
| 连接中断 | 同上，提示会自动重试 | 无 | `#notice` 仍由既有逻辑显示 |
| 弹窗打开期间恢复可写 | 下一次 `render()` 清除提示并重新启用按钮 | 无 | `taskDialogBlockNote` 比对后清除 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `app.js` 源码 | 提交处理不再静默返回；不能下发时写入原因 | `node --test tests/console_task_dialog.test.mjs` | 通过。3 项用例通过，含「写守卫不得吞掉点击」的回归断言 |
| AC-2 | 三种不可写状态 | 文案分别覆盖回放、连接中断、只读观测台 | 同上 | 通过。三个守卫与三句文案逐一断言 |
| AC-3 | 弹窗状态同步 | 打开弹窗时 `#task-submit` 禁用且 `#task-feedback` 带 `data-tone="warn"`；恢复可写后清除 | 同上 + 内置浏览器实测 | 通过。线上只读栈实测 `submitDisabled=true`、`tone=warn`；恢复可写分支由 `taskDialogBlockNote` 比对清除，未在实机触发（本栈不可写） |
| AC-4 | 样式只用既有语义令牌 | `python scripts/console_theme_tokens.py check` 通过 | 该命令 | 通过。`console theme tokens consistent` |
| AC-5 | 线上只读栈 | 打开弹窗即有明确原因，页面无其它回归 | 内置浏览器实测 + 截图 | 通过。`artifacts/verification/console-instruments/task-dialog-readonly.png` 与 `summary.json` 的 `taskDialog` 段 |
| AC-6 | 局部感知地图落点句式规划（`前往 odom 坐标系下的 (1.04, -1.52) 米，巡检周边环境并汇报传感器状态`） | 0-LLM 确定性生成 `[inspect(points=[[1.04, -1.52]]), status()]`；无论是否安装 `navigate_survey_place` 均不得误匹配为语义地名或抛出坐标顺序拒绝；若显式指定非 `odom` 坐标系（如 `map 坐标系下的 (x, y)`）则明确拒绝而不静默错系派发 | `tests/planning_contract.py` | 通过。`CockpitGroundPointPlanning` 2 项及 `planning_contract` 共 14 项全通过（0 LLM 调用，`map` 坐标系返回 `planner.coordinate_frame_mismatch`） |
| AC-7 | 驾驶舱地面落点浮窗（只读/跨系/可写） | 只读/回放/断线时禁用预填按钮并注明原因；当 `gp.frame` 与新鲜里程计控制坐标系（`sources.odom.data.frame`）不一致或里程计缺失时禁用预填并提示坐标系不匹配；可写且同系时点击预填立即打开并同步弹窗状态、清理残留实体绑定 | `node --test tests/console_task_dialog.test.mjs` | 通过。覆盖可写同系、只读观测台、历史回放、`map/odom` 错系与里程计过期 5 组守卫分支 |
| AC-8 | 可写工作台提交任务后反馈 | `POST /agent/tasks` 受理后关闭 `#task-modal`、自动收起 `ground_probe` 浮窗，并在 `#monitor` 顶部展示持久化任务提交回执条（含任务 ID、当前状态与定位入口），不被 360 ms 轮询清空 | `node --test tests/console_task_dialog.test.mjs` | 通过。前端 11 份测试共 76 项全通过，`console_theme_tokens.py check` 通过；真实带车可写栈实机行驶待上车/仿真环境实测 |

证据：`artifacts/verification/console-instruments/`（`summary.json`、`README.md`、`task-dialog-readonly.png`），由 `node scripts/console_instrument_probe.mjs http://127.0.0.1:8921/ artifacts/verification/console-instruments` 采集。

## 迁移与回退

- 安装：无独立部署动作，随 `console/web/app.js` 与 `app.css` 发布。
- 回退：`git checkout` 还原 `console/web/app.js`、`console/web/app.css`、`tests/console_task_dialog.test.mjs` 与 `tests/test_selection.py`；不影响 SDD-086/087/088。
- 发布：`deploy/robot` 仅由 `scripts/release_robot.py` 生成，本次未手改。

## 变更记录

- 2026-12-07 立项：只读观测台上点「下发任务」无任何反应，且驾驶舱预填入口绕过只读守卫。方案为外壳给出原因并禁用提交，先落 SDD 再实现。
- 2026-12-07 实现与实测：改动 `console/web/app.js`、`console/web/app.css`，新增 `tests/console_task_dialog.test.mjs` 并更新 `tests/test_selection.py` 规则与断言；探针 `scripts/console_instrument_probe.mjs` 增加 `taskDialog` 段与截图。复测命令与结果：
  - `node --test`（8 个前端测试文件）→ 60 项通过，0 失败。
  - `python -m unittest tests.test_selection` → 29 项通过。
  - `python scripts/console_theme_tokens.py check` → `console theme tokens consistent`。
  - `python scripts/check_sdd.py --base main` → `SDD check passed.`；`git diff --check` → 退出码 0。
  - 内置浏览器实测：只读栈上打开任务弹窗即显示「当前工作台是只读观测台，未连接任务代理，不能下发任务。」，提交按钮禁用。
- 待验范围：本栈 `task_proxy_mode=observe` 且没有 Agent 服务，**可写路径未在实机验证**（提交成功、弹窗关闭、任务驱动机器人）；恢复可写后清除提示的分支同样未在实机触发。
- 2026-12-07：补充已知地图 AC。待确认提交须在联网前恢复 ID，区分 404、503 和已受理，在重连和手动提交时按原 ID 对账；见 SDD-090 K3/K4/K6。前端调度暂停、实时速度与操作见证分列。

### 2026-12-07 已知地图签收的 K4 复测

任务弹窗先保存原任务 ID、文字和可选的四字段地图绑定。断线或刷新后，Console 查询 Agent 原任务，503 保留草稿；404 允许按原 ID 重试；受理后按文字与绑定核对身份。监控页分别显示任务派发、双分量实时里程计和原运动段停稳见证。当前地图页从 `view=published` 选已确认地标，按任务 ID 仍能读到旧任务及其运动回执。[任务外壳](../../console/web/app.js) · [发布地图视图](../../console/web/monitor-roam-atlas.js) · [K3/K4 契约](SDD-090-offline-field-autonomy-closing-gaps.md)

| 环境与复测 | 实际观测 |
|---|---|
| Windows、Node.js v22.23.4，运行 `node --test tests/*.test.mjs`（PowerShell 可先用 `$cases=(Get-ChildItem tests -Filter '*.test.mjs').FullName`，再运行 `node --test @cases`） | 11 份测试文件共 71 项通过。新回归覆盖提交前保存 ID、刷新遇 503 后人工与自动对账、404 复用原 ID、原位保留地图、同名地标选择、发布图与最近任务切换、旧/新里程计字段、过期与缺角速度、单帧低速和其他运动段的回执。既有只读、回放、断线提示与宿主隔离用例通过。[K4 用例](../../tests/console_motion_and_atlas.test.mjs) · [原只读弹窗用例](../../tests/console_task_dialog.test.mjs) |
| Windows、真实无头 Microsoft Edge 158，运行 `node tests/system/known_map_chromium.mjs artifacts/verification/sdd090-known-map/browser-k4.json` | 使用生产 HTML/JS、浏览器存储和回环 HTTP 故障夹具。归档中连接在提交响应前中断，服务端先后收到 7 个 POST，共 1 个任务 ID；刷新后查询原单遇 503，连接恢复后新增 POST 为 0。点击实际暂停按钮产生 1 个暂停请求。双分量为零时三行 DOM 显示「已停止派发」「低速阈值内」「停稳见证未知」；注入相同任务、工具操作及运动段的合成见证后第三行显示「停稳见证已核实」。[原始计数及 DOM 读数](../../artifacts/verification/sdd090-known-map/browser-k4.json) · [浏览器故障夹具](../../tests/system/known_map_chromium.mjs) |

随后加入地图身份投影回归，同一组 11 份 Node 测试再次运行共 72 项通过。一个采样时刻的两扇同名门保留不同的已发布 ID；检测源明确给出实体、地图和修订时，与同一地图的登记记录核对，匹配后才能形成点选绑定。缺字段、无登记和旧修订的观测只作为候选显示。Python 的 Console 语义投影专项通过 5 项；Windows 本地未安装 ROS 2 Python，另 1 项 ROS 订阅用例跳过。[前端身份回归](../../tests/cockpit_semantics.test.mjs) · [Console 投影回归](../../tests/test_cockpit_semantics.py)

浏览器复测覆盖桌面 Chromium 的真实交互与传输重投。夹具提供里程计、任务与网关回执；随车网络、实物制动距离、机载浏览器及 Orin NX 执行负载仍待实机检验。实际 Agent、Survey 与仿真运动链的签收单独按 SDD-090 K6 追踪。

回退时先从待确认草稿取得原 ID，向现用 Agent 对账并保存回执，处理在途运动。恢复验收前一致版本的 Console 静态资源、清单和后端代理，刷新页面并用原 ID 查询任务。开发基线 `d61e09a` 可核对本轮修改前的外壳与图集；如果仅回退 K4，应保留本规格 AC-1～AC-5 的弹窗守卫，并复跑上述只读用例。涉及板端的回退仍使用受管发布投影。

### 弱网后重新输入相同文字

当刷新后用户重新键入同一指令，文本框会清除前一次点选的临时属性。若服务器确认原 ID 为 404，重投沿用待对账记录中的原始实体和修订。主动点选不同实体或改写命令时保留原记录，要求先处理原单。若服务器已受理则只读取并接管原单。

### 局部感知地图地面落点下单闭环（AC-6 ~ AC-8）

- 2026-12-07 增量修复实测：改动 `agent/planning.py`、`console/web/cockpit.js`、`console/web/app.js`、`console/web/index.html`、`console/web/app.css`，补充 `tests/planning_contract.py` 与 `tests/console_task_dialog.test.mjs`。复测命令与结果：
  - `node --test`（全部 11 份 `tests/*.test.mjs`）→ 76 项通过，0 失败。
  - `python -m unittest tests.repository_contract tests.document_contract tests.planning_contract -v` → 23 项通过，0 失败。
  - `python -m unittest tests.test_skill_workflows tests.test_outdoor_semantic_scene_navigation tests.test_package_boundaries tests.test_selection -v` → 全部通过。
  - `python scripts/console_theme_tokens.py check` → `console theme tokens consistent`；`python scripts/check_sdd.py --base main` → `SDD check passed.`；`git diff --check` → 退出码 0。
  - 待验范围：本次为开发机契约/单元与静态主题回归；带 `edge_core` 实车或 Gazebo 容器内点选局部地面落点并闭环行走到位的实机轨迹留待连接仿真/实车栈验证。
