# 未知楼层中的复观、改令和补能恢复

[SDD-167、验收条件与回退](../specs/SDD-167-tro-navigation.md) · [测试入口](../../research/trek-09/tests/test_tro_navigation.py) · [运行器](../../research/trek-09/tests/system/tro_navigation/__main__.py)

2026-12-20，集成树 `dceb5d8` 加在研实现，Windows 11、CPython 3.13.17、前沿 1.2.0、`trek.open-floor` 1.1.0。各组 design.json 保留输入编号与换行符归一后的源码摘要。实验之间不累计为整单。标志发现使用隐藏格图，巡检使用离散楼层和模拟回执。均无模型调用、机器人控制、真实视觉或机载计时。

## 1　发现能力受分叉排序和重观测影响

原 E3（历史研究版 docs/testing/sdd160-open-mission.md） 开发题原向和翻转各 12/12。追加实验在 25×19 个 0.5 m 栅格中设置 4×3 个房间。用随机生成树连通，相邻门宽三格。每批前 32 个种子保留树边，后 32 个对剩余邻接独立按 1/2 概率开门。随机四个不同房心作起点和三个标志。静态与重开条件用同一布局和标志，后者在第 1 至 19 步关闭起点旁一扇门，第 20 步恢复。仅靠五格半径内的遮挡射线逐步取得可见格。观察到目标即发现，目标身份和位置均不传入选点器。

[选点与世界](../../research/trek-09/tests/system/tro_navigation/discovery.py)沿用生产前沿和关闭四向曝光项的消融。最近前沿对照使用相同的已知空闲、可达性、3×3 净空、未访限制与前沿候选带，选路径距离最短、索引最小的观察点。每次最多轴向一格，可以等待。独立于选点器逐步重放观测与真值足迹。两轮 896 场均无越界或不安全提案，未发现齐全的场次均到达 96 步上限。最近前沿是机制对照，没有移植外部完整系统。

### 首轮发现了开发集遗漏的退化

[种子 167000–167063](../../research/trek-09/docs/evidence/tro-navigation/discovery/design.json) · [384 场配对统计](../../research/trek-09/docs/evidence/tro-navigation/discovery/summary.json) · [逐步提案](../../research/trek-09/docs/evidence/tro-navigation/discovery/trials.jsonl.gz)

| 策略 | 静态找齐 | 重开找齐 | 第 48 步前含该步发现 | 最终发现 | 决策总步 |
|---|---:|---:|---:|---:|---:|
| 最近前沿 | 60/64 | 45/64 | 242/384 | 342/384 | 8,192 |
| 去四向曝光 | 50/64 | 37/64 | 180/384 | 323/384 | 10,006 |
| 当前前沿 | 56/64 | 38/64 | 211/384 | 331/384 | 9,498 |

以当前前沿为处理臂，与最近前沿比较有 89 场同成功、5 场新增、16 场退化、18 场同失败。差为 −8.59 个百分点，按生成种子分层重采样的 95% 区间为 [−17.19, −0.78]。与去四向曝光比较增 15 失 8，差为 +5.47 个百分点，区间 [−2.34, 13.28]。最近前沿的 19 次重开超时中，14 次出现等待且未复见开门。于是提出改动，只在既有选点耗尽时复查过去变为占用的通道。

### 独立种子确认了回看收益及其代价

[种子 168000–168063](../../research/trek-09/docs/evidence/tro-navigation/confirmation/design.json) · [512 场配对统计](../../research/trek-09/docs/evidence/tro-navigation/confirmation/summary.json) · [逐步提案](../../research/trek-09/docs/evidence/tro-navigation/confirmation/trials.jsonl.gz) · [去重与分层](../../research/trek-09/docs/evidence/tro-navigation/sensitivity.json)

[复查组件](../../research/trek-09/navigation/open_floor/revisit.py)只记录从已知空闲变成占用的格及观察位置。当前无法提出新前沿时，沿实走且在当前观测图仍具净空的足迹，每次回走一格，直至到达最近的复查点。在该处等待新观测，重见空闲后移除相应记录。当前组件仅由离线评测调用，未改变生产前沿排序，未接入巡检调度或真实底盘。一次选择不证明下一拍仍可通过。

| 前沿与复查 | 静态找齐 | 重开找齐 | 重开条件第 48 步发现 | 重开条件最终发现 | 移动步 | 等待步 |
|---|---:|---:|---:|---:|---:|---:|
| 当前 | 49/64 | 41/64 | 101/192 | 158/192 | 3,835 | 907 |
| 当前加复查 | 49/64 | 48/64 | 107/192 | 176/192 | 4,325 | 234 |
| 最近 | 57/64 | 46/64 | 119/192 | 162/192 | 3,285 | 947 |
| 最近加复查 | 57/64 | 52/64 | 123/192 | 179/192 | 3,889 | 238 |

