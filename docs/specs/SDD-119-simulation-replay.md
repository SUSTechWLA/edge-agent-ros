# SDD-119 用原工序数据回放传感器、轨迹与抓放

## 背景与价值

SDD-117 的模型可以旋转和分解，只根据最终交付结果显示工件，不能还原实际机械臂。公开展示需要按工序核对底盘、前置和腕部相机、工件接触及补能。保留旧的窗口链接。修复 Wiki 论文块公式的窄列显示，标明软件许可。

## 设计与契约

研究归档提供 216 个工序的独立效果记录与关节回执。离线通过原 MuJoCo 场景、SO-101 和冻结指令重放，逐段校对时间、轨迹、接触、关节值与任务结果。原帧未保留，重渲染与原记录须区分。静态局部栅格来自自采外场 LAS。发布仅用无全局坐标的裁片、衍生画面与只读观测。无模型调用、控制端口、原地图、私有日志或权重。首页沿用原有 WebGL 查看器的交互接口，模型切换到 XLeRobot 双臂结构。上游可视网格离线导入，保留原许可证。

浏览器只消费公开静态文件，无机器人插件或运动权限。隐藏或离开页面暂停。窗口切换丢弃迟到的媒体，失败时报告画面缺失，不能代入其他记录。入口和 CSV 向后兼容。Wiki 公式保留编号、原 TeX 和独立下载源，发布使用可读的静态排版。仓库根目录仍为九个受管文件，许可放在 docs 下并在入口明示。

## 验收与证据

- AC-1 底盘路径、单窗阶段、相机重放、接触与充电事件有来源，可核对失抓、换版、充电中断和结束。错配或缺少证据必须失败。
- AC-2 桌面与移动端可拖动、播放、步进和跳窗，视图同步，原链接、导航和下载可用。检查媒体预算与访问范围。
- AC-3 核心 AGPL-3.0-only，公共 ROS 接口和 edge_contracts 采用 Apache-2.0，核对两份全文摘要与四份清单，保留依赖和其他内容的原条款，保持九文件规则。
- AC-4 检查论文全部展示公式，验证代表性长公式的宽度、编号和 TeX 一致性，检查窄屏与深浅主题。

- AC-5 首页模型基于官方 XLeRobot URDF 及可视几何。离线打包，核对双臂、相机、底盘，旋转、拆解、缩放、复位和无 WebGL 预览可用。同步预览与来源声明。
- AC-6 分开保存 XLeRobot 复跑与原 216 窗的回执。复跑只在本机仿真，通过仿真适配器接入相同工序、局部栅格和独立效果检查。记录机体差异、命令来源、物理接触、到位、抬升、落位、失败与适用边界。页面独立切换，禁止移植旧数据充当新结果。禁止接触实机或向外发出运动命令。实验脚本离线加载、退出时释放，缺依赖拒绝运行，不支持热插拔，不改变运行中插件。

## 迁移与回退

通过 PR 恢复 SDD-118 播放器和发布清单即可回退展示。Wiki 使用独立版本回退。不更改历史实验或设备。已发出的许可按原文适用，不通过回退页面撤销。

## 变更记录

- 2026-12-14 以 3d920e6 为基线。计划按 AC-1 至 AC-4 单独验证归档、播放器、许可和手稿显示。
- 2026-12-14 实现见 docs/site-src/player、docs/site、docs/licensing.md 和 [验收报告](../testing/sdd119-simulation-replay.md)。原 SO-101 指令顺序重放 216 窗，XLeRobot 对 216 个偏移各跑两种接近姿态。两者分开展示。保留八段复跑样例与 [432 行配对结果](../evidence/sdd119/xlerobot.csv)。
- 复测 node --test tests/site_contract.mjs 14 项、node tests/site_browser.cjs 四种视口与本地离线及加载失败、repository_contract、document_contract 和 test_selection 合计 42 项通过。运行 tests/system_suite.py --changed-since HEAD --plan、scripts/check_sdd.py --base sustech/main 和 git diff --check。Wiki 10 章 74 条展示公式独立在线验证。未验证实机、连续双臂任务、跨场地策略迁移。
- 2026-12-14 AC-3 为允许商业使用并鼓励回馈，更新 docs/licensing.md、两份许可全文、四个 ROS 包、网站与社区模板。node --test tests/site_contract.mjs 15 项、tests/document_contract.py 3 项、tests/repository_contract.py 7 项通过，tests/system_suite.py --changed-since HEAD --plan 已生成计划。未执行完整系统套件。合并前核对既有贡献和组织授权，CLA 尚未启用。回退可撤销本次提交，已授出的许可不追溯撤销。
- 2026-12-14 AC-3 补齐 Pages 稀疏检出与触发路径中的 docs/Apache-2.0.txt，避免完整检出通过而 CI 缺文件。复测 node --test tests/site_contract.mjs 和 PR #22 的 Validate public site。
