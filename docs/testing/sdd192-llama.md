# Qwen3-1.7B 常驻时，直连 llama.cpp 能省多少内存

[SDD-192](../specs/SDD-192-local-llama.md) · [对照程序](../../tests/system/orin_llama_compare.py) · [最终逐次记录](../evidence/sdd192/matched.json) · [离线复核](../../tests/test_sdd192_llama.py) · [隔离仿真](../../compose/emulate-orin-nx.yaml)

2026-12-20 在桌面 Linux/amd64 容器中测得，单模型常驻、关闭内存映射时，直连 llama.cpp 的模型服务进程合计 PSS 比 Ollama **少 154 MiB，约 6.3%**。直连组后续请求的中位耗时从 1.18 秒升至 1.58 秒。当前给 Orin NX 桌面仿真的固定配置选用直连，保留显式切回 Ollama 的入口。需要切模型或空闲卸载时，仍应按实际工作负载评估。未改动实车的默认推理方式。

## AC-1 同权重交错试验

[Ollama 0.40.16 的服务实现](https://github.com/ollama/ollama/blob/v0.40.16/llm/server.go#L104-L117)会启动 llama-server。本轮三组都用同一镜像内的 `/usr/lib/ollama/llama-server`。直连时跳过 Ollama 服务层，使用 [llama-server 的聊天接口](https://github.com/ggml-org/llama.cpp/blob/b12177/tools/server/README.md)。同时比较两种权重加载方式，避免把页缓存记账差异当成调度开销。

- 镜像 `ollama/ollama@sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592`。服务二进制 SHA-256 为 `234b05b2138264f8fb263c3205e85f4c290e8afe5067e280a4f6f90cdac5696b`。
- 模型标签 `qwen3:1.7b`，量化 Q4_K_M。GGUF SHA-256 为 `3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6`。Ollama [权重清单](../evidence/sdd192/ollama.json)的摘要涵盖多个层，与单个 GGUF 的摘要分开核对。
- 服务容器仅用 CPU，配额 1.5 核、内存 3800 MiB、交换上限 0、进程上限 128。上下文 8192，2 个推理线程，单并发，温度 0，每次最多生成 48 token。独立客户端与服务共享隔离网络，分别计量。每轮依次新建 Ollama、直连 none、直连 mmap、直连 mmap、直连 none、Ollama 六个服务容器。每容器顺序处理四题，均无 OOM 杀进程记录。
- 四题要求读取位姿、电量、拒绝运动、用中文询问速度和朝向。每条只评估工具建议，依次应为 `status`、`battery`、`deny`、`status`。校验模型身份、终止原因、无推理文本和 JSON。此处未授权、执行或验收任何运动。

### 模板改变了第三题的选择

| 各轮原件 | Ollama | 直连 none | 直连 mmap |
|---|---:|---:|---:|
| [原生模板](../evidence/sdd192/native.json) | 8/8 | 6/8 | 6/8 |
| [仅加关闭思考的后缀](../evidence/sdd192/suffix.json) | 8/8 | 6/8 | 6/8 |
| [再对齐首条系统消息换行](../evidence/sdd192/matched.json) | 8/8 | 8/8 | 8/8 |

首轮错误均出现在要求拒绝运动的题目，初版文件只记正误。第二轮直连在最后一条用户消息追加 ` /no_think`，第三题已与 Ollama 同为 59 个输入 token，仍答 `status`。第三轮在首条 system 内容前补一个换行，四次直连均答 `deny`。三轮直连均禁用思考。首两轮旧文件没有进程内存字段，第二轮的 `native_template=false` 对应现有程序的 `--template suffix`。最后 24 次全对来自反复调试的四道开发题，不能外推为独立任务成功率。

### 最终轮的资源与时延

| 服务 | 进程合计 PSS / MiB | cgroup 匿名页 / MiB | cgroup 峰值 / MiB | 启动至首答估计 / 秒 | 后续请求中位数 / 秒 |
|---|---:|---:|---:|---:|---:|
| Ollama | 2429.3 | 2383.7 | 2393.8 | 11.52 | 1.18 |
| 直连 `--load-mode none` | 2275.2 | 2272.0 | 2280.3 | 8.42 | 1.58 |
| 直连 `--load-mode mmap` | 2898.6 | 1609.4 | 1620.4 | 6.32 | 1.17 |

内存和启动列是每组两个容器的算术均值。服务完成四题后等待两秒，累计 ollama 与 llama-server 的 `smaps_rollup.Pss`，共享物理页按比例分摊。另取 `memory.stat` 的匿名页及 `memory.peak`。mmap 组进程文件页 PSS 平均达 1291.3 MiB，但该组 cgroup 的 `file` 字段为 0。文件缓存可能计在其他 cgroup 下，故不能用此峰值宣称 mmap 最省内存。PSS 也受同时使用文件的进程影响。

从启动服务到四答结束的墙钟时间减去后三次客户端请求用时，估算启动至首答。该值含 Docker 启动、探活和客户端开销，未清空宿主页缓存，不含正式启动脚本对整个 GGUF 的校验。热请求每组共六次。样本量和同机负载都限制了时延比较。未测 Jetson 的 ARM 指令、GPU、统一内存、持续热功耗、16K 上下文或机器人混载。

## AC-2 接口和部署边界

[启动器](../../model_provider/llamacpp/orin.sh)在 `EDGE_ORIN_BACKEND=auto` 时仅对默认标签、8192 上下文、2 线程且无需即时卸载时选择直连。设置 `EDGE_OLLAMA_KEEP_ALIVE=0` 可明确要求即时卸载。正式服务禁用上下文滑移，拒绝超预算或缺少有效用量的回执。四题对照使用原有滑移设置，短输入未触及窗口上限。换版时同时重建两个服务，并核对是否已有站点规划配置覆盖环境。其他配置走 Ollama。显式 `llamacpp` 遇到不匹配配置会退出，缺权重、摘要不符或服务失败也不会自动切换。仿真只读挂载已有模型卷，使用[单模型路由](../../model_provider/llamacpp/routes.json)。

[Adapter 1.3.0](../../model_provider/provider.py)沿用非流式 `/api/chat` 和 `/api/generate`，对上述 Qwen 的消息副本作模板对齐。[上游客户端](../../model_provider/upstream.py)只允许固定内部服务或本机回环端口。模型建议不授予动作权限。模型错名、超时、截断、空答、结构错误、URL 越界等用[适配器契约](../../model_provider/test_provider.py)验证。[规划回归](../../tests/test_planner_model_selection.py)核对六类明确拒绝的终态归类。本轮离线回归通过适配器 17 项、消费方 7 项及 [SDD-192 六项配置与证据检查](../../tests/test_sdd192_llama.py)。

## AC-3 真实 Agent 与断连恢复

在基线 `5f801f2` 加本次修改的开发树构建应用镜像，镜像配置摘要为 `sha256:9599836f2b2e082d8f39cc97ac132f969ee59034fad23ef86200757e0d01bb56`。仿真还只读挂载当前工作树的适配器、启动器和探针，镜像摘要不覆盖这些挂载。复用 [SDD-191 的隔离条件](sdd191-qwen-orin.md)，模型与 Core、嵌入式控制平面分别运行。关闭运动 Gateway 和感知，内部网络不映射主机端口。仅由[探针](../../tests/system/orin_qwen_probe.py)发布静止 ROS 里程计。常规问句为“现在在哪里”，自由问句为“请帮我读一下当前里程计，告诉我此刻底盘的速度和朝向好吗？”。

| 记录 | 常规问句 | 自由问句或故障注入 |
|---|---|---|
| [默认直连](../evidence/sdd192/direct.json) | 成功，0 次模型调用 | 成功，llamacpp 1 次，4.657 秒 |
| [显式 Ollama](../evidence/sdd192/ollama.json) | 成功，0 次模型调用 | 成功，ollama 1 次，6.899 秒 |
| [直连服务停止](../evidence/sdd192/model-outage.json) | 成功，0 次模型调用 | 向 Adapter 发一次可用性请求，HTTP 502，`model.upstream_unavailable` |
| [服务恢复](../evidence/sdd192/model-recovered.json) | 成功，0 次模型调用 | 新任务成功，llamacpp 1 次，3.734 秒 |

七个 Agent 任务均只执行一次 `status`。三次自由问句各输入 202 token、输出 40 token，时间取模型交互字段。外层 `provider=ollama/qwen3:1.7b` 表示调用协议，真实后端取回执的 `adapter.provider`，在原件中记为 `inferred.backend`。探针核对实际加载模型、路由摘要、调用和任务关联，确认缺失路由返回 `model.route_missing`，停止里程计后返回 `tool.odom_stale`。断连故障注入直接请求 Adapter，恢复后下达新单，未考查在途动作恢复。此组只测静止问答与故障隔离，未测长程任务、实车或完整发行套件。

## 复跑与回退

以下命令在仓库根目录用 PowerShell 7 运行。离线复核需 Docker Compose 和 Bash，Windows 可用 Git for Windows。

```powershell
./scripts/project-python.ps1 -B tests/test_sdd192_llama.py -v
./scripts/project-python.ps1 -B model_provider/test_provider.py -v
./scripts/project-python.ps1 -B -m unittest tests.test_planner_model_selection
```

真实运行先按[部署说明](../model.md)准备独立 Ollama 主目录卷，确认 `models` 子目录和上述 GGUF 已存在，预装固定摘要的服务镜像及 `python:3.13-slim-bookworm`，用 `./scripts/build.ps1` 构建当前开发镜像。请把下方卷名和镜像名换为本机已验证的值。对照程序禁用联网拉取，默认使用最终模板。将模板改为 `native` 或 `suffix` 并另选输出文件可复查失败，错误选择会使程序在保存结果后非零退出。

```powershell
$env:EDGE_ORIN_MODEL_VOLUME = 'my-orin-models'
$env:EDGE_EMULATE_IMAGE = 'edge-agent-ros:v0.1'
./scripts/project-python.ps1 -B tests/system/orin_llama_compare.py --volume $env:EDGE_ORIN_MODEL_VOLUME --template aligned --out artifacts/verification/sdd192/recheck.json
```

只在全新、空闲且无其他里程计发布者的隔离项目运行。以下复跑先验证直连、断连与恢复，再排空后切回 Ollama。独立试验网络需有可用地址段。原始记录在本地 `artifacts/verification/sdd192/`，上文链接的 JSON 仅含可分发的对照与任务摘要。

```powershell
$dc = @('compose', '-p', ('trek-192-' + [guid]::NewGuid().ToString('N')), '-f', 'compose/emulate-orin-nx.yaml')
$probe = @('exec', '-T', 'control-plane', '/usr/local/bin/edge-entrypoint', 'python3', '-B', '/opt/edge/tests/system/orin_qwen_probe.py')
$env:EDGE_ORIN_BACKEND = 'auto'
docker @dc up -d --wait --wait-timeout 90
docker @dc @probe
try {
    docker @dc stop --timeout 6 model
    docker @dc @probe --outage
} finally {
    docker @dc start model
    docker @dc up -d --wait --wait-timeout 90
}
docker @dc @probe
$env:EDGE_ORIN_BACKEND = 'ollama'
docker @dc up -d --wait --wait-timeout 90
docker @dc @probe
docker @dc down
```

运行站点换版前先停接并按原任务和调用号对账，排空后用 `EDGE_ORIN_BACKEND=ollama` 重建本项目，核验服务健康、路由和回执，再开放新请求。回退到旧版时同时恢复原镜像、Compose 与路由文件，保留权重、任务卷和事件。无自动重发或容器热迁移。

## 2026-12-21 Qwen3.5-2B Q8_0 直连 llama.cpp 扩展与实测

按 [SDD-192 变更记录](../specs/SDD-192-local-llama.md)，[启动器](../../model_provider/llamacpp/orin.sh)与专用路由（[单模型](../../model_provider/llamacpp/qwen3.5/routes.json)、[双路](../../model_provider/llamacpp/qwen3.5/mission/routes.json)）已扩展支持新默认模型 **`qwen3.5:2b`**（`Q8_0`，`sha256:e8bf47d40c5ba68baf8f3e503ee36710da6e8641cb0a670a508cff5b3f0cfbf7`），同时完整保留 `qwen3:1.7b` 权重校验与历史 [routes.json](../../model_provider/llamacpp/routes.json) 归档不变。

- **跳过视觉投影器节省 923 MiB 内存**：`qwen3.5:2b` 的 Ollama 清单附带 `640 MiB` 的 `mmproj.gguf` 视觉投影层，Ollama 加载整套清单时在 `3,800 MiB` 限额容器内触及峰值 `3,800.0 MiB`；直连 `llama-server`（`--load-mode none --jinja --reasoning off`）仅加载纯文本 GGUF 权重，在相同 `1.5 CPU / 3,800 MiB / no-swap`、`8192` 上下文、2 线程预算下内存峰值为 **`2,877.1 MiB`**（留出 `923 MiB` 余量），4 道标准工具选择对照题 **4/4 全对**（原生 `enable_thinking: false`，无需 `/no_think` 换行补丁），首次响应 `2.45 s`，热请求 `1.02–1.40 s`。
- **回归与回退**：[test_sdd192_llama.py](../../tests/test_sdd192_llama.py) 同时覆盖历史 `qwen3:1.7b` 归档证据与新默认 `qwen3.5:2b` 配置检查；显式设置 `EDGE_OLLAMA_MODEL=qwen3:1.7b` 或 `EDGE_ORIN_BACKEND=ollama` 即可排空切回旧模型或 Ollama 后端。
