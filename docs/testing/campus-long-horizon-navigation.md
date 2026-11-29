# 大型校园长程多站 Agentic 导航、双模底盘语义代价与导播宣传录像验证报告（SDD-064）

本报告记录 [SDD-064](../specs/SDD-064-campus-long-horizon-agentic-navigation.md) 在代尔夫特理工大学（3DBAG / PDOK，`565 × 1,190 m`）Gazebo 真实物理世界中的超长距离、超长运行时间多站点 Agentic Navigation 闭环验收、前端异常与边界诊断核验，以及通用多视角导播录像插件（`task_recorder.promo_studio`）实录成片证据。

## 1. 验证环境与底盘构型

- **物理仿真栈**：`compose.yaml` + `compose/campus-dynamic.yaml` + `compose/campus-core.yaml` + [compose/campus-long-horizon.yaml](../../compose/campus-long-horizon.yaml)（隔离项目 `campus-long-sdd064`，`ROS_DOMAIN_ID=193`，`GZ_PARTITION=sdd058_campus_long01`）。
- **底盘运动学与安全包络**：采用深圳灵遨科技官方 **LingAo LAUGV-50C** 四轮差速底盘实机尺寸（[lingao-laugv50c-footprint.json](../../scene/campus_large/navigation/lingao-laugv50c-footprint.json)：外形 `702 × 495 × 315 mm`、轴距 `300 mm`、轮距 `440 mm`、离地间隙 `57 mm`、外接包络半径 `0.55 m`、越障门限 `min_steppable = 0.70`），同时保留 **Unitree Go1** 四足机器人扩展档案（[quadruped-go1-profile.json](../../scene/campus_large/navigation/quadruped-go1-profile.json)，`min_steppable = 0.35`）。
- **控制权威边界**：`survey-session` 与 `survey-readonly` 仅负责拓扑选路与走廊子图分段接力；速度输出、激光净距扫掠（`0.55 m`）、TTC 制动（`0.8 s`）与到点停稳证明（`0.055 m / 0.12 m + 300 ms` 静止）全程由 C++20 `edge_core` 与 `edge_gateway` 独占。

## 2. 单次启动连续超长程 Gazebo 实跑指标

独立世界真值见证记录见 [truth-witness-final.json](../../artifacts/verification/sdd064-campus-long-horizon-20261127/truth-witness-final.json) 与汇总收据 [summary.json](../../artifacts/verification/sdd064-campus-long-horizon-20261127/summary.json)：

| 指标 | 实测值 | 判据与说明 |
|---|---|---|
| 单次物理世界连续运行时间 | `3,206.90 s`（**`53.45 分钟`**，`sim_s: 1.328 → 3208.232`） | 全程未重启 `sim`、`core`、`gateway`、`perception` |
| 累计 Gazebo 世界真值里程 | **`414.612 m`**（`94,320` 个真值采样点） | 从室内教学楼门厅 `(0.00, 0.00)` 连续横跨西向主干道、运动场与西侧大草坪抵达林带西侧砾石道 `(-244.98, -109.96)` |
| 非地面物理碰撞次数 | **`0` 次**（`non_ground_contacts: []`） | 全程穿门、避障与 `2.8 m` 砾石窄道零擦碰 |
| 局部感知栅格滚动重锚次数 | **`52` 次**（`[-12.0, -12.0]` 平滑跟随至 `[-257.0, -119.9]`） | 验证 `perception/node.py` `rolling_grid:=true` 跨数百米恒定内存与重叠区投票保留 |
| 网关确定性动作追踪 | **`75` 个分段动作**（`<task_id>/leg/<k>/waypoint/1`） | 每段均经 `edge_core` 停稳证明后再激活下一 `≤ 17 m` 走廊子图 |
| 浏览器前端运行期错误 | **`0` 条**（`page_errors: []`） | 连续 `3,340` 帧 CDP 采集中零 JS 异常、零标签重叠 |

## 3. 分阶段任务与边界拦截实测

1. **任务边界零误动作拦截（`AC-3`）**
   - `sdd064-boundary-ambig`（自然语言：`前往等候点`）：触发 `ambiguous_place`，实走 `0.00 m`，前端 `#boundary-panel` 直观展示当前机体位姿/车速/底盘构型，并给出可一键改发的消歧指令（`前往教学楼门外北侧等候点`、`前往教学楼门厅`）。截图见 [01-boundary-zero-motion.png](../../artifacts/verification/sdd064-campus-long-horizon-20261127/01-boundary-zero-motion.png)。
   - `sdd064-boundary-unknown`（自然语言：`前往量子实验楼顶停机坪`）：触发 `unknown_place`，实走 `0.00 m`，上报超出已登记语义地图边界与处置建议。
