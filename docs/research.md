# XLeRobot 如何在巡检途中修正抓取动作

[最新自主委托与端云对照](testing/sdd194-missions.md) · [独立复跑](../research/trek-194/README.md) · [Wiki 09 研究手稿](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper)。下文保留 SDD-122 的历史实验和判据。

[项目首页](../README.md)　/　[文档](README.md)　/　[历史工单](evidence/sdd122/mission.json)　/　[研究手稿](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper)

本文复核 SDD-122 历史实验。当前[自采外场建图与导航](testing/sdd141-missions.md)另行验收。

用户要求机器人先检查广场的标准件，再到其他工位复查。工单还有两条限制。只有连续失抓才能练习，只有独立复验全部通过才能换版。

在[首轮观测](evidence/sdd122/mission.json)中，七个操作都有回执。预抓时指尖已低于工件上表面 19.46 mm，闭爪前就有接触，闭合时接触工件的夹指为零。控制端完成了动作，抓持核验仍然失败。

## 追踪同一张工单

| 阶段 | 依据和决定 |
| --- | --- |
| [规划和改道](evidence/sdd122/mission.json) | 在[实扫栅格](evidence/sdd122/route.json)上从北路口出发，经广场、林荫道和庭院返回。测试注入一处封路，规划路径从 41.148 m 增至 42.748 m。 |
| [隔离练习](evidence/sdd122/mission.json) | 连续四次失抓，检查接近阶段的接触与工件位移。四个配对布局上，零净空方案通过 0/4，5 mm 方案通过 4/4。冻结 5 mm 候选。 |
| [独立复验](evidence/sdd122/mission.json) | 更换八个布局，原策略通过 0/8，新方案通过 8/8。仅对广场标准件获得仿真换版资格。 |
| [重启续办](evidence/sdd122/mission.json) | 在换版回执落盘后注入中断。重启时按原操作号和摘要对账，没有重复换版。 |
| [跨站复核](evidence/sdd122/mission.json) | 在四个工位的六种工位与工件组合上复核。候选通过 45/48 个布局，四组满足换版条件。 |
| [提交报告](evidence/sdd122/mission.json) | 广场圆柱件有一个布局失抓，广场细件有两个布局失抓。两组保留原策略，工单报告为部分通过。 |

![XLeRobot 各工位候选复验结果。六组中有两组仍出现失败](assets/showcase/mission.svg)

每行代表一个工位与工件组合，八格对应八个布局。绿色表示成功，橙色斜纹表示失抓。每组须全部满足资格判据，新增成功且保留旧能力。图中的决定与结果来自同批配对复核，不能把选版后的结果当作另一组独立盲测。

## 持续进化如何计分

在上述 48 个迁移布局中，候选通过 45 个。按每组八个布局全部通过的要求，四组采用候选，两组沿用原策略。沿用原策略的 16 个布局均失败，故按规则选版后通过 32/48。该工单复用了既有的 124 条抓放记录，未再增加独立试次。

下表分别回答两个问题。各项来自独立实验，不能拼接为同一台机器人在现场连续学习的结果。

| 问题 | 对照和发现 | 复核入口 |
| --- | --- | --- |
| 旧能力还在吗？ | 三个种子复用 24 个布局、每个布局 3 种安装角。按验证选择的策略比直接父版多通过 21 项，未丢失成功项。追溯到 v4 则新增 66 项、丢失 11 项。 | [VI-Q 逐条件对照](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Continual-Learning) |
| 发布后接单进程用的是哪一版？ | 开发机上的只读规则经重启与常驻换版后均答对 125/125，撤空后均无新派发。常驻进程的换版首单配对中位耗时少 403.464 ms，常态请求多 13.218 ms。 | [VI-T 软件对照](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Evolution) |

[下载配对表、摘录和复算程序](https://raw.githubusercontent.com/wiki/SUSTechWLA/edge-agent-ros/downloads/Edge-Agent-ROS-Evolution.zip)。解压后运行 `python3 transfer/verify_transfer.py` 和 `python3 activation/verify.py`。两项程序仅从已记录的结果计数，不运行机器人或模型。

## 复核记录

在仓库根目录用 Node.js 22+ 运行。命令从本机读取冻结的[工单与仿真记录](evidence/sdd122/mission.json)和[规划栅格](evidence/sdd122/route.json)，核对文件摘要，按阶段输出结果。无需安装 ROS 或模型。

```sh
node docs/site-src/inspect.cjs failure
node docs/site-src/inspect.cjs report
node docs/site-src/chart.cjs --check
node --test tests/site_contract.mjs
```

用 `task_id` 串起整单，按 `stages[].operation_id` 核对当前步骤和回执摘要。含仿真记录的步骤提供 `run_id`，可以到 `records` 查对应观测。最终报告的 `summary.failed_run_ids` 只列跨站复核中未通过的候选试验，早期失抓与练习仍保留在原记录中。

[检查脚本](site-src/inspect.cjs) · [站点构建](site-src/README.md) · [报告差异](https://github.com/SUSTechWLA/edge-agent-ros/issues/new?template=evidence.yml)

## 实验范围与引用

这份工单验证确定性解析、任务依赖与证据重放。规划路径来自实扫栅格计算。抓放来自既有 XLeRobot 仿真，练习内容是一个几何参数。封路和中断是人为注入的测试条件。结果尚不能证明通用抓取、跨场地稳定迁移或实车长程无人值守。

引用时附上[具体提交 SHA](https://github.com/SUSTechWLA/edge-agent-ros/commits/main/)、[规格](specs/SDD-122-xlerobot-mission.md)、工单编号、阶段与回执摘要。引用手稿时另附[手稿版本](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Versions)。较早研究的[冻结数据表](evidence/sdd119/mission-windows.csv)单独归档，不参与本次评价。
