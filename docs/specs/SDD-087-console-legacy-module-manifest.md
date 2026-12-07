# SDD-087 控制台大模块清单化装载与服务化调用

<!-- 先读 ../plugin-development.md 与 ../../AGENTS.md。 -->

## 背景与价值

SDD-086 交付了页面侧插件宿主，但清单里只有 1 个插件：`external-views`。`index.html` 仍然用 20 个 classic script 标签按固定顺序加载全部大模块，`app.js` 直接消费它们的全局绑定。

可复现输入：把 `console/web/cockpit.js` 的 URL 改成不存在的路径后刷新 `http://127.0.0.1:8921/`。实际结果：`app.js` 的 `render()` 里 `EdgeMap.update(s)`、`CalibrationGuide.setPanelVisible?.()`、`SessionView.liveStatus()` 等调用没有保护，直接抛 `ReferenceError`，`poll()` 的 `catch` 把它当成数据连接中断，整页显示「数据连接中断」，连与驾驶舱无关的事件记录、任务会话、标定工位也一起不可用。期望结果：一个模块加载失败时，只有它自己的面板降级，其余模块与外壳照常工作，并且失败原因以稳定错误码出现在宿主状态里。

可复现输入二：想知道「改 `map.js` 会影响谁」。实际结果：只能人工通读 15 个文件。实测引用关系为 `map.js` 引用 `EdgeScanMap`、`EdgeCockpitSemantics`、`EdgeMonitorAtlas`、`EdgeCockpit`、`LingAoUrdfModel`，而 `cockpit.js` 又引用 `EdgeMap` 与 `EdgeMonitorAtlas`，`monitor-roam-atlas.js` 引用 `EdgeMap`——存在真实的互相引用，没有任何声明能回答这个问题。

本次交付：把 15 个既有大模块纳入 `plugins/manifest.json`，由宿主按声明顺序装载并注册服务；`app.js` 改为经服务调用模块并容忍模块缺失；`index.html` 只保留外壳脚本。

本次不解决：不重写任何大模块的内部实现；不清理模块之间的全局调用（`calibration.js` 仍直接调用 `SessionView`、`CalibrationCamera`）；不把 `window.openCalibrationPage`、`window.pauseTaskById`、`window.resumeTaskById` 改成服务（模块先于外壳装载，无法声明依赖外壳）；不引入打包器；不改动 `console/web/view-plugins/` 目录与 `/view-plugins/views.json` 路径；不改动 5 个独立页面。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用 SDD-086 的页面侧 Plugin 与同一份 `plugins/manifest.json`，新增 `kind: "legacy"` 条目；不新建平行框架，不要求统一基类 |
| Definition | 清单 `schema_version: 1`；条目 `id`、`version`、`kind`、`module` 或 `script`、`slots`、`provides`、`requires`、`after`、`styles`、`root`；新增稳定错误码 `ui.script_unavailable`、`ui.service_unregistered`、`ui.legacy_reload`；`MAX_PLUGINS` 由 16 提到 32 |
| Provider | `console/web/*.js` 既有 15 个大模块。每个模块在文件末尾追加一行 `window.edgeModules?.register('<服务名>', <值>)`，把既有导出登记为服务 |
| Consumer | 外壳 `app.js` 经 `window.edgePlugins.service(name)` 只读解析；模块之间仍走既有全局绑定，本次不改动 |
| 状态所有者 | 宿主持有槽位、服务身份、装载顺序与生命周期；模块持有自己的 DOM、状态与样式；宿主不写模块状态 |
| 上下文与证据 | 页面侧无任务语义，不传 task/trace/operation；`window.edgePlugins.status()` 增加 `kind` 与 `source`，`errors()` 保留稳定错误码 |
| 宿主变更 | `plugin-host.js` 增加 legacy 装载、`after` 顺序、`service()` 只读句柄；`index.html` 移除 15 个 `<script defer>` 标签，保留 `theme.js`、`plugin-host.js`、`app.js` 与全部 `<link rel="stylesheet">` |

术语沿用 dsh 的 Plugin、Service Definition、Service Provider、Consumer。**legacy 适配**是本次新增概念：最接近的原词是 SDD-086 的 module 插件，差别在所有权与生命周期——module 插件持有自己的槽位根节点并可被宿主排空卸载，legacy 适配只借用宿主的发现、顺序、服务注册与故障隔离，模块的全局绑定与 `document` 级监听仍归模块自己，宿主无法撤销。**Tool 在页面侧不适用**；页内 Event 不持久化、不授权动作。

### 清单条目与依赖

