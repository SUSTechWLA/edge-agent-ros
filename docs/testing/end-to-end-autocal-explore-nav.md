# 异构 ROS 控制适配层（`edge_adapter_wheeled`）与全自然语言三阶段自主闭环验收报告

- **关联规格**：[SDD-067](../specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md)
- **适配层入口**：[`ros_adapter/`](../../ros_adapter/README.md) · [`ros_adapter/contract.py`](../../ros_adapter/contract.py) · [`ros_adapter/edge_adapter_wheeled/`](../../ros_adapter/edge_adapter_wheeled/adapter.py)
- **分层 Compose 入口**：[`compose/calibration-ros-adapter.yaml`](../../compose/calibration-ros-adapter.yaml)（阶段一标定监控） · [`compose/ros-adapter-wheeled.yaml`](../../compose/ros-adapter-wheeled.yaml)（阶段二探索与阶段三语言导航控制适配）
- **归档运行号**：`sdd067-autocal-explore-nav-20261128`
- **验证环境**：Windows 11 + Docker Linux 容器（ROS 2 Jazzy + Gazebo Harmonic），`edge_adapter_wheeled` 绑定 `LingAo (NVIDIA Jetson Orin NX Super 16GB)` 已核验底盘画像 `aea5049dc75e34a6acc03634016a89a01821bf3d4b683085afd1efd790386836`，模型路由采用本地 `ollama/qwen3:4b-instruct`（阶段一闭环标定）与 `ollama/deepseek-flash`（阶段二探索与阶段三口语多步导航）。

---

## 1. 实验目标与整体链路

为保障机器人长程自主运行与实车交付，本次验证将底层 ROS 控制提炼为标准化异构适配层 `ros_adapter`（首个示范实例 `edge_adapter_wheeled`，并同步提供四足、多旋翼无人机、机械臂、人形四类异构 `EmbodimentManifest` 模板），随后在隔离 Gazebo 仿真中**全程通过自然语言下发指令**，不改写静态地图配置、不人工预设航点，连续验证三大基础能力闭环：

1. **阶段一（自动标定）**：自然语言触发固定四孔靶板自主换位多视角采集（RGB + 前向俯仰 `40°` Livox MID-360），完成外参标定、独立留出姿态核验与 SDF 安装真值比对，导出不可变 `calibration_id`。
2. **阶段二（空白地图自主探索与语义扫描）**：移除预置 `campus-seed` 底图，从 **100% 未知空白栅格（`EMPTY_MAP`，`known = 0`）** 起步，注入阶段一核验产出的 `calibration_id`，由自然语言触发前沿探索、实时激光无遮挡视线 + RGB-D 路牌多视角确认，自动回撤至安全门厅驻车点并原子发布带标定溯源的语义占据地图。
3. **阶段三（自然语言理解与导航）**：
   - **3A（刚扫新图零重启接力与安全边界）**：不重启任何容器，直接在阶段二刚发布的动态地图上连续下发口语化多站往返自然语言指令，以及重名歧义、未知地点的 `0.00 m` 零误动作拦截验证。
   - **3B（全园区自由口语多步规划与多视角导播录制）**：在大型校园站下发带到达后状态汇报的自由口语复合指令，验证 LLM 多步工具拆解（`navigate_survey_place` × 2 + `status`）、底盘适配层遥测与 `PromoStudio` 自动成片。

---

## 2. 三阶段 Gazebo 自然语言闭环实测结果

### 阶段一：自然语言多视角四孔板自动标定（`edge_adapter_wheeled` `attended_micro_motion`）

