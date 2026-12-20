# SDD-179 官网研究区同步 Trek Wiki 09

## 背景与价值

公开仓 80dc338 的首页 #research 仍展示早期架构论文题名，主按钮打开新稿，下载却取回旧 ZIP。读者无法据此找到开放世界长程任务的实验与边界。以 [Wiki 09 版本页](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Versions) 和 [研究稿 b00a24e](https://github.com/SUSTechWLA/edge-agent-ros/blob/b00a24ede2a202b078b783ba79d62c3e5eb35b21/docs/thesis/trek-09/Paper.md) 为准。

## 设计与契约

- Definition 沿用 SDD-150 双语键、SDD-156 首页研究区与静态链接。中文展示标题拆为“语言驱动的具身自主性”和“面向开放世界中的长程复杂任务”。正式题名为“面向开放世界环境中长程复杂任务的语言驱动具身自主性”。英文完整题名为 Language-Driven Embodied Autonomy for Long-Horizon Complex Tasks in Open-World Environments。
- Provider 为 GitHub Pages 静态页面。手稿、PDF 和复核包归 Wiki 发布版本所有，下载保持独立版本号。研究实现指向已公开的固定提交。主页按问题链接到相应实验，历史项目仍可访问。
- Consumer 为访客浏览器。仅显式点击才前往站外。沿用既有语言偏好，切换时同步手稿地址，不加载外部脚本或重置演示。无脚本时保留中文原文、官方英文题名和下载。无设备、模型调用、持久化任务或插件变更。

## 验收与证据

| 条件 | 可观察结果 | 核验入口 |
|---|---|---|
| AC-1 中英文与无脚本 | 英文题名完整，手稿切换正确，无旧版下载或重复英文题名 | tests/site_i18n_contract.mjs 和 tests/site_home.cjs |
| AC-2 论文与证据 | Wiki 09 PDF、ZIP、五组实验、复核与产品入口可用，历史演示可达 | tests/site_contract.mjs 及公开地址回读 |
| AC-3 发布与缓存 | 新版词典与样式有独立版本，手机和桌面无横向溢出 | Pages 验证及浏览器复测 |

## 迁移与回退

公开站只发布 docs/site。旧页面可继续读取原资源，重新加载后取得新内容。Wiki 不可用时仍可读到标题及仿真说明。撤回本次站点提交并重新发布即可回退。历史归档保留，不改写原始研究数据或机器人接口。

## 变更记录

- 2026-12-20　同步首页研究区及双语词典，增加论文下载与研究入口回归。
- AC-1 至 AC-3。本地运行 Pages 的八个 Node 测试文件共 66 项通过，tests/site_home.cjs 在 1440、390、320、1024 像素通过。另测 375 像素无脚本中文、791 像素中文和 1280 像素英文，手稿与下载入口可见。仓库和文档契约共 11 项通过，选测为 repository。回退入口为本次官网提交。未改变现场设备与运行实现。
