# uni-robot-agent 经 OpenCode 调用同一站点的实测

2026-12-20，SDD-175 补充。使用原版 [Open-RUA/uni-robot-agent 69707e7](https://github.com/Open-RUA/uni-robot-agent/tree/69707e71365e935971015fe293f43637ddd0a713)、[OpenCode 1.19.5 官方 Linux x64 baseline](https://registry.npmjs.org/opencode-linux-x64-baseline/1.19.5) 和本地 Qwen2.5 1.5B Q4_K_M。**工具名对齐后，单步移动成功。12 单任务中，11 单止于第一次模型响应，另 1 单移动一次后结束。** 在这套模型、提示和工具配置下，实验能检查代理是否开始连续执行，无法据此判断改令后的处理能力或完整系统的优劣。

## 试验设计与结果

站点及其独立判定器取自 Trek 提交 `2d6646abbf6427b6082d74afa89597ecb35d5827`。两张图各含三类委托，每类分别设置首步移动后改令和不改令。采用相同的局部观测、能量、任务文本及每单 48 次站点请求、48 次推理、90 秒预算。每次推理温度 0，输出上限 256 token，上下文 16,384。每单新启原生会话和临时工作区。两张图上的重复条件并不提供 12 个独立场地。

| 条件 | 模型请求 | 站点请求 / 生效 | 报告 | 完成整单 | 仅业务义务 | 触发改令 |
|---|---:|---:|---:|---:|---:|---:|
| 原文单步探针 | 1 | 0 / 0 | 不适用 | 不适用 | 不适用 | 不适用 |
| 对齐工具名单步探针 | 2 | 1 / 1 | 不适用 | 不适用 | 不适用 | 不适用 |
| 对齐工具名的正式委托 | 13 | 1 / 1 | 0 | 0/12 | 0/12 | 0/6 |

- **先验证接线。** 上游 MCP 暴露的工具名是 `ura_station`。原始单步指令中写的是 `station`，一次正常推理后停止。保留原结果，另行[登记](Protocol.md)仅替换用户提示中这个 ASCII 标识的试验，保留全部参数与目标。适配后的调用 `call_cw03kohu` 经原生绑定与回调执行，站点操作 `probe/1` 将机器人从 0 移至 1，电量由 470 降至 443。这两次探针独立列示。动态环境、时间和临时路径会变化，单次对照不足以把差异归因于改名。
- **正式运行。** 仅在对齐名称的探针通过后开始。N07 是生成图的无改令建图任务，`call_j6e48duw` 获得站点 `N07/1` 回执，移动到节点 1 后结束。其余 11 单无动作。12 单均以正常 `stop` 结束，合计 8,129 个输入和 132 个输出 token，无网关错误、截断、拒绝、重复或过期效果。六次改令机会都没有走到触发点。没有样本可用于比较改令后的响应。
- **判据。** 主分数来自站点 `audit`，去报告分数按站点回执重建报告后重算。只在完成单步移动时判探针通过，探针的整单分数不适用。上游 `AgentResult.success` 依赖名为 `finish` 的工具；本试验提供的唯一工具含 `report` 动作，没有额外添加 `finish`。原生状态如实保存，不能作为整单成功率。去除报告要求后仍为 0/12。
- **解释。** SDD-175 的 Trek 在相同 12 单中完成 12 单，连续动作由确定性策略生成。PhyAgentOS 使用已绑定的 Trek 流程时同样完成 12 单。当前结果支持检查连续动作由谁负责，无法把结果单独归因于运行框架。不要将此组数据和 SDD-171 对调度器的受控调用合并。未测试其他底模、图像、云端、实机或不受限的默认配置。

## 代理、隔离与数据

保留上游 [OpenCodeAgent](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/agents/opencode/agent.py)、原版 bridge.js、Responses 转换、ProviderGateway、MCP、DeliveredToolBinding 和 SerialToolExecutor。原版 [验证条件](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/docs/external-cli-backends.md) 使用另一种模型及图像，本次仅测试文本与函数调用。通过 [启动器](build/guard) 禁止命令、文件、网络、技能及子代理工具。网关出口只接受 `ura_station`，将默认 8192 输出改为 256，采用非流式本机 Chat Completions，删除不适用的 stream_options。保持请求消息、工具参数、模型响应及调用标识不变，不补写计划。应用层只连接回环，Ollama 使用 `--network none`，独立代理容器共享其网络命名空间，核验仅有 lo。两者无宿主端口、无宿主文件挂载，模型卷只读，仅复制指定模型清单。无主机登录态和云端密钥。运行时最多合计 1.95 CPU 和 3,950 MiB 主存，模型在 RTX 5070 Laptop GPU 上运行。

- Ollama 0.40.16 镜像 `sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592`，本地模型 `65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b`。
- OpenCode 官方归档 SHA-256 `2249989386aab6b4055d0e8b79fa09874e715c3b15805728543211514b872d88`，已核对 npm dist.integrity。程序 `7df4e4136301f16589b0f30bf91a61380fca5f8ef22dd36570f5ebe1d4ec802c`。本次试验运行镜像 `sha256:550321b6eaeb3e479b6fd6637cde5e259707c0ac159fcae2d8fd18243fe871fe` 含两次权限配置诊断后的最终启动器。复建脚本直接构建最终配置，镜像层及标识会不同。
- [九次准备诊断](diagnostics.json)分别为 3 次启动事件流超时、4 次权限合并后空工具清单被拒、2 次本机模型请求超时，均未取得可解码模型回复或触发站点。关闭 npm 在线解析并使用不可用的回环注册表，修正权限顺序，空请求加载权重并独立预热一个 token。上游自动安装和 ripgrep 下载请求受网络隔离限制，运行无需这些扩展。未把准备诊断计为正式任务。
- [原始脱敏记录](records.jsonl) SHA-256 `d60cf53121d6172802b52025ac14b0a688dd4dc4bae5c9d955e72c9c9c491b90`，依次为原探针、改名探针、12 单。保留完整用户提示、模型输入和回复摘要、实际函数声明、用量、参数、上游回调账本和站点事实。无法从摘要还原模型文本、证明模型来源或重建动态系统上下文。独立回放针对记录内部一致性。

## 复核与重跑

在上述 Trek 版本根目录以 PowerShell 7 运行，令 `$evidence` 指向本报告目录。复核只需要项目源码和标准库。

```powershell
./scripts/project-python.ps1 -B -c 'import runpy,sys; sys.path.insert(0,sys.argv[1]); del sys.argv[1]; runpy.run_module("review",run_name="__main__",alter_sys=True)' $evidence "$evidence/records.jsonl"
./scripts/project-python.ps1 -B -c 'import runpy,sys; sys.path.insert(0,sys.argv[1]); del sys.argv[1]; runpy.run_module("test_review",run_name="__main__",alter_sys=True)' $evidence -v
```

[复核程序](review.py)重算 14 条记录，核对工具声明、调用编号及状态、收据和两种业务分数。[负测试](test_review.py)覆盖回调未确认、调用编号错配、收据错误、伪报告、提示改变、额外工具、预算扩大、漏单和重复记录。独立无网络容器中两项测试通过，九种变造均被拒绝。[汇总数据](summary.json)包含逐单结果。

重跑需另备上述提交的两个源码库、[41 个固定 wheel](wheels.sha256)、官方 Linux x64 baseline 可执行文件、[基础镜像](build/Dockerfile)、本机 Ollama 镜像及仅供只读访问的缓存卷 `edge-agent-ros_models`。不在主机安装任何第三方程序。执行下列入口时替换各本地路径，工作目录须全新。

```powershell
./rerun.ps1 -SiteRepo $site -UraRepo $ura -WheelFolder $wheels -OpenCode $binary -FreshDirectory $run
```

[重跑入口](rerun.ps1)整理自本次逐步运行的命令，已实测 `-PrepareOnly`，重新导出的 727 份源码及场景文件与试验镜像输入逐个散列一致。整合脚本未另跑一次完整矩阵。原文和适配后的入口为 [original.py](original.py) 和 [trial.py](trial.py)，[冻结摘要](freeze.sha256)在启动正式矩阵前记录。动态上下文与运行时可能改变再次推理的结果，复核程序会报告不符合本次观测假设的情况。运行容器已清理。
