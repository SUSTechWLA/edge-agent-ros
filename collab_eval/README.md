# 多模型协作评测指标插件（`collab_eval` · `SDD-096`）

`collab_eval` 是面向弱网/断网具身任务恢复（`weak_net_task_recovery`）的只读观测、事前故障分层与离线介入策略评估插件。插件本身**零新增 LLM 调用、零底盘运动控制权、不回写任何任务终态**。

## 职责与边界

- **共享纯计算内核**：`edge_contracts/collab_eval.py`（仅标准库），统一实现事前决策快照分层（第①/②/③层与防事后泄漏隔离）、六组对照可比性门禁（`A`、`B`、`C`、`D`、`E_single`、`E_retry`）、簇加权配对 95% 区间、提案净纠偏、选择性触发离线策略比较与嵌入式资源开销（CPU、RSS、Heap、IPC HTTP 字节、SQLite WAL 写入、0-LLM 命中率、板端功耗/温度见证）。
- **离线独立复算**：`python -B -m analysis.collab_eval --bundle <bundle.json> [--brief]`，与 Console API 共享同一计算模块。
- **派生存储与事件归档消费**：`collab_eval/store.py` 自持 `collab-eval.sqlite` 与 `ModuleJournal`，通过持久游标幂等消费 Console `History` 事件；`model.provider.*` 事件仅通过有来源 `X-Edge-Task-Id` 头关联任务，无关联头的调用单列计入 `unattributed_model_calls`。
- **只读 HTTP 接口**：`collab_eval/service.py` 提供 `/api/collab-eval/{experiments,summary,tasks,task-drilldown,export}`（及受观察模式门禁保护的版本化导入 `/api/collab-eval/import`）。
- **Console 热插拔前端工作台**：`console/web/collab-eval-workbench.{js,css}`（`collab-eval@1.0.0`），挂载于 Console 正常顶部导航栏 `#collab-eval`（“协作评测”）。

## 独立启停与回退

- 禁用插件：`EDGE_COLLAB_EVAL_DISABLED=1`（接口返回 `404 collab_eval.disabled`，其余 Console 与 0-LLM 业务完全不受影响）。
- 重建派生库：删除 `collab-eval.sqlite*` 后重启 Console 或调用 `store.rebuild()`。
