# 静态项目站与交互回放

[官网](https://sustechwla.github.io/edge-agent-ros/) · [站点规格](../specs/SDD-117-project-site.md) · [回放规格](../specs/SDD-131-office-delivery.md) · [公开实验记录](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

首页位于 [docs/site/index.html](../site/index.html)，由 [Three.js 模块](player/rover.js) 展示 XLeRobot 前置双臂模型。[跨楼配送](https://sustechwla.github.io/edge-agent-ros/player/index.html)是独立的静态回放。旧感知链接转到本次取件帧，并提示旧工位已退役。旧帧号和工单时间不可互换。

[双视角实验](https://sustechwla.github.io/edge-agent-ros/harness.html)与[三维随行入口](https://sustechwla.github.io/edge-agent-ros/harness.html?view=follow)来自同一次六站往返仿真。页面先加载局部记录和独立旁观记录，选择随行时再按需读取已有的外场包。数据复建、浏览器复测、误差和回退见 [SDD-137 实验报告](../testing/sdd137-harness-pages.md)。

## 本地复建

使用 Node.js 22 或更高版本，在仓库根目录执行以下命令。安装过程限定在本站源目录。用静态服务器预览整个 `docs/site` 目录，保留播放器、数据与媒体的相对路径。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/chart.cjs
node docs/site-src/player/build.cjs
node docs/site-src/explore/build.cjs
node docs/site-src/harness/build.cjs
node --test tests/site_harness_contract.mjs tests/site_contract.mjs tests/site_office_contract.mjs tests/site_explore_contract.mjs tests/site_explore_route.mjs
~~~

站点构建不重跑物理仿真。修改首页模型时同步更新备用图 `robot.webp`。

## 三维地图

[实景漫游入口](https://sustechwla.github.io/edge-agent-ros/explore/index.html)独立加载，首页只请求全景预览图。使用同源 HTTP 静态服务器并保持目录结构。地图需要支持 WebGL 2、DecompressionStream 及 Web Crypto 的浏览器，远程部署用 HTTPS。无 WebGL 时保留静态图。可用 `#NW-3-slice` 打开图书阅览室三层剖面，`#E1-1-outside` 体验东楼门外，`#E4-13-lobby` 查看高层门厅。

- [加载器](explore/loader.js)固定清单摘要。[参考线](explore/reference.js)只含局部坐标下的四条修正线和门槛面。换版须同步核验地图、修正线、静态测试、[测试记录](../testing/sdd133-explore.md)和打包后的脚本。
- 页面只读，无机器人授权。测试机另需可用的 Playwright 和 Edge。执行 `node tests/site_explore_walk.cjs`、`node tests/site_explore.cjs`。用 `--live` 检查已部署站点，用 `--poster` 从本地全景画布更新封面。用 `node docs/site-src/explore/build.cjs --check` 校验构建一致性。

## 配送回放与发布

- [实验报告](../testing/sdd131-office-delivery.md)和[摘要](../evidence/sdd131/record.json)绑定本次工单。只更新经过核验的 `player/office-data.js`、`player/media/office.mp4`、`office-map.webp`、`head.webp` 和 `follow.webp`。不得把私有 LAS、完整 GLB、绝对坐标、设备配置或其他工单的录像放入站点。
- 视频每帧为左右并排的随行与车载视角，均为 960×540。相对轨迹的每行依次为仿真秒、地图向东米、向南米、航向弧度、速度、累计里程、门净宽（负值表示无事件）。新版本以事件、时钟和摘要共同核验。
- 通过 `player/index.html#detour`、`#handoff` 和 `#frame-N` 跳转。旧工位播放器、专用数据与媒体退出发布清单。SDD-122 的路径和工单仍可用 [field_route.py](player/field_route.py) 和 [mission.py](player/mission.py) 复查。
- Project Pages 工作流只上传 `docs/site`。回退时还原整个经过核验的发布包，勿单换媒体或脚本。不要重新引入退役素材。

## 维护仓库首页

首页保持聚焦，一句话说明用途，一条可核对的入门路径。其他实现细节进[工程手册](../handbook.md)，实验分母、时间与复核步骤进[实验页](../research.md)。公开代码、站点、手稿各自记录版本。不要用公开代码的最新提交替代当时的研究版本。

- `node docs/site-src/inspect.cjs failure` 核对连续失抓证据。用 `report` 读取分组复验结果。
- `node docs/site-src/chart.cjs` 生成[研究图](../assets/showcase/mission.svg)。加 `--check` 只读核对。
- [可选封面生成器](cover.cjs) 直接渲染 Three.js 轮臂。使用独立 Node 工具环境提供 Playwright 与 sharp（本次为 1.62.1、0.35.5），安装 Chromium 或将 BROWSER_CHANNEL 设为 msedge。运行 `node docs/site-src/cover.cjs` 更新动图、静帧和站点分享封面。只更新文章时不需要重渲染。
- 使用 Playwright 运行 `node tests/site_home.cjs` 和 `node tests/site_office.cjs`。部署后使用 `--live` 核对线上站点。

工程 Wiki 导出器会在空目录引导创建页面，刷新时保留已有 Home、侧栏、页脚和独立研究页。先导出到暂存目录并检查差异，避免用历史工程稿覆盖人工维护的页面。撤销展示改动时用 Git 回退对应 PR，随后对线上链接和冻结数据再做复核。


## 门控运输与接触实验

[SDD-130](../specs/SDD-130-field-interactions.md) 使用 [lab.html](../site/lab.html) 展示一条变速运输剪辑与两条定点接触试验。以 `node docs/site-src/lab.cjs <已审核的派生视频目录>` 同步相对采样、视频、缩略图与摘要。该目录含 `route.json`、`samples.json` 及三个同名 MP4/WebP 对。重建不依赖网页访问任何后端。保留原运输回放的链接、时间轴与单独证据。详见[复验说明](../testing/sdd130-field-interactions.md)。
