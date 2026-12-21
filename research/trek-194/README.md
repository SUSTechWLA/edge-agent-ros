# Trek 自主委托 · 可独立复跑的模拟站点

[中文报告](../../docs/testing/sdd194-missions.md) · [任务设计](../../docs/testing/sdd194-design.md) · [原话和逐单结果](docs/evidence/sdd194/tasks.csv) · [配置对照](docs/evidence/sdd194/summary.json) · [Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions)

这个目录包含本次实验使用的 Agent、任务插件 1.4.2、模型路由、模拟站点、合成输入及核验器。与仓库根目录的常规部署分开运行。研究进程自带所需版本的契约和执行器，不能将其中的同名模块混入其他进程。目录中的代码按[仓库许可范围](../../docs/licensing.md)提供，实验数据、第三方资源与权重另行核权。没有附带模型权重、账户或设备配置。

## 不用模型复核

Windows 在仓库根目录使用 PowerShell 7。第一条命令运行研究目录的专项回归和归档核验。其余命令按需选用，分别从 E、G、H 读取真实模型的历史结构化建议，交给当前 Agent、回环 HTTP 和新建站点账本。过程不向外发送数据，不需 API 密钥。

```powershell
./scripts/project-python.ps1 -B tests/test_trek194_offline.py -v
Push-Location research/trek-194
try {
    ../../scripts/project-python.ps1 -B -m tests.system.sdd194_host E
    ../../scripts/project-python.ps1 -B -m tests.system.sdd194_host G
    ../../scripts/project-python.ps1 -B -m tests.system.sdd194_host H
} finally {
    Pop-Location
}
```

Linux 下从仓库根目录运行：

```sh
python3 -B tests/test_trek194_offline.py -v
cd research/trek-194
python3 -B -m tests.system.sdd194_host G
```

[逐单核验](tests/system/sdd194_evidence.py)重新执行模拟站点的状态变化，按原号核实回执和结果，检查 642 行统计及 62 份来源文本摘要。历史文本只读，不执行。原题有 50 个正例和 4 个负例，补充题为 10 个正例和 6 个负例，9 个配置共 630 行。另外的 12 行来自三张局部可见静态图。不要将重复试验解释成独立样本。

## 规划到签收

1. [提交器](tests/system/sdd194_study.py)给每单创建独立站点，受信装配启用 `adaptive=True`，精简首次规划时另设 `compact=True`。原始委托、任务与目录绑定，不允许自由选择出站地址。
2. [语义模块](navigation/initiative/semantics.py)提出有序目标。[执行器](navigation/initiative/session.py)根据新观察推进，检查后才请求选品。规划复核和现场复核各最多一次。导航、回桩、补能与授权不依赖模型。
3. [模型路由](agent/mission_routing.py)支持 `local`、`cloud` 和 `hybrid`。只有受信部署方可选择[双路配置](model_provider/llamacpp/mission/routes.json)。混合模式仅将确有冲突的复核发往经授权的上游。真实复测会产生费用，需经过批准的合成输入、独立网络、只读的外部凭据和受信镜像。详见[复跑条件](../../docs/testing/sdd194-missions.md)。
4. [任务授权](agent/initiative.py)和[独立核验](tests/system/sdd194_review.py)分别检查能否执行和结果是否成立。停用前排空并按原号核对所有未决操作。退出独立进程即可恢复常规工作流，无需更换实车组件。

## Offline verification

Use Python 3.11 or newer. The first command in the Linux block runs the isolated tests and checks all archived outcomes. The second example replays the 12 long missions with recorded proposals and a fresh simulated ledger. Read the [per-task data](docs/evidence/sdd194/tasks.csv) alongside the [summary](docs/evidence/sdd194/summary.json). A successful positive requires both the Agent and the station to accept delivery. Blocked negatives are scored separately. The independent checks run in the same process as the simulated Agent. This study does not establish performance on hardware or in new buildings.
