# 真人英语指令与机器人动作的对应关系

[SDD-177](../specs/SDD-177-human-commands.md) 基线 f33645a。两项试验共用部分 RxR 命令，分母不能相加。第一项问单点提案可否保留目标，第二项问预先示范路线能否由另一位说话者的完整指令选中并逐步执行。均不调用模型或实体设备。

## 单点提案的收益和损失

Robocup 跨采集组的 13 条可单点评分命令中，原入口保留 12 个目标，严格入口保留 11 个。另 154 条中给出导航提案的次数从 10 降至 1，其中多动作命令从 4/22 降至 0/22。**原提案加同一别名表过滤已获得相同计数**，这批真人数据不支持把改善归因于动词扩展。可评分集太小，且现场并未验证可达性。

|独立分组|条数|可评单点|原入口精确|仅过滤精确|换技能精确|严格入口精确|其余样本提案，依上述四法|
|---|---:|---:|---:|---:|---:|---:|---|
|S4R 开发|87|7|6|6|7|7|3、0、0、0 / 80|
|Robocup 跨采集|167|13|12|11|11|11|10、1、1、1 / 154|
|其他五组，仅诊断|402|13|8|8|8|8|26、3、0、0 / 389|
|合成控制|108|32|16|16|32|32|51、0、0、0 / 76|
|RxR 英文多视点路径|4,551|无单点标签|—|—|—|—|均 0 / 4,551|

Robocup 有 11 条两版都对、1 条两版都未匹配、1 条新丢、0 条新增。按脚本文件名排序，组内第 47 条的 mirror 未登记，第 139 条含机器人称呼和 shower，两版都没取到目标。其余样本含 8 条目标未唯一对应场景别名、5 条其他移动角色、22 条多框架及 119 条其他。原提案中前一类有 6 次，多框架有 4 次，包含把后续找物、取物或开电视并入地点的情况。严格入口剩余的第 68 条目标词组为 dining table，场景中标作 table。别名粒度就能造成差异，故不能将这 1 次计为证实的错误运动。没有提案同样不能推断正确理解了全部要求。

[事后敏感性分析](../../research/trek-09/tests/system/tro_human/sensitivity.py) 去除评分器的唯一场景别名条件，单看全部 21 条单框架唯一 Goal 的目标词组。原入口完整保留 18/21，过滤、换 Skill、严格三法均保留 12/21，有提案时词组均正确。因此“其余样本提案减少”包含真实的覆盖代价。场景别名是否齐全会影响对该方法的评价。

原入口在 Robocup 上产生 22 次提案、144 次模型前截断、1 次显式拒绝。换 Skill 后相应为 12、154、1。严格入口 12 次提案、155 次显拒。合成控制涵盖 8 个地点，否定、歧义、额外要求的原提案分别为 8/24、18/26、25/26，过滤与严格两法均为零。该控制只证明固定样本下的行为。

RxR 只取 val_unseen 的全部英文 Guide 原话，en-US 1,517 条，en-IN 3,034 条，130 个不同标注者编号，11 个场景。原入口与换 Skill 后均 4,190 次模型前截断、361 次显拒。严格入口 4,551 次显拒，其中 4,398 条超过 160 字符，3 条其他格式不符，150 条没有满足单点请求。没有截取前缀。这里没有考核路线成功率。

### 评分和版本

