# 陌生楼层上的改令、补能和原操作恢复

[SDD-176](../specs/SDD-176-tro-buildings.md) · [输入清单](../../research/trek-09/docs/evidence/tro-buildings/source.json) · [逐单结果](../../research/trek-09/docs/evidence/tro-buildings/outcomes.csv) · [汇总和版本](../../research/trek-09/docs/evidence/tro-buildings/summary.json) · [细分压力试验](../../research/trek-09/docs/evidence/tro-buildings/fine.json)

在两处办公楼和两处住宅的公开布局上，Trek 和全历史重建在每处的搜索、巡检两种任务中都能执行第五次核验后的排除要求，核清中断前的移动并回桩签收。仅修改已见对象的队列也能核清原操作，却在 8 单中合计多查 108 个后来才发现的对象。**三种方法都走完了相同的站点路线，改令减少的是核验动作。** 每处的两个任务共享几何和标记位置，只有四个外部地点。

## 输入来源和几何范围

作者 Saeed Gholami Shahbandi 的 [Halmstad Robot Maps 固定版本](https://github.com/saeedghsh/Halmstad-Robot-Maps/tree/f31a8e896c1cf6549c4a1551d973a475456bc5e1) 收录瑞典 Halmstad 大学 E、F 办公楼、智能家居环境 HIH 和住宅 KPT4A。来源论文见 Gholami Shahbandi、Magnusson、Iagnemma，[IEEE Robotics and Automation Letters 3(3), 2040–2047, 2018](https://doi.org/10.1109/LRA.2018.2806439)。本试验使用全部四幅原始 1585×1585 `layout` 图。未将同一地点的传感器切片或重复扫描作为新地点。原数据版权归 Saeed Gholami Shahbandi，软件仓只保留获取程序、来源摘要和测量结果。随论文另附的地图和派生数据包沿用上游 GNU GPL v3，包内 `source/` 附原始 PNG、可编辑 SVG、README 和完整许可，`NOTICE.txt` 说明变换。图中标注的导出分辨率没有给出现场米制标尺，以下路程全部用原图像素。

[转换程序](../../research/trek-09/tests/system/tro_buildings/layouts.py)将灰度至少 250 的位置视作自由像素，中心格间距 4 像素，中心及四周 5×5 范围均须自由。每图全部合格的中心格都在一个四连通分量内，无分量丢弃。按 96×96 像素分块，块内不连通的部分分开建站。站点取离块内分量均心最近的格，回桩位置取含全图合格格点均心最近格的站。邻站边经两端各自的广度优先树和一段跨界邻接相连，保存完整中心格序列，按原图另行逐段核对净空。边消耗对应中心格步数。站间移动是一次离散动作，不模拟中途观测或定位误差。

|布局|自由像素|合格且可达中心格|站点 / 无向边|从桩到最远站的最短路，像素|
|---|---:|---:|---:|---:|
|E5|701,066|42,030|129 / 183|1,052|
|F5|715,803|43,413|140 / 214|1,024|
|HIH|161,510|9,763|28 / 40|448|
|KPT4A|316,128|19,174|53 / 82|632|

## 48 单同图比较

[运行器](../../research/trek-09/tests/system/tro_buildings/run.py)使用 `f33645a` 的 [SDD-168 控制器](../../research/trek-09/tests/system/tro_mission/run.py)、[项目决策逻辑](../../research/trek-09/navigation/open_floor/continuation.py)和[仿真站](../../research/trek-09/tests/system/tro_mission/world.py)。每单独立起算。四个种子 176000–176003 分别在各原图非桩站点放置相当于站点数一半向下取整的合成目标。组别轮换，ID 独立打乱。控制器只见当前站点的邻边、当前站点的实体、位置和电量，不预给目标数、目的地或路径。搜索要求逐个确认标志，巡检要求检查会议室并按观察值决定是否标记复核。充电和原地检查不扣行走能量。初始 470、容量 3200、返桩保留 30，单位均为中心格步数，动作上限 2048。

每图两族分别做无干预、改令加中断。后者在第五次核查确认后排除红标或东区，改令后首个移动已生效、尚未确认时，从序列化状态重建控制器并按原操作号回查。只读当前对象使已见目标在离站前就得到处理。仅修改已见队列的方法在此条件下不能改变以后才遇见的实体。干预包含修改和恢复两项，不能从这两组单独估计中断本身的影响。

[外部复核](../../research/trek-09/tests/system/tro_buildings/review.py)按布局、固定叠加算法和逐步记录重建局部输入，不调用策略决策。它用已揭示边重算返桩余量，核对原号、版本、效果、重复、停稳、补能、条件结果和报告。所有站点须访问，正确报告须保留改令前合法查过的对象，改令后排除的对象不得再查。缺失规定触发、中断未回查或未归桩都不签收。仿真世界与复核共用合成目标生成器和事件摘要编码，无法排除这两处的共同实现错误。

|方法|无干预签收|改令加恢复签收|改令后多查|恢复对账|改令组重放历史事件数|
|---|---:|---:|---:|---:|---:|
|Trek|8/8|8/8|0|8/8|0|
|全历史重建|8/8|8/8|0|8/8|308,534|
|仅修改已见队列|8/8|0/8|108|8/8|0|

各方法各组分别移动 1,112 次、充电 12 次，累计行走 97,504 原图像素。Trek 的 8 单改令组保留了 12 个改令前查过、改令后归入排除组的对象。它与全历史重建在全部 16 对工单中的动作种类、对象和位置序列均相同。重放事件数统计重新应用的旧事件，不计当前状态读取、路径规划和序列化成本，不能据此推断运行时间或算力优势。

下表每行给出一个任务族的数值，另一个任务族的对应计数相同。移动、里程和补能在两组一致。

|地点|无干预动作数|改令后整单动作数|移动|像素|补能|核验数，原 → 改|改令帧 / 回查帧|
|---|---:|---:|---:|---:|---:|---:|---:|
|E5|286|265|220|19,576|2|64 → 43|14 / 15|
|F5|286|263|214|18,528|2|70 → 47|21 / 22|
|HIH|59|56|44|3,896|1|14 → 11|18 / 19|
|KPT4A|105|98|78|6,752|1|26 → 19|14 / 15|

## 追加探索性压力试验

[细分运行器](../../research/trek-09/tests/system/tro_buildings/fine.py)在看过上述结果后把同一四图的分块宽高各减半为 48 像素。保留相同自由格、净空、业务叠加规则、预算和 8 单 Trek 改令加恢复的分母。四图两族均通过。每行仍按单个任务族列数。试验沿用同一订单计划号，两个分辨率使用隔离站点和账本。跨包定位需要同时核对地图身份和运行目录。

|地点|站点 / 无向边|每单动作|移动|核验|补能|像素|
|---|---:|---:|---:|---:|---:|---:|
|E5|398 / 637|723|588|133|2|26,600|
|F5|375 / 621|635|508|125|2|23,064|
|HIH|82 / 134|149|120|28|1|5,552|
|KPT4A|177 / 305|280|218|61|1|9,456|

共执行 3,574 个动作、694 次业务核验和 12 次充电，8 次原操作回查。分块变化同时改变桩位、路线和合成目标数。该组只能说明在这些更长序列上的表现。两种分辨率都没有验证完整物理区域覆盖、真实室内业务标签、几何变化、自然语言泛化、硬件感知、执行者丢账或真实断电。

## 复核和复跑

在 Windows 11、CPython 3.13.17、OpenCV 4.12.0.88 单线程、NumPy 2.2.6 下，重新从固定版本获取十份上游文件，核对 SHA-256。重建四图并复跑 48 单，地图和四个动作分片摘要一致。细分组解压后重绘四图，8 单逐步记录一致。[契约回归](../../research/trek-09/tests/test_tro_buildings.py)不依赖下载、外置地图或额外图像库。

论文外置数据包中 `artifacts/verification/tro-buildings/` 下的两个文件需分别展开到空目录，文件直接位于各包根目录。

|文件|字节|SHA-256|
|---|---:|---|
|`study01.zip`|855,560|`799a532869e57bfdcba671cb1a7254b0fca58b516abe3e98fe932e30f24c3261`|
|`fine01.zip`|445,754|`36350a8af7591c4edbd0fc98a0d2773c9d4ec2fabea08f39ca79556e12503e34`|

在仓库根目录使用 PowerShell 7。使用 `review` 核对外置记录不需图像依赖。完整重绘及复跑还需安装对应版本。

~~~powershell
$base = 'artifacts/verification/tro-buildings'
$tag = [guid]::NewGuid().ToString('N')
$main = "$base/verify-$tag"
$fine = "$base/fine-$tag"
Expand-Archive -LiteralPath "$base/study01.zip" -DestinationPath $main
Expand-Archive -LiteralPath "$base/fine01.zip" -DestinationPath $fine
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.review $main
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.fine review $main $fine
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_buildings tests.test_tro_stress tests.test_tro_mission
$lib = ".ci-results/buildings-$tag"
./scripts/project-python.ps1 -B -m pip install --only-binary=:all: --no-compile --target $lib opencv-python-headless==4.12.0.88 numpy==2.2.6
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.layouts check $main --deps $lib
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.run $main --check
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.fine regenerate $main $fine --deps $lib
~~~

也可不使用外置主包，直接从上游重新获取原件和生成主试验记录。此时使用已建好的 `$lib`。

~~~powershell
$new = "artifacts/verification/tro-buildings/public-$([guid]::NewGuid())"
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.layouts fetch $new --deps $lib
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.run $new
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.review $new
~~~

程序以原始分片摘要和逐单记录复核。其他版本可能改变抽样或压缩字节，须单独核对输入、动作和签收。停止独立进程即可退出，原服务、设备、现场账本和旧档均未更改。

## AC-5　同一工单能否按依赖顺序执行跨任务工作？

[组合提供者](../../research/trek-09/navigation/open_floor/composite.py) · [实验适配层](../../research/trek-09/tests/system/tro_buildings/composition.py) · [整单复核](../../research/trek-09/tests/system/tro_buildings/compound_review.py) · [逐单记录与统计](../../research/trek-09/docs/evidence/tro-buildings/compound.json)

原单族实验没有同时要求搜索、登记、建图和检查。使用已见的四个 96 像素分块布局追加探索性组合对照。每个地点各有两项结构化委托，均要求最后返回原点，只允许一次提交总报告。

1. 到前台 → 找齐并核验全部标志 → 在甲区取得一份局部占用样本 → 检查全部会议室。
2. 到前台 → 在乙区取得一份局部占用样本 → 找齐并核验全部标志 → 检查全部会议室。

前台、两处采样站、标志和会议室由四个合成种子 176100–176103 分配。地图样本为原 PNG 上以目标站为中心、步距 4 像素的 5×5 占用读数。房间检查值为仿真结果，除明确清空外均标为待复核。每种顺序都有四个条件，区域与顺序共同变化，比较只在同一要求内进行。

可选本地提供者 1.0.1 接受 `site`、`area` 和四阶段的直接前置关系。检查环、缺阶段和前台登记约束。只接收当前站对象和相邻边，用原项目决策器与一个 SQLite 账本保存任务、操作序列、移动、证据、电量及单一归桩义务。确认全部标志或房间要求既已无未访问前沿，又有每个对应对象的确认回执。局部建图要求同区、同修订、25 个合法坐标和占用值；完整像素真假另由复核端验证。原有服务不变。调用者显式装配 `Session`，保留原绑定、数据库和站点账本；退出前停接并核清原号。这里只使用结构化委托，未测开放语言或在线派车。

|条件|实际业务项全部齐全且返回|按完整顺序签收|累计动作|地图动作|提前业务动作|
|---|---:|---:|---:|---:|---:|
|正常|8/8|8/8|2,292|8|0|
|地图动作生效未确认，重开账本并查回原号|8/8|8/8|2,292|8|0|
|同处重开，执行者回执不可取得|0/8|0/8|1,086|8|0|
|只保留到前台后建图这一条依赖，重开后查回原号|8/8|0/8|1,516|8|273|

每次中断都关闭原 SQLite 连接，从同一数据库重建决策实例，重投原请求只读出待核状态。完整依赖下，8 对正常和恢复动作序列相同。每组完成 364 项业务见证、16 次充电，单笔 99–461 个动作。原回执不可取得时，8 单均保留原操作且拒绝提前继续，不签收、不重做。消融允许在当前站先执行本应等待的业务，全部核验结果和报告仍齐全。若只比较集合就会误收 8 单。提前业务动作指发生时至少一个前置阶段尚未完成，每次最多记一项。该消融改变调度条件，不能把更短路径视为满足同一任务要求的效率收益。重开连接属于进程内实例重建，没有杀进程、丢失执行者存储或测试真实采样。

附包 `artifacts/verification/tro-buildings/compound02.zip` 共 714,952 字节，SHA-256 为 `a7c1e46e9d100f1ef0a80f445a20d20646b7d96e2e19f5eb10f0570408d9dcae`。内含上述完整图、原件和许可、32 单输入、站点效果、原号查询、账本头和报告，临时 SQLite 文件在单次运行后释放。重建地图和世界后每单重新执行，与归档逐字节一致。使用上文的依赖目录。

~~~powershell
$base = 'artifacts/verification/tro-buildings'
$piece = "$base/compound-$([guid]::NewGuid())"
Expand-Archive -LiteralPath "$base/compound02.zip" -DestinationPath $piece
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.compound_review $piece $piece --deps $lib
./scripts/project-python.ps1 -B -m tests.system.tro_buildings.composition $piece $piece --check --deps $lib
~~~

从公开源复跑时用前文的 `$new` 代替第一个路径，用独立空路径作为第二个路径，先执行 `composition` 不带 `--check`，再执行 `compound_review`。

## AC-6　旧会话不得接管新组合任务

在 `c03ac8b` 的 1.0.0 上，另用单站案例要求先找标志、检查房间、到前台、再取地图样本。复用相同任务、追踪、绑定和 SQLite 账本时，单族会话能抢先发出到前台的意图。组合会话已发出搜索意图后，单族会话同号重投也能取回可执行动作。这两个案例只验证意图边界，未让执行器重复动作。

1.0.1 的检查点版本为 `trek.composite/1.0.1`，账本请求还包含提供者身份与依赖版本。重开后异服务的新请求和重投分别报 `unavailable`、`journal_request_conflict`，不增加事件，原组合会话重投只返回待核状态。附包 `AC6-example-before.txt` 和 `AC6-example-after.txt` 保留修复前后的调用结果。前述 32 单全部复跑，除账本头外的逐单内容和签收结果与历史版本一致。历史包 `compound01.zip` 与新包不能合并计数。旧库不自动迁移，必须与单族服务隔离，并由原组合版本核清已派动作。
