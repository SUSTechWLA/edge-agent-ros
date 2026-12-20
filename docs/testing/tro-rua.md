# 动作已经生效，哪个组件还能查回回执？

[SDD-165](../specs/SDD-165-tro-rua.md) · [组件调用](../../research/trek-09/tests/system/tro_rua/component.py) · [运行与复核](../../research/trek-09/tests/system/tro_rua/__main__.py) · [回归](../../research/trek-09/tests/test_tro_rua.py) · [结果与版本](../../research/trek-09/docs/evidence/tro-rua/report-001.json) · [逐格原始记录](../../research/trek-09/docs/evidence/tro-rua/records-001.zip)

2026-12-20 在 Windows、CPython 3.13.17 上使用 dceb5d8 开发树。执行者为合成文件服务替身，调度与存储组件使用下列源代码。问题只涉及客户端能否查回指定操作的执行记录。未加载模型、真实控制器、图像、语义验收、ROS 或完整 RUA 系统，结果不估计整单成功率。

## 三种组件和实际接线

| 组件 | 实际入口 | 接线及限制 |
|---|---|---|
| [uni-robot-agent 0.2.0](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/execution/scheduler.py)，MIT | JobRegistry.create、ResourceScheduler.submit、JobRegistry.get | 原版独占队列与内存注册表。给调用者原 job_id，重新实例化后查询注册表。未加载上层工具、遥测、会话或模型。 |
| [PhyAgentOS-core 1.2.0](https://github.com/PhyAgentOS/PhyAgentOS-core/blob/35d9c6de1b5208533a969dcce0ae763a86561c0c/PhyAgentOS/forge/task.py)，MIT | AgentTaskCoordinator.create_task、start_action、reconcile_nonterminal、get_task | 原版 SQLite 任务存储和无绑定测试入口，调用方保留 task_id。按其[测试客户端模式](https://github.com/PhyAgentOS/PhyAgentOS-core/blob/35d9c6de1b5208533a969dcce0ae763a86561c0c/tests/test_agent_task.py)提供异步动作与状态接口。语义验收模式 off，未提供 Gateway URL，原始记录保留缺少场景证据的错误。未运行受管 Forge、物理执行、恢复锁或 SessionVerifier。 |
| [Trek 楼层 Journal](../../research/trek-09/navigation/open_floor/journal.py)，存储格式 v1 | apply、load、events | 原版日志的纯回调保存待决意图，外层再调用执行者。调用方保留 task_id。这个提供者内部测试没有运行完整楼层策略，日志本身不发动作，也不把结果改成成功。 |

所有路径得到相同的合成任务、目标 west-17 与预先分配的随机 operation_id。执行者用这个客户端编号登记效果，并把同一个值用作 invocation_id。**这是一项有条件的后端能力。** 若站点只接受服务端事后产生的编号，测试中靠预存参数找回结果的路径将失去依据。每格独立目录与编号，查询权限相同。完成或中断前的单一调用写出 attempt，生效则追加 effect 并保存回执。中断通过专用子进程以 81 退出，恢复用新的 Python 解释器，测试主进程只传回各路径所需的本地查询键。相同机器和磁盘仍可用。观察日志由复核方读取，未用作恢复信息。

## 五个确定性窗口

下表每一列是一个组件及取号方式，单元格为是否查到执行者的对应回执。U、P、T 依次代表上表的三个组件。H 使用各路径既有操作句柄。A 允许适配者从组件公开读回的动作参数取 operation_id。I 给调用方另存同一份独立索引，调度组件不需要自行保存该索引。三种条件都实际运行同一组件。PhyAgentOS 若已按本地 invocation_id 查询则直接使用其结果，只在无号时尝试补查。

| 窗口 | H-U | H-P | H-T | A-U | A-P | A-T | I-U | I-P | I-T |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| live，由原进程正常查询 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| unknown，生效前中止，执行者无法证明未受理 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| lost，已生效，返回号前中止 | 0 | 0 | 1 | 0 | 1 | 1 | 1 | 1 | 1 |
| saved，执行者已返回号后中止 | 0 | 1 | 1 | 0 | 1 | 1 | 1 | 1 | 1 |
| offline，已返回号后中止，恢复时执行者不可查 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

45 个配置中，36 次中止和重开，36 次写出模拟效果。正常 9 格均取得回执。两个可查询的中止窗口合计，每组件每条件 2 格。H 下 U、P、T 分别取回 0、1、2 份。A 下 P 也取回 2 份，I 下三者均为 2 份。其余两个窗口共 18 格未取得回执。窗口是人为枚举的边界，不能据此给出分布上的可靠性、显著性或泛化排名。

**差异的原因在于可恢复的标识。** 在 lost 窗口，U 的新注册表找不到旧任务。P 的动作记录保存了调用参数，原生恢复仍因缺少 invocation_id 保持 unknown。外层适配者可从参数补查，原记录仍为 unknown。T 在调用前已把客户端号写入 pending，外部按号读到回执后，Journal 仍为 pending。I 的相同结果表明持久客户端索引可以消除这两格的检索差距。保存编号不能解决执行者失联。测试器对所有方法均禁止盲目重发，未发生重复效果是共同规则。完整任务的实体、权限、实际效果和独立签收另行评价。

另有两个接口检查，均未并入 45 格。U 在已有一个独占任务运行时拒绝取消该任务，成功取消排队的 east 并调度 west，观察到的效果顺序为 base、west。T 提交 r1、r2 后重新打开日志，重投 r1 返回原始 step-1，当前修订仍为 2，回调总共执行两次。同号改参被拒绝。

## 复核已有证据

在仓库根目录运行。归档是从 `artifacts/verification/tro-rua/run-001/` 逐文件选取的 49 个 JSON。解压到新目录以免覆盖旧记录。这里不需要第三方运行依赖。

```powershell
$review = Join-Path $env:TEMP ("tro-rua-review-" + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath docs/evidence/tro-rua/records-001.zip -DestinationPath $review
./scripts/project-python.ps1 -B -m tests.system.tro_rua review $review
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_rua tests.test_sdd161_journal
```

每个单元原件按“组件-窗口-取号方式”命名，例如 `phy-lost-arguments.json`。复核检查清单版本、文件散列、运行脚本和日志源码身份、退出码、原始事件顺序、操作号、次数及回执。源码换版后请在对应版本复核。散列不提供外部可信时间戳。回归额外检查缺件、错版、错误号和伪造效果。

## 重新运行两个开源组件

下列准备步骤需联网取得固定提交与依赖。实验运行阶段不访问外部服务。使用新目录，避免影响已有运行。若使用本机已备好的 `.ci-results/tro-rua`，可跳过准备段，直接将变量 `$src` 指向该目录。所有外部代码和安装依赖保留在实验目录，不进入机器人镜像。

```powershell
$src = ".ci-results/tro-rua-" + [guid]::NewGuid().ToString('N')
New-Item -Type Directory -Path $src | Out-Null
git clone --no-checkout https://github.com/Open-RUA/uni-robot-agent.git "$src/ura"
git -C "$src/ura" -c core.autocrlf=false checkout --detach 69707e71365e935971015fe293f43637ddd0a713
git clone --no-checkout https://github.com/PhyAgentOS/PhyAgentOS-core.git "$src/phy"
git -C "$src/phy" -c core.autocrlf=false checkout --detach 35d9c6de1b5208533a969dcce0ae763a86561c0c
$packages = (Get-Content docs/evidence/tro-rua/report-001.json -Raw | ConvertFrom-Json).manifest.packages
$packages.PSObject.Properties | ForEach-Object { "$($_.Name)==$($_.Value)" } | Set-Content -Encoding ascii "$src/deps.txt"
./scripts/project-python.ps1 -B -m pip install --only-binary=:all: --disable-pip-version-check --no-compile --target "$src/deps" -r "$src/deps.txt"
```

```powershell
$out = "artifacts/verification/tro-rua/" + [guid]::NewGuid().ToString('N')
./scripts/project-python.ps1 -B -m tests.system.tro_rua run $out --src $src --summary "$out-summary.json"
./scripts/project-python.ps1 -B -m tests.system.tro_rua review $out
```

工作目录有变更、外部版本不符、缺失依赖或非预期子进程退出时停止，原场次不覆盖。中断的运行须保留原目录并另起场次。实验没有调整默认任务、部署或机器人配置。停用时停止运行上述命令即可。