- [原始输入及标签](../../research/trek-09/tests/system/tro_human/sources.py) 由评分器读取。单一 Motion 或 Arriving 框架且只有一个 Goal 角色，提取标注完整词元跨度，去除开头 to 和 the，归一大小写、空格后，恰有一个场景实体的 lexical_references 含该完整词组。其余原句全部保留，按类别统计提案。只有一步 navigate_survey_place、带版本和绑定且 place 与原标签完全相等才计精确。未使用作者新打分。
- [评估入口](../../research/trek-09/tests/system/tro_human/study.py) 只向规划器传入原话、固定能力及可选版本绑定。原技能与换版均调用 Agent 的 planning.plan，工具表含 status、survey_area 和 navigate_survey_place 6.2.3。模型和 HTTP 入口被阻断。仅过滤一列是原提案离线过滤，没有再次调用。严格消费者要求 [81 个预登记别名](../../research/trek-09/tests/system/tro_human/places.txt) 整句匹配和绑定复核。旧目录不变。更换目录本身仍可走普通模型回退，详见[插件说明](../../research/trek-09/plugins/skill_packs/english_navigation/README.md)。
- 先看 S4R 开发组原文、其他组结构及计数，再锁定正式规则。[锁定清单](../../research/trek-09/tests/system/tro_human/lock.json) 的 LF 字节 SHA-256 为 `264e29d95f2246b5fdee8e11861c840f954d48d713c98a3fdc14fbf9a73e751b`，生成 Skill 摘要为 `cabd8115a36813021c5a72c9780286c840e69121c6ecb03e8ec409ddf7960805`。656 条英文命令按大小写与空格归一后互异。HuRIC 没有承诺跨组说话人互斥，也没有另做人工盲测。
- [逐条结果](../../research/trek-09/docs/evidence/tro-human/records.json.gz) 含 5,315 条，保留组内序号、输入长度、原句与目标摘要、分组、提案或阻断状态和工具绑定。[汇总与归档摘要](../../research/trek-09/docs/evidence/tro-human/summary.json) 由这些原件重算。没有复制原句、音频和标注者编号，公开文本可以通过摘要重新匹配。

### 2.0.1 工具停接与换绑修订

c03ac8b 的专用入口接受过被标记为停接、离线和只读的工具，并生成待处理提案。ID 错配还会产生 KeyError。实验从未派发这些动作。新入口在匹配前校验能力，并在返回前重验 Skill、工具状态、预期绑定、动作数量、目标和待处理标志。兼容原始 V1 清单不含动态状态的情况。静态快照无法反映外部站点的实时健康。旧版只留作核验，详见[站点安装和回退](../../research/trek-09/plugins/skill_packs/english_navigation/README.md)。

[2.0.1 锁定清单](../../research/trek-09/tests/system/tro_human/lock-2.0.1.json) 的 LF 字节 SHA-256 为 `4946d5cecda27fb66c8020fa0d79968f661c77bd1144a19c5b18ba254127e677`。同样 81 个别名生成 Skill 摘要 `1f1fd341c2969b2d274e4bee1cda3970977f34bbc80a87d8e8b26176eebdc704`。完整[复测记录](../../research/trek-09/docs/evidence/tro-human/guarded/records.json.gz)和[摘要](../../research/trek-09/docs/evidence/tro-human/guarded/summary.json)另存。5,315 条全部重跑，四法逐条比较，118 处只有 Skill 版本和摘要更新，决策差异为零。上述计数及事后分析不变。新旧同源试验不能相加。

保留初次归档、原锁和两份旧源码字节，即[旧专用入口](../../research/trek-09/tests/system/tro_human/original/profile.py.txt)及[旧运行器](../../research/trek-09/tests/system/tro_human/original/study.py.txt)。[版本核对](../../research/trek-09/tests/system/tro_human/versions.py)直接按旧锁检查这些字节和其余依赖，再比较原始逐行结果。需要单独重执行 2.0.0 时在 c03ac8b 的离线工作副本使用下方 study verify 命令。不要将历史入口配置为在线服务。

## 多步指令的路线复用

**主要发现。** 已知同一起点有多条示范路线，且参考至少两步时，带位置检索与它的终点简化版在 2,428 条改述中都走对 1,260 个终点。逐步比对后，保留原路线的有 1,228 条完全一致，只保留终点并走最少跳的有 616 条。保留原路线仍有 1,200 条未达严格标准。执行器封存了全部选定动作，没能发现检索本身选错了路线。

在上述单点试验之后，对同一公开集追加 AC-5 至 AC-7。先核对字段、作者和路径规模，再冻结方案，未拿正式分数调节规则。采用 en-US 的 40 个标注者编号提供 1,517 个示范，每条含示范原话和离散视点路径。en-IN 的另外 90 个编号提供 3,034 条完整查询，同一条示范两条查询。两组编号和归一的原话均无交集。输入语言区域随角色改变，不能由此单独推断口音或说话者影响。

