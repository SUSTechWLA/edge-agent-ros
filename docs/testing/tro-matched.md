# SDD-171　同一任务策略下，恢复信息怎样改变整单履约

[规格](../specs/SDD-171-matched-rua-orders.md) · [调度与恢复适配器](../../research/trek-09/tests/system/tro_matched/controller.py) · [试验矩阵与站点](../../research/trek-09/tests/system/tro_matched/station.py) · [审查器](../../research/trek-09/tests/system/tro_matched/review.py) · [原件归档](../../research/trek-09/docs/evidence/tro-matched/records-001.zip) · [逐单评分与汇总](../../research/trek-09/docs/evidence/tro-matched/report-001.json)

三种组合共用同一套楼层任务策略。仅凭组件自身记录恢复随机执行票据时，进程重启令 uni-robot-agent 的内存注册表丢失，18 单全部停止。PhyAgentOS 与 Trek 各完成 18 单。给调用方同等持久索引或让执行者接受可由逻辑操作号推导的查询票据后，三种组合都完成了 12/12 单。**站点履约与组件终态仍可能不同。** PhyAgentOS 在 24 单中留下了未知动作记录，适配者取回原回执并完成整单后，其原生终态仍为失败。

## 比较范围

2026-12-20，在 b584fa7 的 Windows、CPython 3.13.17 环境测试。三种组合均复用 [SDD-168](tro-mission.md) 的中文指令、`continuation` 决策与回执归并、局部观测和独立站点。仅执行组件及其正常查询路径不同。下表中 U、P、T 表示三种适配方式。