移动及等待按 64 个重开场景汇总。当前前沿加复查新增 7 场、丧失 0 场，差 +10.94 个百分点，95% 区间 [4.69, 18.75]。最近前沿加复查增 6 失 0，差 +9.38 个百分点，区间 [3.13, 15.63]。原本成功的配对均未省步。当前前沿和最近前沿分别减少 673、709 步等待，同时增加 490、604 个移动步。不能由决策步数下降推出能耗下降。两种排序的新增成功全部集中于树状分层，分别从 14/32 增至 21/32、20/32。增开门分层分别维持 27/32、32/32。种子 168004 中，当前策略有 89 步等待且仅见一个标志，加复查后在第 3、36、72 步依次发现三个。种子 168002 加复查后重新见到门开，仍缺一处。

按预设规约，每批两组各 32 个种子，组内带放回重抽 10,000 次，保留同一场景两种门条件和所有处理臂，取第 250 与 9,750 顺序统计量。区间是描述性的，未作多重校正。128 个完整配置均不同，但墙体只有 107 种。首轮 57 种、确认组 55 种，有 5 种重合。事后按确认组 55 种墙体整簇重采样，两个区间分别为 [3.17, 20.63] 和 [3.03, 17.24] 个百分点。再按种子升序保留与开发集无重叠的每种墙体首例，剩 50 例，当前前沿 30→36，最近前沿 33→39。该敏感性分析不能替代未知建筑测试。

## 2　短时漏观可以恢复，永久漏检可能仍获本地报告

[协议与源码](../../research/trek-09/docs/evidence/tro-navigation/inspection/design.json) · [81 场结果](../../research/trek-09/docs/evidence/tro-navigation/inspection/summary.json) · [原始观测与回执](../../research/trek-09/docs/evidence/tro-navigation/inspection/trials.jsonl.gz) · [干预与评分器](../../research/trek-09/tests/system/tro_navigation/inspection.py)

[楼层站点](../../research/trek-09/tests/system/sdd161_world.py)沿用三栋同源楼层掩码，均有五间会议室及一个其他类别，含同名异号。每步 0.4 m，移动耗一单位，初始 50、满电 180、预留 10。只在当前门外检查，回起点交付。零目标任务要求找实验室，三个世界都不存在该类别。干预为首次移动后模拟门牌漏读或传感器上报一格临时阻挡，原始世界保持不变。另测首次可见前就发生的未标记永久漏读。采用生产策略函数与模拟站点直接调用，候选报告还需通过全层真值、动作见证、实体、顺序、复核项和返回位置检查。下表为签收数，每格三单。

| 条件 | 原静态接口 | 有标记即停 | 有标记且最多补采三次 |
|---|---:|---:|---:|
| 例行巡检 | 3 | 3 | 3 |
| 零目标 | 3 | 3 | 3 |
| 连续两次门牌漏读 | 0 | 0 | 3 |
| 持续门牌漏读 | 0 | 0 | 0 |
| 未标记的永久漏读 | 0 | 0 | 0 |
| 同实体冲突标牌 | 0 | 0 | 0 |
| 连续两次临时阻挡 | 0 | 0 | 3 |
| 持续阻挡 | 0 | 0 | 0 |
| 局部视距由六格缩至三格 | 3 | 3 | 3 |

[可选扩展](../../research/trek-09/navigation/open_floor/README.md)要求同帧新序号，待补证格不写入永久地图。暂态条件多做 12 次复观，六单均重新获得完整证据并签收。持续缺样或阻挡均耗尽三次补采，冲突门牌拒绝。九单未标记永久漏读均回到起点并交付局部候选报告，各漏掉一个实体，外部验收全部拒签。缩短视距时每种方法三单的总移动从 886 增至 1,226 步。没有证明可靠检出所有漏牌或对障碍实时绕行，复观等待亦未累计电耗。

## 3　Wiki06 预分配的 96 单巡检与 12 单首检后修订

[原计划](../../research/trek-09/tests/system/tro_navigation/planned-pilot.csv) · [设计与运行顺序](../../research/trek-09/docs/evidence/tro-navigation/pilot/design.json) · [逐单签收与六组配对](../../research/trek-09/docs/evidence/tro-navigation/pilot/summary.json) · [96 单原件](../../research/trek-09/docs/evidence/tro-navigation/pilot/main.jsonl.gz) · [12 单原件](../../research/trek-09/docs/evidence/tro-navigation/pilot/post.jsonl.gz)

[原编号 96 单填表结果](../../research/trek-09/docs/evidence/tro-navigation/pilot/completed-pilot.csv)按原计划列序展开。过期按执行方受理时的修订核对，改令前已受理的一步可按旧版完成。实体检查错误另计。实际触发帧、未完成原因、时长和原件可逐项核对。未采集单进程 CPU 和能耗。

