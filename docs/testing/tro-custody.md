# SDD-170 抓持中改派、释放后恢复

同一个自由刚体从中间工作台被夹起，目的地在两个固定托盘之间改派。进程中断发生在站点完成释放之后、确认返回之前。**同一物理落点可能对应不同的工单结果。** 仅留完成游标的一组 16 场均落对盘，8 场中断后缺少原操作号，无法继续。固定初始目的地的一组 8 场改派全部错盘，虽然控制器自报完成，外部审查均判失败。

[规格](../specs/SDD-170-custody-transfer.md) · [逐场复算](../../research/trek-09/docs/evidence/tro-custody/summary.json) · [首次几何试跑](../../research/trek-09/artifacts/verification/tro-custody/pilot.json.gz) · [64 场与 3 次故障诊断原始物理帧、工单和进程记录](../../research/trek-09/artifacts/verification/tro-custody/main.json.gz)

## 机制和样本

2026-12-20，Windows 主机，MuJoCo 3.17.0、NumPy 2.5.5。复用 [SDD-106 的 SO-101 双指接触模型](../../research/trek-09/tests/system/sdd106_payload.py)和 [SDD-107 的路点与插值](../../research/trek-09/tests/system/sdd107_station.py)。在平面上使用带轮底座，轮速命令为零。两指用原实验的近似碰撞垫。工件主体 20 或 26 g，另有 0.9 g 凸耳。夹持依靠摩擦和接触。初始化之后只发送原六轴控制目标，没有焊接工件、改写其位姿或移动托盘。现场真值来自模拟器的理想接触和位置读数。

初次 24 g 主体与 ±0.48 rad 的两盘试跑，一侧超过肩关节下限，物体最终同时接触托盘及端部。保留两场原帧与当时脚本。将负侧移至 −0.343 rad，加入关节限位检查。正式开发矩阵为两个初始盘、两种质量、改派有无、中断有无，四法各 16 场。两侧几何和两种质量均在开发时看过。除首次两场外，另做过四组几何调试，不计入正式分母。相同条件配对，固定顺序。四法共享控制器和物理站点，仅改变状态读取、目标更新或恢复信息。没有语言输入或外部 RUA 产品对照。

[决策子进程](../../research/trek-09/tests/system/tro_custody/consumer.py)为测试专用消费者，使用 SDD-161/168 同一个 Journal 类和独立 SQLite 库。每个意图以随机操作号先提交。举升后保留持物事实，再可修改目的地。全历史组逐次从首事件重放同一决策逻辑。固定组记录修订但维持原目标。游标组只保留未决标记用于恢复，禁止读取供审查留存的意图号。执行者账本及模拟器保留在[父进程](../../research/trek-09/tests/system/tro_custody/run.py)，仅决策进程被强制终止。新进程按原号核对执行者回执，再取一帧独立观察。未决持物字段表示最后已确认状态，不能据此假定当前仍持物。

## 独立审查结果

|方法|目标盘支撑|整单签收|中断后原号核对|错报完成|受阻|
|---|---:|---:|---:|---:|---:|
|Trek|16/16|16/16|8/8|0|0|
|全历史重放|16/16|16/16|8/8|0|0|
|固定初始目的地|8/16|8/16|8/8|8|0|
|仅完成游标|16/16|8/16|0/8|0|8|

[独立判据](../../research/trek-09/tests/system/tro_custody/audit.py)重建事件链、受理顺序、举升、目标修订、原号、容器状态与退避。检查举升末三帧双指接触且高出初始位置 20 mm 以上，转运期间双指持续接触，释放及退避末三帧仅目标盘支撑，中心误差至多 15 mm，高度偏差至多 3 mm。整单另要求有效确认和退避完成。三个额外试验在原号查询时返回异号或失联，或在重新观察时报告错误盘，均在退避前停止，保留未决操作且没有重投。仅返回观察中的错误盘为注入值，原始物理帧另存。

总计 67 场、102 个决策进程、35 次强制终止、458 个动作。每动作 18 个 50 ms 周期，MuJoCo 以 2 ms 积分。[重积分](../../research/trek-09/tests/system/tro_custody/replay.py)直接重放控制目标，8,244 个控制帧与 57 个容器观察帧全部和原物理测量一致。每场只受理一次抓持和一次释放，20 Hz 记录仅有一个连续双指接触区间。Trek 三帧最小举升量为 41.143 至 50.718 mm，退避末三帧最大平面误差为 5.739 至 8.799 mm。4/16 场经过导轨接触，8/16 场退避期间有单指再次接触，均在最后三帧前解除。不能声称无碰擦或排除采样间的瞬态。全历史与 Trek 持平，16 格为同一工作站的重复条件，不能据此估计场外可靠性。

## 复测和回退

仓库根目录 PowerShell 7 可直接核对原件。

```powershell
./scripts/project-python.ps1 -B -m tests.system.tro_custody.audit
./scripts/project-python.ps1 -B -m unittest tests.test_sdd161_journal tests.test_tro_custody -v
```

完整仿真可直接指定已有 SDD-106 缓存。下面以新缓存为例，准备脚本从固定公开版本下载 XML 与网格，按旧清单校验，无需 LAS。新进程号及操作号预期变化。渲染入口用 C03-trek 原指令重放并核对同帧后输出八张图。

```powershell
$fixture = ".ci-results/tro-custody-public"
./tests/system/tro_custody/prepare.ps1 -Fixture $fixture
$out = "artifacts/verification/tro-custody/repeat-" + [guid]::NewGuid().ToString("N")
New-Item -ItemType Directory -Path $out | Out-Null
./scripts/project-python.ps1 -B -m tests.system.tro_custody.replay $fixture
./scripts/project-python.ps1 -B -m tests.system.tro_custody.run $fixture "$out/main.json.gz"
./scripts/project-python.ps1 -B -c 'from tests.system.tro_custody.audit import *; import sys; print(summary(Path(sys.argv[1]))["counts"])' "$out/main.json.gz"
./scripts/project-python.ps1 -B -m tests.system.tro_custody.render $fixture "$out/frames"
```

原试验使用已有且摘要匹配的缓存。程序不连接 ROS。中断期间仿真时钟暂停，未测持续扰动、掉电、执行者重启、现场视觉、物体身份混淆和实物接触安全。停用实验入口即可撤回，保留原始证据，勿向生产提供者导入试验库。
