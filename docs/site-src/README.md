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
