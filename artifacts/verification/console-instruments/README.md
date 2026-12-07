# SDD-088 控制台仪表读数与链路健康展示 · 验证记录

运行对象：桌面监控栈 `http://127.0.0.1:8921/`，仓库只读挂载，`EDGE_CONSOLE_OBSERVE_ONLY=1`（无 Agent）。

采集方式：`node scripts/console_instrument_probe.mjs http://127.0.0.1:8921/ artifacts/verification/console-instruments`，
脚本只读页面并触发控制台自身的 GET 请求（`/api/state`、`/api/events`、`/api/replay`），不写任何业务数据。

## 读数与趋势

- 融合位置拆成 `X 0.00` 与 `Y 0.00` 两个带标签的数值，单位 `m` 跟在值后；航向 `15.9°`、速度 `0.000 m/s`。
- 三个趋势微图的折线数为 `[2, 1, 1]`（位置 X、Y 两条，航向与速度各一条）；动作指标没有趋势。
- 状态点全部 `fresh`；链路条共 6 条年龄进度条，年龄文本 `0.0s`–`1.2s`。

## 模块状态

- 按钮文本 `模块 16/16`，`data-tone="ok"`。
- 对话框摘要「已挂载 16 / 清单声明 16 个插件，17 个服务，0 条宿主错误。」，插件 16 行、服务 17 行、错误 0 行。
- 对话框内可写控件数为 0（无表单、无输入框、无提交按钮）。

## 主题与回放

- `monitor-light.png` 与 `monitor-dark.png` 为同一时刻两套主题的指标带，宿主 `errors()` 均为空。
- 回放时三个趋势 SVG 的折线数为 0、`hidden=true`、`data-empty="replay"`，`#metric-note-pos|yaw|speed` 显示「回放」占位；
  链路条改为 `replay` 状态并显示「快照」。
- 点击「返回实时」后折线数恢复 `[2, 1, 1]`，占位隐藏，链路条回到 `fresh`。

## 任务弹窗的只读反馈（SDD-089）

- 在只读栈上打开任务弹窗：`#task-feedback` 显示「当前工作台是只读观测台，未连接任务代理，不能下发任务。」，`data-tone="warn"`，`#task-submit` 禁用。
- 截图 `task-dialog-readonly.png`，结构化结果见 `summary.json` 的 `taskDialog` 段。
- 可写路径（提交成功、弹窗关闭）未在本栈验证：本栈没有 Agent 服务。

## 键盘快捷键

- 在 `#task-filter` 输入框内按 `m`：对话框不打开，字符写入输入框。
- 失焦后按 `m` 打开，再按 `m` 关闭；`t` 在浅色与深色之间切换。
- `1`–`4` 依次切到 `#sessions`、`#monitor`、`#review`、`#events`，每次只显示对应区块；对话框打开时按 `3` 不切页签。
  这三项在采集完成后桌面监控栈离线，改在 `python -m http.server 8931 --directory console/web` 的静态服务上验证。

## 未验证

- 本栈无 Agent，任务会话、运行复盘与标定工位只有空态，未用真实任务数据验证。
- 链路条的过期排序分支未在实机触发：采集时 6 个来源全部 `fresh`，没有可排序的过期样本；排序由
  `pills.sort` 按 `{stale:0, idle:1, fresh:2, replay:2}` 保证，并由 `tests/map_semantic_workbench.test.mjs` 断言。
- 趋势历史只存在于页面内存，刷新即清空；未验证长时间运行后的内存表现。