所有 11 个场景只用示范路径中出现的有向边，合计 912 个视点、2,299 条边、650 个起点。按场景及视点编号排序后重新编号。265 个起点只有一条示范，其他 385 个起点有 2–12 条示范。检索器已知当前视点和完整示范库，每次仅接收当前视点和原句，不能读取查询作者、目标、路径编号、参考轨迹和起始朝向。真实目标路线必在库中。此设计检验已示范路线上的新表述。它没有检验未示范路线、图像条件导航、未知建筑建图或自然语言中的每个条件。

|预定义子集|指令|盲选|全文|全文加位置|同一检索只保终点|
|---|---:|---:|---:|---:|---:|
|主要，至少两候选且至少两步|2,428|742|1,145|1,228|616|
|主要中的至少十步|748|224|361|406|119|
|有不同路线共享起终点|130|36|39|42|13|
|仅一条候选|530|530|530|530|296|
|仅一步|98|50|48|47|47|
|全部|3,034|1,300|1,701|1,783|937|

各列均为实际到站动作全序相同的条数。子集可重叠。主集含 10 个场景、1,214 条不同路线。全部样本中的单候选会抬高主要方法的表观表现。共享起终点子集来自 65 条不同路线，后两法各 74 个终点相同。在单步子集，盲选略高于两个文本方法。

|主集配对，以全文加位置为左项|左独对|右独对|双对|双错|全序一致率差，百分点|95% 场景重采样区间|
|---|---:|---:|---:|---:|---:|---:|
|盲选|809|323|419|877|+20.02|17.37 至 21.77|
|全文|150|67|1,078|1,133|+3.42|2.42 至 4.47|
|同一检索只保终点|616|4|612|1,196|+25.21|19.72 至 29.94|

按主集场景有放回重采样 10,000 次，每次保留抽中场景内所有配对，按查询加权，种子 177。仅 10 个场景，作者可能跨场景重复，区间只描述这些样本。另以 18,724 条参考边为分母，按每句首次偏离前的连续正确前缀累加。按表中四法分别为 9,432、12,202、12,781 和 7,802。离开指定路径后，即使重新汇合也不补计前缀。严格一致会惩罚同样合理的替代走法。

### 逐步验收

[检索器](../../research/trek-09/plugins/skill_packs/english_navigation/routes.py) 1.0.0 只用示范学习英文词项的逆文档频率。词频和逆文档频率分别为 `1 + ln(tf)` 与 `1 + ln((N+1)/(df+1))`，余弦计分。全文加位置将全文分与对应三段相似度均值各取一半，按词数三等分，不做口述时间对齐。并列及盲选按路线摘要固定次序。终点简化版使用相同检索结果，在已知有向图上按编号顺序广度优先搜索。没有拒绝阈值。路线漏选和错选都保留。

[离散站点](../../research/trek-09/tests/system/tro_human/walk.py) 通过公开接口驱动原 [PatrolWorkOrderRunner 1.2.1](../../research/trek-09/navigation/patrol_work_order_runner.py)。每次真实调用执行器，从图上当前位置校验有向邻接，模拟行进和停稳。节点序号只为适配接口而编码为坐标，非真实几何。独立于检索器的站点同时模拟控制器和观察者，不代表真实传感器独立性。第一步生效后抛出连接中断，重建执行器对象，保留同一 SQLite 内存库并按原操作号回查。四法共 12,136 单均触发一次原号回查，89,305 次移动受理并封存，零重派。此处只测逻辑丢回执，未中止进程。动作完整性不代表语言目标正确。

[初次冻结清单](../../research/trek-09/tests/system/tro_human/routes-lock.json) 的 LF 字节 SHA-256 为 `44001ae76462608fb4fa93c943233b115a074e66b05b27ad86210d4192d838d7`。首轮复跑在读档比较处报错。候选数量键在内存中为整数，转成 JSON 字符串后排序发生变化。原始[逐条轨迹](../../research/trek-09/docs/evidence/tro-human/routes.json.gz)和[汇总](../../research/trek-09/docs/evidence/tro-human/route-summary.json)保留。仅变更 JSON 值比较和新实验输出、锁文件定位，[复测清单](../../research/trek-09/tests/system/tro_human/routes-lock-v2.json) 的 LF 字节 SHA-256 为 `aa798e922184e78ef61c36782dfc9d3b1356f38e9924b348446e6b697a7e90de`。单元测试逆向检查源码仅有这三处差异，并验证除清单外的原件内容一致。两轮没有增加独立样本数。