- **自然语言输入**：`请帮我自主标定当前传感器`
- **任务 ID / 规划模型**：`fixed-cal-dc38522c53194423` · `ollama/qwen3:4b-instruct`
- **执行与精度指标**：
  - 围绕固定四孔标定板自主规划并完成 **12 个视角采样**（`7` 组训练姿态 + `5` 组独立留出验证姿态），**11 次物理底盘换位**全部通过 `navigation.pose_witness` 独立世界位姿停稳见证（驻车线速度 `0.0 m/s`、到点位置误差 `25.8–31.9 mm`）。
  - **训练集 3D 孔心拟合误差**：RMS **`5.55 mm`**（`0.005549 m`），最大平面距离 `6.41 mm`。
  - **独立留出集（5 姿态）3D 孔心核验误差**：RMS **`10.83 mm`**（`0.010829 m <= 25 mm` 门限）。
  - **相对 Gazebo SDF 真实安装外参误差**：平移误差 **`7.72 mm`**（`0.007723 m <= 35 mm` 门限），旋转误差 **`0.0454°`**（`<= 1.5°` 门限），`within_limits = true`。
  - **产出核验标定身份**：`cal.rev.21d6d46e0124b5c10063eaa945d96130d42aa1edac215ab8def05c394036baef`。
  - **`edge_adapter_wheeled` 遥测**：`forwarded_commands = 10,975`，`watchdog_trips = 0`，`estop_trips = 0`，`stationary_verified = true`（`19` 帧零速确认）。
- **原始证据**：
  - [阶段一完整标定与物理换位证明](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-calibration-summary.json)
  - [外参空间发布回执](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-spatial-publication.json)
  - [Gazebo SDF 安装真值对照](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-mount-truth.json)
  - [阶段一 `edge_adapter_wheeled` 状态采样](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-adapter-status.txt)

### 阶段二：零预置空白地图自然语言自主探索与语义建图

- **自然语言输入**：`请你帮我把校园教学区自主探索扫描一遍，建立好语义地图`
- **任务 ID / 规划模型**：`ba8addfaaa6e43f59869e9434300cd12` · `ollama/deepseek-flash`
- **执行与建图指标**：
  - 初始状态确认为 `EMPTY_MAP`（目标教学区 `0 / 3,360` 已知栅格，无任何静态预置地图）。
  - 机器人经 `/edge/cmd_vel_raw -> edge_adapter_wheeled -> /cmd_vel` 自主穿过门廊扫描教学楼室内外前沿，目标教学区已知覆盖率达 **`3,293 / 3,360`（`98.01%`）**，全图累计扫描已知栅格 **`10,974` 格**；仅剩 `67` 格位于实心砖墙内部不可达，经驻车确认后按 `autonomous_skip_unreachable` 安全收敛并自动执行 `Return-to-Staging` 返回室内门厅高净空区，最终原子发布 `MAP_PUBLISHED`（修订摘要 `61b921d1d3993e153de9dd780cc1112674cfb7ea6e14cea7bfc27e13cc90cb46`）。
  - **标定溯源闭环**：发布地图 `manifest.json` 完整记录 `"calibration_id": "cal.rev.21d6d46e0124b5c10063eaa945d96130d42aa1edac215ab8def05c394036baef"`。
  - **实时多视角语义路牌确认**：`campus_semantic_signs.py` 结合实时 `/scan` 三束激光遮挡检验与 `/model/edge_rover/rgbd/camera_info` 视锥投影，在多视角长基线（`>= 0.18 m`）下将两处语义地标晋升为 `confirmed` 并生成可达入口位姿：
    - `教学楼门厅`（`poi-6b03e94e10ee2481`，`indoor`，入口 `[-0.95, -0.05, 3.07]`）
    - `教学楼门外北侧等候点`（`poi-1df18db7237caa69`，`outdoor`，入口 `[3.25, 0.65, 0.28]`）
- **原始证据**：
  - [空白探索发布的 `manifest.json`（含阶段一 `calibration_id` 与多视角语义观测链）](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json)
  - [空白探索发布的占据栅格 `occupancy.json`](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/occupancy.json)
  - [阶段二地图发布工作台实拍](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage2-blank-map-published.png)

### 阶段三：自然语言理解与导航（刚扫新图零重启接力 + 全园区口语多步巡航）

