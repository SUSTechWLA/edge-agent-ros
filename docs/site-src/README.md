# 静态项目站与交互回放

[官网](https://sustechwla.github.io/edge-agent-ros/) · [验收规格](../specs/SDD-117-project-site.md) · [公开实验记录](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Experiments)

站点采用原生 HTML、CSS、JavaScript 和 Three.js。首页位于 [docs/site/index.html](../site/index.html)，交互逻辑与样式分文件直接维护。图表的 216 条记录来自公开的 [任务 CSV](../site/mission-windows.csv)。首页与播放器共用 [轮臂渲染模块](player/rover.js)。播放器用结果控制手中是否有工件，概念模型不复现测量姿态。展示数据与公开分支的运行时版本独立记录。

## 本地复建

Node 22 或更高版本，在仓库根目录执行以下命令。安装过程限定在本站源目录。播放器 HTML 内嵌必要依赖，可直接离线打开，首页建议用静态服务器预览。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/player/build.cjs
node --test tests/site_contract.mjs
~~~

构建器据 CSV 写入首页数据，生成渲染脚本、许可证与独立播放器。已有静态图是用相同概念场景绘制的备用视图。使用新的几何时同时更新 loaded.webp、empty.webp 和首页 robot.webp。更新试验记录时保留原始负例并独立复核摘要、窗口数及页面文字，避免悄然更换实验分母。公开目录不得包含站点设备地址、运行日志、地图原件、模型权重或私有仓库内容。

## 发布与回退

[工作流](../../.github/workflows/project-pages.yml) 在 PR 校验实际待发布文件。主分支站点变更通过后，仅打包 docs/site。其他分支与仓库不能在该工作流中部署。若验证失败，修正后重试。若已发布版本需要回退，通过 PR 恢复前一版站点文件。历史 Wiki 资料和原 docs/project-page 保持原路径。

站点从子路径提供服务，资源使用相对路径。回放可通过 player/index.html#window-18 定位。浏览器禁用 WebGL 时显示静态模型，仍可操作时间轴。模拟电量与分时结果只供分析。

## 维护仓库首页

首页保持聚焦，一句话说明用途，一条可核对的入门路径。其他实现细节进[工程手册](../handbook.md)，实验分母、时间与复核步骤进[实验页](../research.md)。公开代码、站点、手稿各自记录版本。不要用公开代码的最新提交替代当时的研究版本。

- `node docs/site-src/inspect.cjs 4` 从仓库内的冻结表格汇总第 4 条。更换数据时同时更新已复核的内容摘要、测试和结论。
- `node docs/site-src/chart.cjs` 生成[研究图](../assets/showcase/mission.svg)。加 `--check` 只读核对。
- [可选封面生成器](cover.cjs) 直接渲染 Three.js 轮臂。使用独立 Node 工具环境提供 Playwright 与 sharp（本次为 1.62.1、0.35.5），安装 Chromium 或将 BROWSER_CHANNEL 设为 msedge。运行 `node docs/site-src/cover.cjs` 更新动图、静帧和站点分享封面。只更新文章时不需要重渲染。
- `node tests/site_browser.cjs` 用 Playwright 在桌面、窄屏、无 WebGL 和减少动画模式检查筛选、分享、拖动、键盘步进及回放链接。部署后追加 `--live`，需要代理时配置 PAGES_PROXY。只访问项目站点自身资源，结果在本地 .ci-results/showcase。
- 在官网复制某条记录的链接可直接打开 [18 号窗口](https://sustechwla.github.io/edge-agent-ros/?window=18#mission)。剪贴板不可用时，页面显示可选中的地址。筛选只改变浏览顺序，始终保留完整时间轴。

工程 Wiki 导出器会在空目录引导创建页面，刷新时保留已有 Home、侧栏、页脚和独立研究页。先导出到暂存目录并检查差异，避免用历史工程稿覆盖人工维护的页面。撤销展示改动时用 Git 回退对应 PR，随后对线上链接和冻结数据再做复核。
