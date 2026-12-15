# SDD-118 公开文档与任务回放验收

> **历史验收记录。** [SDD-131](../specs/SDD-131-office-delivery.md) 已替换旧播放器。本文的画面、时间和复测命令仅适用于当时版本。可查阅[退役前源码](https://github.com/SUSTechWLA/edge-agent-ros/tree/bdfef2f52a6665d85e3167a253a04e12ad23f35d)。

[规格](../specs/SDD-118-public-handbook.md) · [仓库入口](../../README.md) · [生成和复核](../site-src/README.md) · [仿真记录](../research.md)

2026-12-14，在公开主干 b68a2e6 的基础上验证。发布前的结果如下。线上版本以对应提交的 Project Pages 部署与实际网址为准。

| AC | 可复查的结果 | 测试与产物 |
| --- | --- | --- |
| AC-1 | 原首页 188 行非空内容缩至 27 行。桌面动画轮臂与窄屏减少动画的静态封面均可用，折叠案例可展开。保留原快速运行锚点，完整操作步骤迁至工程手册。 | [中文入口](../../README.md) · [英文入口](../README.en.md) · [工程手册](../handbook.md) · [生成器](../site-src/cover.cjs) |
| AC-2 | 第 4 条找回回执但抓持失败，第 5 条通过，第 18 条中断 30 秒，第 216 条收尾。无效窗口号均拒绝。网站、回放和研究图与固定 CSV 对齐。 | [本地读取器](../site-src/inspect.cjs) · [站点契约](https://github.com/SUSTechWLA/edge-agent-ros/blob/bdfef2f52a6665d85e3167a253a04e12ad23f35d/tests/site_contract.mjs) 6 项通过 |
| AC-3 | Edge 浏览器，1440 和 390 像素启用 WebGL，320 和 1024 像素禁用 WebGL 并减少动画。四组各遍历 216 个窗口、三组种子、四层架构，检查筛选计数、前后移动、分享降级、键盘步进、回放与页面宽度。结果均通过。 | [浏览器场景](https://github.com/SUSTechWLA/edge-agent-ros/blob/bdfef2f52a6665d85e3167a253a04e12ad23f35d/tests/site_browser.cjs) · [交互实现](https://github.com/SUSTechWLA/edge-agent-ros/blob/bdfef2f52a6665d85e3167a253a04e12ad23f35d/docs/site/site.js) · 运行时截图保存在 .ci-results/showcase |
| AC-4 | 空目录能生成工程页面，已有主页、导航和研究页不会被覆盖。站点工作流只发布 docs/site。资料勘误与行为故障分流，表单不请求原始现场日志。 | [Wiki 回归](../../tests/repository_contract.py) · [资料表单](../../.github/ISSUE_TEMPLATE/evidence.yml) · [贡献入口](../../CONTRIBUTING.md) |

## 复核

在 PowerShell 7 项目根目录运行，浏览器用例需要可用的 Playwright 和 Chromium。Linux CI 使用 python3。变更包含社区模板，选择器保守列出全量。本次本地执行以下文档、站点和消费者检查。机器人运行时代码未变，未在这次文档验收中重跑机器人或训练实验。

```powershell
node --test tests/site_contract.mjs
node tests/site_browser.cjs
./scripts/project-python.ps1 -B -m unittest tests.repository_contract tests.document_contract tests.test_selection -q
./scripts/project-python.ps1 -B tests/system_suite.py --changed-since HEAD --plan
./scripts/project-python.ps1 -B scripts/check_sdd.py --base sustech/main
git diff --cached --check
```

## 设计取舍

借鉴 [LeRobot](https://github.com/huggingface/lerobot#quick-start) 的最短入门示例、[Nav2](https://github.com/ros-navigation/navigation2#nav2) 的分角色导航、[uv](https://github.com/astral-sh/uv#uv) 的实验图配工况和 [Isaac Lab](https://github.com/isaac-sim/IsaacLab#support) 的支持入口。GitHub 首屏以短说明和可操作示例为主，独立站提供三维浏览，实验页说明分母和限制。素材使用项目自身概念模型与既有公开记录。

回退时在短期分支撤销本次合并，检查站点后重新发布。Wiki 可独立撤回对应变更。无需切换机器人镜像。
