# SDD-166　按原句比较三类委托，再用 Agent 验证派发

2026-12-20 · [规格](../specs/SDD-166-tro-language.md) · [复算程序](../../research/trek-09/tests/system/tro_language/study.py) · [逐组统计和原件摘要](../../research/trek-09/docs/evidence/tro-language/summary.json) · [契约及篡改测试](../../research/trek-09/tests/test_tro_language.py)

在 54 条应当接受的留出指令中，新版完整保留 36 条，旧版保留 16 条。20 条由错转对，16 条两版均对，18 条均错。收益最大的变化是能把用户指定的部分先后关系编译成一条满足约束的串行计划。剩余 18 条错误全部来自初单和修改、查询的有限表达覆盖。

## 样本和分母

[开发集 72 句](../../research/trek-09/tests/system/tro_language/dev.jsonl)与[留出集 108 句](../../research/trek-09/tests/system/tro_language/holdout.jsonl)均为依据 Wiki 07 与公开规格编写的中文合成样本，编题 AI 也参与后续实现。先写语义、对照、评分方式和原文，再读取两处生产实现。题面与标签用 LF 规范化 SHA-256 锁定，开发阶段只跑开发题。锁定被测源码后才运行两版留出题。两组无完全相同的原句，但有相同结构、最小改写和部分共同词汇。没有独立人工裁决、真实说话人、语音转录或外部盲测。旧集 64 句的分母和本实验独立。只给被测入口原句和原任务的类别，参考动作只给评分程序。

| 留出可接受输入 | 旧版完整 | 新版完整 | 旧版遗漏 / 适用 | 新版遗漏 / 适用 |
|---|---:|---:|---:|---:|
| 全层门口巡检 | 5/18 | 11/18 | 104/144 | 56/144 |
| 在途修改及只读进度 | 5/18 | 7/18 | 28/39 | 26/39 |
| 三动作组合 | 6/18 | 18/18 | 53/83 | 0/83 |

初单 8 个字段为楼层、全称、类别、门外范围、复核条件、充电续查、返程和汇报。复核条件的两个值作为一个字段。修改和查询按意图、适用的区域和类别逐字段计。三动作按地点、区域、WGS84 和显式先后边逐项计。未提案时计全部适用字段遗漏。三类字段含义不同，分开解释。新版仍拒收含“培训室”的五条可行初单，尚有两条可行初单和十一条改令或查询未匹配，例如“已经查了几间？”。

- 三动作的 6 条全序均由两版完整解析。另 12 条含 6 个两条边构成的分叉或汇合、5 个单边和 1 个未指定顺序，旧版 0/12，新版 12/12。判据枚举三动作全部排列并保留所有满足显式边的答案。规划时在无前驱的动作中按提及顺序选择，复用同一份技能快照逐项绑定。原本全序路径不依赖这个新入口。
- 另有需询问或确认的 27 句和应拒绝的 27 句。旧版将“那片区域”和“某地”当作明确参数，各发出一份错误计划，新版均无提案。其余对照两版均无提案。两版对同一条强制并发请求均触发了一次模型回退，在调用前截断。故新版 54 个对照中 53 个明确阻断，1 个仍需回退。楼层入口只有统一拒绝信号，不能把无提案率解释为区分拒绝与追问的准确率。
- 开发集可接受 36 条，完整匹配由 14 增至 35。新版未把“原点”自动当成出发点。旧版遇到“先汇报经纬度，然后去门卫室和扫描东厅并建图，后两项顺序不限”时把后两项吸收为地名，漏掉建图。新版按用户要求汇报后串行执行另两项。36 个开发对照两版均无提案，其中相同一条问句在回退前截断。

## 新版真实调度线程的本地回环

每条留出可行三动作指令依次进入四个独立临时账本，按原文发给真实 Agent HTTP 服务。记录 HTTP 返回、调度事件、调用序列、验收和状态。运动、建图与定位由测试替身提供，WGS84 读取仍走原状态分派入口。一次故障最多有两个待派发步骤，末步故障无机会观察后续误调用。

