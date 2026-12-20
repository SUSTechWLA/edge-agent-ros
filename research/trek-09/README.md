# Trek 09　独立研究实现

[研究稿与复盘](../../docs/thesis/README.md) · [实验与反例](../../docs/testing/tro-overview.md) · [系统契约](../../docs/specs/SDD-174-live-mission.md) · [决策服务](navigation/open_floor/live_provider.py) · [模拟站点](tests/system/tro_live/world.py)

这份目录保存与论文相同的研究实现、输入摘要、模拟站点和配对验收程序。实验依赖特定的技能、调度器、控制器和服务接口版本。仓库根目录仍是公开系统的运行入口。研究副本独立运行，不安装到站点，不注册到默认 Agent，不连接机器人。版本记录中的原始提交号用于标识实验条件，公开仓使用独立历史。

## 从干净检出复跑

使用 Python 3.11 或更高版本。在仓库根目录打开 PowerShell 7。第一条命令从独立进程运行 118 项检查，第二组命令运行本地演示。

~~~powershell
./scripts/project-python.ps1 -B tests/test_trek_offline.py -v
Push-Location research/trek-09
try {
    ../../scripts/project-python.ps1 -B -m tests.system.tro_live.demo
} finally {
    Pop-Location
}
~~~

在 Linux 上，进入本目录运行以下命令。

~~~sh
python3 -B -m unittest discover -s tests -p 'test_tro_*.py' -q
python3 -B -m tests.system.tro_live.demo
~~~

演示启动回环 HTTP 服务并在充电确认中断后重启决策进程。预期执行 258 个离散动作、5 次补能、20 次复核，签收 58 项。需要保留日志时，在演示命令末尾提供一个尚不存在的输出目录。站点掌握真实清单，控制器只收到局部观察和变化提示。重启记录与原子动作都可以从[归档事件](../../docs/thesis/trek-09/data/live/demo/events.json)核对。

## 复现范围

本目录覆盖论文专项测试及上述演示。各实验报告中的历史命令针对原研究工作树。完整的 Docker、Gazebo、外部模型、原始语料、地图及第三方运行时按相应报告单独准备。这里未分发原始标注员记录、模型权重、现场地图、系统卷或原仓 Git 历史。技术报告的部分历史路径和命令只供追溯。分组回归表对应原系统候选，本目录的测试不替代全系统验收。

研究软件遵循[项目许可说明](../../docs/licensing.md)。目录内 edge_contracts 对应公共接口，其余项目原创实现对应核心与插件。第三方来源、引用和条件见[文献表](../../docs/thesis/trek-09/literature/文献对照.md)及各实验报告。
