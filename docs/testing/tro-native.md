# SDD-175　原生代理在哪一步停止执行长程委托

[规格](../specs/SDD-175-native-rua-loop.md) · [站点](../../research/trek-09/tests/system/tro_native/site.py) · [原生回路](../../research/trek-09/tests/system/tro_native/driver.py) · [流程对照](../../research/trek-09/tests/system/tro_native/workflow.py) · [复核](../../research/trek-09/tests/system/tro_native/review.py) · [逐单结果](../../research/trek-09/docs/evidence/tro-native/report.json)

在固定的 Qwen2.5 1.5B 本地配置上，PhyAgentOS 的代理循环能用站点工具移动，但原子工具组的 12 单都在连续执行前停止。即使只检查业务效果、允许缺少报告也没有一单完成。给同一模型一个已经绑定原话的 Trek 流程工具后，12 单都完成了。**该组的连续动作由 Trek 程序决定。** 结果受模型、指令格式和可用工具共同影响，不能归因于两个平台的通用能力差距。

## 方法与比较边界

2026-12-20 在 f33645a 和 Windows CPython 3.13.17 上运行。[PhyAgentOS 1.2.0](https://github.com/PhyAgentOS/PhyAgentOS-core/tree/35d9c6de1b5208533a969dcce0ae763a86561c0c) 使用原版 AgentLoop.process_direct、ContextBuilder、消息会话、ToolRegistry 和 CustomProvider。保留原有系统上下文与工具调用循环。每单新建临时工作区，移除命令、文件、消息、网络及子代理工具。模型仅能发起实验站点函数。其每次实际动作及报告都由适配器依次调用原生 ForgeToolStartActionTool 和 ForgeToolActionStatusTool，原生 AgentTaskCoordinator 登记结果。无绑定测试客户端将站点响应代入 Forge 接口。任务预先创建，执行过动作才用原生 finalize_task。语义验收 off，保留缺少网关场景证据的错误。未启用真实硬件、完整受管运行时、相机或远程服务。

使用 Ollama 0.40.16 及本机已缓存的 Qwen2.5 1.5B Q4_K_M。模型摘要 `65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b`。服务只映射 127.0.0.1:17575，原模型卷只读，试验容器只复制清单并引用权重。推理请求使用 OpenAI 兼容接口，温度 0、16,384 上下文、每次最多输出 256 token。实验进程限制为回环连接。系统上下文中含动态时间与临时目录，因此保存输入和自由文本摘要、工具参数、结束原因与 token 计数；无法以摘要重建完整自由文本。

- 使用 SDD-168 的开发图 A 和程序生成种子 175001，分别含 5、11 个节点。建图汇报、搜索返回、条件巡检各自开关首步改令，每组 12 单。三种原话在 [站点定义](../../research/trek-09/tests/system/tro_mission/world.py)。建图时改目标区域，搜索排除红色，巡检跳过东区且优先西区。首个移动受理后触发，未发生移动时保留未触发项。所有方法均有当前节点、相邻边与消耗、当前与相邻实体、能量、动作结果和修订信息。站点提供给原子工具组的已访和已完成清单只来自本单既有观察。无全图答案。
- 站点每单最多 48 次请求，含被拒绝动作和报告。模型至多 48 次请求，90 秒任务预算。只允许单边移动、当前实体操作及在起点充电。站点保留返桩余量。报告时方法明确提交已完成实体 id，公共适配器附上相应回执值、修订和当前位置。要求原始有效效果、覆盖、改令、补能、返回或建图位置及报告一致。另算仅检查已发生业务义务的结果，不要求报告。未完成的动作不会由审查器补行。
- 最初登记三组。P 使用原版单轮会话，模型选择每一步站点请求。P+提醒在未提交时至多八次向同一会话重送原指令、已知观测和继续执行提示，连续两次没有站点动作即停。T 调用 Trek 的 continuation 策略，经同一站点执行。T 在开跑前已核对 12 单的请求预算，原生 P 也试跑了两个建图任务。本组属于开发性固定配置检查。
- 观察到原生 P 早停后，追加两个流程对照。P+类型要求模型用 execute_order 的 family 参数选择 map、search 或 inspect。P+绑定提供已经绑定原始工单的无参 execute_order，模型仍须自行触发。两者只有在原生注册表通过参数检查后才进入流程。流程运行 Trek 的确定性解析、决策、改令和归并，每项请求继续经原生 Forge 与独立站点。两者增加了原子工具组没有的程序能力。流程诊断同时改变工具粒度、参数和工具说明，不能视为单因素因果估计。

## 逐组结果

| 组别 | 完成整单 | 仅业务义务 | 改令实际触发 | 模型请求 | 站点请求 | 生效 | 拒绝 | 提交报告 | 原生任务 succeeded |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| P 原子工具 | 0/12 | 0/12 | 2/6 | 20 | 8 | 4 | 4 | 0 | 4 |
| P+提醒 | 0/12 | 0/12 | 2/6 | 42 | 9 | 4 | 5 | 0 | 4 |
| T 确定性策略 | 12/12 | 12/12 | 6/6 | 0 | 194 | 182 | 0 | 12 | 不适用 |
| P+类型 | 0/12 | 0/12 | 0/6 | 25 | 0 | 0 | 0 | 0 | 0 |
| P+绑定 | 12/12 | 12/12 | 6/6 | 24 | 194 | 182 | 0 | 12 | 12 |

P 的四单首步移动成功后以文本返回。原生离线终态依据已执行记录将四单记为成功。另四单在当前地点找不到指定实体，四单未触发站点动作。提醒后成功的移动数不变。P+类型的 12 单均发出了工具调用，但任务族值无效或含额外字段，原生参数检查均未放行。首轮诊断和加入绑定组后的重跑都如此。公开重跑中 N05 有一次本地 HTTP 500，原版重试后又产生了带额外参数的请求。包括该次错误在内共计 25 次调用。首次冷启动的准备阶段也曾超时，未计入正式场次。

P+绑定和 T 每对的全部观察、效果、报告摘要一致，均有 8 次充电。建图每单 5 次站点请求，较大图的搜索和巡检各单为 28 至 30 次，含报告。该例检验了组件能否调起并完成给定的流程，不说明模型自己发明了连续执行方案。每组包含同两图的重复干预，60 单不能折算成 60 个独立环境。

## uni-robot-agent 的适用范围

[SDD-171](tro-matched.md) 已实际运行其调度器。这里没有把相同调度器再计为原生模型回路。固定提交 [69707e7 的注册表](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/registry.py#L39-L45) 提供五个后端。项目解释器和实验目录均未安装 openai-codex、claude-agent-sdk 或 google-antigravity。PATH 只发现单独的 codex.exe，未发现 opencode、gemini 或 claude。

- [Codex 后端](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/codex/agent.py#L136-L141) 要求 Python SDK，[接线](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/codex/agent.py#L188-L234)使用 Responses 协议，回合设置 Sandbox.full_access。pip 试解析能取得 0.147.0 SDK 依赖，但原有本机条件没有为该子运行时建立相同的文件、命令及网络隔离。没有用系统 Codex 或现有登录态代跑。
- [Claude 入口](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/claude_code/agent.py#L75-L80) 和 [Antigravity 入口](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/antigravity/agent.py#L107-L115)另需 SDK。其余两项的[上游验证范围](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/docs/external-cli-backends.md#L10-L23)为特定 Linux OpenCode、经兼容修改的 Gemini CLI 和支持图像的 Qwen 接口。当前 1.5B 模型声明 completion 和 tools。独立沙箱和其他接口仍可另行适配，本报告没有实验依据断言 U 无法本地运行。

## 复核与重新运行

原始场次位于 `artifacts/verification/tro-native/`。公开包由 [run-001](../../research/trek-09/docs/evidence/tro-native/records.json.gz)、[workflow-002](../../research/trek-09/docs/evidence/tro-native/family.json.gz) 和 [bound-001](../../research/trek-09/docs/evidence/tro-native/bound.json.gz) 的压缩原件组成。单步正控制实际到达节点 1，单列。原先的 workflow-001 不叠加样本。无需 GPU、第三方包或模型即可离线复算。

```powershell
./scripts/project-python.ps1 -B -m tests.system.tro_native.review docs/evidence/tro-native
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_native tests.test_tro_matched tests.test_tro_mission
```

重新运行须准备固定模型卷、Ollama 镜像、独立第三方源码及[依赖清单](../../research/trek-09/docs/evidence/tro-native/requirements.txt)。脚本检查模型摘要、容器镜像、挂载、提交与洁净状态。不使用在线模型。以下步骤须在已有相同只读卷与本地镜像的隔离测试机进行。若已有相同依赖和源码，直接复用相应目录。

```powershell
git clone --no-checkout https://github.com/PhyAgentOS/PhyAgentOS-core.git .ci-results/tro-rua/phy
git -C .ci-results/tro-rua/phy -c core.autocrlf=false checkout --detach 35d9c6de1b5208533a969dcce0ae763a86561c0c
./scripts/project-python.ps1 -B -m pip --isolated install --only-binary=:all: --no-compile --target .ci-results/tro-native/deps -r docs/evidence/tro-native/requirements.txt
docker volume inspect edge-agent-ros_models
if ($LASTEXITCODE -ne 0) { throw 'Missing model volume' }
$image = "sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592"
$cid = docker run -d --pull never --name sdd175-local-f33645a --cpus 2 --memory 3900m --gpus 'device=0' -e OLLAMA_MODELS=/tmp/local -e OLLAMA_NO_CLOUD=1 -e OLLAMA_NOPRUNE=1 -e OLLAMA_CONTEXT_LENGTH=16384 -e OLLAMA_NUM_PARALLEL=1 --mount type=volume,source=edge-agent-ros_models,target=/cache,readonly -p 127.0.0.1:17575:11434 --entrypoint /bin/sh $image -c 'mkdir /tmp/local && cp -r /cache/models/manifests /tmp/local/manifests && ln -s /cache/models/blobs /tmp/local/blobs && exec ollama serve'
if ($LASTEXITCODE -ne 0 -or $cid -notmatch '^[a-f0-9]{64}$') { throw 'No dedicated container' }
try {
    Start-Sleep -Seconds 5
    $out = "artifacts/verification/tro-native/" + [guid]::NewGuid().ToString('N')
    ./scripts/project-python.ps1 -B -m tests.system.tro_native.pilot "$out/pilot"
    ./scripts/project-python.ps1 -B -m tests.system.tro_native.run "$out/main"
    ./scripts/project-python.ps1 -B -m tests.system.tro_native.workflow "$out/main/records.json.gz" "$out/bound" --bound
    ./scripts/project-python.ps1 -B -m tests.system.tro_native.workflow "$out/main/records.json.gz" "$out/family"
    Copy-Item -LiteralPath "$out/bound/workflow.json.gz" -Destination "$out/main/bound.json.gz"
    Copy-Item -LiteralPath "$out/family/workflow.json.gz" -Destination "$out/main/family.json.gz"
    ./scripts/project-python.ps1 -B -m tests.system.tro_native.review "$out/main"
} finally {
    docker stop --timeout 8 $cid
    docker rm $cid
}
```

原场次结束已关闭独占模型容器，未修改共享模型卷、运行中现场服务及任何生产插件。
