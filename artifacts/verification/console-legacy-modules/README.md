# SDD-087 控制台大模块清单化装载 · 验证记录

运行对象：桌面监控栈 `edge-desktop-monitor-console-1`，`http://127.0.0.1:8921/`，仓库只读挂载，`EDGE_CONSOLE_OBSERVE_ONLY=1`（无 Agent）。

## 装载结果

16 个插件全部 `mounted`（15 个 legacy + 1 个 module），17 个服务就绪，宿主 `errors()` 为空，页面注入 15 个带 `data-plugin-script` 的脚本标签。五个页签均可切换且无提示条。

## 故障隔离实验

把清单里 `cockpit` 的 `script` 改成 `/cockpit-missing.js` 后刷新：

- 宿主记录 `ui.script_unavailable`，其余 15 个插件照常装载；
- 页面 `#notice` 为空、连接状态为「服务已连接」，不再整页误报数据连接中断；
- 任务会话、运行复盘、事件记录三个页签仍可见；
- 清单恢复后重新装载为 16 个插件、零错误。

## 门禁

- `node --test`（7 个前端测试文件）：56 项通过，0 失败。
- `python -m unittest tests.test_selection`：28 项通过。
- `python scripts/check_sdd.py --base main`：`SDD check passed.`
- `git diff --check`：退出码 0。

## 未验证

- 本栈无 Agent，任务会话、运行复盘与标定工位只有空态，未用真实任务数据验证。
- legacy 模块不支持运行时换版，未验证也不声称支持。
- 模块之间的全局调用未清理。
