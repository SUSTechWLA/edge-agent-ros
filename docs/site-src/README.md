# 静态项目站与交互回放

[官网](https://sustechwla.github.io/edge-agent-ros/) · [站点规格](../specs/SDD-117-project-site.md) · [回放规格](../specs/SDD-141-sensor-missions.md) · [公开实验记录](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

首页位于 [docs/site/index.html](../site/index.html)，由 [Three.js 模块](player/rover.js) 展示 XLeRobot 前置双臂模型。首个回放为[三栋楼的巡检仿真](https://sustechwla.github.io/edge-agent-ros/?lang=zh#showcase)。下方可查看 [FAST-LIVO2 与在线 ROAM](https://sustechwla.github.io/edge-agent-ros/survey/raw.html)。[全园连续建图](https://sustechwla.github.io/edge-agent-ros/survey/index.html)使用简化观测。[打包与核验说明](survey/README.md)包含两次现场几何仿真。`node tests/site_survey.cjs` 可复测互动，`--live` 核对部署，`--record` 录制全园速览。独立的[跨楼导航与恢复](https://sustechwla.github.io/edge-agent-ros/missions/index.html)按采样时标呈现，旧地址跳转到新入口。

[双视角实验](https://sustechwla.github.io/edge-agent-ros/harness.html)与[三维随行入口](https://sustechwla.github.io/edge-agent-ros/harness.html?view=follow)来自同一次六站往返仿真。页面先加载局部记录和独立旁观记录，选择随行时再按需读取已有的外场包。数据复建、浏览器复测、误差和回退见 [SDD-137 实验报告](../testing/sdd137-harness-pages.md)。

## 楼栋巡检回放

[SDD-157](../specs/SDD-157-building-replay.md) 记录 E2 运动中改站、Hall 封路绕行和 W2 回桩续行的来源和适用范围。网页只需 [buildings](../site/buildings) 内的静态文件。场景和原始实验材料不随站点分发。

离线复建需要已归档的两份实验 JSON、SDD-133 的三维资产与 SDD-142 的 field-strict 地面数据。脚本检查输入摘要。使用项目 Python、MuJoCo 3.17、NumPy、OpenCV、FFmpeg 和 ffprobe，在仓库根目录执行。下例的 `$Research` 为实验归档根路径，`$Fields` 为两个场景目录的共同父目录。依赖位于独立目录时给 render.py 传入一个或多个 `--lib`，可通过 `--ffmpeg` 和 `--ffprobe` 指定程序。

~~~powershell
./scripts/project-python.ps1 -B docs/site-src/buildings/verify.py --research $Research --write
./scripts/project-python.ps1 -B docs/site-src/buildings/render.py --assets $Fields
node docs/site-src/buildings/package.mjs
node --test tests/site_contract.mjs tests/site_i18n_contract.mjs
node tests/site_home.cjs
~~~

核验归档和已有事件时省略 `--write`。用 `--preview 6` 每六格检查一次镜头，另包含停留点。渲染器读入原场景并按记录设定位置，采用运动学重放，不运行新的规划、传感器推理或动力学验收。运行后比对 `.ci-results/replay/` 中的帧序列和导出的 MP4。核对封面、方向、遮挡、事件时机和三份摘要，再随同本次发布提交媒体。不同渲染环境产生的字节可能不同。更新媒体时同步更新页面引用版本。

## 本地复建

「小驰」的[页眉标识](../site/xiaochi.svg)采用 08 号定稿。面罩和对话气泡表示机器人在端侧接收自然语言目标，回环箭头表示中断恢复，拼图表示可独立换装的技能。浏览器使用[小尺寸图标](../site/favicon.svg)，以方块简化拼图接口，在浅色标签栏上保留深色底。八个页面各自引用这两份文件，分享图和仓库封面由 `cover.cjs` 读取同一份页眉标识生成。换版时同步更新各页图标和分享封面的缓存版本，完整运行封面生成器以覆盖动图。

使用 Node.js 22 或更高版本，在仓库根目录执行以下命令。安装过程限定在本站源目录。用静态服务器预览整个 `docs/site` 目录，保留播放器、数据与媒体的相对路径。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/survey/build.cjs
node docs/site-src/missions/build.cjs
node docs/site-src/player/build.cjs
node docs/site-src/explore/build.cjs
node docs/site-src/harness/build.cjs
node --test tests/site_survey_contract.mjs tests/site_harness_contract.mjs tests/site_contract.mjs tests/site_missions_contract.mjs tests/site_atlas_contract.mjs tests/site_explore_contract.mjs tests/site_explore_route.mjs
~~~

站点构建不重跑物理仿真。首页保留 [XLeRobot 云台与双臂](player/xlerobot.js)，在固定立柱上另装 [MID-360 与定位 RGB 共架](player/mid360.js)。打开[共架特写](https://sustechwla.github.io/edge-agent-ros/index.html?view=rig)，点击「云台俯视」，下方抓取 RGB-D 转动，上方定位组件保持固定。结构尺寸、对时、标定和扫描边界见[改装设计与几何对照](../architecture/xlerobot-sensor-rig.md)。任务回放各自保留历史安装和定位配置。

修改首页装配后，用 Node 22.12+ 运行 `node docs/site-src/player/check-rig.mjs --dense` 核对云台和支架，再依次运行 `node docs/site-src/player/build.cjs`、`node docs/site-src/cover.cjs` 和 `node docs/site-src/player/build.cjs --check`。同时更新无 WebGL 备用图、分享图和仓库封面。用 `node tests/site_home.cjs` 核对共架特写、云台俯视、整车复位和静态降级。

## 中英文双语

公开页面默认中文，页眉开关可切换英文，选择记在 `edge-agent-lang`。每个页面在 `<head>` 先同步加载共享运行时 `docs/site/i18n.js`，再加载本页字典 `<页面>.i18n.js`，然后才是页面脚本。静态文本用 `data-i18n`、`data-i18n-html`、`data-i18n-attr` 标记，动态文本用 `EdgeI18N.put` / `EdgeI18N.attr`，画布文字用 `EdgeI18N.t` 并监听 `edge:langchange` 重绘。数据文件不改，渲染时按原值翻译。

- 词条变化须同步提升脚本标记 `?v=i18n-1`，否则浏览器可能继续使用缓存里的旧字典。
- `node --test tests/site_i18n_contract.mjs` 核对运行时、字典、标记和页面脚本，`Project Pages` 工作流在每次改动 `docs/site/**` 时运行它。

## 三维地图

[实景漫游入口](https://sustechwla.github.io/edge-agent-ros/explore/index.html)独立加载，首页只请求全景预览图。使用同源 HTTP 静态服务器并保持目录结构。地图需要支持 WebGL 2、DecompressionStream 及 Web Crypto 的浏览器，远程部署用 HTTPS。无 WebGL 时保留静态图。可用 `#NW-3-slice` 打开图书阅览室三层剖面，`#E1-1-outside` 体验东楼门外，`#E4-13-lobby` 查看高层门厅。

- [加载器](explore/loader.js)固定清单摘要。[参考线](explore/reference.js)只含局部坐标下的四条修正线和门槛面。换版须同步核验地图、修正线、静态测试、[测试记录](../testing/sdd133-explore.md)和打包后的脚本。
- 页面只读，无机器人授权。测试机另需可用的 Playwright 和 Edge。执行 `node tests/site_explore_walk.cjs`、`node tests/site_explore.cjs`。用 `--live` 检查已部署站点，用 `--poster` 从本地全景画布更新封面。用 `node docs/site-src/explore/build.cjs --check` 校验构建一致性。

## 跨楼回放与发布

- [实验报告](../testing/sdd141-missions.md)和[媒体校验](../evidence/sdd141/media.json)绑定本轮运行。只发布相对坐标、脱敏测距和影像。不得混用其他任务、原始 LAS 与完整 GLB。
- 用 `node docs/site-src/missions/build.cjs` 构建网页。播放时以相机视频为时钟，向前取最近一次已产生的观测。通过 `?at=blocked` 和 `?at=restart` 跳转。逐层试验独立在 `atlas/index.html` 运行。
- 使用 Playwright 运行 `node tests/site_home.cjs`、`node tests/site_missions.cjs` 和 `node tests/site_atlas.cjs`。部署后使用 `--live` 核对。使用 `--record` 录制首页速览，需要本地 FFmpeg。

## 维护仓库首页

首页保持聚焦，一句话说明用途，一条可核对的入门路径。其他实现细节进[工程手册](../handbook.md)，实验分母、时间与复核步骤进[实验页](../research.md)。公开代码、站点、手稿各自记录版本。不要用公开代码的最新提交替代当时的研究版本。

- 历史研究只读核对独立放在 `tests/site_archive_contract.mjs`，不在 Pages 流程中重建旧任务。
- `node docs/site-src/chart.cjs` 生成[研究图](../assets/showcase/mission.svg)。加 `--check` 只读核对。
- [可选封面生成器](cover.cjs) 直接渲染 Three.js 轮臂。使用独立 Node 工具环境提供 Playwright 与 sharp（本次为 1.62.1、0.35.5），安装 Chromium 或将 BROWSER_CHANNEL 设为 msedge。运行 `node docs/site-src/cover.cjs` 更新动图、静帧和站点分享封面。只更新文章时不需要重渲染。
- 使用 Playwright 运行 `node tests/site_home.cjs` 和 `node tests/site_missions.cjs`。部署后使用 `--live` 核对线上站点。

工程 Wiki 导出器会在空目录引导创建页面，刷新时保留已有 Home、侧栏、页脚和独立研究页。先导出到暂存目录并检查差异，避免用历史工程稿覆盖人工维护的页面。撤销展示改动时用 Git 回退对应 PR，随后对线上链接和冻结数据再做复核。

## 独立接触实验

[开门](../site/lab.html#door)和[推箱](../site/lab.html#bench)各自使用一组样本和媒体。用 `node docs/site-src/lab.cjs --check` 只读校验站内文件。更新公开包时，先核对源数据，再运行 `node docs/site-src/lab.cjs <已审核的派生视频目录>`。目录需包含 `samples.json`、`door.mp4`、`door.webp`、`bench.mp4`、`bench.webp`。构建后同步提交视频、海报、逐帧测量和[摘要](../evidence/sdd130/record.json)。事件判据和浏览器复测见 [SDD-130 实验报告](../testing/sdd130-field-interactions.md)。