| 子场景 | 自然语言输入 | 任务 ID / 模型拆解 | Gazebo `/ground_truth` 独立核验结果 |
|---|---|---|---|
| **3A-1 新扫地图零重启多站往返** | `请先带我去教学楼门外北侧等候点看看，然后再回到教学楼门厅` | `efd25a9f0fee417f953d09d7c0e0a7a6` · `deepseek-flash` 自动拆解为 2 步 `navigate_survey_place`，直接绑定阶段二新扫地图 `ba8addfaaa6e43f59869e9434300cd12` | **`SUCCEEDED`**：穿门前往门外北侧等候点（`[3.25, 0.65]`）后再穿门返回教学楼门厅，终点世界真值 `[-0.9058, -0.0039, 3.1387]`（相对入口目标误差 **`6.38 cm <= 12 cm`**），驻车线速度 `0.0 m/s`；`edge_adapter_wheeled` 转发 `3,184` 帧指令，`watchdog_trips = 0`，`stationary_verified = true` |
| **3A-2 歧义别名零误动作拦截** | `麻烦去一下等候点` | `079b89e0ea914f5bb479d9bfffe141a2` · 命中 `教学楼门厅` 与 `教学楼门外北侧等候点` 共享别名 `等候点` | **`BLOCKED`**：起止世界真值均为 `[-0.9058, -0.0039, 3.1387]`，物理位移 **`0.0000 m`**，提示消歧候选 |
| **3A-3 未知地点零误动作拦截** | `带我去未探明的地下机房` | `6a212b69c5ff43c484d6ea78092ea420` · 未出现在已确认语义地图中 | **`BLOCKED`**：起止世界真值均为 `[-0.9058, -0.0039, 3.1387]`，物理位移 **`0.0000 m`** |
| **3B 全园区自由口语多步规划 + 导播录制** | `我想让你先去校园前广场转转，接着去校园前广场南侧露台看看，到地方后报告一下机器人当前位置` | `promo-video-t1` · `deepseek-flash` 自动拆解为 **3 步复合计划**：`step 1: navigate_survey_place("校园前广场")` → `step 2: navigate_survey_place("校园前广场南侧露台")` → `step 3: status()` | **`SUCCEEDED`（三步全绿）**：依次穿过门厅到达前广场（`[11.45, -0.01]`）与前广场南侧露台，终点世界真值 `[11.5626, -12.7258, -1.4985]`，速度 `0.0 m/s`；`edge_adapter_wheeled` 转发 `2,593` 帧指令，`watchdog_trips = 0`；`PromoStudio` 自动生成多视角宣传视频（`promo_exit_code = 0`） |

- **原始证据**：
  - [阶段二与阶段三综合验收记录 `campus-stages-summary.json`](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/campus-stages-summary.json)
  - [阶段 3A 刚扫新图多站往返抵达画面](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3a-fresh-map-multistop-arrived.png)
  - [阶段 3A 歧义/未知地点零位移拦截画面](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3a-boundary-blocked.png)
  - [阶段 3B 全园区自由口语多步巡航抵达画面](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3b-colloquial-llm-campus-arrived.png)
  - [多视角导播录制清单 `promo-manifest.json`](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/promo-manifest.json) · [演示视频 `autonomy-closed-loop-promo.mp4`](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/autonomy-closed-loop-promo.mp4)

---

## 3. 联合仿真中发现并根治的 7 个跨阶段工程 Bug

