# SDD-120 · XLeRobot 逐窗回放

[打开第 009 窗](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-9) · [高低位对照](https://sustechwla.github.io/edge-agent-ros/player/index.html#xl-004-low) · [SO-101 归档](https://sustechwla.github.io/edge-agent-ros/player/index.html#so-9)

默认时间轴展示 [SDD-119](sdd119-simulation-replay.md) 中 XLeRobot 的 216 次高位接近试验。每次从相应工件偏移独立初始化，使用几何逆解和右臂，左臂待机。单次物理时间 18.8 秒。图表展示每次落位偏差。第 163 和 209 窗并列最大，可重复点击“落位偏差最大”依次查看。

工位视角按 MuJoCo 状态重渲染。头部、腕部相机在条件 004、005、018、216 使用保留的仿真采样，其他窗口从机体状态和相机参数重渲染。画面为 10 fps，接触与关节来自对应的效果记录和动作回执。逐窗与 [432 行配对结果](../evidence/sdd119/xlerobot.csv) 的高位行核对，不使用 SO-101 电量和事件。原 72 小时调度通过独立标签打开。三组结果均为模拟器记录。

## 复核

运行 [站点构建](../site-src/README.md) 后执行以下命令。

~~~sh
node --test tests/site_contract.mjs
node tests/site_browser.cjs --all-windows
~~~

- 15 项静态检查通过，含所有视频摘要、帧数、编码、时长和独立的遥测数据。
- 浏览器逐一定位 216 段回放。在第 009 窗核对 1.80 秒、14.30 秒三个区域像素的变化，抬升时显示 54.47 mm，落位偏差为 1.0105 mm。旧链接 #window-9 直接打开 XLeRobot，原历史另用 #so-9。
- 1440、1024、390 和 320 像素视口，离线文件、片段缺失、服务器不支持定位和重试通过。无机体控制或训练权限。恢复 d9380bc 的站点和链接可撤回本次显示变化。
