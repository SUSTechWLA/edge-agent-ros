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
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html">▶ 跨楼送会议资料</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/explore/index.html">三维地图</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#detour">封路绕行</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#handoff">核对签收</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/lab.html#door">按门测力</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper">研究论文</a>
</p>

XLeRobot 从东楼前台领取资料，按门出楼，遇封路后停车绕行，交给西楼行政值班岗再空载返岗。双视角和地图来自同一次 361 米仿真。外场来自自采 LAS，室内补建，人工装卸与签收为模拟事件。

## 快速运行

用 Node.js 22+ 查看另一组实验中的失抓记录，无需安装 ROS、下载模型或连接机器人。

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node docs/site-src/inspect.cjs failure
```

<details>
<summary><strong>动作回执都到了，为什么还要重练？</strong></summary>

广场首轮抓放收到了 7 份回执，但夹爪提前碰到工件，闭合时两指都没握住。连续 4 次失抓后，系统调整接近高度，在 8 个独立布局上复验通过。跨站复查时，广场细件和圆柱件仍有失败，保留原策略。

把命令末尾换成 `detour`、`practice` 或 `report`，分别查看封路改道、隔离练习和最终报告。路线来自实扫栅格计算，抓放使用 XLeRobot 仿真记录，任务中断为测试注入。

候选在 48 个布局中通过 45 个。按整组准入规则选版，同批通过 32 个。两项成绩来自同一批仿真记录。

[核对实验方法](docs/research.md) · [查看工单与证据](docs/evidence/sdd122/mission.json)

</details>

[持续进化实证](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Evolution) · [跨代得失](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Continual-Learning) · [配对数据与复算程序](https://raw.githubusercontent.com/wiki/SUSTechWLA/edge-agent-ros/downloads/Edge-Agent-ROS-Evolution.zip)

想自己跑一次任务？[启动 ROS 2 仿真](docs/handbook.md#快速运行)，然后试试输入「去庭院巡检」。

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
