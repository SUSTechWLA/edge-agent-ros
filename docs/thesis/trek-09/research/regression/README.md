# 仓库回归与研究复核

**系统候选为 6d9cfa9b72c7dad07477679090c7486073a3e9f2，论文固定复核为 2d6646abbf6427b6082d74afa89597ecb35d5827。** 研究原件按各自运行时的源文件与版本核对。后续候选修复校园授权、仿真站点的地图封存和验收用例，没有重新生成 HuRIC 或 RxR 的锁文件。

[分阶段记录](stages.md) · [可核查的每次运行](runs.json) · [仿真量测](measurements.json)

**同一候选的 21 个选中阶段均有通过记录。** A、B 两组直接通过，C 组有一项 rover-commissioning 未通过，D 组在同一提交上按原判据独立补跑通过。保留 C 组失败终态。没有将分组合并成单次全绿记录。涉及模型、插件发布、监控、会话、录制和镜像清理的附加步骤单列在 runs.json。

### 园区局部探索与复查

运行 20261220T063441Z-1c9d23a2，固定整句“探索附近的陌生校园，建立初始地图，选一个已探明的安全位置停车复查，再回到出发点”。三组均经原版 Agent 任务入口只提交一次，零模型，均完成初始地图、已知安全点复查与返程。按原地图文件重新核对了摘要。下表链接的是逐步工单原件，内部网格与地图路径指向原工作树的对应运行目录。

|模式|导航段数|恢复次数|保存地图时新增已知格|返回误差|
|---|---:|---:|---:|---:|
|[有相机，中途暂停感知](campus/unknown-campus.json)|5|1|490|54.5 mm|
|[无相机，中途暂停感知](campus/camera-free-fault.json)|5|1|487|53.5 mm|
|[无相机，连续](campus/camera-free-continuous.json)|4|0|426|52.7 mm|

误差是估计起终点在里程计坐标系中的欧氏距离，判据为不超过 0.13 m。地图为局部图，试验没有要求全园覆盖、任意语言解释或自然跨充电。第二次到达时若已有满足条件的站点，无需强制延后。延后条件另以两次旧地图失败和合成断言检查。

## 各关口分别说明什么

研究版通过 118 项专题回归。独立的文档、仓库、分层及选测联合回归通过 93 项。Review.ps1 和 Supplement.ps1 已分别从隔离的研究版复算，包含真实语料路径及弃答判定、站点变化和动态相机联跑。OpenCode 的独立回放验证 14 条记录，两个测试覆盖有效记录和九类篡改。以上不包含重复运行全部来源模型或实机。完整离线包保留复算日志与脚本。仓库收录[论文](../../Paper.md)及其引用的分组记录。

系统候选另跑 118 项专题回归。相对 origin/main 的测试计划选择 21 个阶段。分组从同一个提交的独立干净工作树启动，保持测试程序、模型卷名称、摄像头与园区资源不变。未使用实时设备。board 确认 x86_64 容器内的板端运行镜像和模拟 ROS 源，不能外推为 Orin 上的时延、热功耗或实车测试。某阶段通过也不代表其中所有条件测试均适用，运行总表保留显式跳过和失败。系统套件可整组失败而其中部分阶段通过。

### 复跑命令

使用仓库 PowerShell 7 入口，先按项目指引准备 Docker、离线模型卷和 artifacts/sim-assets，确认是隔离仿真环境。没有园区模型会跳过资源相关检查。为避免把分组复测写成一次全绿，列出实际入口。下列各行分别在相应独立工作树运行，可顺序执行。

~~~powershell
./scripts/project-python.ps1 -B tests/system_suite.py --stages repository planner campus-world --ollama-cache-volume edge-agent-ros_models
./scripts/project-python.ps1 -B tests/system_suite.py --stages board observations plugin-isolation agent-contracts scene-contracts --ollama-cache-volume edge-agent-ros_models
./scripts/project-python.ps1 -B tests/system_suite.py --stages rover-commissioning agent-faults model core motion-sensors motion-world resilience console-missions places scene-binding scene-outage clock-reset ui --ollama-cache-volume edge-agent-ros_models
./scripts/project-python.ps1 -B tests/system_suite.py --stages rover-commissioning --ollama-cache-volume edge-agent-ros_models
~~~

