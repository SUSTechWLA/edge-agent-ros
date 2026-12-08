# SDD-086 控制台前端插件宿主与声明式组件清单

<!-- 先读 ../plugin-development.md 与 ../../AGENTS.md。 -->

## 背景与价值

当前 `console/web` 由 `index.html` 与 5 个独立页面组成，脚本全部是 classic script，共享同一个全局词法作用域：`app.js` 顶层的 `el`、`node`、`api`、`fmt`、`fields` 被整页脚本共用；跨模块调用靠 `window.openCalibrationPage`、`window.pauseTaskById`、`window.resumeTaskById`、`window.calibrationCorridorState`、`window.InteractionCenter`；DOM 靠全局 `id`；样式是全局选择器。仓库内唯一的页面插件机制是 `view-plugins.js`，它只把外部视图以链接形式挂到两个槽位。

可复现输入：给「融合感知」面板增加一个字段，需要改 `cockpit.js` 与 `index.html`，并可能触碰共享的 `el`/`api` 与全局 `id`。实际结果：升级一个部分会牵动共享全局，其他面板是否受影响只能靠人工回归。期望结果：每个界面组件有独立清单条目、契约和生命周期；禁用、缺依赖或换版一个插件时，其他插件与页面其余部分不变，并且有自动化证据。

本次交付：页面侧插件宿主（清单发现、槽位挂载、服务解析、页内类型化事件、排空与卸载）、把现有 `view-plugins.js` 改造为首个插件、契约与边界测试。

本次不解决：不迁移 `cockpit.js`、`interaction-center.js`、`app.js` 等既有大模块；不引入打包器；不提供跨页面共享运行时；不改动 `console/web/view-plugins/` 目录与 `/view-plugins/views.json` 路径（它们是 `compose.yaml`、`compose.hardware.yaml`、`compose/campus.yaml` 的挂载点 `EDGE_CONSOLE_VIEWS_DIR` 与 `campus-views`，外部团队按该路径交付视图）。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 页面侧 Plugin。复用既有 `view-plugins` 注册路径并把它泛化为声明式清单，不新建平行框架，不要求所有插件继承同一基类 |
| Definition | 清单 `schema_version: 1`；条目 `id`、`version`、`module`、`root`、`slots`、`provides`、`requires`、`styles`；服务名与事件名小写点分；稳定错误码 `ui.manifest_invalid`、`ui.service_conflict`、`ui.service_missing`、`ui.dependency_cycle`、`ui.slot_missing`、`ui.module_invalid`、`ui.service_undeclared`、`ui.plugin_stopped`、`ui.event_invalid`、`ui.manifest_unavailable` |
| Provider | `console/web/plugins/manifest.json` 声明；模块 `console/web/<module>` 导出 `apply(ctx)` |
| Consumer | 同一页面内的其他插件经 `ctx.service(name)` 调用；当前清单内无跨插件消费者 |
| 状态所有者 | 宿主持有槽位、服务身份与生命周期；插件持有自己的 DOM、状态与样式；宿主不写插件状态 |
| 上下文与证据 | 只传服务名与 binding，不传 task/trace/operation（页面侧无任务语义）；`window.edgePlugins.status()` 与 `errors()` 供验收读取 |
| 宿主变更 | `index.html` 增加 `data-slot` 声明并以 `type="module"` 加载 `plugin-host.js`；未改动任何既有脚本的行为 |

术语沿用 dsh 的 Plugin、Service Definition、Service Provider、Consumer 与 Context/Fiber。**Tool 在页面侧不适用**：宿主不面向模型，不提供模型可选操作。**Event 是页内类型化通知**，不持久化、不授权动作，与后端 EventBus 无关。**binding 覆盖清单条目与其依赖版本，不计算代码摘要**，与后端一致；行为变更必须提升声明版本。

### 隔离规则

