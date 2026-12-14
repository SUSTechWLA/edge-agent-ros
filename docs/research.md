# 从第 4 次失抓读懂任务记录

[首页](../README.md)　/　[文档](README.md)　/　[交互时间轴](https://sustechwla.github.io/edge-agent-ros/#mission)　/　[论文手稿](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper)

另见 [XLeRobot 复跑](https://sustechwla.github.io/edge-agent-ros/player/index.html#xl-004-high) · [配对记录和评估范围](testing/sdd119-simulation-replay.md)。这项独立实验只复用原工件初始偏移，结果不并入下文。

216 次抓放都通过了最终落位检查，为什么只有 212 次交付成功？对比第 4、5 次的夹指接触和抬升高度，就能看出区别。

![72 小时调度中的模拟电量、8 次补能中断与各窗口交付状态](assets/showcase/mission.svg)

曲线表示模拟电量，圆点标出充电中断。底部每条短线代表一次抓放，橙色为失败，绿色为核验通过。点击窗口编号可直接定位回放。

| 窗口 | 观察到的事件 | 怎样解读 |
| --- | --- | --- |
| [004](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-4) | `reconciled=1`，`grip_lost` | 动作回执已找回。闭合时只有一指接触工件，抬升阶段工件升高 28.69 mm。连续第 4 次抓持未通过，触发 97.66 秒模拟练习。 |
| [005](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-5) | `promoted`，`verified` | 换版后双指接触，工件抬高 54.44 mm，首次通过完整交付核验。 |
| [018](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-18) | `interrupted_ms=30000` | 充电接触中断 30 秒，续办后交付成功。 |
| [216](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-216) | `end_h=72.0` | 同一任务结束，共 212 次交付成功、4 次失败、37 次补能。 |

闭合、抬升和对齐三个阶段结束时，两根夹指都必须接触工件。抬升和对齐结束时，工件相对初始位置的高度增量还必须超过 35 mm。释放后另查落位和稳定性。这里的“失抓”对应原因码 `grip_lost`，表示抓持核验失败。

## 复核记录

打开窗口编号，在自采外场扫描生成的静态局部地图上查看底盘轨迹，按阶段对照关节回执和接触记录。原始相机帧未保存。前视、腕视和外部观察画面均由 MuJoCo 在原场景中重放 SO-101 冻结指令后重新渲染。

在仓库根目录用 Node.js 22+ 运行。把窗口号替换为 1 到 216 之间的整数，逐条检查。命令读取本机的[公开 CSV](site/mission-windows.csv)，先检查内容摘要，再汇总各列。

```sh
node docs/site-src/inspect.cjs 18
node --test tests/site_contract.mjs
```

[检查脚本](site-src/inspect.cjs) · [数据与图表生成](site-src/README.md) · [报告差异](https://github.com/SUSTechWLA/edge-agent-ros/issues/new?template=evidence.yml)

## 哪些结论可以复核

这是单工位分时仿真，216 个窗口共享状态。72 小时指调度时间，物理仿真实际推进 4,061 秒，其余时间按事件推进。公开仓可以复算记录与图表，缺少原始扫描和训练材料，无法由这个命令重训策略或复现完整物理实验。

换到其他工位后，三个种子只有一个通过全部晋级条件。单次连续成功不足以证明普遍迁移或实车无人值守能力。[查看跨工位比较](https://sustechwla.github.io/edge-agent-ros/#learning) · [实验限制](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

## 引用与版本

引用代码时使用 [GitHub 提交记录](https://github.com/SUSTechWLA/edge-agent-ros/commits/main/) 中的具体 SHA。引用实验时附上[研究手稿版本](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Versions)、窗口号和 CSV 摘要。手稿状态与正式出版记录分开标注。
