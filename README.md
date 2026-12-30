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

## 从空图出发，补能后还能接着扫吗？

外场取自实采 LAS，室内由仿真补建。机器人从原始观测估计位姿并在线选路。对照[返航受阻](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-f)与[转向修正后到桩](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-i)的记录，可以追踪一次返回过程。两场同种子的 5 Wh 试验中，一场[有效续扫六次](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-j)，[延长预算后](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-extended)只有两次。**原始观测条件下的全园连续建图仍待验证。**

[实验条件](docs/thesis/SDD-144-raw-sensor-survey.md) · [简化输入下的 207.65 公里回放](https://sustechwla.github.io/edge-agent-ros/survey/index.html) · [跨楼导航](https://sustechwla.github.io/edge-agent-ros/missions/index.html)

[定位与恢复 Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Localization-and-Recovery)另列开发版进展。公开仓库的可运行范围见[工程手册](docs/handbook.md)，开发版实验需按各自的构建和运行条件复核。

## 前方有路，为什么还会回撤？

横坡可能让车身侧倾。开发版会先尝试绕到原目标，再检查同一区域有没有漏扫点。每次移动前都要复核当前净空和定位。查看[探索决策图](docs/architecture/exploration-core.svg)和[公开 Survey 的实现边界](docs/architecture/exploration-and-release.md)。

在公开仓可独立复核[诊断仿真选版](docs/architecture/experiment-release.svg)。新实验可选择已核验的新版，旧实验重试仍按原计划复核。[四项合成测试](tests/test_sdd199_experiment_release.py)无需启动机器人。

## Trek 如何根据现场反馈规划

同样一句“检查所有急救站，给缺登记用品的站点补一件合用的东西”，两次任务在现场分别发现缺标签纸和缺记号笔。模型先提出子目标，收到检查回执后再选品。执行器负责局部探索、补能、权限检查和按原操作核验。

在独立的合成实验中，DeepSeek Flash 全云组和本地 Qwen3-1.7B 首答、云端复核的混合组各通过 **49/50 个原题正例、5/10 个补充正例**。旧策略全云组通过 8/10 个补充正例。两组新策略均未完成三个补充负例要求的现场调查。长程组复用了两条已见指令，最长一单有 380 次模拟动作、28 次补能和两次模型咨询。实车长程仍待验证。

[双语演示](https://sustechwla.github.io/edge-agent-ros/?lang=zh#adaptive) · [自主委托 Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions) · [运行代码与复核](research/trek-194/README.md) · [分组结果与失败分析](docs/testing/sdd194-missions.md) · [逐单记录](research/trek-194/docs/evidence/sdd194/tasks.csv)

## 快速运行

**复核公开回放。** 用 Node.js 22+ 核对视频、轨迹、地图与实验摘要，无需安装 ROS 或接入机器人。

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node --test tests/site_survey_contract.mjs tests/site_missions_contract.mjs tests/site_atlas_contract.mjs
```

**启动 Gazebo 仿真。** 按[工程手册](docs/handbook.md#快速运行)运行 Docker Compose，先试「只规划到庭院的路线」，再试「去庭院巡检」。[默认场景](docs/semantic-scene.md)预先标注了工位、门廊和庭院。

常规部署默认使用本地 **Qwen3-1.7B**（Ollama 标签 `qwen3:1.7b`），首次使用请先[准备权重](docs/model.md#部署与复启)。[Orin NX 桌面限额仿真](docs/testing/sdd192-llama.md)单独使用 llama.cpp 和预置 Q4_K_M 权重。自主委托对照实验有自己的运行入口。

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
