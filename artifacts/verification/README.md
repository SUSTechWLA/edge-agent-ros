# 独立验收运行记录

每次运行 `scripts/verify.ps1` 都在这里建立一个运行号目录，保存本轮任务、轨迹、容器日志和验收结果。复盘时先打开该次的 `result.json`（若运行中断可能缺失），再按任务或操作 ID 查同目录的现场文件。

| 要查什么 | 路径 |
|---|---|
| `v1.0.0` / SDD-069 实车自主就绪（LingAo + Orin NX）、SLAM 无关适配与 6 节点 ROS 2 容器闭环预演 | [6 节点实车拓扑闭环预演汇总](sdd069-hardware-autonomy-readiness-20261129/rehearsal-summary.json) · [板端 C++ 运动停稳与重启对账契约](sdd069-hardware-autonomy-readiness-20261129/navigation-contract.json) · [SDD-069 规格说明](../../docs/specs/SDD-069-hardware-autonomy-readiness-and-slam-agnostic-adapter.md) |
| SDD-068 六种多模态地图（占据栅格 / 多视角语义 / 安全包络溯源 / ROAM 四通道轮足切换 / 真彩正射点云 / 拓扑环绕）前端直观交互实测 | [浏览器交互核验记录](sdd068-six-map-workbench-20261128/browser-verification.json) · [① 占据净距探针](sdd068-six-map-workbench-20261128/01-map-occupancy-clearance-probe.png) · [② 多视角视线扇区](sdd068-six-map-workbench-20261128/02-map-multiview-semantic-landmarks.png) · [③ 包络探针与标定溯源](sdd068-six-map-workbench-20261128/03-map-safety-envelope-provenance.png) · [④ 轮式 vs 四足越障切换](sdd068-six-map-workbench-20261128/04a-map-roam-steppable-wheeled-veto.png) · [⑥ 拓扑建筑环绕拾取](sdd068-six-map-workbench-20261128/06-map-topology-building-loop.png) |
| SDD-067 异构 ROS 控制适配层（`edge_adapter_wheeled`）封装下的“自动标定 → 空白地图探索建图 → 口语多站自然语言导航”全闭环 | [阶段一移动自标定汇总](sdd067-autocal-explore-nav-20261128/stage1-calibration-summary.json) · [阶段二空白探索发布地图](sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json) · [阶段二与三验收汇总](sdd067-autocal-explore-nav-20261128/campus-stages-summary.json) · [口语多步导航演示片](sdd067-autocal-explore-nav-20261128/autonomy-closed-loop-promo.mp4) · [端到端验收报告](../../docs/testing/end-to-end-autocal-explore-nav.md) |
| 双雷达相对相机的软件时间标定及配对拒绝 | [运动标靶与独立时差真值](soft-sync-20261125/moving.json) · [静止负对照](soft-sync-20261125/static.json) · [工作台画面](soft-sync-20261125/moving-task.png) |
| Agent 在静止 Gazebo 工位举板标定双雷达，同一识别工具查询校园标牌 | [任务与工具决策](autocalibration-20261125/agent-decisions.json) · [同帧两类检测](autocalibration-20261125/target-detection.png) · [原始样本与外参](autocalibration-20261125/run-04/recordings.zip) · [安装真值对比](autocalibration-20261125/run-04/gazebo-truth.json) |
| 校园导航演示：从教学楼门厅到前广场南侧露台 | [精选前端实录](campus-long-navigation-20261124/campus-terrace-navigation.mp4) · [全校地图与实走轨迹](campus-long-navigation-20261124/global-arrival.png) · [独立世界位姿验收](campus-long-navigation-20261124/world.json) |
| 8910 日用任务台如何展示完整 TU Delft 校园、三维模型及教学楼任务 | [全校正射底图](campus-phase1-20261124/campus-global.png) · [全校三维](campus-phase1-20261124/campus-3d.png) · [浏览器实测与配准检查](campus-phase1-20261124/campus-atlas-verification.json) |
| 校园教学楼室内外地点导航，含往返、重名和未知地点四次自然语言提交 | [四条指令的原速验收录像](campus-phase1-20261124/campus-navigation.mp4) · [实测轨迹](campus-phase1-20261124/round-trip.png) · [任务验收](campus-phase1-20261124/verification.json) · [真值与 ROS 包](campus-phase1-20261124/gazebo-evidence.zip) |
| 一条巡检任务从中文下发、超时重试、在途 Agent 重启直至归位 | [带章节的录像](rover-long-mission/continuous-02/video/index.html) · [七站世界位姿审计](rover-long-mission/continuous-02/waypoint-audit.json) |
| 工作台上实际怎样提交中文；机器人如何依据地图自主选点 | [工作台只读任务操作](rover-console-recording/20261119T020956Z/console-position-task.mp4) · [探索与取消的两轮补充实验](commission-exploration/filmed-01/video/rover-exploration.mp4) |
| 车体回弹时的取消失败 | [第一次实测](20261117-031103-3a9cc1/cancel.json) |
| 修复后的四次取消及该轮综合结果 | [取消实测](20261117-031532-ae63c8/cancel.json) · [综合结果](20261117-031532-ae63c8/result.json) |
| 这两次运行的环境、判断标准和解释 | [联合验收报告](../../docs/v1/console-validation.md) |
| 校园模型、往返穿门、机体动作和三处激光测站 | [原始验收数据](unified-campus/final.json) · [读数方法与复测步骤](../../docs/testing/campus-robot-view.md) |
| 校园任务页能否展示机器人实际运动并核对停稳 | [独立真值往返](campus-mission-20261124/round-trip.json) · [浏览器的实时返程采样](campus-mission-20261124/live-return.json) · [桌面与窄屏浏览器验收](campus-mission-20261124/browser.json) · [运动中的画面](campus-mission-20261124/motion.png) |
| 校园任务的全局路线、局部规划和三维点云能否同步显示 | [运动中的画面](campus-task-routes-20261124/motion.png) · [局部三维](campus-task-routes-20261124/local-3d.png) · [浏览器逐帧核对](campus-task-routes-20261124/browser.json) · [独立 Gazebo 见证](campus-task-routes-20261124/simulation.json) · [XYZ 投影检测](campus-task-routes-20261124/xyz-render.json) |
| SDD-058 从空图探索、异常补扫、人工介入续跑及发布地图导航 | [前端实录](sdd058-office-20261124/office-exploration.mp4) · [章节](sdd058-office-20261124/chapters.json) · [独立 Gazebo 验收](sdd058-office-20261124/acceptance.json) · [发布地图](sdd058-office-20261124/map/manifest.json) |
| SDD-058 连续横穿后自行复查，以及持续堵塞保持停车 | [连续横穿录像](sdd058-dynamic-20261124/dynamic-crossing.mp4) · [持续堵塞录像](sdd058-dynamic-20261124/dynamic-blocked.mp4) · [独立 Gazebo 真值](sdd058-dynamic-20261124/acceptance.json) · [浏览器验收](sdd058-dynamic-20261124/browser-verification.json) |
| 校园教学楼内实际转弯、行人横穿续跑和连续阻塞停车 | [世界坐标与速度](campus-smooth-20261124/world-trajectory.png) · [独立计分](campus-smooth-20261124/trajectory-verification.json) · [逐次复查验收](campus-smooth-20261124/acceptance.json) · [横穿录像](campus-smooth-20261124/dynamic-crossing.mp4) · [堵塞录像](campus-smooth-20261124/dynamic-blocked.mp4) |
| 校园门厅连续通行、门边站人、横穿及持续堵塞 | [三场完整前端录像](campus-continuous-20261124/campus-navigation.mp4) · [实际路线、速度与净距](campus-continuous-20261124/world-trajectory-speed.png) · [可拖动局部地图实录画面](campus-continuous-20261124/local-3d.png) · [58 项独立验收及原始采样索引](campus-continuous-20261124/verification.json) |
| 四种机体的传感器、桥中断、自然语言诊断和场景重载 | [最终运行时的原始闭环记录](edge-field/campus-qualified.json) · [升级与现场验收](../../docs/testing/edge-field-readiness.md) |

完整运行留在生成它的机器上。要让同事通过 Git 复现一个判断，先检查所选文件是否含凭据、私人任务或设备信息，然后在本目录的 `.gitignore` 末尾逐文件加入 `!/<运行号>/<文件名>`，在报告里直接引用这个文件。精选原件和同一轮的其他日志共用运行号和路径。运行整套 `tests/system_suite.py` 的汇总、各阶段日志及夹具仍按该套件自身的运行号保存在 `.ci-results/system/runs/`。
