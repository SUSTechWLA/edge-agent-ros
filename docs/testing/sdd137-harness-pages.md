# SDD-137　用同一时刻的两种视角核对端侧决策

2026-12-15，站点基线 ed48f5e。[验收规格](../specs/SDD-137-interactive-harness.md) · [双视角实验](https://sustechwla.github.io/edge-agent-ros/harness.html) · [三维随行](https://sustechwla.github.io/edge-agent-ros/harness.html?view=follow) · [独立办公配送](https://sustechwla.github.io/edge-agent-ros/player/index.html#detour)

## 哪些行为由端侧完成

第 150 轮在 Docker 和 MuJoCo 中执行。用户给出一句话，没有提供地图、分段航向或回程路径。

> 请记住出发点，检查云台和双夹爪，你自己挑条能走的路探一探三十米，每五米报一下我在哪以及前面还有多少空位，最后回到出发点

本地 Qwen2.5 1.5B 参与一次意图理解。端侧 Harness 校验、选取能力、记录步骤、核对结果与恢复。执行端使用仿真 MID360、IMU、轮速和模拟 RTK，FAST-LIVO2 工作在雷达惯性模式。移动经 Core 与 ROS 网关下发。15 个父步骤、6 个观测子任务、12 次读数和 7 段底盘运动完成。第 4 步等待回执时强制终止两个 Agent 进程，原操作经核对后继续，第一段只派发一次。其余服务保持运行。

仿真独立评分为 **59.8922 米、261.73 秒、终点位置误差 1.221 厘米、接触样本 0**。终点没有恢复原朝向。回放含任务前后传感器采样，时间窗 266.9 秒。每帧显示的位置差基于两条归一化、量化后的坐标序列，表示本机估计与仿真位置的差异，和车辆到起点的距离分别计算。

## AC-1 至 AC-3　交互对照

[首页](../site/index.html)从选路、续办与学习三个问题进入。[局部回放与试算](../site/harness.js)在每次决策时只使用该次记录的 360 个测距，按原走廊半宽与转角评分重算 19 个方向。展示用语法仅接受“直行”或“自主探索”加 0.2 至 20 米。访客可以改距离、拖动路障或切换缺测。所有改动仅作用于浏览器内当前候选，不向机器人派发，不为假设生成后续轨迹。

| 对照 | 页面读数 | 验收 |
| --- | --- | --- |
| 六段实测各重算一次 | 0°、左 10°、0°、0°、左 10°、0° | 方向 6/6 一致，114 个候选深度误差均小于 0.2 mm |
| 第六段自主探索 5 米 | 正前方 2.7 米放半径 0.5 米的障碍，直行变为左转 40° | 同一份测距，原始画面、选角和轨迹保持不变 |
| 保留路障，只允许直行 5 米 | 走廊不足，停止 | 不再选择侧向绕行 |
| 人为移除正前方一束 | 拒绝试算 | 还原后重新得到直行 |
| 第一次观测后中断 | 查看子任务已完成、进程中断、恢复对账的三个时刻 | 第 2 至 6 站重新读传感器，复用技能 |
| SDD-131 办公配送固定帧 | 封路到停稳 4.9 秒，前进 1.58 米，驻留 2.6 秒后改道 | 可叠加改道前路线，签收后核对载重减少 650 克 |

办公配送使用[独立实录和播放器](../site/player/office.js)，保留其场景定位和模拟收件人条件，不与六站往返合并计数。第 149 轮曾因极坐标扫描缺口被中止。修正扫描投影原点后复测第 150 轮。没有放宽缺测时的停机条件。

### 学习开关对照

两轮使用相同输入、场景、种子、配置与中断条件。学习仅改变观测子任务是否复用已验收的读取方法。两轮各调用顶层模型一次，均完成 6 站、12 次传感器读取。

| 轮次 | 学习 | 确定性子规划请求 | 复用 | 耗时 |
| --- | --- | ---: | ---: | ---: |
| 147 | 开 | 1 | 5 | 262.625 秒 |
| 148 | 关 | 6 | 0 | 260.948 秒 |

只观察到少做 5 次确定性子规划。启用学习的一轮慢约 1.68 秒，没有证据表明推理次数减少或任务更快。第 150 轮用于交互展示，未充当这组开关对照。

## AC-4 至 AC-6　旁观权限和空间核验

- [本机记录](../site/harness-data.js)由[局部导出器](../site-src/harness/export.py)读取已核对摘要的记录生成。相机画面在任务后按原仿真状态以 1 Hz 重渲染，配对 267 帧，共 189,241 个着色激光点、131,467 个 RGB-D 点。用 12 厘米体素压缩，颜色只取首次出现帧，出现时刻向上取整到 0.1 秒。回放仅作显示提亮。该轮控制没有使用在线视觉更新。
- [旁观记录](../site/harness-observer.js)由[独立导出器](../site-src/harness/observer.py)按同一时钟对齐 1,337 个仿真位姿、120,330 个抽稀测距和 268 份关节采样。由[旁观组件](../site/harness-world.js)接收播放时间和本机位置，单向更新显示。[测试](../../tests/site_harness_contract.mjs)在读取旁观数据会抛错的条件下重算方向，读取次数为零。缺失旁观包时局部试算仍可使用。两份文件都是任务结束后的静态投影，网页不具备现场控制接口。
- [俯视底图](../site/harness-overview.webp)源自相同 MuJoCo 模型，离线隐藏机器人子树。坐标映射为 u = 840 + 30x、v = 720 − 30y。用单独的五个标记核对，[像素中心偏差均为零](../evidence/sdd137/overhead.json)。该校准只检验投影。最远观测时刻 149.0 秒，位置约 (29.862, −1.174) 米。仪表可同时看速度、角速度、接触数与位置差。
- [随行视角](../site-src/harness/scene.js)按需载入已有场景外观和双臂模型。位置和朝向来自模拟器，14 个关节读取最近一份已过去的样本。俯视图标放大，三维图保留平面底盘与起伏地面的高度差，省略部分植被和室内陈设。每圈扫过约 95 ms，将 90 束近似投影到平面，无法替代三维碰撞检测。六次选路前的 540 个对应抽稀量与原始量相差均小于 2 厘米。
- 设备为 x86 Docker 仿真，未验证真车、Orin 热功耗、整机断电、全部楼层、长期无人值守和任意开放指令。访客路障是局部几何试算，不能推断实体会绕过该障碍。

## 复测与回退

在仓库根用 Node.js 22 或更新版本构建。浏览器测试需 Playwright 和 Chromium，Windows 本轮用 Edge。部署后给三个浏览器脚本加 `--live` 可核验 Pages。

~~~powershell
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/harness/build.cjs --check
node docs/site-src/player/build.cjs --check
node docs/site-src/explore/build.cjs --check
node --test tests/site_contract.mjs tests/site_office_contract.mjs tests/site_harness_contract.mjs tests/site_explore_contract.mjs tests/site_explore_route.mjs
$env:BROWSER_CHANNEL='msedge'
node tests/site_home.cjs
node tests/site_harness.cjs
node tests/site_office.cjs
./scripts/project-python.ps1 -B tests/test_selection.py -v
./scripts/project-python.ps1 -B tests/document_contract.py -v
./scripts/project-python.ps1 -B tests/repository_contract.py -v
./scripts/project-python.ps1 -B tests/system_suite.py --changed-since HEAD --plan
~~~

本地静态与数据契约 41/41。首页和[双视角浏览器用例](../../tests/site_harness.cjs)覆盖 1440、1024、390、320 像素宽度，三维随行实测桌面及触屏两种配置。起始、中断、终点各显示 0、12,811、80,390 个体素。对损坏场景清单、旁观数据缺失和主记录缺失分别验证退回俯视、只看局部和停止试算。修复了面板隐藏时半径为负、第一帧时间戳早于按钮事件时播放中断的问题。[配送测试](../../tests/site_office.cjs)覆盖三种宽度及固定帧证据。全系统 21 阶段只生成回归计划，没有在站点分支重新执行机器人全套测试。

在具备原始归档和场景的开发机上可再做逐字节比对。以下变量分别为三轮归档目录、实验源码工作树和场景目录。普通站点构建不依赖这些文件。

~~~powershell
./scripts/project-python.ps1 -B docs/site-src/harness/export.py --edge "$run150/edge" --learn "$run147/edge" --control "$run148/edge" --check
./scripts/project-python.ps1 -B docs/site-src/harness/observer.py --run $run150 --check
./docs/site-src/harness/overhead.ps1 -PrivateRoot $checkout -SceneDir $scene -Check
~~~

回退时撤销 SDD-137 站点提交，重新部署 Pages。原配送和独立地图的素材未替换。页面刷新即清除所有访客试算，无运行中任务或持久化数据迁移。