| 注入 | 终态符合 | 有后继的工单 | 后续误调用 / 机会 | 实际调用 | 独立核验回调 |
|---|---:|---:|---:|---:|---:|
| 正常完成 | 18/18 | — | — | 54 | 36 |
| 导航核验否决 | 18/18 | 13 | 0/18 | 36 | 27 |
| 建图核验否决 | 18/18 | 12 | 0/19 | 35 | 27 |
| 经纬度过期 | 18/18 | 11 | 0/17 | 37 | 19 |

54 个故障均在对应动作已派发之后阻断，54 个后续步骤没有操作号。72 张留出工单的账本与模型回调都为零次模型调用。开发集另有 12 张正常与 36 张故障工单均符合预期。按先后边生成串行计划不表示同时执行或在出错后继续其他互不依赖的步骤。两组回环均未测量真实位置、区域覆盖、运动制动或硬件响应。

## 原件和复跑

[开发旧版](../../research/trek-09/artifacts/verification/tro-language/study01/dev-before.json.gz) · [开发新版与 48 次回环](../../research/trek-09/artifacts/verification/tro-language/study01/dev-after.json.gz) · [留出旧版](../../research/trek-09/artifacts/verification/tro-language/study01/holdout-before.json.gz) · [留出新版与 72 次回环](../../research/trek-09/artifacts/verification/tro-language/study01/holdout-after.json.gz)

在集成树用 PowerShell 7 运行以下命令。前四条只读复核不启动物理设备。源码重跑需另备 dceb5d8 对应旧实现及其依赖，使用全新输出路径。每版须独立 Python 进程，程序严格校验原始被测源码摘要。回环标识和主机时刻每次不同，比较统计而非压缩文件哈希。

~~~powershell
$study='tests/system/tro_language/study.py'
$out='artifacts/verification/tro-language/study01'
./scripts/project-python.ps1 -B $study review dev $out
./scripts/project-python.ps1 -B $study review holdout $out
./scripts/project-python.ps1 -B -m unittest tests.test_tro_language -v
$old = '<historical-baseline>'
$repeat = 'artifacts/verification/tro-language/repeat-' + [guid]::NewGuid().ToString('N')
foreach ($split in 'dev','holdout') {
  ./scripts/project-python.ps1 -B $study before $split $repeat --source $old
  ./scripts/project-python.ps1 -B $study after $split $repeat
  ./scripts/project-python.ps1 -B $study review $split $repeat
}
~~~

在开发树还运行了以下回归。共 141 项语言、技能、计划、授权、适配与包边界用例，45 项楼层服务用例及 15 项规划契约通过。测试选择计划只代表覆盖建议，未把系统全量发布门槛计为已通过。停接与回退按 SDD-166 执行，保留已受理任务及旧版操作号。

~~~powershell
./scripts/project-python.ps1 -B -m unittest tests.test_tro_language tests.test_sdd151_language tests.test_sdd160_e1 tests.test_sdd159_e1 tests.test_skill_workflows tests.test_sdd090_offline_field_autonomy tests.test_outdoor_semantic_scene_navigation tests.test_topological_patrol tests.test_skill_index tests.test_skill_family tests.test_repeat_skill_routing tests.test_sdd138_intent tests.test_sdd136_intent tests.test_sdd134_language tests.test_sdd124_planner tests.test_planner_model_selection tests.test_sdd138_interrupt tests.test_package_boundaries -q
./scripts/project-python.ps1 -B -m unittest discover -s tests -p "test_sdd161*.py" -q
./scripts/project-python.ps1 -B tests/planning_contract.py
./scripts/project-python.ps1 -B tests/system_suite.py --changed-since HEAD --plan
git diff --check -- agent/composite_language.py edge_contracts/open_floor.py
~~~