1. 插件是 ES 模块，不得写 `window` 全局。
2. 不得使用 `document.getElementById`，只能在 `ctx.slot()` 返回的根节点内查询。
3. 插件模块不得 `import` 其他模块，跨插件数据只经 `ctx` 交换。
4. 插件样式每条选择器必须以 `[data-plugin="<id>"]` 开头，不得 `@import`。
5. 插件只能声明并使用清单里写明的槽位与服务。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | 清单每 8 秒以 `no-store` 读取一次；校验通过后按依赖顺序动态 `import` 并 `apply`。ES 模块使用清单版本作为 URL 查询参数；同一页面换版必须加载新版代码，回退必须恢复原版本。 | 无 | 宿主 `status()` 记录插件、版本、binding 与状态 |
| 依赖缺失 / 冲突 / 断连 | 缺提供者、同一服务名两个提供者、依赖成环、槽位不存在或 `apply` 抛错时，该插件不挂载；其余插件照常 | 无 | 宿主 `errors()` 记录稳定 `ui.*` 错误码；一个服务名仍要求唯一提供者 |
| 清单不可读或校验失败 | 不装载新插件 | **保持已挂载插件不变**，避免抖动 | 记录 `ui.manifest_unavailable` 或 `ui.manifest_invalid` |
| draining / 卸载 | 停止接受新的注册；`ctx.signal` 中止，在途 `ctx.fetch` 立即失败 | 由 `ctx.alive()` 与 `ctx.signal` 判定，插件不得在中止后继续写 DOM | 按注册逆序执行 disposer，移除插件根节点与注入样式，撤销服务注册与事件订阅 |
| 换版 / 旧 binding | 条目或依赖版本变化使 binding 变化时，旧实例先排空卸载，再挂载新实例；依赖它的插件按新 binding 重新挂载 | 旧实例的在途请求随 `ctx.signal` 中止 | 不提供双版本并行；消费者不得跨版本复用旧实例 |
| 超时 / 崩溃 / 重启 | 插件崩溃不自动重启，宿主继续轮询；页面刷新即重新发现 | 无 | 插件私有持久状态需自带键前缀，宿主不清理 |

### 当前已有、本次交付与后续目标

- 当前已有：`view-plugins.js` 外部视图验真挂载、`observations/*.json` 热挂传感器、`#calibration` 按需页签、SDD-072 人机抽屉。
- 本次交付：`plugin-host.js` 宿主、`plugins/manifest.json` 清单、`view-plugins.js` 改为插件模块、`tests/console_plugin_host.test.mjs` 契约与边界测试、测试选择规则。
- 后续目标：把 `window.*` 跨模块调用改为服务；把 `cockpit.js`、`interaction-center.js`、`app.js` 逐个拆分为插件，每个独立 SDD；新组件从第一天按插件编写。旧模块当前**不可热替换**，不得据此宣称前端已全面插件化。

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | 非法 `id`、`version`、`module`、空 `slots`、自依赖、重复 `id`、未知 `schema_version` | 抛 `ui.manifest_invalid`，不挂载任何插件 | `node --test tests/console_plugin_host.test.mjs` | 通过 |
| AC-2 | 同一服务名两个提供者、缺提供者、依赖成环、正常依赖 | 冲突与环被拒；依赖方先于消费者挂载 | 同上 | 通过 |
| AC-3 | 插件挂载到声明槽位；缺槽位；`apply` 抛错 | 根节点带 `data-plugin`；故障插件不挂载且不影响其他插件 | 同上 | 通过 |
| AC-4 | 卸载一个已挂载插件 | `ctx.signal` 中止、disposer 逆序执行、根节点与注入样式移除、服务撤销 | 同上 | 通过 |
| AC-5 | 提供者版本从 1.0.0 升到 1.1.0 | 提供者与消费者都重新挂载，消费者 binding 改变而自身版本不变 | 同上 | 通过 |
| AC-6 | 清单读取失败 | 已挂载插件保持不变，只记录错误 | 同上 | 通过 |
| AC-7 | 清单内模块与样式的静态检查 | 无 `window` 赋值、无 `getElementById`、无 `import`、导出 `apply`；样式选择器全部带作用域；`index.html` 声明了清单用到的全部槽位并以模块加载宿主 | 同上 | 通过 |
| AC-8 | 既有外部视图行为 | `/view-plugins/views.json` 路径与「归档启动事件 + `/health` 身份一致才显示」的逻辑不变；页面无报错 | 浏览器实测 | 部分通过：路径与判断逻辑未改，线上宿主 `errors()` 为空；本栈没有运行外部视图，链接显示本身未实测 |
| AC-9 | 线上热插拔，轮询驱动且不刷新页面 | 清空清单后插件卸载、页面其余部分完好；升到 1.0.1 后重新装载且 binding 变化；恢复 1.0.0 后 binding 与初始一致 | 内置浏览器实测 `http://127.0.0.1:8921/` | 通过：binding `cf651e26` → 卸载（根节点 0，页面完好）→ `6d92ac7d` → `cf651e26`；证据 `artifacts/verification/console-plugin-host/summary.json` |