| id | script | provides | after |
|---|---|---|---|
| scan-map | /scan-map.js | ui.scan-map | — |
| urdf-model | /lingao-urdf-model.js | ui.urdf-model | — |
| cockpit-semantics | /cockpit-semantics.js | ui.cockpit-semantics | — |
| map | /map.js | ui.map | scan-map, urdf-model, cockpit-semantics |
| roam-atlas | /monitor-roam-atlas.js | ui.roam-atlas | map, cockpit-semantics |
| cockpit | /cockpit.js | ui.cockpit | map, roam-atlas, urdf-model, scan-map, cockpit-semantics |
| review | /review.js | ui.run-review | — |
| sessions | /sessions.js | ui.sessions | — |
| calibration-live | /calibration-live.js | ui.calibration-camera | — |
| calibration-preflight | /calibration-preflight.js | ui.calibration-preflight | — |
| calibration-motion | /calibration-motion.js | ui.calibration-motion, ui.calibration-results, ui.calibration-corridor | — |
| calibration-map | /calibration-map.js | ui.calibration-corridor-map | — |
| calibration-studio | /calibration-studio.js | ui.calibration-studio | — |
| interaction-center | /interaction-center.js | ui.interaction-center | sessions |
| calibration | /calibration.js | ui.calibration-guide | sessions, calibration-live, calibration-preflight, calibration-motion, calibration-map, calibration-studio, interaction-center |
| external-views | module /view-plugins.js | ui.external-views | — |

`after` 只表达装载先后，不是 `requires`：`map.js` 与 `cockpit.js` 互相引用，用 `requires` 会成环被 `plan()` 拒绝。实测这些引用都是运行时引用（今天 `map.js` 先于 `cockpit-semantics.js` 装载且工作正常），所以 `after` 允许成环，宿主用稳定扫描打破环，剩余条目按清单声明顺序装载。

### 样式归属

样式仍由 `index.html` 的 `<link>` 静态声明。宿主是延迟执行的模块脚本，改为注入样式会晚于首次绘制，产生首屏闪烁与布局跳动。清单不接管样式，legacy 条目不声明 `styles`。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 宿主读清单，按 `after` 稳定顺序逐个注入 `<script data-plugin-script>` 并等待 `load`；每 8 秒重新发现一次 | 无 | `status().plugins` 记录 `kind`、`version`、`binding`、`source` |
| 依赖缺失 / 冲突 / 断连 | 脚本 `error` 事件 → `ui.script_unavailable`，该模块不注册服务，其余模块照常装载；声明的服务未登记 → `ui.service_unregistered` | 无 | `errors()` 记录稳定错误码；同一服务名仍要求唯一提供者 |
| 清单不可读或校验失败 | 不装载新插件，保持已挂载插件不变 | 无 | `ui.manifest_unavailable` 或 `ui.manifest_invalid` |
| draining / 卸载 | legacy 实例从清单消失时，宿主移除脚本标签并撤销服务注册；**模块的全局词法绑定、`document` 级监听与定时器不会被撤销** | 已注入的脚本不受影响 | 页面刷新是唯一完整的卸载路径 |
| 换版 / 旧 binding | legacy 条目版本或 `script` 变化时**不重新执行脚本**，只更新 `status()` 里的版本与 binding，并记录 `ui.legacy_reload` | 无 | classic script 顶层 `const` 重复声明会抛 `SyntaxError`，因此 legacy 模块不支持运行时换版 |
| 超时 / 崩溃 / 重启 | 清单轮询每 8 秒会再次尝试装载仍未挂载的条目；已挂载插件不受影响；单个脚本崩溃不触发重启 | 无 | `errors()` 保留最近 64 条；页面刷新即重新发现 |

### 隔离规则

