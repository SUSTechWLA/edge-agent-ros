# 空图探索与仿真选版

[导航架构](navigation-core.md) · [诊断仿真验收摘要](../acceptance/SDD-199-experiment-plans.md) · [公开运行手册](../handbook.md)

机器人在路口选方向，实验创建者在启动前选构建。两次选择发生在不同阶段，权限也不同。

| 在这个仓库里可以做什么 | 需要的输入 | 可以核实的结果 |
|---|---|---|
| 阅读公开 Survey 的前沿选择与补扫代码 | 栅格、位姿、范围和车体净空 | 候选观察点、已知格数、暂缓区域 |
| 独立测试诊断仿真的选版组件 | 合成构建、回执与计划工厂 | 新实验选版、旧计划复核、拒绝和回退 |
| 阅读开发版探索流程 | 以下路线示意 | 理解何时尝试绕行或回到岔口。复现实验另需对应的控制库、启动器和场景 |

## 前方有路，车为什么还会回撤？

横坡指沿车身左右方向的地面倾斜。车头正前方可能没有障碍，但左右轮高度差可能导致车体侧倾。规划器还要检查通道宽度、制动距离、定位可信度和返航余量。仅凭前方有空地，无法确定能安全通过。

![开发版从室内起步，遇到横坡后尝试绕行、补扫和复观，必要时再回到岔口](exploration-core.svg)

[查看 PNG](exploration-core.png) · 图中路线为示意，未使用现场轨迹。

开发版把可达的室内漏扫点排在前面。起点在室内时，先检查还值得去的房间和分支。即使室内尚有未知格，若路线不可达、定位退化或需要返航，也要允许暂停或离开。看到横坡时，先换路径，再考虑换目标。两者都不行时，停车重新观测。若需要回到岔口，要重新确认沿途净空，不能仅凭去程经过就沿车辙倒车。

公开 Survey 中可以沿三处入口核查决策。

1. [前沿与补扫](../../exploration/survey_strategy.py)由 `frontier` 计算观察点，`refocus` 结合待复核地标选择另一视角。暂缓区只影响选点，覆盖仍基于原始栅格。若暂缓区仍有未知格，结果可为 `PARTIAL / deferred_unknown_region`。
2. [走廊规划](../../exploration/survey_route.py)结合底图和当前观测。[驻车复查](../../exploration/corridor_review.py)另行核验通道。定位保持仅说明全局修正受限，判断室内外还需其他观测。
3. [探索会话](../../exploration/survey_session.py)维护任务进度。执行后要对照新观测与实走里程。单看候选线、重规划次数或一次回环，不能推断新增覆盖或整栋楼已完成。

要判断室内优先是否省时，应固定起点、构建、能源和仿真时长，对照首次出门时的室内覆盖、重复进门次数、单位时间新增覆盖、回撤距离及受阻时间。同时报告碰撞、越界和安全停车。这里没有给出效率提升或全园完成的结论。

## 改完策略，下一场实验会用新版吗？

接入 [ExperimentPlans](../../scripts/sdd199_experiment_release.py) 的诊断创建者可以在新请求到来时读取候选列表。它选择**按优先级排在最前且通过核验的构建**。更新源文件、提交 Git 或提高版本号都不会自行批准构建。默认 Gazebo 启动流程没有接入这个选择器。

![实验 A 绑定旧版，实验 B 绑定新版，停接新版后新实验 C 回退，A 和 B 分别复核原版本](experiment-release.svg)

[查看 PNG](experiment-release.png) · [复看合成输入和断言](../../tests/test_sdd199_experiment_release.py)

### 创建者如何接入

以下片段展示调用顺序。创建者负责提供登记目录、候选查询、构建校验接口和无副作用的计划工厂。完整可运行实例见测试的 `build` 与 `planner`。

```python
from scripts.sdd199_experiment_release import ExperimentPlans

plans = ExperimentPlans(folder, approved_releases, api, factory)
request = {"run": "k73-release-a", "budget": 500}
preview = plans.resolve(request)                 # 预览，不占用标识
bound = plans.resolve(request, bind=True)        # 以此时的合格列表为准
verified = plans.verify(request, expected=bound) # 创建者使用前复核
```

- `approved_releases` 传入查询函数时每次重新读取，传入普通列表时在构造时保存快照。每条 `Release` 指定绝对构建路径、回执路径、可信回执摘要、版本和可选的停接标记。目录可见不能代替核验。
- `api` 提供镜像标识、版本查询和源码核验。组件比对回执、源码清单、库与证据摘要。验证真实源码内容依赖注入的校验器。调用方负责确保初始回执可信，并在创建时核对实际镜像。
- `factory` 从请求和构建身份生成确定的诊断计划。它可能被调用多次，不能在里面派发任务。登记目录须支持同目录硬链接。登记包含本机路径和请求，只在本地保存。
- 首次登记时，停接或证据核验失败可跳过候选。没有合格候选则拒绝。工厂生成不兼容计划时直接报错。并发登记只保留胜出的一份，其他请求读取并核对它。
- 撤回时为新版设置 `draining`，保留旧登记用到的条目和证据。若已登记的回执消失或输入变化，复核失败，禁止自动换版。停接操作与首次写入并非同一事务，严格切换时由创建者串行处理。

**在途控制器继续使用原构建。** 选版组件不控制底盘，不派发实验，也不把诊断结果晋升为生产版本。设备交接另见[物理插件流程](plugin-physical-handoff.md)。

## 离线复核

在仓库根目录用 Python 3.10 或更高版本运行。测试在临时目录构造数据，无需 ROS、容器、站点凭据或真机。

```powershell
./scripts/project-python.ps1 -B -m unittest discover -s tests -p test_sdd199_experiment_release.py -v
```

```sh
python3 -B -m unittest discover -s tests -p test_sdd199_experiment_release.py -v
```

共四项测试。可按[验收摘要](../acceptance/SDD-199-experiment-plans.md)核对用例名称、失败条件与回退方式。这里验证了登记与复核，真实控制库加载、机器人运动与实车效果需要另行验收。
