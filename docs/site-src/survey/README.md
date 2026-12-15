# 全园感知闭环与自主充电回放

[交互回放](https://sustechwla.github.io/edge-agent-ros/survey/index.html) · [SDD-143](../../specs/SDD-143-sensor-closed-survey.md) · [验收报告](../../testing/sdd143-survey.md)

网站只读展示同一条任务。端侧根据模拟传感器估计位姿并累积点云，前端按仿真时间读取观测。全局和局部图共用同一份压缩数据。没有加载原场景、绝对位置、真值轨迹或运动接口。建筑代号、候选格分母与位置误差属于事后核验。室外来自自采 LAS，室内含建模补全。未验证实机续航与物理对接。

## 静态回放与测试

仓库根目录使用 Node.js 22 或更高版本，预览时通过本机 HTTP 或 HTTPS 提供整个 `docs/site` 目录。浏览器需支持 WebGL 2、Web Crypto 和 DecompressionStream。任一包损坏或缺失时冻结交互，保留本次 20 秒视频和核验说明。

~~~sh
npm ci --prefix docs/site-src --ignore-scripts
node docs/site-src/survey/build.cjs --check
node --test tests/site_survey_contract.mjs
node tests/site_survey.cjs
~~~

浏览器验收另需 Node.js 可解析的 Playwright 与 Chromium。环境变量 `BROWSER_CHANNEL=msedge` 可选。参数 `--live` 复核已部署站点。参数 `--record` 从完整仿真时间轴等距跳采 240 帧，以每秒 12 帧生成视频和封面。用 `FFMPEG_PATH` 指定 FFmpeg，用 `SURVEY_OUT` 选择中间帧和截图目录。

## 用验收输入重新打包

仅在保有同源场景与已核验试验的机器上运行。第一个参数目录需要 `audit.json`、`trace.csv` 和 `frames.bin`。第二个参数读取同源场地的门表，输出只含楼号对应的名称。构建过程不加载上一版的位姿和点云。

~~~sh
node docs/site-src/survey/pack.cjs "<本次验收目录>/publish" "<场地目录>/field-strict/field.json"
node docs/site-src/survey/build.cjs
node tests/site_survey.cjs --record
node --test tests/site_survey_contract.mjs
node tests/site_survey.cjs
~~~

打包脚本核对字段、时序、站数、信号范围、观测与终点计数，保存数据和输入摘要。两份二进制文件内部用 gzip 压缩，HTTP 必须保留原始文件字节。`build.cjs` 将清单长度和 SHA-256 固定到 `survey.js`。升级或回退要同步更换页面、脚本、清单、二进制数据和视频。每次新录制后先检查画面与清单的一致性，再更新测试中对应的清单、视频与封面摘要。站点不写入本体状态，不能控制机器人。

## 观察时序与画面

- 通过 `?at=start`、`indoor`、`near`、`dock`、`charge`、`resume`、`return` 和 `finish` 跳转。也能用 `?i=0` 这样的零基编号逐站查看。按下播放后以仿真秒倍速前进。停车充电期间里程保持不变，传感器时间继续递增。
- 金线显示电量，绿线表示累计已见的可达格比例，金色底纹表示充电。点击任一补能记录可核对该次充电与续扫时的累计点数、里程和语义更新。楼号按钮按首次进入排序。
- 全局图按高度着色，局部图默认显示模型 RGB 并过滤高于当地地面 4 米的遮挡。金色射线只取本帧部分回波。点击「语义」显示当时已确认的几何分类和接触过的充电位置。未分类的站点不着色。语义不包含自动识别的楼号。车模放大以便观察。
- 车标允许在相邻采样间插值。点云、累计计数、电量和分类只取当前或更早的样本。估计轨迹的格内残差与离散规划格分别归档，行驶里程按规划器实际记录的步数核对，不能用浮点位置重新取整推算。
- `trace.bin` 每站 64 字节，小端。前 16 字节为双精度秒数和米数，随后依次保存估计 XYZ、航向、独立楼号、阶段、已见与近访计数、语义修订与标签、保留字节、电量、核验误差、全局与局部点的前缀长度、估计行走格相对横纵索引。`cloud.bin` 先全局、后局部，各自按站序排列。每点 9 字节，三个有符号 16 位坐标按 2 cm 量化，随后是 RGB 三字节。远景做额外抽稀。

## SDD-144 原始观测仿真回放

[原始观测回放](../../site/survey/raw.html)和 SDD-143 的简化输入独立加载。前者仅显示离线仿真结果。首次加载 3.0.6 的 cycle33，切换试次单独请求一包，校验 SHA-256 通过后才显示。缺包、坏包或快速切换时不得显示上次结果。需要 HTTPS 或本机静态服务器，无 WebGL 依赖。

在持有已封存试次的机器上执行以下命令。发布产物只包含各次端侧估计值、终局栅格、计数与评分摘要。只读公开站无需原始场地或运行目录。

~~~sh
node docs/site-src/survey/export-raw.mjs <独立试次的父目录>
node --test tests/site_contract.mjs tests/site_survey_contract.mjs
node tests/site_survey.cjs --raw
~~~

导出器核对派发版本、评分中的轨迹和占据图摘要及连续序号。3.0.6 必须同时核对端侧同期回执 `receipt.hashes` 和独立评分中的 `occupancy.yaml`、`occupancy.pgm` 与 `trace.csv` 三个摘要，任何一处缺失或不符都拒绝导出。仅较早八组旧评分未绑定配套的 `occupancy.yaml`。本次根据各组留存文件的原始字节事后固定 SHA-256，核对地图原点、分辨率和 PGM 引用。摘要仅能识别固定之后的修改，不证明此前文件未变。任何一组核对失败，整批停止写出。若更换样本，先复核评分、仿真配置、终态与 AC，再更新 HTML 选项、raw.js 中的 SHA-256 和独立测试期望。末尾未配对帧只作终态说明。全部试次均未通过全园覆盖。

- 3.0.6 的 cycle30、cycle32 返航余量不足，途中停止。cycle31 充电期间缺少关键回执。cycle33 三次补能后分别新增 924、1、0 格。点击「仅 +1 格」进入第二轮 1405 号帧，下一轮返航时的地图更新不计入续扫。
- 3.0.4 的 cycle26、cycle27 分别沿用种子 3197、143。两次开发复测各充电两轮，首轮新增 1,326、1,307 格，次轮均无增量，回桩停止。
- 3.0.0 的 cycle16、cycle17、cycle19 各充电两次、有效续扫一次。cycle18 补能时回执缺失，atlas10、atlas11 探索受阻。旧版六个回放数据文件保持原始字节。

- 栅格按 PGM 上到下排列。整数除以 3 取整为连续格数，余数 0、1、2 对应未知、空闲、占据。每格 0.1 米，原点是相对起点的左下角。仅作终局底图。
- trace 数组下标为序号 i，时间为 (i + 1) / 10 秒。列顺序为相对 X、Y 毫米，航向毫弧度，阶段索引，万分比电量，百分之一安，触点，近访格，规划次数，前后回波数，有效深度像素，已知格，当前目标 X、Y 厘米。仅 3.0.6 追加可用前后回波数、深度采样数，来源依次为 `nf_usable`、`nr_usable`、`depth_sampled`，保留原始计数。`sources` 前两项为 PGM 和轨迹 SHA-256，3.0.6 第三项为配套 YAML SHA-256。无估计时前三列为空。控制决策不读取评分真值。
- cycles 依次给出中断、正电流、再出发、回到暂停点的帧序号和续扫新增近访格。只核算重新探索后的区间。终止时的最后一个端侧触点值和稍后独立判定的停桩结果分开显示。