| 组合 | 真实运行的组件 | 适配和边界 |
|---|---|---|
| U | [uni-robot-agent 0.2.0](https://github.com/Open-RUA/uni-robot-agent/blob/69707e71365e935971015fe293f43637ddd0a713/uni_robot_agent/execution/scheduler.py) 的 JobRegistry 和 ResourceScheduler | 每次动作均经独占 FIFO 调度，在回调中受理和生效。调用者保存首个 job_id。新解释器用该键读取新注册表。没有加载上层遥测、对话历史或额外任务存储 |
| P | [PhyAgentOS-core 1.2.0](https://github.com/PhyAgentOS/PhyAgentOS-core/blob/35d9c6de1b5208533a969dcce0ae763a86561c0c/PhyAgentOS/forge/task.py) 的 AgentTaskCoordinator、SQLite 存储、start_action、observe_action、reconcile_nonterminal、finalize_task | 每单一个原生任务，调用者保存 task_id。离线无绑定客户端，语义验收 off，保留缺少绑定网关证据的原错误。原记录有调用号时由协调器查验，没有调用号时允许外层读其动作参数补查。没有修改未知记录。未运行完整受管 Runtime、技能绑定或 SessionVerifier |
| T | [Trek Journal v1](../../research/trek-09/navigation/open_floor/journal.py) 的 apply、load、events | 以原任务号和操作号持久登记调用意图，提交事务后调用执行者。查回原效果后再登记核对事件。日志本身不发运动指令，也无独立整单终态 |

同一调用方为三组保存首步动作已受理时的逻辑任务快照，包含当前图、修订、未决命令及稳定的 operation_id，另存组件本地查询键。除明确的索引组外，快照不含执行票据。各组可通过公开组件记录及入参恢复票据。默认票据是由调用者在调用前分配、执行者认可的随机标识，与逻辑操作号分开。索引组另给每个方法持久化的命令与票据映射。稳定号组将逻辑操作号的 SHA-256 前 32 位十六进制字符串用作执行票据，三个方法都可自行推导。这一规则只测试命名方式，不承担授权或鉴别功能。

所有改令、回复归并、未知区域探索、目标选择、返桩和最终报告由共享策略处理。没有复现三套系统各自的语言模型、完整代理、动作识别、感知和机器人控制。每单串行发一个未决动作，未考察并行排队吞吐或调度延迟。

## 干预和审查

- 使用 SDD-168 已公开的开发图 A 和 C，以及建图汇报、搜索返回和条件巡检三族指令。每族两图，每图八种工况，每工况三方法，合计 144 单，单方法 48 单。图内任务与故障重复使用，不能当作 144 个独立建筑或随机样本。提交顺序按固定种子打乱。每单独立目录，首场最多并行 3 单，复跑最多并行 2 单。
- 站点由父进程独占，控制子进程经管道收发观察、命令、修订和回执。首个移动受理后、生效前分别更换建图区、排除红色标志或跳过东区并优先西区。已受理的首步移动仍按原修订完成。站点保留真实效果与位置。丢回执时在执行者生效后、返回执行票据前以 81 退出。已返回组在组件已得到调用票据、调用者尚未核对效果时退出。新解释器重开原工作区，共 108 次。仅此控制进程中止，操作系统和站点继续运行。
- 每个动作含任务、追踪、操作、修订、绑定、现场代次和帧。重启时只允许按原票据取回执行者记录，查不到即停，不重发未知动作。非重启步骤也必须经原组件提交、站点受理、效果查询和归并。每单最多 180 次意图，所有场次保留。
- 审查器重建站点和原始指令，核验动作与票据对应、快照、进程退出、消息先后、窗口、可达性、能量余量、充电、逐项目标及最新报告。状态与履约分开计分。审查器另外核对 U 的重启后活动记录、P 的逐动作状态和任务终态、T 日志的同序重建结果。结果摘要另列每对共同完成订单的观察、效果和报告摘要是否相同。

## 结果

每格是按外部站点证据签收的单数，分母均为 6。每行覆盖三族任务和两幅图。

| 工况 | U | P | T |
|---|---:|---:|---:|
| 无干预 | 6 | 6 | 6 |
| 仅改令 | 6 | 6 | 6 |
| 丢回执 | 0 | 6 | 6 |
| 改令并丢回执 | 0 | 6 | 6 |
| 改令并丢回执，另给持久索引 | 6 | 6 | 6 |
| 改令并丢回执，允许推导执行票据 | 6 | 6 | 6 |
| 改令并丢回执，另给索引但执行者失联 | 0 | 0 | 0 |
| 改令且组件已收到票据后重启 | 0 | 6 | 6 |
| **全部 48 单** | **24** | **42** | **42** |

U、P、T 在三族任务中分别都完成 8/16、14/16、14/16 单。每组均有 36 次实际进程重启，按原票据发起恢复查询的次数分别为 18、36、36。U 与 T 同时完成 24 单，T 单独完成 18 单，两者都停 6 单。P 与 T 共同完成 42 单，共同停止 6 单。每个共同完成的配对均有相同的观察、动作回执和报告摘要。U、P、T 各产生 246、396、396 个离散效果，含 16、28、28 次充电。共 1,038 个效果，未见重复或过期效果。阻止盲目重投是共享约束。

U 的内存注册表在重启后已不含首步 job_id。保留客户端索引或可推导的票据后，外层取回原效果，工作恢复。此时 U 的新注册表没有补写已丢失的首步。P 的原生协调器在票据已返回时完成原号查询。票据未返回时，P 的 SQLite 记录仍保留客户端调用参数，外层可以查回原效果，但原协调器没有该次 invocation_id，首个动作状态保持 unknown。P 的原生任务终态为 18 单 succeeded、24 单 failed，另 6 单未取得结果，仍为 executing。后 6 单没有调用 finalize。U 和 T 此处只输出动作或决策记录，无可匹配的原生任务终态。**结果支持区分执行可核对性、组件记录和任务履约，不能用于完整 RUA 系统排名。**

## 复现和回退

公开归档逐文件选自 `artifacts/verification/tro-matched/run-001/`。含 144 份逐单原件、版本及设计清单、内容摘要清单。归档 SHA-256 为 `9a4b777758af8502e60874d927f1bab0a0e87367068b1597585134c9792660c4`。九单试跑位于 `pilot-001/`，不计入结果。另以 `run-002/` 和不同并发度完整复跑，144 行逐单评分及汇总均一致。两场中的随机票据和组件键自然不同，未将复跑叠加为新样本。

离线核查不需要第三方安装。原始工作区内的临时库只用于运行期重开，公开包保留组件调用和结果记录，不含第三方源码、真实站点数据或系统镜像。

```powershell
./scripts/project-python.ps1 -B -m tests.system.tro_matched.review docs/evidence/tro-matched/records-001.zip
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_matched tests.test_tro_rua tests.test_tro_mission
```

重新运行前按 [SDD-165 依赖准备](tro-rua.md#重新运行两个开源组件)检出两个固定提交和独立依赖目录。若已完成准备，将下列 `$src` 指向相应目录。执行阶段只访问本地文件和子进程。

```powershell
$src = ".ci-results/tro-rua"
$out = "artifacts/verification/tro-matched/" + [guid]::NewGuid().ToString('N')
./scripts/project-python.ps1 -B -m tests.system.tro_matched.run $out --src $src --jobs 3
./scripts/project-python.ps1 -B -m tests.system.tro_matched.review "$out/records.zip" --out "$out-report.json"
```

旧证据按对应源码和解释器复核。新场次拒绝覆盖已有目录。停止独立命令即可停用，真实楼层服务、生产任务及真实运动控制权保持不变。