[评分器](../../research/trek-09/tests/system/tro_human/routes.py) 逐条读取[复测编号轨迹](../../research/trek-09/docs/evidence/tro-human/rechecked/routes.json.gz)，校验边、原查询号、计数及[分场景摘要](../../research/trek-09/docs/evidence/tro-human/rechecked/route-summary.json)。原始视点、句子和标注者编号未入库。站点原始内存表不随档案持久化，操作级核验需通过 verify 复跑。

## 语料、采集和许可

[HuRIC 2.1](https://github.com/crux82/huric/tree/685c87c8d650cf4f0479843153ca48caa9c7bc46) 的[作者说明与授权](https://github.com/crux82/huric/blob/685c87c8d650cf4f0479843153ca48caa9c7bc46/README.md) 声明数据为 Apache 2.0。[Bastianelli、Castellucci、Croce、Iocchi、Basili 和 Nardi，LREC 2014](https://aclanthology.org/L14-1440/) 第 4520–4521 页说明，S4R 参与者使用已知词表与能力，在模拟家庭或诱导情境发话。RoboCup@Home 2013 的参与者按场景提示在比赛场及咖啡区录音，亦含描述。早期 GG 是机器语法生成再由人朗读。此处按 2.1 发布实际数量统计，不沿用早期论文数字。其他英文 Release1/2、Rockin1/2、Simpleset 五组合计 402 条，来源异质，不逐条认定为自发真人命令。意大利语 241 条不参加。语义依据另参见 [Vanzo、Croce、Bastianelli、Basili 和 Nardi，Artificial Intelligence 278，103181，2020](https://doi.org/10.1016/j.artint.2019.103181)。

[Ku、Anderson、Patel、Ie 和 Baldridge 的 RxR，EMNLP 2020](https://arxiv.org/abs/2010.07954) 第 4 节及附录描述合同标注员探索网页模拟器、口述并自行转写的过程。按[作者说明](https://github.com/google-research-datasets/RxR#license) 使用 CC-BY 导航标注。只使用 Guide 的人工英语记录，未使用翻译、模型生成增强、Matterport3D 图像或模型。英文记录与原始印地语和泰卢固语分开。

## 离线复核

可使用随附原始输入目录，或将 [HuRIC 作者版本](https://codeload.github.com/crux82/huric/zip/685c87c8d650cf4f0479843153ca48caa9c7bc46) 和 [RxR 官方验证集](https://storage.googleapis.com/rxr-data/rxr_val_unseen_guide.jsonl.gz) 存在同一目录。HuRIC 文件名 `huric.zip`，SHA-256 为 `8cd74ab1e78b22f8b2edf3aba3af93acc28e67394989edb877399a07c7200f64`。RxR 文件名 `rxr.jsonl.gz`，SHA-256 为 `6019223c1192a837fe8192eeab48c69249fe8bb0d2649db783a084c9448dca00`。校验锁定原始压缩字节，重打包会被拒绝。以下从仓库根目录以 PowerShell 7 运行，示例输入目录按实际路径指定。

```powershell
$corpora = 'D:/Trek-TRO/data/human-inputs'
./scripts/project-python.ps1 -B -m unittest tests.test_tro_human
./scripts/project-python.ps1 -B -m tests.system.tro_human.study review
./scripts/project-python.ps1 -B -m tests.system.tro_human.study review --input $corpora
./scripts/project-python.ps1 -B -m tests.system.tro_human.study verify --input $corpora
./scripts/project-python.ps1 -B -m tests.system.tro_human.versions
./scripts/project-python.ps1 -B -m tests.system.tro_human.sensitivity --input $corpora
./scripts/project-python.ps1 -B -m tests.system.tro_human.routes review
./scripts/project-python.ps1 -B -m tests.system.tro_human.routes review --input $corpora
./scripts/project-python.ps1 -B -m tests.system.tro_human.routes verify --input $corpora
```

第一条 review 仅需库内档案，第二条还逐项重建标签。verify 完整重执行并比较结果摘要，已执行且相符。独立生成可将 verify 换为 run 并追加 `--output <新目录>`。回退停用专用消费者，切回原 Skill 目录，不在途换版，不涉及设备操作。
