# SDD-125 · 从工单追到同一帧

> **历史验收记录。** [SDD-131](../specs/SDD-131-office-delivery.md) 已替换旧播放器。本文的画面、时间和复测命令仅适用于当时版本。可查阅[退役前源码](https://github.com/SUSTechWLA/edge-agent-ros/tree/bdfef2f52a6665d85e3167a253a04e12ad23f35d)。

> 本文保留旧工单的验收时间。在 [SDD-126 重建场景](sdd126-survey.md) 中，同一重拍事件出现在 40.0 s，先前的 48.2 s 分享链接定位新工单 44.6 s。

感知回放的重拍事件和独立练习回答不同的问题。前者解释本次交付为什么改变接近高度，后者展示在另一组起始条件下怎样比较候选净空。两项试验都出现 5 mm，不能拼接为一次在线训练。

| 入口 | 使用的记录 | 可核对的内容 |
| --- | --- | --- |
| `#mission-practice`、`#perception-repair` | [SDD-124](sdd124-perception.md) 连续工单 | 第 7 个事件，43.6 s，重拍后工件移动 0.54 mm。点云背景、模拟测距、位姿、关节、相机和当前事件随同一帧切换 |
| `#experiment-practice` | [SDD-122 工位记录](../evidence/sdd122/mission.json) | 0 mm 组通过 0/4，5 mm 组通过 4/4。默认片段 source-probe1-0 属于后者，片段时间独立计算 |
| `#experiment-practice/<run>`、旧 `#mission-practice/<run>` | 该次练习的原始回执 | 校验编号属于本阶段。8 次中 1 次有配套视频，其余显示本次接触和落位结果，不播放其他试次 |

原问题可由直接打开旧链接复现。旧站同时高亮感知与编排，并把单次工位的 14.30 s 显示在用户预期的连续任务上下文里。修复后只选中当前入口，切换实验会显示来源并提供返回链接，记录的原始时间不变。连续回放主画面的 LAS 来自外场扫描，仿真测距和相机均有单独来源，未新增实机数据。文档的接近净空已按原始 0.005 m 纠正。

## AC-4 复测

在配置好浏览器与 Playwright 的环境运行下列命令。加 `--live` 复核部署后的浏览器用例。

```sh
node docs/site-src/player/build.cjs
node --test tests/site_contract.mjs
node tests/site_perception.cjs --full-mission
node tests/site_browser.cjs --full-mission --all-windows
node tests/site_home.cjs
```

本地静态契约 19 项通过，浏览器验证连续两张工单的 26 个事件、1440/390/320 像素布局、二维降级、相机缺失、原链接与 8 条记录逐次切换。验收直接比对回执、当前影像文件和遥测，另查刷新、分享与无效试验编号。测试入口见[感知浏览器用例](https://github.com/SUSTechWLA/edge-agent-ros/blob/bdfef2f52a6665d85e3167a253a04e12ad23f35d/tests/site_perception.cjs)和[档案用例](https://github.com/SUSTechWLA/edge-agent-ros/blob/bdfef2f52a6665d85e3167a253a04e12ad23f35d/tests/site_browser.cjs)。

回退时以 7b8e443 为基准整包还原源文件、构建产物和站点测试。原始数据和影片未覆盖。
