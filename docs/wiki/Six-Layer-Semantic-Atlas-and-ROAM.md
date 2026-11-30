# 六层交互式语义图谱与 ROAM 论文深度对比

[返回 Wiki 首页](Home.md) · [架构总览](Architecture-and-DSH-Harness.md) · [六层交互地图规格 (`SDD-068`)](../specs/SDD-068-six-layer-interactive-map-workbench.md)

---

## 一、向 *ROAM*（ETH Zurich RSL & Apple, *Science Robotics*）致敬与工程演进

ROAM 论文（*Bridging vision-language reasoning and learned control for legged navigation in the wild*）揭示了具身移动领域的一条黄金定律：

> **大模型绝不应直接输出高频运动指令或图像像素轨迹，而应作为低频（`0.1 Hz`）“常识语义顾问”，将人类语言与场景规则委托为多层可通行代价图（`risk / steppable / preferred`），再交由高频几何规划与控制层执行。**

在此核心共识之上，**Edge Agent ROS (`v1.0.0`)** 针对**室内无 GPS 场景、跨本体复用（轮式/四足/无人机）与生产级可追溯性**完成了三项关键演进：

| 对比维度 | ROAM 原论文系统（ANYmal D 野外导航） | Edge Agent ROS (`v1.0.0`) |
|---|---|---|
| **全局先验与室内外覆盖** | 依赖室外卫星正射图 + OpenRouteService 粗路点 + RTK-GNSS，主要面向开阔野外，不涉及无 GPS 陌生建筑内部建图 | **三级渐进地图架构**：① 室外支持与 ROAM 相同的**零预建图 GPS/滚动窗口直航**；② 陌生室内支持**空白地图自主前沿探索**；③ 探索结果自动晋升为**多视角核验语义与拓扑图谱** |
| **跨本体越障解耦** | 专为四足机器人 RL 步态控制器训练定制 | **同一份四通道语义代价契约（`edge_contracts/semantic_costmap.py`）跨本体解耦**：同一台阶区域（`steppable`）对 `LingAo` 轮式自动硬否决，对 `Unitree Go1` 四足自动准入 |
| **高层空间关系推理** | 人工在卫星 GUI 上点选目标点，VLM 仅负责局部地面材质打分与路牌触发 | 支持**纯自然语言拓扑环路推理**（如“顺时针绕教学楼转一圈再回室内门厅”），经 `\|ΣΔθ\| ≥ 315°` 有向环绕角校验与断环零误动作拦截 |
| **SLAM 与硬件解耦** | 深度绑定 ANYmal 机载 Graph-MSF + Velodyne + 6 路 RealSense | **`BaseSlamAdapter` + `BaseRosControlAdapter` 标准清单解耦**：上层对 `FAST-LIVO2`、`LIO-SAM`、`RTAB-Map`、`slam_toolbox` 完全无感，室内断 GPS 平滑切换 `INDOOR_ODOM_HOLD` |
| **执行安全与事后审计** | 研究原型日志记录 | **DSH 双轨 Harness + C++20 独立停稳见证 + 六层可交互溯源地图**，每一次拦截、降级与外参标定均可按 `operation_id` 追查原件 |

---

## 二、回答核心问题：机器人必须提前建立语义地图才能导航吗？

**不需要强制预建图！** 本系统按现场条件自动匹配 **三级渐进式地图策略**：

1. **Tier 0 · 零预建图在线滚动窗口模式（`live-rolling-window`，对标 ROAM 野外模式）**
   - **适用场景**：室外园区、广场、道路或临时进场，仅有实时激光/点云里程计与可选 RTK-GNSS。
   - **工作方式**：开启 `allow_mapless_navigation: true`（`compose/hardware-autonomy.yaml` 默认启用），直接下发局部坐标或 `经纬度: lat, lon`，机器人在随车移动的 `24 m × 24 m` 实时滚动栅格上边感知避障边向目标推进。
2. **Tier 1 · 零先验在线前沿探索模式（`survey_area` v2）**
   - **适用场景**：第一次进入完全没有卫星图和 CAD 图的室内大厅、走廊或地下空间。
   - **工作方式**：一句「自主探索当前区域并发布地图」，机器人自动寻找未知边界（Frontiers），并对检测到的门牌、出口、设备执行跨视角基线核验。
3. **Tier 2 · 持久化语义-拓扑先验图谱（Promoted Semantic Atlas）**
   - **提前建图的核心收益**：在无 GPS 室内实现**零探索开销直达语义房间**（“去西侧实验室门口”）、支持**跨建筑全局最优绕行**（避免钻入长死胡同再折返）、以及支持“**顺时针绕楼一圈**”等**全局闭合拓扑指令**。

---

## 三、六层交互式地图图谱逐层拆解（`#six-map-deck`）

