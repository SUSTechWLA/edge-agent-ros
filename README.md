<h1 align="center">远行 Trek</h1>

<p align="center">面向开放世界长程复杂任务的自然语言驱动具身自主系统</p>

<p align="center">
  <a href="#快速运行">快速运行</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="docs/community.md"><strong>参与贡献</strong></a> ·
  <a href="docs/licensing.md"><strong>软件许可</strong></a> ·
  <a href="docs/README.en.md">English</a>
</p>

<p align="center">
  <a href="docs/LICENSE.md">核心 · AGPL-3.0-only</a> ·
  <a href="docs/Apache-2.0.txt">公共接口 · Apache-2.0</a>
</p>

<a href="https://sustechwla.github.io/edge-agent-ros/">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/showcase/poster.png">
    <img width="100%" src="docs/assets/showcase/orbit.webp" alt="远行 Trek · 旋转查看搭载 MID-360 与 RGB 定位共架、云台 RGB-D 抓取相机的 XLeRobot。打开交互演示">
  </picture>
</a>

<p align="center">
  <a href="docs/architecture/xlerobot-sensor-rig.md">传感器改装方案</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/?lang=zh#showcase">三栋楼巡检回放</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/survey/raw.html">▶ FAST-LIVO2 × ROAM · 原始观测回放</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/atlas/index.html">逐层建图</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/explore/index.html">三维漫游</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper">研究论文</a>
</p>

[查看返航受阻记录](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-f) · [查看转向修正后的记录](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-i) · [论文与试验边界](docs/thesis/SDD-144-raw-sensor-survey.md)

外场来自实采 LAS，室内为仿真补建。机器人从原始观测估计位姿并在线选路。一次 5 Wh 试验连续六次有效续扫，[同种子延长试验](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-extended)只有两次。全园连续建图尚未通过。另见 [简化条件下的 207.65 公里回放](https://sustechwla.github.io/edge-agent-ros/survey/index.html) 和 [跨楼导航](https://sustechwla.github.io/edge-agent-ros/missions/index.html)。

## Trek 如何根据现场反馈规划

同样一句“检查所有急救站，给缺登记用品的站点补一件合用的东西”，两次任务在现场分别发现缺标签纸和缺记号笔。模型先提出子目标，收到检查回执后再选品。执行器负责局部探索、补能、权限检查和按原操作核验。

在合成仿真中，全云 DeepSeek Flash 与本地 Qwen3-1.7B 首答、云端复核的混合方案各完成原题 **49/50**、补充题 **5/10**。旧策略全云在补充题完成 8/10。长程组最长一单有 380 次模拟动作，包含 28 次补能，只咨询模型两次。该组沿用两条已见指令。独立研究目录可离线复核，日常部署保持本地默认，实车长程仍待验证。

[双语演示](https://sustechwla.github.io/edge-agent-ros/?lang=zh#adaptive) · [自主委托 Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions) · [运行代码与复核](research/trek-194/README.md) · [分组结果与失败分析](docs/testing/sdd194-missions.md) · [逐单记录](research/trek-194/docs/evidence/sdd194/tasks.csv)

## 快速运行

文本模型默认使用本地 **Qwen3.5-2B**（Ollama 标签 `qwen3.5:2b`，保留 `qwen3:1.7b` / `qwen2.5:1.5b` 显式兼容别名）。首次启动请先[准备权重](docs/model.md#部署与复启)。标准流程继续走确定性技能。Docker 中的 [Orin NX 限额仿真](docs/testing/sdd192-llama.md)默认用 llama.cpp 直连预置的 Q8_0 权重（`2,877 MiB` 峰值内存），固定 8192 上下文和两线程。使用 `EDGE_ORIN_BACKEND=ollama` 或 `EDGE_OLLAMA_MODEL=qwen3:1.7b` 可恢复原后端或旧模型。普通多模型部署与实机配置保持不变。

用 Node.js 22+ 核对视频、轨迹、地图与实验摘要，无需安装 ROS 或接入机器人。

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node --test tests/site_survey_contract.mjs tests/site_missions_contract.mjs tests/site_atlas_contract.mjs
```

[跨楼与往返测试记录](docs/testing/sdd141-missions.md) · [开发手册](docs/handbook.md)

## 参与贡献

| 我想… | 从这里开始 |
| --- | --- |
| 第一次提交 PR | [挑选入门任务](docs/community.md) · [阅读贡献指南](CONTRIBUTING.md) |
| 扩展机器人能力 | [开发第一个插件](docs/plugin-development.md) |
| 报告问题 | [新建 Issue](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose)，附上复现步骤、预期和实际结果 |

[查看路线图](docs/community.md) · [认识贡献者](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)

## 软件许可

**允许商用。** 请按所用模块的许可条款使用和分发。

| 代码范围 | 许可证 |
| --- | --- |
| 核心、网关、官方插件等原创软件 | [AGPL-3.0-only](docs/LICENSE.md) |
| 公共契约 `edge_contracts/` 和 ROS 接口 `src/edge_interfaces/` | [Apache-2.0](docs/Apache-2.0.txt) |

[查看源码提供义务、第三方声明及研究资料的适用范围 →](docs/licensing.md)
