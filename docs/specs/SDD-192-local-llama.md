# SDD-192 本地 llama.cpp 与 Ollama 同权重对照

## 背景与价值

SDD-191 已在桌面限制资源运行 Qwen3-1.7B。本地 Ollama 0.40.16 通过子进程运行 llama-server。需要区分常驻调度开销、加载策略与推理开销，验证同预算是否值得为单模型站点提供直连后端。真实板端 GPU、统一内存与功耗不能用该试验判定。

## 设计与契约

- 先比较同镜像、同 GGUF、同 CPU 配额、线程、上下文、无交换与单并发，使用新容器交错运行。记录冷启动、热调用、内存峰值、匿名页和文件页，结果须匹配预先定义的输出。共享文件缓存可能跨容器记账，按加载方式分组。只有正确性通过且观察到常驻内存收益才启用直连配置。
- Definition 沿用 SDD-021 的非流式 chat/generate 请求与原模型标签。Provider 仍为 Model Adapter，单独声明本地 `llamacpp` 路由，转换至固定的本地 `/v1/chat/completions`。使用服务端预置模型、线程和上下文。禁用思考，拒绝不支持的语义、模型身份不符和截断。协议不允许任意出站地址、鉴权头、重定向或自动换模型。保留显式 Ollama 和原云授权。
- Consumer 为 Agent 和获准的模型消费者。模型请求须保留原 task、trace、operation、request 和父事件关联，Adapter 的路由摘要和上游目标需可核对。沿用原标准技能、运动授权和终态所有权，未新增高频调用。只发布脱敏摘要，未分发的本机原始数据随独立验收目录由运维保管。
- 服务与模型权重由站点部署者管理。预置不可写 GGUF，按镜像摘要和权重身份启动，模型加载完成后才受理。配置缺失、服务中断时拒绝，常规技能不依赖模型。停接后核对原任务和未决模型调用，排空后再卸载或换版。重启保留账本，不自动重发未知调用，无热迁移。

## 验收与证据

| AC | 输入与预期 | 入口 |
|---|---|---|
| AC-1 | 同模型、相同限额交错重复，核对每条结果、资源与时间 | 独立 Docker 对照 |
| AC-2 | 正常、错身份、错误格式、超时、截断、本地 URL 越界、原路由兼容 | Adapter 及规划消费者回归 |
| AC-3 | 真实 Agent 调用、常规零推理、断连与恢复，旧模式仍可选 | 隔离 Compose 与任务回执 |

## 迁移与回退

按独立部署清单核对已批准的路由、权重与镜像。切换后检查实际模型、回执及未决任务。排空后恢复 SDD-191 的服务、路由和镜像，保留卷与原事件。不通过桌面试验自动改变实机部署。

## 变更记录

2026-12-20 基线 5f801f2，先登记 AC-1 到 AC-3。优先验证原有二进制与同权重的直接服务，对照后决定部署范围。

2026-12-20 AC-1 至 AC-3 实施和回归见[原始记录与复跑步骤](../testing/sdd192-llama.md)。同权重直连关闭内存映射，四题每组 8/8，进程合计 PSS 平均减少 154 MiB。仅调整独立限额仿真默认配置。模型服务、控制平面共用 model_provider/llamacpp/orin.sh，显式 Ollama 可恢复旧模式。tests/test_sdd192_llama.py 六项、规划契约十五项及选测通过。验证直连、断连、常规零调用、恢复与后端切换，未运行板端。

AC-2 补充验收。显式即时卸载时不得强制常驻，auto 选择 Ollama，显式直连拒绝。直连服务禁用上下文滑移。若返回截断标志、用量缺失、类型异常或令牌超过请求上限，即使终止原因声称正常也不得签收。

2026-12-21 扩展 `model_provider/llamacpp/orin.sh` 与 `model_provider/llamacpp/qwen3.5/{,mission/}routes.json` 支持 `qwen3.5:2b`（`Q8_0`，`sha256:e8bf47d4...`）直连 `llama-server`，同时保留 `qwen3:1.7b`（`sha256:3d0b7905...`）与历史 `model_provider/llamacpp/routes.json` 归档路由不变。实测 4 题同限额对照（`1.5 CPU / 3,800 MiB / no-swap`，`8192` 上下文，2 线程）：直连 `llama-server`（`--load-mode none --jinja --reasoning off`，原生 `enable_thinking: false` 无需 `/no_think` 补丁）4/4 全对，热延迟 `1.02–1.40 s`，首次延迟 `2.45 s`，内存峰值 **`2,877.1 MiB`**（跳过 `640 MiB` `mmproj.gguf` 视觉投影器，较 Ollama 的 `3,800.0 MiB` 峰值节省 **`923 MiB`**，留有 `923 MiB` 安全余量）。`tests/test_sdd192_llama.py`（含历史 `qwen3:1.7b` 归档回放与新默认 `qwen3.5:2b` 双校验）及 `model_provider/test_provider.py`（20/20）全通过。回退可设 `EDGE_OLLAMA_MODEL=qwen3:1.7b` 或 `EDGE_ORIN_BACKEND=ollama`。
