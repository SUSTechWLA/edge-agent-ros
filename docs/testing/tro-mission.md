# 从指令修订到原操作恢复的配对试验

[SDD-168](../specs/SDD-168-mission-continuation.md) · [原 144 单设计](../../research/trek-09/tests/system/tro_mission/plan.csv) · [状态机](../../research/trek-09/navigation/open_floor/continuation.py) · [站点与真值](../../research/trek-09/tests/system/tro_mission/world.py) · [复算](../../research/trek-09/tests/system/tro_adjudicate.py) · [第二份实现](../../research/trek-09/tests/system/tro_challenge/README.md)

## 结论与适用范围

全历史重建与增量记录在全部 612 个配对条件中给出相同的动作类型、目标、实体、修订和能量。生成图上每单决策耗时之和的中位数是 3.034 和 0.771 ms，按图配对的均值差为 2.894 ms，10,000 次整图重抽的 95% 区间为 2.500 至 3.316 ms。两种方法各编码 11,524,892 字节的模拟站点消息。首步后快照总字节分别为 228,362 和 239,432，增量版在这个时刻更大。测量覆盖单台 Windows 主机、标准库 Python 3.13.17 与重复折叠历史的特定实现。没有模型、物理引擎或云端计费。

| 方法 | [开发](../../research/trek-09/docs/evidence/tro-mission/development.csv) | [生成](../../research/trek-09/docs/evidence/tro-mission/generated.csv) | 生成图失效目标效果 | 生成图重复效果 | 生成图原号查询 |
|---|---:|---:|---:|---:|---:|
| 增量 | 36/36 | 576/576 | 0 | 0 | 288 |
| 全历史重建 | 36/36 | 576/576 | 0 | 0 | 288 |
| 只更新当前队列的排除项 | 24/36 | 384/576 | 484 | 0 | 288 |
| 只留完成游标 | 18/36 | 288/576 | 0 | 0 | 0 |

三族为到前台后按指定区域采 5×5 补丁并汇报站点坐标、逐一确认标志后返回、门口巡检后返回。后两族要求走遍图中节点。模型以外的控制流只接受限定中文。站点只揭示邻边与相邻对象，巡检候选已按目标类别筛选。每条边能耗等于长度，初始电量 470，容量 3,200，返桩余量 30。预算为 180 次决策和 5 秒主机时间。真值生成器与复算共享，评测器无决策权。生成图变换拓扑和对象，同一布局的三个任务及四种干预相关。48 图无一分歧时独立同分布生成假设下，至少一次图内分歧的概率单侧 95% 上界为 6.05%。没有跨真实建筑等效性结论。

**事件顺序**　首次移动已受理，效果尚未返回时改令。48 图每个排除任务族共 168 个受影响对象，已有 47 个可见，后发现 121 个。队列对照保留具名建图区修改与相同优先排序，只对已见对象应用排除，121 × 两任务族 × 两种带编辑条件恰为 484 个过期效果。各方法在相同图中使用同一观测规则，轨迹可分叉。中断发生于首步生效、未确认，按方法序列化重建内存。失原号时即使看见新位置也没有对应操作的回执，游标组保守停止。该项无真实进程终止。

**单独终止进程**　[45 次](../../research/trek-09/docs/evidence/tro-mission/phase-proof.json)在三族三场地的首个业务动作处终止持有 SQLite 的子进程。受理前、已受理未生效、生效未确认、确认后各九次。执行者未被终止，受理前须能证明该号尚未入列。新进程重开后重投原请求取原意图，由调用者和站点共同保证不重复。36 次完整效果、观察和报告与独立通过的同题参考逐项一致。另九次模拟生效后原号查询不可用，均保留待核对，未交报告。此组不使用首步重启的窗口判据，独立核对业务动作时间窗、原号和匹配轨迹。

**失败保留**　[首轮原件](../../research/trek-09/artifacts/verification/tro-mission/early.zip)中增量和全历史均仅 26/36。返桩首边误用从桩出发的方向。修正为从当前位置朝桩的第一跳后全量重跑。开发阶段还将全历史快照从重复保留状态和历史改为仅保留历史。本机独立交付的 matrix.zip含 2,448 场和单独 45 场。逐场评分脚本在固定组内打乱方法顺序，配对统计见[分析表](../../research/trek-09/docs/evidence/tro-mission/analysis.json)。

**评分边界**　开发 36 份成功记录派生出 1,564 份负例。单独使用内部轨迹核验会误收 72 条未绑定的输入或真值摘要。完整冻结评分无误收，1,424 条明确拒绝，140 条抛出异常。保持原评分器以复现历史，新增 [adjudicate](../../research/trek-09/tests/system/tro_adjudicate.py) 接受评测者原计划行，复核原话、图、时钟区间、计划中断窗口与最后一帧，把损坏记录归为失败。相同 1,564 条全部明确拒绝，36 条原件全通过。另以反序时钟和错误窗口做回归。该检查不能验证模拟时钟来自真实设备或抵抗成套伪造。

## 复跑

两个超过 2 MiB 的压缩包只随本地论文数据包交付，仓库中保留各包的 SHA-256。先将 matrix.zip 放到本机 artifacts/verification/tro-mission/，也可以直接运行下方新实验命令。在 PowerShell 7 运行下列命令。各次均用空目录，保留原始数据。完整轨迹按任务 ID 命名。新运行耗时会变化。

```powershell
$d = Join-Path 'artifacts/verification' ('tro-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath 'artifacts/verification/tro-mission/matrix.zip' -DestinationPath $d
./scripts/project-python.ps1 -B -m tests.system.tro_mission.run "$d/development" --review
./scripts/project-python.ps1 -B -m tests.system.tro_mission.run "$d/generated" --split generated --review
./scripts/project-python.ps1 -B -m tests.system.tro_adjudicate $d
./scripts/project-python.ps1 -B -m tests.system.tro_challenge
./scripts/project-python.ps1 -B -m tests.system.tro_mission.run "$d/new-dev"
./scripts/project-python.ps1 -B -m tests.system.tro_mission.run "$d/new-generated" --split generated
./scripts/project-python.ps1 -B -m tests.system.tro_recovery "$d/new-windows"
./scripts/project-python.ps1 -B -m unittest discover -s tests -p 'test_tro_*.py'
```

另附的 repeat.zip含当版 E1–E6、四臂技能、具名楼内巡检、未列站点 12 单和签收负例。12 单共 3,754 次动作、54 次核验和 24 次模拟补能，38 次待复核。三个误签数仍为 15、9、0。[压缩包校验](../../research/trek-09/docs/evidence/tro-mission/archives.json)。各目录仅选取可分发模拟输入，不使用实机日志。

## 安装与回退

跨族接口仅供显式离线调用，未注册运动工具。结束测试、停接后按原绑定核清未决操作，再切回 dceb5d8 和原库。保持 1.1.0 观测服务与 1.0.0 跨族实验格式分离。未换版现场、未发布镜像或标签。
