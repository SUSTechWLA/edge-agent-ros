# 全园探索回放

[交互回放](https://sustechwla.github.io/edge-agent-ros/survey/index.html)将同一次几何仿真的行驶轨迹、覆盖计数和离线生成的三维首回波按里程对齐。页面为只读消费者，不连接机器人。建筑编号与覆盖率来自事后核验。主测限定相邻 10 cm 格的高差不超过 5 cm，`?mode=planar` 为没有这项限制的独立对照。两次运行的文件分别封装，不能交叉替换。

## 从仓库复建

在仓库根目录使用 Node.js 22 或更高版本。预览时用本机静态服务器或 HTTPS 提供整个 `docs/site` 目录。浏览器需支持 WebGL 2、Web Crypto 及 DecompressionStream。无法交互时仍可观看严格版的 20 秒视频。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/survey/build.cjs --check
node --test tests/site_survey_contract.mjs
node tests/site_survey.cjs
~~~

浏览器验收另需能被 Node.js 解析的 Playwright 与可用的 Chromium。可设置 `BROWSER_CHANNEL=msedge`。传入 `--live` 检查已部署站点。传入 `--record` 从本机严格版沿总里程等距取 240 帧，调用 FFmpeg 以 12 fps 生成 `preview.mp4` 和 `preview.webp`。可用 `FFMPEG_PATH` 指定可执行文件，`SURVEY_OUT` 指定截图和中间帧目录。速览有跳帧，逐帧核对用页面上的上一帧与下一帧。

## 从已核验的仿真结果更新

只在已有完整外场验收目录的机器上执行。两个工况分别需要 `audit.json`、`poses.csv`、`trace.csv` 和 `web-final/{cloud.json,cloud.bin,local.bin}`。平面对照位于目录根部，主测位于其 `strict/` 子目录。楼栋编号取同一目录下 `field-checked/field.json` 的门表。

~~~sh
node docs/site-src/survey/pack.cjs "<验收目录>"
node docs/site-src/survey/pack.cjs "<验收目录>" --planar
node docs/site-src/survey/build.cjs
node tests/site_survey.cjs --record
node --test tests/site_survey_contract.mjs
node tests/site_survey.cjs
~~~

`pack.cjs` 核对逐帧位置、朝向、里程、点包摘要、楼栋集合和终点计数，生成 `manifest.json`、`trace.bin`、`cloud.bin`。后两个文件内部用 gzip 压缩，交给静态服务器时保留原始字节。构建脚本将两份清单的字节数和 SHA-256 固定到同一 `survey.js` 中。缺包、版本不一致或校验失败时，页面停止交互。换版与回退均需将页面、数据、播放器和速览一起更换。公开目录仅放相对坐标缩略数据，原始 LAS、完整模型、完整点云及运行目录保留在本机。

## 确认观察时序

- `?at=start`、`?at=indoor`、`?at=near`、`?at=return`、`?at=finish` 分别进入起点、首次进楼、首次补扫、返航和完成。用 `?i=0` 这样的零基编号直接选帧。楼栋按钮按首次进入排序。
- 轨迹与扫描按同一里程轴读取。车位可在相邻记录之间插值，显示的全局点和局部回波始终取当前及更早的观测。倍速按 0.5 m/s 折算。地图已见与近访百分比的分母为独立审核给出的起点可达车心格数。
- 双视图共用一个 WebGL 上下文。全局默认按高度着色，局部默认为模型 RGB，过滤高于当地地面 4 米的遮挡。车模仅表示位置和航向，未回放机械臂动作。局部金色射线取自本帧的少量首回波。网页的抽稀、配色和放大车模均不参与规划或验收。
