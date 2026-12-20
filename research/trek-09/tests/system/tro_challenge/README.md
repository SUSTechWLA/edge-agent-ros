# SDD-168 逐单复核与反例

对应[规格 AC-1、AC-4、AC-5](../../../../../docs/specs/SDD-168-mission-continuation.md)。[复核计划](plan.md)列出首轮前固定的判据。[原始记录](../../../artifacts/verification/tro-challenge/independent.zip)含两批逐单复算结果、两份配对反例结果及初次脚本原始字节。[汇总](../../../docs/evidence/tro-challenge/summary.json)列出源码和数据摘要、分母、计数及配对表。

## 逐单复核

复核代码只调用公共场地生成函数 `truth`，根据[计划](../tro_mission/plan.csv)和原事件重构委托、局部观测、连通边、能量账、修订、原号查询、目标、顺序、返回与交付报告。评分和策略实现未用作重构依据。首轮读取开发样本时曾把另一条记录的首帧当成 G00 的首帧。此处按各自 ID 和时间顺序逐例复算。优先检查西区只在当前已见且未完成的候选中判定。若沿已知图最短路径抵达候选并回桩后可保留 30 单位能量，且西区与非西区均有候选，才计一次选择机会。

|数据|逐单判定相符|Trek 成功|全历史重规划成功|仅改队列成功|仅留游标成功|Trek 西区优先冲突 / 机会|
|---|---:|---:|---:|---:|---:|---:|
|开发 3 图|144/144|36/36|36/36|24/36|18/36|0/4|
|生成 48 图|2,304/2,304|576/576|576/576|384/576|288/576|0/226|

两个完整方法的成功、移动代价及可观察消息字节相同。全历史组分别记录重读 5,556 和 393,868 个事件，Trek 均为 0。仅改队列组出现 12 和 484 个过期动作，分别涉及 12 和 192 张工单。仅留游标组在 18 和 288 张工单上缺少恢复身份并停止。两批共核对 45,770 次操作与 47,912 帧观察。表中的一致性包括对失败的确认。计时、重读量及字节数只在原记录之间核对，未重新测量。共用场地生成器及已生成的合成事件，可能存在共同错误。复核由同一项目的另一 AI 代理执行，无第三方盲审、外部 RUA 整机对照或硬件保证。

## 配对反例

按 36 张开发组 Trek 工单生成每项只改一处或一组关联字段的反例。原件在两个边界均通过。反例包含 1,438 个结构与执行错误、54 个委托或编辑变更、72 个事件一致重命名或场地摘要变更。结构与执行错误分为回执 612、观测 252、报告 432、效果 88、恢复 54 个。每个边界各处理同一批 1,564 个反例，按工单、类别、变更名配对。

|首轮边界|反例通过|明确拒绝|抛出 ValueError|
|---|---:|---:|---:|
|内部 audit|72|1,424|68|
|公开 scored|0|1,424|140|

例如，单独交换报告中的对象会被拒绝。替换初始委托原句或场地摘要各 36 次，内层均通过，公开入口均抛出异常。另 68 次涉及回执缺失、重复、错序或修改目的地，两个边界均抛出异常。未返回成功和正确返回拒绝应分别统计。反例有共同原件，数量取决于适用操作，不能据此推断自然故障率。后续若增设异常处理，应保留首轮并将同题结果标为开发复测。

## 复现

在仓库根目录使用 PowerShell 7。以下只读检查核对原包摘要、初次脚本及工作树副本、计划、逐单汇总和配对结果。不会运行压缩包中的代码。

```powershell
./scripts/project-python.ps1 -B -m tests.system.tro_challenge
./scripts/project-python.ps1 -B -m unittest tests.test_tro_challenge -v
```

深度复算还需要 SDD-168 正式开发和生成材料，分别在 `development`、`generated` 下保留原始 `manifest.json`、`results.csv` 和全部 `*.json.gz`。若以归档分发，先将两套文件分别按此目录恢复。以下命令只读取这些材料，独占创建新输出，末步逐项与原包比较。原验证脚本要求计划及评分器原始字节一致，计划为 LF。Git 改变反例协议文件的行尾时，仅在核对其原始字节摘要和行尾归一后的源码后才允许比较。

```powershell
$d = "artifacts/verification/tro-mission"
$t = "tests/system/tro_challenge"
$o = "artifacts/verification/tro-challenge/repeat-" + [guid]::NewGuid().ToString("N")
New-Item -ItemType Directory -Path $o | Out-Null
./scripts/project-python.ps1 -B "$t/recount.py" "$d/development" "$o/development-recount.json"
./scripts/project-python.ps1 -B "$t/recount.py" "$d/generated" "$o/generated-recount.json"
./scripts/project-python.ps1 -B "$t/challenge.py" "$d/development" "$o/first-challenge.json"
./scripts/project-python.ps1 -B "$t/check_public.py" "$d/development" "$o/public-challenge.json"
./scripts/project-python.ps1 -B -m tests.system.tro_challenge --compare $o
```

2026-12-20 在新目录重跑上述四项，逐行判定、原因与全部计数一致。复跑只作可复现性检查，不计入样本量。复核入口与运行时隔离，停用入口即可退出，保留初始原件。
