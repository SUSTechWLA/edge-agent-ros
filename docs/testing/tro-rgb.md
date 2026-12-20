# 让标牌读数进入整单决策

[SDD-173](../specs/SDD-173-visual-observation.md) · [读码和融合](../../research/trek-09/navigation/open_floor/sign_reader.py) · [成像模型](../../research/trek-09/tests/system/tro_rgb/camera.py) · [整单测试](../../research/trek-09/tests/system/tro_rgb/study.py) · [第二组几何与统计](../../research/trek-09/tests/system/tro_rgb/sweep.py) · [回归](../../research/trek-09/tests/test_tro_rgb.py)

## 首轮 32 图

[汇总](../../research/trek-09/docs/evidence/tro-rgb/summary.json) · [768 单及图像摘要](../../research/trek-09/docs/evidence/tro-rgb/records.json.gz)

沿用 SDD-168 搜索中文工单。每图保持无改令、首步受理后排除红标且生效后逻辑重启两种条件。每次只揭示相邻边。当前站**首次到达**时拍摄，其他点的实体不可见，重访没有重复采集。每站至多一牌，另有两个空点。原站点执行、控制器、原操作号和回执不变。世界端按隐藏清单检查，不向决策者发数量或漏读提示。每图重新打乱色组，读码器以 ArUco 4×4_50 编号和透视校正后的外沿主色输出实体。未识别返回空集合。有效且不一致的读数阻断。分母包括少查、未触发和阻断。

仿真只生成标牌和遮挡物的相机投影，没有真实楼层背景。每图固定一枚未被排除的非红标牌作为定向干预点，立柱宽 22 mm，宽板 230 mm，均与初始视线对准。光照、深度、水平偏角和背景噪声按种子确定。固定相机 192×144，焦距 190 像素。先按站生成共用帧，再读取本组许可帧，不传其他组的结果。理想组只得到当前点实体。两种干预的下表结果一致，不能将其作为 64 张图。

|场景|理想当前点|单帧|同位两帧|横移 69 mm 两帧|
|---|---:|---:|---:|---:|
|无遮挡|32/32|32/32|32/32|32/32|
|立柱|32/32|0/32|0/32|12/32|
|宽板|32/32|0/32|0/32|0/32|

立柱下两帧方法都消费 696 张图，分别有 32、20 份报告遗漏一枚目标。平行横移的签收差为 +37.50 个百分点，整图重抽 95% 区间为 [21.88, 56.25]。首批同位和异位第二帧用不同噪声。下组统一第二帧噪声。能耗只按行走边计，不含传感器和平移开销。

## 第二组 64 张新图

[结果和源码摘要](../../research/trek-09/docs/evidence/tro-rgb/sweep.json) · [320 单及帧摘要](../../research/trek-09/docs/evidence/tro-rgb/sweep.json.gz)

只做立柱、改令加中断。两帧固定平行光轴。每个距离用同一场景和噪声，在全部 689 个站点共读 1,378 帧、走 1,209 条边。两个独立的投影函数在 69 mm 逐像素核对。按已知几何计算标牌边界及中间码面的水平投影。失败条件可以重叠，几何相伴不证明因果。未解释为失败时牌面在框内且立柱与码面投影未重叠。所有失败都是候选报告漏一项，未发生越权、阻断或重复。

|横移 mm|整单签收|失败中立柱与码重叠|失败中标牌外缘出框|其中中心出框|未解释|
|---:|---:|---:|---:|---:|---:|
|0|0/64|64|0|0|0|
|69|36/64|26|0|0|2|
|138|61/64|1|0|0|2|
|207|52/64|0|10|0|2|
|276|28/64|0|33|3|3|

相对于 69 mm，138 mm 新增 25 单、损失 0 单。相对于 138 mm，276 mm 新增 2 单、损失 35 单。每项按图重抽 10,000 次，差的描述性 95% 区间分别为 [26.56, 51.56] 和 [−65.63, −37.50] 个百分点。试验只涉及这五个距离、指定遮挡和相机几何。读码成功和表观空白均不能保证实际世界已找全，138 mm 不是设备推荐值。

