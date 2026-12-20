# 未示范路线的英语导航补充实验

[实验短报告](report.md)　·　[先行协议](protocol.md)　·　[冻结摘要](lock.json)　·　[完整计数](study01/summary.json)　·　[逐条轨迹](study01/episodes.json.gz)

[事后弃答诊断](abstention-report.md)　·　[追加协议](abstention-protocol.md)　·　[追加冻结摘要](abstention-lock.json)　·　[九种规则与区间](abstention01/summary.json)　·　[逐条选择](abstention01/selection.json.gz)

这份独立补充研究检查已知站点网络上的指令及路线复用。每场只给模型当前匿名站点和另一位说话者的整段原话，示范库只含其他起终点对。没有运行运动控制器、原地充电、Matterport3D 模拟器、真实机器人或外部模型。结果不计入 SDD-177 的原始分母。

## 输入和归属

**Room-Across-Room (RxR).** Alexander Ku, Peter Anderson, Roma Patel, Eugene Ie and Jason Baldridge. [Room-Across-Room: Multilingual Vision-and-Language Navigation with Dense Spatiotemporal Grounding](https://arxiv.org/abs/2010.07954). EMNLP 2020. The [original Guide annotations](https://storage.googleapis.com/rxr-data/rxr_val_unseen_guide.jsonl.gz) are provided unchanged as `rxr.jsonl.gz`. The [authors' license statement](https://github.com/google-research-datasets/RxR#license) specifies Creative Commons Attribution (CC-BY) for annotations. Retain this attribution with the archive. No endorsement by the authors is implied. No Matterport3D scans, images, connectivity files or geometry are included.

原始压缩包 SHA-256 为 `6019223c1192a837fe8192eeab48c69249fe8bb0d2649db783a084c9448dca00`。其元数据含数据集原始标注员编号，逐例结果已去除这些编号、路径 ID 和自然语言，并将站点、场景改为摘要编码。这些编码可和公开记录重新匹配，不能保证不可识别。本实验仅取英语人工转写，未使用自动扩增、翻译或音频。脚本从原件中划分、重编号、建立有向边并预测离散动作，派生结果属于本实验。例子和开发校验只用于测试代码，不作为真实用户样本。

`route_index.py` 是 2d6646a 中 `plugins/skill_packs/english_navigation/routes.py` 的逐字副本，原算法版本 1.0.0。`engine.py` 提供训练折独立索引、词项基线和两段匹配。`experiment.py` 负责切分与核验。所用脚本均为 Python 标准库。冻结清单以 LF 换行计算源码摘要，不宣称可信时间戳。新算法只供离线研究，未并入主仓或更改系统运行行为。

## 复核步骤

从 `edge-agent-ros` 工作树根目录以 PowerShell 7 调用项目入口，下面假设本目录与仓库同级。若单独解压，改为补充目录的绝对路径即可。

```powershell
$d = '../extra-human'
./scripts/project-python.ps1 -B -m unittest discover -v -s "$d"
./scripts/project-python.ps1 -B "$d/experiment.py" review
./scripts/project-python.ps1 -B "$d/audit.py"
./scripts/project-python.ps1 -B "$d/experiment.py" verify
./scripts/project-python.ps1 -B "$d/abstention.py" review
./scripts/project-python.ps1 -B "$d/abstention.py" verify
```

- review 只读逐例结果和脚本锁。从其他折配对的参考路径重建各折训练图，验证同起终点及正反向隔离、查询顺序、路线边及可拼接性、各策略配对、分母、百分位区间和档案摘要。
- audit 不导入主运行器或学习方法。另以图遍历、动态规划的最少连续片段数及边序列对齐复算主分母和八个方法。附带对重组与同终点对照的胜负原因分解，属于审计性分析。
- verify 还会读取原始语料，核对作者隔离、五折示范、真人原话与匿名路径，完整重新预测并逐条比较。新跑可使用 `run --out <不存在的新目录>`，禁止覆盖 study01。
- 实验将每条行进路径记为站点编号列表，按相邻编号对得到有向动作。空列表表示没有提案。返回路径必须无重复站且每一条边均来自当折训练，原路完全相同以整段站点逐个一致为准。原位停留没有伪装成到达。
- 主结果使用 en-IN 的两条查询分别计数，每条训练轨迹配对两条查询。报告中的图上可达和可拼这些上界只使用参考标签计算，不反馈检索器。不同策略、逆序、重复运行不增加独立真人指令数。
- 弃答追加实验使用原档案。其 review 由候选分数和完整路线复算九种判定及区间，verify 逐句从公开原件重建检索分差、核对首选提案及判定。验证现有归档请用 verify。追加实验的 run 只在没有 abstention01 的新副本中首次生成该目录。

2026-12-20 使用项目签名入口在 Windows 上完成了两个实验的 review 与 verify。重新预测的 3,034 句八组轨迹及全部弃答判定与档案逐项相同。10 项测试通过，含无候选、重复终点、零分、门槛边界及从两个档案另行重建主集与所有规则计数。图与动作审计结果保存在 [study01/audit.json](study01/audit.json)。[文件清单](SHA256SUMS.txt)记录除清单自身外的原始字节摘要。