| 编号 | 暴露环节 | 根因定位 | 修复落点与回归覆盖 |
|---|---|---|---|
| **Bug 1** | 阶段一 → 阶段二标定溯源断层 | `exploration/site_config.py` 仅读取静态 JSON 中的 `calibration_id`，无法注入阶段一刚产出的已核验标定回执 | 支持 `EDGE_SURVEY_CALIBRATION_RECEIPT`（自动校验 `passed` / `revision`）与 `EDGE_SURVEY_CALIBRATION_ID` 注入；`tests/test_end_to_end_autonomy_loop.py` 覆盖 |
| **Bug 2** | 阶段二 → 阶段三新地图无法导航 | 自然语言触发 `survey_area` 时任务 ID 动态生成，与静态配置的 `navigation_map_id` 不一致，导致紧接的语言导航报“未找到唯一的已发布导航地图” | `Survey.publish()` 将新完成的 `survey` 地图持久化标记 `promoted_navigation_map = True`，优先作为活跃导航底图；`tests/test_end_to_end_autonomy_loop.py` 覆盖 |
| **Bug 3** | LLM 多步自然语言计划被 `Survey.poll` 拒绝 | `deepseek-flash` 对复合口语指令会生成 `step/1..k` 多步计划，而 `Survey.poll` 原先硬编码 `step == "1"` 且 `len(steps) == 1` | 支持 `step_num` `1..16`（`row_key = key if step_num == 1 else f"{key}.step.{step_num}"`）并按 `task_id` 聚合实时步骤状态；兼容 `survey_area` v1–v2 与 `navigate_survey_place` v1–v6 |
| **Bug 4** | 模型规划来源字段漏记 | `Survey.poll` 读取 `source.get("planner")`，而 `agent/service.py` 实际写入 `source.get("provider")`，导致真实 LLM 规划在会话中误标为 `local` | 修正为 `source.get("provider") or source.get("planner") or "local"`，真实记录 `ollama/deepseek-flash` |
| **Bug 5** | `compose/campus-core.yaml` 独立启动缺卷挂载 | 不叠加 `campus-long-horizon.yaml` 直接启动 `campus-core.yaml` 时，`console` 缺少 `./edge_contracts`（报 `ModuleNotFoundError`），`survey-readonly` 缺少 `./exploration` 与 `./navigation` 新代码挂载 | 在 `compose/campus-core.yaml` 补齐只读源码契约挂载，`docker compose config --quiet` 验证通过 |
| **Bug 6** | 多路牌交替观测冲刷滑动窗口导致确认退化 | 两块路牌同时可见时，`A, B, A, B` 交替到达绕过了仅比较上一条 `previous["label"]` 的去重，静止停顿期间填满 `[-94:]` 窗口并挤掉早期基线视角，使地标从 `confirmed` 退回 `proposed` | `Survey.update_semantic` 改为按同 `label` 最近一次入库位姿做空间基线去重（位移 `< 0.16 m` 不重复入窗），并允许同时间戳不同 `source_id` 共存 |
| **Bug 7** | 探索收尾贴门框驻车导致阶段三连续轨迹起步受阻 | `survey_area` 原用 `radius = 0.30 m` 选前沿点，小于 `LingAo` 外接圆 `0.393 m` 与连续轨迹 `0.55 m` 安全净距，探索结束时易停在门框边缘（净距 `0.48 m`），导致阶段三无法起步 | 统一探索包络 `explore_radius = radius + clearance_margin_m`（`0.85 m`，保持 `2.0 m` 门洞畅通同时避开墙角死区），并在 `MAP_PUBLISHED` 前自动执行 `Return-to-Staging` 回撤至高净空出发区 |

---

## 4. 复现命令与待实机验证项

```powershell
# 1. 运行异构 ROS 控制适配层与端到端闭环契约测试
.\scripts\project-python.ps1 tests/test_ros_control_adapter.py -v
.\scripts\project-python.ps1 tests/test_end_to_end_autonomy_loop.py -v

# 2. 运行仓库与规划器全量回归门禁
.\scripts\project-python.ps1 tests/system_suite.py --stages repository planner
node --test tests/map_semantic_workbench.test.mjs
```

- **已验证范围**：五类异构机体 `EmbodimentManifest` 与 `SafeHold` 状态机契约、`edge_adapter_wheeled` 底盘控制封装，以及隔离 Gazebo Harmonic 仿真下“自动标定 → 空白地图探索建图 → 口语自然语言多站导航与异常零位移拦截”全链路闭环。
- **待实机验证范围**：在实车 `LingAo + Jetson Orin NX Super 16GB`（`192.168.0.144`）现场物理环境下，按 `sh scripts/robot.sh observe` → `calibration_station.py --mode hardware` → 低速受控场地探索与语言导航顺序开展有人值守实车闭环验收。