## 复核和复跑

在 PowerShell 7 的仓库根目录执行。review 读取压缩原件并按站点、任务、查询键、真值和报告重算，无需图像库。regenerate 使用相同环境从种子重绘每帧、复跑全程、验证解码、帧散列及动作原件。重生成使用 OpenCV 4.12.0.88、NumPy 2.2.6、CPython 3.13.17（Windows x64，单线程 OpenCV），其他构建的浮点和栅格边界可能不同。独立外部验收沿用对应世界生成器、帧融合和原站点的受理代码，无法检出共同实现错误。

~~~powershell
$d='docs/evidence/tro-rgb'
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.study review $d
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.sweep review $d
./scripts/project-python.ps1 -B -m unittest tests.test_tro_rgb
$lib='.ci-results/reader-'+[guid]::NewGuid().ToString('N')
./scripts/project-python.ps1 -B -m pip install --only-binary=:all: --no-compile --target $lib opencv-python-headless==4.12.0.88 numpy==2.2.6
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.study regenerate $d --deps $lib
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.sweep regenerate $d --deps $lib
~~~

以 run 替换 regenerate 并使用同一全新输出目录可保存新一轮。停掉显式调用并核清未决操作后退出即可，无真机、外部模型或常驻服务改动。

## AC-5　只移除第二帧的立柱会怎样？

[运行与复核](../../research/trek-09/tests/system/tro_rgb/counterfactual.py) · [320 单原件](../../research/trek-09/docs/evidence/tro-rgb/counterfactual.json.gz) · [配对统计与种子](../../research/trek-09/docs/evidence/tro-rgb/counterfactual.json) · [回归](../../research/trek-09/tests/test_tro_counterfactual.py)

这是看到 AC-4 结果后追加的探索性对照。先在内存中检查去柱后的目标读数，再按同一 64 张图和五种距离重跑全部 320 单。对指定非红标牌，先重绘有立柱的第二帧，要求图像散列和解码与原件完全相同。随后只去掉该帧立柱，重新完成检测、融合、动作、改令、逻辑中断与回查。首帧和其余所有节点沿用原帧，位置、光照、噪声和拍摄预算固定。每个距离仍读 1,378 帧、行走 1,209 条边。两组共享图和种子，统计推断不能把它们算成 128 张图。

|横移 mm|原签收 / 64|去柱签收 / 64|挽回|损失|两次都失败|目标第二帧像素不变|
|---:|---:|---:|---:|---:|---:|---:|
|0|0|64|64|0|0|0|
|69|36|64|28|0|0|0|
|138|61|63|3|1|0|11|
|207|52|51|0|1|12|38|
|276|28|28|0|0|36|60|

138 mm 时原先失败的 173113、173140、173154 都恢复，只有 173140 在原分析中出现立柱与码面水平重叠。去柱还令 138 mm 的 173152 和 207 mm 的 173144 从成功变为漏检，说明仅凭码面几何重叠无法预测解码变化。两次都失败的 12 单和 36 单中，移除立柱均没有改变目标第二帧的像素。276 mm 的 36 个失败仍有 33 个伴随标牌外缘截断，实际中心出框的只有 3 个。这个对照无法区分视野、成像尺度、采样和解码的具体影响。所有失败均交出少一项的候选报告，未发生重复、越权或阻断。

使用上文相同的解释器及依赖目录。复核从 AC-4 两份原件读取配对基准，重绘还逐字节比较新增记录。复跑时将 `sweep.json` 和 `sweep.json.gz` 复制到独立空目录并以该目录执行 `run`。

~~~powershell
$d='docs/evidence/tro-rgb'
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.counterfactual review $d
./scripts/project-python.ps1 -B -m tests.system.tro_rgb.counterfactual regenerate $d --deps $lib
./scripts/project-python.ps1 -B -m unittest -v tests.test_tro_counterfactual tests.test_tro_rgb
~~~