### 第 ① 层：二维占据栅格与车体净距探针（Occupancy & Clearance Probe）
![第1层 占据栅格与净距探针](../../artifacts/verification/sdd068-six-map-workbench-20261128/01-map-occupancy-clearance-probe.png)
- **空间范围**：局部滚动窗口（实车默认 `24 m × 24 m`，`0.10 m/cell`）或探索累计全局栅格。
- **交互能力**：实时绘制激光/双 MID-360 切片射线束与自由空间，鼠标移至任意栅格即可读取精确世界坐标 `(x, y)` 与距最近硬障碍物的欧氏净距 `clearance_m`。

### 第 ② 层：多视角核验语义地标与入口位姿图（Multi-View Verified Landmarks）
![第2层 多视角语义地标图](../../artifacts/verification/sdd068-six-map-workbench-20261128/02-map-multiview-semantic-landmarks.png)
- **如何建立语义？（拒绝单帧幻觉）**：前端检测器/VLM 提出语义候选后，必须在不同观测位姿满足**多帧命中次数与观测视角基线夹角门限（Multi-View Parallax Verification）**，才会从虚线琥珀色 `candidate` 晋升为实心青色 `confirmed` 地标，并计算门洞法向生成安全的入口停靠位姿（`standoff pose`）。

### 第 ③ 层：膨胀安全包络与传感器标定溯源层（Safety Envelope & Calibration Provenance）
![第3层 安全包络与标定溯源](../../artifacts/verification/sdd068-six-map-workbench-20261128/03-map-safety-envelope-provenance.png)
- **物理含义**：展示按车体包络半径膨胀后的硬禁行红区、缓冲黄区与安全绿区，并绑定当前生效的传感器外参标定摘要（标定留出 `RMS`、样本哈希与时间戳），一眼区分“路线偏了是因为规划问题还是外参未标定”。

### 第 ④ 层：ROAM 四通道语义代价与轮/足越障切换（4-Channel ROAM Costmap）

| `LingAo` 四驱轮式：台阶硬否决（`BLOCKED`） | `Unitree Go1` 四足：台阶准入通行（`ADMITTED`） |
|---|---|
| ![轮式台阶硬否决](../../artifacts/verification/sdd068-six-map-workbench-20261128/04a-map-roam-steppable-wheeled-veto.png) | ![四足台阶准入](../../artifacts/verification/sdd068-six-map-workbench-20261128/04b-map-roam-steppable-quadruped-admitted.png) |

四通道语义代价函数严格保证**物理不可通行障碍的单调硬否决（Monotonic Geometric Veto）**，绝不因模型给了高 `preferred` 分数而撞墙或冲下台阶：

```math
C_{\text{total}}(p) = \begin{cases}
+\infty, & \text{if } O_{\text{geom}}(p) = \text{occupied} \;\lor\; \big(S_{\text{step}}(p) > 0 \land \neg \text{allow\_step}(M)\big) \\
C_{\text{base}}(p) + w_r R(p) + w_p \cdot \mathbb{I}[\text{has\_preferred}] \cdot \big(1 - P(p)\big), & \text{otherwise}
\end{cases}
```

且当语义层超过 `TTL` 未刷新时，规划器自动无感退回纯几何 `A*`（标记 `semantic_prior_stale`），确保通信或推理卡顿时底盘依然绝对安全。

### 第 ⑤ 层：真彩正射影像与局部 3D RGB-D 点云（Orthophoto & 3D PointCloud）

| 二维真彩正射与语义混叠 | 局部三维 RGB-D 真彩点云自由检视 |
|---|---|
| ![真彩正射混叠](../../artifacts/verification/sdd068-six-map-workbench-20261128/05a-map-orthophoto-blend.png) | ![局部3D点云](../../artifacts/verification/sdd068-six-map-workbench-20261128/05b-map-local-3d-rgbd-pointcloud.png) |

- **全局 vs 局部职责清晰**：局部窗口高帧率渲染机载 RGB-D 真彩三维点云供操作员核查门框高度与低矮障碍；全局持久化三维点云则交由 `FAST-LIVO2` / `RTAB-Map` 等后端按标准 `PointCloud2` / PCD 扫描保存，Agent 无需感知底层 SLAM 实现细节。

### 第 ⑥ 层：室内外统一拓扑路网与建筑环绕图（Topological Walk Graph & Loop Patrol）
![第6层 拓扑路网与建筑环绕](../../artifacts/verification/sdd068-six-map-workbench-20261128/06-map-topology-building-loop.png)
- **交互能力**：可视化展示室内走廊、出入口门廊与室外校园步道的连通图（`walk_graph`）及建筑物多边形（`structures`）。点击任意建筑即可预览顺时针/逆时针环绕有向边，若该建筑处于死胡同断环区域则直接高亮拦截原因。

继续阅读下一章：**[三阶段全自然语言自主闭环实录 →](Three-Stage-Autonomy-Closed-Loop.md)**