1. module 插件规则不变：不得写 `window` 全局、不得 `document.getElementById`、不得 `import`、样式选择器以 `[data-plugin="<id>"]` 开头。
2. legacy 模块只允许写 `window.edgeModules` 这一个宿主拥有的登记句柄，且必须用 `window.edgeModules?.register(...)` 可选调用，保证模块在宿主之外被直接加载时行为不变。
3. legacy 模块不得 `import` 其他模块。
4. 外壳 `app.js` 不得直接引用模块的全局标识符，一律经 `svc(name)` 解析，缺失即跳过。

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `kind` 非法、legacy 条目同时给 `module` 与 `script`、legacy 条目带 `slots`、`script` 非根相对 `.js`、`after` 含自身或非法 id、插件数超过 32 | 抛 `ui.manifest_invalid`，不装载任何插件 | `node --test tests/console_plugin_host.test.mjs` | 通过 |
| AC-2 | `after` 顺序、`after` 成环、`after` 指向不存在的 id | 依赖先装；成环时剩余条目按声明顺序装载且不拒绝任何插件；未知 id 被忽略 | 同上 | 通过 |
| AC-3 | legacy 脚本 `load` 后登记服务 | 服务出现在 `status().services`，`service(name)` 返回登记值；脚本标签带 `data-plugin-script` | 同上 | 通过 |
| AC-4 | legacy 脚本 `error`、脚本装载成功但漏登记某个 `provides` | 抛 `ui.script_unavailable` / `ui.service_unregistered`，该模块不注册任何服务，其余模块照常 | 同上 | 通过 |
| AC-5 | legacy 条目版本或 `script` 变化后再次 `apply` | 脚本只执行一次；`status()` 版本与 binding 更新；`errors()` 含 `ui.legacy_reload` | 同上 | 通过 |
| AC-6 | legacy 实例从清单消失 | 脚本标签移除、服务撤销 | 同上 | 通过 |
| AC-7 | 随仓清单与源码的静态一致性 | 每个 legacy 条目的脚本文件存在且含对应 `register` 调用；15 个 legacy 脚本不再出现在 `index.html`；`index.html` 仍以模块方式加载宿主并保留 `theme.js` 与 `app.js`；module 条目的边界规则仍成立 | 同上 | 通过 |
| AC-8 | `app.js` 不再直接引用模块全局 | 源码中不出现 `SessionView`、`RunReview`、`InteractionCenter`、`CalibrationGuide`、`EdgeMap`、`EdgeCockpit`、`EdgeScanMap`、`calibrationMotion`、`calibrationResultRows` 标识符 | `node --test tests/console_plugin_host.test.mjs` | 通过 |
| AC-9 | 线上页面 | 16 个插件全部 `mounted`，服务齐全，`errors()` 为空；五个页签可切换 | 内置浏览器实测 `http://127.0.0.1:8921/` | 通过：15 个 legacy + 1 个 module、17 个服务、零错误、注入 15 个脚本标签；五个页签标题正确且无提示条 |
| AC-10 | 线上把某个 legacy 脚本 URL 改成不存在后刷新 | 宿主记录 `ui.script_unavailable`；依赖它的面板降级，其余页签与外壳正常，页面不再整页显示数据连接中断 | 内置浏览器实测 | 通过：仅 `cockpit` 缺失，其余 15 个插件装载；`#notice` 为空、连接状态「服务已连接」；任务会话、运行复盘、事件记录仍可见；清单恢复后回到 16 个插件零错误 |

证据：`artifacts/verification/console-legacy-modules/{summary.json,README.md}`。

未验证项：本栈为只读观测台且无 Agent，任务会话、运行复盘与标定工位只有空态，未用真实任务数据验证；legacy 模块的运行时换版未实现也未验证。

## 迁移与回退

- 安装：无独立部署动作。`index.html` 随仓库发布，宿主与清单同页加载。`console/web/view-plugins/` 目录、URL 与 compose 挂载点未改变。
- 回退：把 `index.html` 的 15 个 `<script src="..." defer>` 标签加回原位置（顺序与 SDD-086 之前的版本一致），`plugins/manifest.json` 里的 legacy 条目可以保留但不再被装载；`app.js` 的 `svc()` 在 `window.edgePlugins` 缺失时返回 `undefined`，因此回退后需要同时还原 `app.js`。备份见 `artifacts/verification/console-plugin-host/backup-before-big-change/`。
- 发布：`deploy/robot` 仅由 `scripts/release_robot.py` 生成，本次未手改。

## 变更记录

- 2026-12-07 立项：SDD-086 只迁移了 1 个插件，15 个大模块仍是 `index.html` 里的固定顺序 classic script，`app.js` 未保护地消费它们的全局绑定，任一模块加载失败会让整页误报数据连接中断。方案为清单化装载 + 服务化调用，先落 SDD 再实现。
- 2026-12-07 测量：15 个模块的导出形态混合（`window` 属性与全局词法绑定），跨模块引用图存在 `map ↔ cockpit ↔ roam-atlas` 环，`monitor-roam-atlas.js` 与 `theme.js` 已用 `document.readyState` 守卫，无 `DOMContentLoaded` 时序陷阱。据此选择 legacy 适配而非重写为 ES 模块。
- 2026-12-07 实现：`plugin-host.js` 增加 `kind: "legacy"`、`after` 稳定顺序、`service()` 只读句柄、`ui.script_unavailable` / `ui.service_unregistered` / `ui.legacy_reload`；15 个模块各追加一行 `window.edgeModules?.register(...)` 并提升版本号；`plugins/manifest.json` 改为 16 条；`index.html` 移除 15 个 `<script defer>`；`app.js` 增加 `svc()` 与 `modulesReady` 门控，移除全部模块全局引用；`tests/console_plugin_host.test.mjs` 增加 7 项 legacy 用例与外壳边界用例；`tests/map_semantic_workbench.test.mjs` 的两条断言随设计更新；`tests/test_selection.py` 新增 legacy 模块规则并把 `scan-map.js`、`review.js`、`sessions.js` 与两个浏览器验收纳入 `plugin-isolation` 阶段。
- 2026-12-07 复测：`node --test`（7 个前端测试文件）56 项通过；`python -m unittest tests.test_selection` 28 项通过；`python scripts/check_sdd.py --base main` 通过；`git diff --check` 退出码 0。
- 2026-12-07 线上实测（AC-9、AC-10）通过，证据见 `artifacts/verification/console-legacy-modules/`。故障隔离实验中 `calibration-studio.js` 出现过一次瞬时加载失败并在下一次轮询成功，未能复现，原因未查明。