模型故障与模型验收放在同一组，保留附加的设计、自动工具生成和发布用例。board 与 observations 放在同一组，保留演进组件及看门狗挂载检查。places、resilience 和 agent-faults 同组，触发关联附加检查。独立复测只重跑发生问题的阶段，仍按原阈值判断。

### 本地网络和重现边界

本机 Docker Desktop 默认网络池地址不足。没有改全局 daemon，也没有清除其他项目网络。仅给独立测试进程临时前置 本地 Compose 启动器。它为具名测试项目的默认桥接网络补充独立子网，显式 IPAM、外部网络及其他驱动保持原定义。各组用独立的 TRO_TEST_NET_OCTET 和 SDD108_TEST_SUBNET，分别为 A 的 248、B 的 247、C 的 249 与 D 的 246，对应 10.x.y.0/24 及 10.244.x.0/24。此启动器带原机 Docker 程序路径，只作本次环境记录。默认网络资源充足时不需要这个变通方案，不要写入系统 PATH。首次环境诊断曾发生网络冲突、管道编码与并发写入问题，修正启动器后从干净检出复跑，没有改变业务判据。

原始各次系统套件输出保留在本地工作树的 .ci-results/system/runs/运行号 目录。runs.json 中的 tree 是工作树在 原始试验目录 下的名称，记录运行、版本、洁净状态、选择范围、阶段状态、时长和原始摘要。为避免泄露本地路径、环境与临时凭据，不打包完整容器日志。metrics 类数值取原始记录的脱敏字段，SHA-256 供在原工作树中逐件比对。重建时间、容器编号与独立仿真轨迹不保证逐字节一致。

## 故障、修订与回退

- f33645a 的整套 21 阶段实际结束，五阶段失败。SDD-049 修复对适配器实例的验收，SDD-007 将无任务的 Console 健康诊断与真实生产者事件分开。c03ac8b 仍遇到网络冲突、Windows 连接中断及校园验收失败。按次保留记录，旧版本通过项不计入最终结果。
- 6895d11 对 [SDD-025](../../../../specs/SDD-025-large-campus-world.md) 的双足起飞请求核对原始拒绝原因、空步骤、完整事件和零派发。后续录制仍在等待现场观测前超时。完整探索委托被普通组合语句解析器拆错，触发 planner.composite_clarify。延长等待不能产生新观测。
- 2d39e4f 的 SDD-151（历史研究版 docs/specs/SDD-151-composite-language.md） 增加站点明确启用的整句授权。原句、工具和绑定须同时符合部署授权，执行前再核对，默认入口维持原规则。录制测试明确启用，不能计为模型自由理解组合任务。
- 第一次到达离原点约 0.10 m，第二次到达点即当前位置，两个成功导航回执不足以提供满足间距的复查点。6d9cfa9 按 [SDD-039](../../../../specs/SDD-039-frontier-mapping.md) 让测试用的探索提供者在原预算内继续寻找可复查地点。先查候选，再封存，读回地图后再核对。保留原间距、净空和停止保护。中间实验 04 因导航停稳未确认而锁停，未验证返程。开发原件在 campus151 工作树 .ci-results/system/runs 下。
- 6895d11 的一次 rover-commissioning 在等待取消时尚无可用的网关或新鲜里程计。6d9cfa9 首次复测的独立见证进程在替换 truth.json 时收到 PermissionError，移动见证不完整，按失败记录。单独用同一提交和原判据重跑，取消前位移 0.130376 m，停车窗漂移 0 m，最后速度为零。相同运行中，探索在 4 个目标预算耗尽时已知格由 1,415 增至 2,082，共 3,600 格，终态 PARTIAL。停止地图服务后零步拒绝，保留对重复运行和错误机器人身份的拒绝。
- 回退时先停接和核清操作，在各受影响的工作树保留操作记录。先撤回 6d9cfa9 的测试站点版本与录制夹具，再撤回 2d39e4f 的工位授权。旧版本可能重新出现所述阻断。恢复研究版可独立检出 2d6646a，不能据此绕开停稳与操作对账。
