<h1 align="center">Edge Agent ROS</h1>

<p align="center">让 ROS 2 机器人按自然语言工单执行长程任务，遇到异常能查证、练习并复验。</p>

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
    <img width="100%" src="docs/assets/showcase/orbit.webp" alt="Edge Agent ROS · 旋转查看 XLeRobot 前置双臂。打开交互演示">
  </picture>
</a>

<p align="center">
  <a href="https://sustechwla.github.io/edge-agent-ros/survey/index.html">▶ 全园自主建图 · 倍速回放</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/atlas/index.html">逐层建图</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/explore/index.html">三维漫游</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper">研究论文</a>
</p>

一条指令，端侧 Agent 自主探索室外与 33 栋楼的首层，途中 37 次回桩充电再续扫。园区仿真基于自采 LAS，室内为补建。查看 [207.65 公里点云回放](https://sustechwla.github.io/edge-agent-ros/survey/index.html) · [覆盖边界](docs/testing/sdd143-survey.md) · [独立跨楼导航与恢复](https://sustechwla.github.io/edge-agent-ros/missions/index.html)。

## 快速运行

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