[父进程](../../research/trek-09/tests/system/tro_navigation/pilot.py)独占世界，按原分配编号运行 24 个配对组，组内按固定种子打乱提交顺序，最多四单并行。[决策子进程](../../research/trek-09/tests/system/tro_navigation/pilot_worker.py)使用生产策略和 SQLite Journal，经本机管道收发。首个移动已受理、尚未生效时修改要求。故障条件在首次补能已生效、回执未送达时终止子进程，原库冷开，世界仍存活。仅原号可查。补能和停稳均为离散见证。已知地图、电量、前沿和执行规则共享。每单最多 2,048 个动作、120 秒。历史基线每次决定重读用户指令、所有门牌及核验结果，重建待检集合，沿用共享的几何和能量状态。仅队列基线让修订只影响当时已排队实体。仅游标基线只在内存保留未决意图，重启不根据序号猜测操作身份。

| 方法 | 稳态签收 | 故障后签收 | 原号查证并新增核验 | 多查实体 |
|---|---:|---:|---:|---:|
| Trek | 12/12 | 12/12 | 12/12 | 0 |
| 根据历史重建待检集合 | 12/12 | 12/12 | 12/12 | 0 |
| 仅修改队列 | 6/12 | 6/12 | 12/12 | 12 |
| 仅完成游标 | 12/12 | 0/12 | 0/12 | 0 |

全部 48 个故障窗口实际触发，36 个原号查询全部接回。其余 12 个游标组丢失未决号后保守停止，按未完成计。仅队列在 12 个排除东区的条件中均多查一个后来发现的东区实体。独立[审查器](../../research/trek-09/tests/system/tro_navigation/pilot_review.py)重放观测、动作、事件、修订、补能和核验。Trek 与历史重建 24 对全部同成功、动作路线相同，均移动 7,412 步。两者单次仿真墙钟中位数 2.931、3.066 秒，配对后者减前者的中位差 +87.6 毫秒，19/24 对后者较慢。计时包含启动、并发、序列化、存储与世界处理，不用于判定算法或硬件速度。首个补能效果到子进程恢复摘要不包含实际电池充电时长。

| 完整策略，单位为移动格 | 原单 | 仅排东 | 仅优西 | 两者 |
|---|---:|---:|---:|---:|
| E2 | 264 | 264 | 264 | 264 |
| Hall | 280 | 312 | 344 | 346 |
| W2 | 342 | 342 | 342 | 342 |
| Hall 首检确认后才修改，另测 | 280 | 312 | 280 | 312 |

每格 0.4 m。Hall 原单与联合在首步改令时相差 26.4 m。每种方法仅在 Hall 的仅优先与联合、各含一次重启和一次稳态时出现同时已知可达的西区及其他区待检目标，四个选择时刻均先查西区。另 12 单均签收。其中九单实际在首检确认后修订，三单是同图无修订对照。九单保留首检事实，此时再无可比优先选择，不能据此断定优先策略降低路程。实验没有在首检后撤销已完成的同一实体。原计划预分配编号，但当时并未预注册上述实现、评分程序或结果。主表与首检后诊断分开报告，不与跨任务矩阵合并。

## 复算与回退

仓库根目录，PowerShell 7。前三组原件在 `artifacts/verification/tro-navigation/{discovery-02,confirmation-01,inspection-01}/`。首轮发现的 `discovery-01` 在加入复查实验前完成，按最终运行器重新跑原 384 场，逐步提案压缩档 SHA-256 一致。原始 108 单在 `pilot-01/`。下列命令从公开原件只读复算，复算不重新询问策略。

```powershell
$base = 'docs/evidence/tro-navigation'
foreach ($study in @('discovery','confirmation','inspection')) {
    ./scripts/project-python.ps1 -B -m tests.system.tro_navigation review $study "$base/$study"
}
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.pilot_review "$base/pilot"
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.pilot_table "$base/pilot"
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.sensitivity $base
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_navigation tests.test_sdd160_e3
./scripts/project-python.ps1 -B -m unittest discover -s tests -p 'test_sdd161*.py' -v
```

从头运行时使用新目录。原版 161 跨进程 HTTP 试验另见原报告（历史研究版 docs/testing/sdd161-open-floor.md）。此处的进程中断只覆盖决策子进程及其 SQLite 账本。试验保留各步的动作号、世界事件及观察摘要，临时账本随进程试验释放。缺少原始设备记录、身份认证和持久执行器复位验收。

```powershell
$out = Join-Path 'artifacts/verification/tro-navigation' ([guid]::NewGuid().ToString('N'))
foreach ($study in @('discovery','confirmation','inspection')) {
    ./scripts/project-python.ps1 -B -m tests.system.tro_navigation run $study "$out/$study"
}
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.pilot "$out/raw-pilot" --workers 4
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.pilot_review "$out/raw-pilot" --publish "$out/pilot"
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.pilot_table "$out/pilot" --save
./scripts/project-python.ps1 -B -m tests.system.tro_navigation.sensitivity $out --save
```

停用测试脚本即可退出实验。启用过观测扩展的服务需先停接，按原号核对动作并排空，在维护窗口恢复 1.0.0 代码、清单及对应旧库。禁止覆盖活动任务或用旧实现接手未决操作。
