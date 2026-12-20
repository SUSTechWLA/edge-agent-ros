# 未知楼层工单决策服务

`trek.open-floor` 1.1.0 提供可选的 `mission.floor`。适用于单楼层离散验证。没有驱动、运动授权、默认 Agent 路由或现场自动注册。仅在受信本机使用。

协议与热换边界（历史研究版 docs/specs/appendices/sdd161-provider.md） · [中文契约](../../edge_contracts/open_floor.py) · [操作与日志](journal.py) · [决策](policy.py) · [独立站点示例](../../tests/system/sdd161_order.py)

## 运行

在隔离仓库根目录执行。输出位置必须尚未存在。站点创建临时目录、独立 SQLite、动态回环端口及 SDD-039 只读前沿服务，无需 Docker、模型、ROS、现场数据或设备。

```powershell
./scripts/project-python.ps1 -B -m tests.system.sdd161_order --create artifacts/verification/floor-local
./scripts/project-python.ps1 -B -m tests.system.sdd161_order --review artifacts/verification/floor-local
```

单独装配由站点启动 `-m navigation.open_floor.provider --directory <dir> --db <db> --port 0`。用首行 JSON 作为 `trek.open-floor.json` 安装，由同目录清单声明 `exploration.frontier` 的回环 `/frontier`。使用 `ServiceSnapshot.pin` 解析绑定。服务串行处理 `POST /floor`。每条请求携带任务、追踪、请求号及绑定。单帧观察需给出当前位姿、已知桩位、稳定地图身份、能量参数、可见格及门牌，不得附送全局清单。示例见站点与[测试](../../tests/test_sdd161_provider.py)。

`start` 先接收约束。每次 `step` 只提出一个有编号的意图。站点受理后可以 `dialogue` 改变未来工作，已受理的动作继续核清。执行者用 `ack` 交回原号证据。重投请求不能获得第二个动作。超时先 `read`，按原号查询执行者，查不到时停止。候选报告只覆盖已观测且可达范围。独立检查器负责核对完整性。

## 短时遮挡和观测缺失

首帧可选 [SDD-167](../../../../docs/specs/SDD-167-tro-navigation.md) 的 `observation.perception`，例如 `{"sequence":12,"doors_complete":false,"obstructions":[[4,7]]}`。同一任务的采样序号严格递增。遮挡格须在本次 cells 报为占用。缺失门牌或临时遮挡时不派发动作，摘要仍为 ACTIVE，reason 为 `awaiting_observation`。执行方保持原位、原帧、能量和地图，用新请求号重新采样。补齐原视野并明确原遮挡格空闲才可继续，三次补采仍不满足时进入 BLOCKED。完全相同的请求重投只返回当前摘要。

原静态格式仍可单独使用，不同模式不能中途切换。质量标记来自观测者，未识别的漏牌仍需独立验收。未提供钟同步或物理停稳保证，仿真中等待不扣电。版本升级前先用原实现排空原任务，不用新版绑定接手旧账本。

## 退场

先置 draining，保留原版、依赖和端口，仅允许原绑定回执及只读查询。核清在途状态、停止进程再撤下清单。换版不继承旧操作。断电、执行器同时失忆、凭据管理、端口抢占和日志回收不在本实验覆盖范围。单次观测上限 128 KiB，最多 4,096 格、256 个门牌、2,048 步。逐事件记录会增长，任务结束前不裁剪。

## 离线标牌读取 1.0.0

[SDD-173](../../../../docs/specs/SDD-173-visual-observation.md) 的可选本地观察适配器位于 [sign_reader.py](sign_reader.py)。只在显式构造 Reader 时导入 OpenCV。读 BGR 帧，解出字典编号和色带，combine 核对同站同批内最多两帧的顺序和一致性。无读数只返回空集合，不能证明此处无标牌。不得把跨站、冲突或陈旧帧拼为一次观察。调用方负责新鲜度、任务关联和拍摄许可。无持久状态，不控制相机或车辆，不会装入原 HTTP 楼层服务。实测边界见[视角试验](../../../../docs/testing/tro-rgb.md)。

## 动态任务服务 mission.live 1.0.1

试运行 [SDD-174](../../../../docs/specs/SDD-174-live-mission.md) 的独立服务和模拟站点。不得将测试清单注册到生产站点。

~~~powershell
./scripts/project-python.ps1 -B -m tests.system.tro_live.demo
~~~

示例启动随机回环端口，从 ServiceSnapshot 读取绑定，通过真实 HTTP 调用新进程，模拟执行者进行充电、动作回执、途中变更和最终签收。可在命令末尾追加不存在的输出目录以导出 events.json 和 report.json。所有 HTTP 请求与响应由此例演示，目录、库、进程与现有 mission.floor 隔离。

独立集成时先创建私有目录并运行以下命令。

~~~powershell
./scripts/project-python.ps1 -B -m navigation.open_floor.live_provider --directory $registry --db $journal --port $localPort
~~~

就绪后由安装方将首行清单原样写到目录中的 trek.live-mission.json。消费者按 mission.live 固定版本，POST /live。每次带 task_id、trace_id、binding、kind、request_id。同请求同负载重投只返回当前进度。改令用 edit 加 text 和当前 revision。start 带 site、text 以及可选布尔 final_sweep。step 的 view 须包含完整同帧的当前位置实体、邻边、能量和变化水位。命令落库后只有原始应答携带 command。动作需独立授权，ack 携带 receipt，未确认前 read 查询原号。命令未收到且执行方无可核证记录时保持待核，禁止另发新号。只允许本地受信进程访问，没有内置鉴权和实体识别能力。单站完整清单、不可迁移的标识和递增代次必须由上游提供。

未获可信变化通知时可选 final_sweep 做交付前一轮复查。只给出时点候选，复查本身也可能过期。生产部署仍需独立监测来源、验收方和运动安全控制器。停接时置 draining，核对剩余操作后停止。重启只允许原绑定、原地址、原库，与现场执行者继续对账。无在途热迁移。撤下描述并保留账本可回退。

[外部几何上的阶段组合](../../../../docs/testing/tro-buildings.md)使用独立的本地组合入口。该入口接收显式顺序和区域，不解析自由对话。
