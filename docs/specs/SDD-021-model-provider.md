# SDD-021 可独立启停的本地与云端 Model Adapter

## 背景与价值

当前规划器、声明工具作者、设计作者、软件候选作者与发布 CLI 都能发送 Ollama 非流式 chat。远端 DeepSeek 使用不同的鉴权方式、结构化输出参数和终止原因。若各消费者自行处理这一差异，切换模型会同时改变多个执行责任方。目标是由一个独立提供者承担协议转换，让部署者分别选择哪些角色可以处理联网任务。

## 设计与契约

2026-12-20 本地直连扩展见 [SDD-192](SDD-192-local-llama.md)。Adapter 1.3.0 复用已有安装方式与非流式文本协议。成功回执 `adapter` 增加 `provider` 和 `adapter_version`。`upstream_model` 来自路由，`reported_model` 仅记录本地服务实际返回的有效型号。直连要求型号与目标一致。请求头 `X-Edge-Request-Id` 用于关联回执与事件，不作为执行授权或重试依据。原 Ollama 与云路由保持兼容。切回旧版本前先恢复 Ollama 及路由并排空在途调用，旧服务无法识别 `llamacpp`。

2026-12-03 运行 `python model_provider/test_provider.py -v`，9 项通过。真实 JPEG 经隔离传输替身验证固定请求、route 身份与私有日志字段。禁用角色、摘要错误、增加自定义提示、非 DeepSeek Flash 路由均无上游调用。真实账号、网络和现场图片由站点验收。

