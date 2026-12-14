<h1 align="center">Edge Agent ROS</h1>

<p align="center">让 ROS 2 机器人理解自然语言任务、复用技能，并用传感器数据核验结果。</p>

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
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#window-9">▶ XLeRobot 回放</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#so-4">72 小时仿真回放</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper">研究论文</a>
</p>

## 快速运行

用 Node.js 22+ 查看一次抓持核验失败的仿真记录，无需安装 ROS 或连接机器人。

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node docs/site-src/inspect.cjs 4
```

<details>
<summary><strong>工件放稳了，为什么任务仍然失败？</strong></summary>

第 4 次夹爪闭合时只有一指接触工件，随后仅抬高 28.69 mm，未超过 35 mm。系统触发隔离练习。把命令末尾改成 `5`，查看换版后首次通过核验的记录。

[对照 216 条仿真记录](docs/research.md) · [查看原始表格](docs/site/mission-windows.csv)

</details>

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