## 迁移与回退

- 安装：无独立部署动作，宿主随 `index.html` 加载；`console/web/view-plugins/` 目录、URL 与 compose 挂载点均未改变，外部团队交付方式不受影响。
- 回退：把 `index.html` 的 `<script type="module" src="/plugin-host.js?v=1.0.0"></script>` 改回 `<script src="/view-plugins.js?v=1.1.5" defer></script>`，并把 `console/web/view-plugins.js` 恢复为 classic 版本；`plugins/manifest.json` 与 `plugin-host.js` 可保留但不再被引用。
- 发布：`deploy/robot` 仅由 `scripts/release_robot.py` 生成，本次未手改。

## 变更记录

- 2026-12-07 立项：前端全局耦合导致升级一个部分会牵动共享作用域，且缺少隔离证据。方案为页面侧声明式插件宿主，先落 SDD 再实现。
- 2026-12-07 编号：起草时用 SDD-084，与并行会话的 `SDD-084-edge-runtime-consolidation-and-orin-nx-benchmark.md` 冲突；改号 085 时对方也已改到 085，最终取 SDD-086。全程未改动对方文件。
- 2026-12-07 实现：新增 `console/web/plugin-host.js`、`console/web/plugins/manifest.json`、`tests/console_plugin_host.test.mjs`；`console/web/view-plugins.js` 改为插件模块；`index.html` 增加 `data-slot="map"`、`data-slot="sensor"` 并改为模块加载宿主；`tests/test_selection.py` 增加规则与断言。
- 2026-12-07 复测：`node --test tests/console_plugin_host.test.mjs` 13 项通过；`python -m unittest tests.test_selection` 28 项通过；`python scripts/check_sdd.py --base main` 通过；`git diff --check` 退出码 0。
- 2026-12-07 线上实测查出三个单元测试覆盖不到的缺陷并已修复：`refresh()` 在隐藏标签页与清单失败时不重排轮询；`boot()` 创建宿主后未调用 `start()`；默认定时器对象脱离全局接收者，在浏览器内抛 `Illegal invocation`，导致轮询从未启动。已补三项回归测试（`boot` 自动发现、清单失败仍轮询、隐藏标签页仍发现）。
- 2026-12-07 线上热插拔实测通过（AC-9），证据见 `artifacts/verification/console-plugin-host/`。
- 回归 AC-5 的同页 ES 模块换版。在同一路径写入两个不同的提供者，清单由 1.0.0 切换至 1.1.0 再回退；原宿主第二次动态导入仍返回首版。浏览器入口 `plugin-host.js?v=1.1.1` 改用带清单版本的导入 URL。Windows Node 22.23.4 的真实 ESM 加载器依次返回首版、新版、首版。复测命令 `node --test --test-name-pattern "same page imports" tests/console_plugin_host.test.mjs`。legacy 脚本继续使用清单中的 script URL。
- 2026-12-07 合并 SDD-087。原实现直接从外壳调用全局对象，驾驶舱脚本加载失败时可导致无关面板也提示断连。15 个旧模块现由清单声明，按 `after` 装载，通过服务表调用。脚本加载失败记录 `ui.script_unavailable`，其余模块继续工作。旧版完整规格可用 `git show d61e09a:docs/specs/SDD-087-console-legacy-module-manifest.md` 查阅。
