<a href="https://sustechwla.github.io/edge-agent-ros/">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/showcase/poster.png">
    <img width="100%" src="docs/assets/showcase/orbit.webp" alt="Edge Agent ROS · 旋转查看 XLeRobot 前置双臂。打开交互演示">
  </picture>
</a>

<p align="center"><strong>让 ROS 2 机器人听懂任务、复用技能、核验结果。</strong></p>

<p align="center">
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#window-9"><strong>▶ XLeRobot 回放</strong></a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#so-4"><strong>72 h 回放</strong></a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper">论文</a> ·
  <a href="CONTRIBUTING.md">参与开发</a> ·
  <a href="docs/README.en.md">English</a>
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

[启动 ROS 2 仿真 →](docs/handbook.md#快速运行) · [开发第一个插件 →](docs/plugin-development.md) · [软件许可](docs/licensing.md) · [参与开发与路线图](docs/community.md) · [贡献者](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)
