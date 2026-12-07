# SDD-088 控制台仪表读数与链路健康展示

<!-- 先读 ../plugin-development.md 与 ../../AGENTS.md。 -->

## 背景与价值

SDD-087 把 15 个大模块纳入清单装载之后，`index.html` 的实时监控页仍然用最朴素的文字展示核心信息。

可复现输入：打开 `http://127.0.0.1:8921/#monitor` 观察顶部指标带。实际结果：`融合位置 m` 的值是 `0.00 , 0.00`，逗号两侧各一个空格，X 与 Y 没有各自的标签；单位 `m`、`°`、`m/s` 写在标签里而不是值旁边；三个连续量（位置、航向、速度）没有任何趋势信息，值班人员只能靠反复刷新判断「在动还是没动」。右侧链路新鲜度条只有 `● 融合位姿 · 0.0s` 这样的文字，看不出哪个来源快要过期。

可复现输入二：SDD-087 上线后，16 个插件的版本、状态与错误只存在于 `window.edgePlugins.status()`，页面上没有任何入口，值班人员必须打开控制台才能判断「是模块没装还是数据没来」。

期望结果：连续量有趋势、状态与单位；链路健康能一眼看出谁将过期；模块装载状态在页面内可查。

本次交付：指标带改为仪表读数（分轴标签、单位、状态点、趋势微图）、链路新鲜度改为带年龄进度条并按风险排序、新增模块状态对话框与键盘快捷键。

本次不解决：不改地图、驾驶舱、六层图集与标定工位的内部渲染；不改配色令牌（沿用 SDD-081）；不改动 5 个独立页面；不新增数据源，全部读既有 `/api/state` 与 `window.edgePlugins.status()`。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 外壳 `app.js` 的渲染函数与 `index.html` 的既有 DOM；不新增插件，不改清单 |
| Definition | 指标历史缓冲：`pos`、`yaw`、`speed` 各保留最近 48 个采样点（每点 `{t, x, y, yaw, v}`）；趋势微图为内联 SVG `polyline`，`viewBox` 固定 120×26 |
| Provider | `app.js` 的 `render()` 与 `renderSourceFreshness()`；模块状态由 `window.edgePlugins.status()` 提供 |
| Consumer | 值班人员；`#module-dialog` 供排障 |
| 状态所有者 | 历史缓冲归 `app.js`（页面内存，刷新即清空，不持久化）；模块状态归宿主 |
| 上下文与证据 | 只读 `/api/state` 既有字段 `sources.pose/odom`、`cockpit`；不新增请求 |
| 宿主变更 | 无。`index.html` 增加 `#metric-spark-*`、`#module-status-btn`、`#module-dialog` 与快捷键处理；样式追加到 `app.css`，只用 SDD-081 既有语义令牌 |

术语：沿用 SDD-081 的语义令牌与 SDD-086/087 的宿主句柄。**趋势微图**是本次新增概念：最接近的原词是图表，但它是**无坐标轴、无刻度、不可交互**的形状提示，只表达「变化方向与幅度」，不表达数值，数值始终由旁边的主读数承担；`aria-hidden` 且不进入无障碍树。

### 指标带

| 指标 | 读数 | 趋势 | 状态 |
|---|---|---|---|
| 融合位置 | `X` 与 `Y` 各自标签 + 数值 + `m` | X、Y 两条折线 | 位姿源新鲜度 |
| 航向角 | 数值 + `°` | 单条折线 | 位姿源新鲜度 |
| 轮式里程计速度 | 数值 + `m/s` | 单条折线 | 里程计源新鲜度 |
| 当前动作 | 文本 | 无 | 活动动作 / 无活动动作 |

历史缓冲在 `poll()` 成功且非回放时追加；回放模式不写入，避免历史快照污染实时趋势。

### 链路新鲜度

每个来源保留药丸形态，新增一条年龄进度条：`width = clamp(age_s / ttl_s, 0, 1)`。排序规则：有数据但已过期的排最前，其次等待中，最后新鲜。文字仍显示年龄秒数。

### 模块状态对话框

`#module-status-btn` 显示 `模块 n/m`（已挂载 / 清单声明），点击或按 `m` 打开 `#module-dialog`：插件表（id、kind、version、state、source）、服务表（name、pluginId、version）、错误列表（稳定错误码 + 消息）。对话框只读，不提供装载、卸载或换版操作。

### 键盘快捷键

