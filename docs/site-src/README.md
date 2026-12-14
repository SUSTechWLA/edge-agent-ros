# 静态项目站与交互回放

[官网](https://sustechwla.github.io/edge-agent-ros/) · [站点规格](../specs/SDD-117-project-site.md) · [回放规格](../specs/SDD-119-simulation-replay.md) · [公开实验记录](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

首页位于 [docs/site/index.html](../site/index.html)，由 [Three.js 模块](player/rover.js) 展示 XLeRobot 前置双臂模型。[任务全程](https://sustechwla.github.io/edge-agent-ros/player/index.html#mission-start)从一份中文工单出发，将十阶段回执、扫描栅格改道和抓放试验关联到同一任务。参见[复核方法](../testing/sdd122-mission.md)。项目站不再发布其他机体的画面和调度曲线。历史研究引用的[原调度表](../evidence/sdd119/mission-windows.csv)保留在研究档案。

## 本地复建

使用 Node.js 22 或更高版本，在仓库根目录执行以下命令。安装过程限定在本站源目录。用静态服务器预览整个 `docs/site` 目录，保留播放器、数据与媒体的相对路径。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/chart.cjs
node docs/site-src/player/build.cjs
node --test tests/site_contract.mjs
~~~

站点构建不重跑物理仿真。修改首页模型时同步更新备用图 `robot.webp`。更新回放时保留失败窗口，独立复核摘要、窗口数和画面对应关系。仅发布裁去全局坐标的局部栅格和经审核的衍生资料。公开目录不得包含站点设备地址、运行日志、地图原件、模型权重或私有仓库内容。

## XLeRobot
[异构复跑](https://sustechwla.github.io/edge-agent-ros/player/index.html#xl-004-high)展示同一初始条件下的高、低位接近。两组均有工位、头部和腕部视角。详见[实验边界与检查](../testing/sdd119-simulation-replay.md)。

首页的 24 份可视网格来自 [XLeRobot 固定版本](https://github.com/Vector-Wangel/XLeRobot/tree/7af6d56384391a04f5e9ec4978639eb59c0bf113)。更新几何时，在该版本的本地副本上运行 `./scripts/project-python.ps1 -B docs/site-src/player/pack_xlerobot.py <XLeRobot 根目录>`，再运行站点构建和封面生成器。转换只读前置版 URDF 的可视几何，更新 [Apache-2.0 声明](../site/LICENSE-XLeRobot.txt)与网格索引。主页的计算盒、面板、灯光和线束用于展示，不参与仿真。

## 发布与回退

[工作流](../../.github/workflows/project-pages.yml) 在 PR 校验实际待发布文件。主分支站点变更通过后，仅打包 docs/site。其他分支与仓库不能在该工作流中部署。若验证失败，修正后重试。若已发布版本需要回退，通过 PR 恢复前一版站点文件。历史 Wiki 资料和原 docs/project-page 保持原路径。

站点采用相对路径。默认和旧窗口链接进入四站巡检。按阶段定位可用 `#mission-detour`、`#mission-failure`、`#mission-resume` 或 `#mission-report`。固定窗口的独立试验改用 `#run-9`，姿态对照用 `#xl-004-high`。深链接只切换观测，不派发机器人任务。

- 运行 [field_route.py](player/field_route.py) 可从已发布的脱敏栅格重算原路和改道。操作方如有原外场 twin，可用 `--twin` 指向编译目录，核对源摘要后再导出。二维路径不包含整车动力学。
- [mission.py](player/mission.py) 按受限中文语法复核任务和 124 条工位试验，执行中断恢复。地图测距由栅格射线模拟。工位画面来自对应 MuJoCo 状态，单段计时。连续播放按事件选取片段，不能用网页播放时长推断实际工时。
- 更新归档时一并核验 [任务记录](../evidence/sdd122/mission.json)、[路线](../evidence/sdd122/route.json)、[六段媒体索引](player/clips.json) 和 [站点检查](../../tests/site_contract.mjs)。`#run-9` 使用既有独立工位实验，不参与四站成绩。

## 维护仓库首页

首页保持聚焦，一句话说明用途，一条可核对的入门路径。其他实现细节进[工程手册](../handbook.md)，实验分母、时间与复核步骤进[实验页](../research.md)。公开代码、站点、手稿各自记录版本。不要用公开代码的最新提交替代当时的研究版本。

- `node docs/site-src/inspect.cjs failure` 核对连续失抓证据。用 `report` 读取分组复验结果。
- `node docs/site-src/chart.cjs` 生成[研究图](../assets/showcase/mission.svg)。加 `--check` 只读核对。
- [可选封面生成器](cover.cjs) 直接渲染 Three.js 轮臂。使用独立 Node 工具环境提供 Playwright 与 sharp（本次为 1.62.1、0.35.5），安装 Chromium 或将 BROWSER_CHANNEL 设为 msedge。运行 `node docs/site-src/cover.cjs` 更新动图、静帧和站点分享封面。只更新文章时不需要重渲染。
- 使用 Playwright 运行 `node tests/site_home.cjs` 与 `node tests/site_browser.cjs --full-mission --all-windows`。前者检查首页、无 WebGL 降级与分享，后者实测十阶段自动续播、三机位、局部地图、216 条档案和故障重试。部署后可分别加 `--live` 核对 GitHub Pages。

工程 Wiki 导出器会在空目录引导创建页面，刷新时保留已有 Home、侧栏、页脚和独立研究页。先导出到暂存目录并检查差异，避免用历史工程稿覆盖人工维护的页面。撤销展示改动时用 Git 回退对应 PR，随后对线上链接和冻结数据再做复核。