`POST /api/vision/indoor-scope` v1 是独立的本机观察角色。只有配置 `EDGE_MODEL_SURVEY_VISION=deepseek-flash`、路由别名确指 DeepSeek 的 `deepseek-flash`、图像摘要一致且编码尺寸合格才可发送。固定提示和返回结构仅描述可见公共地面、房门和地标像素。普通 chat/generate 保留原文本协议。沿用上游固定 HTTPS 地址、凭据文件及 ModuleJournal，只记录身份、摘要、模型回执及失败码。回退时撤销角色配置并排空旧服务，服务商故障时视觉消费者保持未知。协议依据 [DeepSeek Vision](https://api-docs.deepseek.com/guides/vision/)。

新插件提供 GET /health、/api/tags 与 POST /api/chat、/api/generate。按部署者只读路由目录中 routes.json 的模型别名选择本地 Ollama 或固定的 DeepSeek HTTPS 端点。每次调用固定接口快照，热更新只影响后续请求。已有 planner-profile.json 和各作者的 URL/model 参数即接入点。已部署本地模型可单独使用。云凭据只以文件进入授权插件。相同请求最多向一个上游发送一次，模型输出只作建议，参数与业务结果仍由调用方独立校验。

DeepSeek 的 JSON object 模式附带来自调用方的 schema 提示。服务将长度限制、终止原因、用量映射回 Ollama 契约，并支持顶层 `think`（布尔值）与本地驻留参数 `keep_alive`（整数秒或时长字符串，仅转发至本地 Ollama，不向云端透传）。HTTP 异常、格式错误、认证失败、限流、不可达等有独立错误码。各请求在 ModuleJournal 中记录开始与结果以及路由摘要、请求摘要和上游模型。公开事实只包含受限元数据。原生消费者当前不传 trace 头时，可使用请求规范摘要和时间窗口比对。移除插件不会授予动作权限。

## 验收与证据

- AC-1 本地模型请求保留消息、格式与选项。更换 route 后新请求命中新模型，已接收请求按原快照完成，原 Qwen 目标失联也不向云端发送。
- AC-2 DeepSeek 非流式请求仅向固定官方源发授权头。服务把结构、token 限额和终止原因正确转换，异常响应可定位。公开响应和事件不泄露密钥、私有提示、用户正文或上游错误正文。
- AC-3 无效 JSON、未知路由、失效配置、超时、截断、未支持的输入和凭据缺失均可重复验证；请求具有体积、并发及总耗时上限。
- AC-4 通过 Docker 访问实际 Agent 或插件请求，分别记录本地 Qwen 与真实云端的输入类型和终态；无设备副作用。验证其他插件可独立工作。离线夹具、账号实际访问与模型输出分别记录。
- AC-5 在上游请求发出后中断插件并保留事件卷。重启将未确认请求记录为结果未知，以原 call_id 关联并恢复新请求受理。确认阶段与本地待办同事务提交，恢复不重发推理或重复计费。

## 迁移与回退

运维选型工具通过同目录原子替换已有 planner-profile.json，写入稳定适配入口和模型别名，并在下一次规划请求生效。切换、备份与恢复由部署者控制，保留原有环境回退路径。

使用独立 Compose overlay 安装，默认绑定本机回环。启用云路由还需单独挂载 secret。现有规划器可原子替换既有契约目录的 planner-profile.json 来换来源，无需重启 Agent。现有作者如果此前直连 Ollama，首次换 URL 需重建相应作者，后续改变已配置别名可更新路由目录。停用前先切回原有调用配置并排空在途模型请求。

## 变更记录

2026-12-20 复核发现 Agent 把所有 HTTP 502 当作暂时不可用。为避免因直连结果明确无效而重发，仅将下列六种 HTTP 502 错误识别为终止拒绝，分别是 `model.llamacpp_model_mismatch`、`model.llamacpp_incomplete`、`model.llamacpp_reply_invalid`、`model.llamacpp_empty_reply`、`model.llamacpp_reply_too_large` 和 `model.llamacpp_schema_mismatch`。原有错误码与网络超时沿用既有处理。

2026-12-20 同一 GGUF 对照中，直连的模板差异会改变工具选择。补充 AC-2，只有 `llamacpp` 路由最终选中的 `qwen3:1.7b` 对传输副本作模板对齐。首条消息为 system 时在内容前补一个换行符，最后一条 user 内容后附加 ` /no_think`，同时保留 `enable_thinking=false`。原始消息及其请求摘要保持不变，其他模型和路由不改写。

2026-12-20 在基线 `5f801f2` 上增加 SDD-192 AC-2。直连的 `server_policy` 声明 8,192 上下文、2 线程、常驻、关闭思考。较短上下文或正数驻留时间仅作请求提示，不会重配进程。拒绝立即卸载、超长上下文、不同线程数、开启思考与输出上限不小于上下文的请求。

2026-12-20 使用 `scripts/project-python.ps1 -B` 运行 `model_provider/test_provider.py -v` 通过 17 项，覆盖环回服务器、模板、重复字段、精确模型身份、结构化回复、超时、地址约束、请求关联与在途换路由。`tests/test_frontier_brain_and_direct_control.py -v` 通过 7 项，`tests/test_planner_model_selection.py -v` 通过 7 项，`tests/planning_contract.py -v` 通过 15 项，`tests/test_package_boundaries.py -v` 通过 2 项，`tests/test_skill_workflows.py -v` 通过 4 项，`tests/test_autonomous_read.py -v` 通过 15 项，`-m unittest discover -s tests -p test_feedback_planner.py -v` 通过 24 项。该组测试使用本地夹具，未测真实推理、云账号或板卡性能。

2026-11-30 补齐板端内置 Ollama 部署清单（`compose/ollama-hardware.yaml`，已纳入 `scripts/release_robot.py` 机器人发行投影）与实车云端 `deepseek-flash` 模型适配器验证：新增 `compose/ollama-hardware.yaml` 在真机（Jetson Orin NX / Linux）上以 `network_mode: host` 与持久化卷 `edge-ollama-models` 托管本地 Ollama（`http://127.0.0.1:11434`），并与既有 `compose/model-provider.yaml` + `compose/model-provider-hardware.yaml` + `compose/model-provider-cloud.yaml` 配合提供本地 Qwen 与云端 DeepSeek（`deepseek-flash`）热切换路由；API 凭据仅存于仓库外私有只读密钥文件，严禁进入源码或公共事件。回退上述清单可恢复原部署结构。

2026-11-26 边缘端 Ollama / Qwen3 推理加速与低延迟优化：（1）`agent/planning.py` 新增混合推理模型识别（对 `qwen3`、`qwen3:8b`、`qwen3:4b` 等非 `-instruct` / `-thinking` 混合标签自动默认 `think: false`，避免结构化工具选择前空转生成数百至上千个 `<think>` token），支持在 `planner-profile.json` 及环境变量（`EDGE_OLLAMA_THINK`、`EDGE_OLLAMA_KEEP_ALIVE`、`EDGE_OLLAMA_NUM_CTX`、`EDGE_OLLAMA_NUM_PREDICT`、`EDGE_OLLAMA_NUM_THREAD`）中受控配置 `think` 与 `keep_alive`（非法值按 `planner.profile_invalid` 失败关闭），并为 Ollama 模式下的 `feedback_plan` / `response_schema` 增加 `reason.maxLength=160` 输出收敛约束；（2）`agent/author_tool.py` 对齐 `num_ctx: 4096` 与混合 Qwen3 的 `think: false`，消除跨入口调用触发的 Ollama runner 重载；（3）`model_provider/provider.py`、`model_provider/select_planner.py` 与 `model_provider/config/routes.json` 支持校验并透传 `think` / `keep_alive`、热切换推理预算参数，并预置 `qwen3:4b-instruct` 与 `qwen3:8b` 本地路由；（4）`compose.yaml`、`compose.hardware.yaml`、`compose.calibration-model.yaml` 默认启用 `OLLAMA_FLASH_ATTENTION=1`、`OLLAMA_KV_CACHE_TYPE=q8_0`、`OLLAMA_NUM_PARALLEL=1` 与 `OLLAMA_KEEP_ALIVE=30m` 以降低边缘统一内存占用并消除 5 分钟空闲冷卸载。

2026-11-18 实现前登记 AC-1 至 AC-4。范围为独立 Model Adapter、部署、测试与运维，不修改 Agent、ROS 运动内核、模型消费者和公共总线协议。

实现前增补 AC-5，处理接受推理后丢失确认的窗口。2026-11-18，Windows Python 3.11 和只读、无设备、无外部网络的 Linux Docker 各通过 7 项测试。真实环回 HTTP 在途请求使用旧 Qwen 路由时，同时收到的新请求使用更新后的映射。实际 307 跳转的第二个服务器收到 0 次请求，阻塞上游在整体超时时限内回收。首次中断遗留 1 个待确认操作，重启仅提交 1 条结果未知事实，下一次重启没有新增相同事实。其他用例检查已知 schema 的错误值、余额/认证/限流分类、截断、缺少凭据和来源摘要。模拟测试只使用合成正文、凭据和上游，账号能否付费以及真实模型完成规划的能力由独立现场测试验证。[插件实现和操作指南](../../model_provider/README.md) · [可复现测试](../../model_provider/test_provider.py)