`1`–`4` 切换任务会话 / 实时监控 / 运行复盘 / 事件记录，`t` 切换主题，`m` 打开模块状态。焦点在 `input`、`textarea`、`select`、`contenteditable` 或对话框内时不触发。快捷键只改变本页 hash 与主题，不提交任何表单。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 首次渲染 | 指标显示 `—`，趋势微图为空，不画折线 | 无 | 无历史时不显示 `0` 值折线 |
| 数据中断 | `poll()` 失败时保留既有历史，不清空 | 既有折线保持 | `#notice` 仍由既有逻辑显示 |
| 历史回放 | 不追加历史；趋势微图显示「回放」占位 | 无 | 回放时指标仍显示快照值 |
| 模块未挂载 | `#module-status-btn` 显示 `模块 0/0`，对话框显示宿主错误 | 无 | 宿主缺失时按钮隐藏 |
| 页面隐藏 | `document.hidden` 时既有轮询已暂停，历史不增长 | 无 | 无 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `index.html` 与 `app.js` 源码 | 四个指标各有 `#metric-spark-*`（动作除外）；位置读数拆成 X、Y 两个带标签的数值；单位与数值同处一行 | `node --test tests/map_semantic_workbench.test.mjs` | 通过。测试含 SDD-088 用例；线上 `#metric-pos`=`0.00`、`#metric-pos-y`=`0.00`，三个趋势微图折线数 `[2,1,1]`（位置 X、Y 两条） |
| AC-2 | 链路新鲜度渲染 | 每个药丸含年龄进度条，宽度由 `age_s / ttl_s` 推导；过期来源排在最前 | 同上 | 通过（排序分支未在实机触发）。线上 6 条 `.fresh-bar`、年龄 `0.0s`–`1.2s`；采集时全部 `fresh`，无过期样本，排序由 `pills.sort` 与测试断言保证 |
| AC-3 | 模块状态对话框 | `#module-dialog` 列出插件、服务与错误；按钮文本为 `模块 n/m`；只读，无提交控件 | 同上 | 通过。按钮 `模块 16/16`；摘要「已挂载 16 / 清单声明 16 个插件，17 个服务，0 条宿主错误。」；插件 16 行、服务 17 行、错误 0 行；对话框内可写控件 0 个 |
| AC-4 | 快捷键 | `1`–`4`、`t`、`m` 生效；焦点在输入框内时不触发 | 同上 | 通过。`#task-filter` 内按 `m` 不打开对话框且字符写入输入框；失焦后 `m` 打开、再按 `m` 关闭；`t` 在 light/dark 间切换；`1`–`4` 依次切到 `#sessions`、`#monitor`、`#review`、`#events` 且只显示对应区块；对话框打开时其他快捷键不生效 |
| AC-5 | 样式只用既有语义令牌 | `python scripts/console_theme_tokens.py check` 通过；`python -m unittest tests.test_console_theme` 通过 | 两条命令 | 通过。`console theme tokens consistent`；`tests.test_console_theme` 5 项 OK |
| AC-6 | 线上页面（浅色与深色） | 指标带、趋势微图、链路进度条、模块对话框可见且不破坏既有布局；宿主 `errors()` 为空 | 内置浏览器实测 + 截图 | 通过。`monitor-light.png`、`monitor-dark.png`、`module-dialog.png`；宿主 `errors()` 为空 |
| AC-7 | 回放模式 | 回放时不追加历史，趋势区显示占位 | 内置浏览器实测 | 通过。回放后三个趋势 SVG 折线数 0、`hidden`、`data-empty="replay"`，`#metric-note-*` 显示「回放」；返回实时后恢复 `[2,1,1]` |

证据：`artifacts/verification/console-instruments/`（`summary.json`、`README.md` 与四张截图），由 `node scripts/console_instrument_probe.mjs http://127.0.0.1:8921/ artifacts/verification/console-instruments` 采集。

## 迁移与回退

- 安装：无独立部署动作，随 `index.html` 与 `app.css` 发布。
- 回退：`git checkout` 还原 `console/web/index.html`、`console/web/app.js`、`console/web/app.css` 与 `tests/map_semantic_workbench.test.mjs`；不影响 SDD-086/087 的清单与宿主。
- 发布：`deploy/robot` 仅由 `scripts/release_robot.py` 生成，本次未手改。

## 变更记录

- 2026-12-07 立项：SDD-087 之后核心读数仍是纯文字，连续量无趋势、链路无过期预警、模块状态只能从控制台读。方案为仪表读数 + 链路进度条 + 模块状态对话框，先落 SDD 再实现。
- 2026-12-07 实现与实测：改动 `console/web/index.html`、`console/web/app.js`、`console/web/app.css`，宿主 `plugin-host.js` 增加 `status().declared`。复测命令与结果：
  - `node --test tests/map_semantic_workbench.test.mjs tests/console_plugin_host.test.mjs` → 34 项通过，0 失败。
  - `python scripts/console_theme_tokens.py check` → `console theme tokens consistent`。
  - `python -m unittest tests.test_console_theme` → 5 项 OK。
  - `node scripts/console_instrument_probe.mjs http://127.0.0.1:8921/ artifacts/verification/console-instruments` → 采集读数、双主题、对话框与回放占位，摘要见 `artifacts/verification/console-instruments/summary.json`。
  - 内置浏览器实测：输入框内按 `m` 不触发；`m` 开合对话框；`t` 切主题；`1`–`4` 切页签。
- 2026-12-07 补测：采集完成后桌面监控栈离线（`http://127.0.0.1:8921/` 连接被拒），`1`–`4` 与「对话框打开时其他快捷键不生效」改在 `python -m http.server 8931 --directory console/web` 的静态服务上用内置浏览器验证通过（快捷键与路由是纯前端行为，不依赖 `/api/state`）。
- 2026-12-07 修正：首次实测发现回放时趋势区只清空 SVG、没有可见占位，与 AC-7 不符。补 `#metric-note-pos|yaw|speed` 占位元素、`setTrendNote()` 与 `.metric-trend-note` 样式，并补测试断言后复测通过。
- 2026-12-07 修正二：在内置浏览器面板宽度（639–923px）下实测发现「模块 n/m」按钮加入连接区后顶栏空间不足，五个页签被挤成竖排。补 `.tabs a{white-space:nowrap}` 与两档断点（≤1180px 收紧间距，≤1000px 页签移到第二行），复测页签横排、无横向溢出。
- 待验范围：本栈为只读观测台且无 Agent，任务会话、运行复盘与标定工位只有空态，未用真实任务数据验证；链路条的过期排序分支未在实机触发（采集时全部来源 `fresh`）。