2. **第一程：室内门厅至西向林荫道 7 站巡航与现场缺陷捕获（`campus-promo-01`）**
   - 清单见 [promo-manifest-part1.json](../../artifacts/verification/sdd064-campus-long-horizon-20261127/promo-manifest-part1.json)。从 `(0, 0)` 室内门厅穿门出发（局部三维穿门见 [02-doorway-local-3d.png](../../artifacts/verification/sdd064-campus-long-horizon-20261127/02-doorway-local-3d.png)），依次核验到达「校园前广场」`11.45 m`、「校园前广场南侧露台」`24.5 m`（ROAM 四模式与跟车视角见 [03-roam-admitted-follow.png](../../artifacts/verification/sdd064-campus-long-horizon-20261127/03-roam-admitted-follow.png)）、「院系南侧步道」`52.1 m`（三维数字孪生见 [04-campus-3d-twin.png](../../artifacts/verification/sdd064-campus-long-horizon-20261127/04-campus-3d-twin.png)）、「球场西向步道」`91.5 m`、「运动区林荫道」`137.4 m`、「运动场南绿地」`186.1 m`，累计里程计实走 **`264.96 m`**（`50` 个走廊接力段）。
   - 在接近第 7 站 `(-215.50, 11.62)` 触发动态走廊复查时，暴露出 `exploration/corridor_review.py` 硬编码校验旧 `office.fixture` 底盘 ID 导致拒绝 `lingao.laugv50c.4wd_diff_drive` 的真实工程 bug；系统按契约零碰撞安全刹停并在 `#boundary-panel` 如实上报 `corridor_blocked`。
3. **热升级修复与第二程：运动场入口 → 西侧草坪 → 林带砾石道闭环到达（`campus-promo-02`）**
   - 在保持 Gazebo 物理世界与 `core`/`gateway`/`perception` 连续运行的前提下，补充 `corridor_review.py` 多底盘轮廓表（`v1.5.0`）并消除拓扑节点终点零长度重复航段（`v1.7.0`），热重启无状态软插件容器。
   - 下发 `sdd064-west-gravel-tour-03`（`依次前往西侧草坪入口、西侧大草坪、林带西侧砾石口`），小车从运动场入口连续跨越铺装主路与 `2.8 m` 宽林带砾石道（`gravel`，`steppable = 0.88 >= 0.70`），历经 `22` 个走廊接力段、实走 **`138.84 m`**，3 个目标站点全部核验通过，最终停靠于 `(-244.984, -109.957)`（距目标 `(-245.0, -110.0)` 终点误差仅 **`0.046 m`**），状态进入 **`SUCCEEDED / ARRIVED`**，全程轨迹自起点至终点完整保留无截断。截图见 [05-gravel-loop-arrived.png](../../artifacts/verification/sdd064-campus-long-horizon-20261127/05-gravel-loop-arrived.png)，清单见 [promo-manifest-part2.json](../../artifacts/verification/sdd064-campus-long-horizon-20261127/promo-manifest-part2.json)。

## 4. 宣传视频与导播录像产物（`AC-6`）

由新增插件 [task_recorder/promo_studio.py](../../task_recorder/promo_studio.py) 与 [task_recorder/promo_director.cjs](../../task_recorder/promo_director.cjs) 自动导播录制并合成的全流程多视角宣传片已归档于：

- [campus-long-horizon-showcase.mp4](../../artifacts/verification/sdd064-campus-long-horizon-20261127/campus-long-horizon-showcase.mp4)：完整串联任务边界零误动作拦截、室内门厅局部三维穿门、ROAM 四通道语义图层实时切换、3DBAG 全校三维数字孪生、西向主干道 265 m 多站巡航及西翼砾石林道 `SUCCEEDED` 终点停稳全过程。

## 5. 复跑命令

```powershell
# 1. 单元与契约回归
./scripts/project-python.ps1 -m unittest -v tests/test_campus_long_horizon.py tests/test_promo_recorder.py tests/test_semantic_costmap.py tests/test_semantic_map_workbench.py
node --test tests/map_semantic_workbench.test.mjs tests/map_planar.test.mjs tests/map_spatial.test.mjs

# 2. 启动校园长程仿真站点并录制多视角宣传视频
docker compose -p campus-long-sdd064 -f compose.yaml -f compose/campus-dynamic.yaml -f compose/campus-core.yaml -f compose/campus-long-horizon.yaml up -d
./scripts/project-python.ps1 -m task_recorder.promo_studio record --url http://127.0.0.1:8912/exploration-mission.html --preset campus-tour --output-dir .ci-results/campus-promo
```
