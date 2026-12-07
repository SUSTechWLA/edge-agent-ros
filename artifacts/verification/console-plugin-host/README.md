# 控制台前端插件宿主验收证据（SDD-086）

本页记录 `console/web/plugin-host.js` 的实际验证结果，原始数据见 `summary.json`。

- 单元与边界测试：`node --test tests/console_plugin_host.test.mjs` 13 项通过；`python -m unittest tests.test_selection` 28 项通过。
- 线上实测目标：`http://127.0.0.1:8921/`（桌面监控栈 console，仓库只读挂载），在内置浏览器里按轮询驱动验证，全程不刷新页面。
- 热卸载：清空清单后插件根节点归零，页面其余部分（顶栏、主题切换、地图画布）完好，宿主无错误。
- 换版：版本升到 1.0.1 后重新装载，binding 由 `cf651e26` 变为 `6d92ac7d`。
- 回退：恢复 1.0.0 后 binding 回到 `cf651e26`，与初始一致。

线上实测查出三个单元测试覆盖不到的缺陷，均已修复并补回归测试：隐藏标签页与清单失败时不重排轮询、`boot()` 未调用 `start()`、默认定时器对象脱离全局接收者导致浏览器内抛 `Illegal invocation`。

未验证项：本栈没有运行外部视图，链接显示本身未实测；本栈无 Agent，任务会话与运行复盘的页面形态未覆盖。
