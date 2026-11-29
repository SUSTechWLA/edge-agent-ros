# 三阶段全自然语言自主闭环：自标定 → 空白探索建图 → 口语化长程导航

[返回 Wiki 首页](Home.md) · [端到端闭环验收报告](../testing/end-to-end-autocal-explore-nav.md) · [全流程实录视频](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/autonomy-closed-loop-promo.mp4)

---

一台真正可落地的具身智能无人车，不能依赖工程师每次进场前手工量尺写外参、手工推车扫图、手工标航点坐标。**Edge Agent ROS (`v1.0.0`)** 将机器人的完整生命周期打通为**全自然语言驱动的三阶段闭环**：

```mermaid
flowchart LR
    S1["阶段一 · 传感器自动标定<br/>「请帮我标定当前传感器」<br/>8 视点换位 · RMS 5.80 mm"]
    S2["阶段二 · 空白地图自主探索<br/>「自主探索当前区域并发布地图」<br/>Frontier 搜索 + 多视角地标晋升"]
    S3["阶段三 · 口语长程与拓扑导航<br/>「顺时针绕教学楼一圈回门厅」<br/>ROAM 四通道 + RTK/SLAM 在线消漂"]

    S1 -->|"固化验证通过的外参"| S2
    S2 -->|"发布 map.pgm + 语义拓扑图谱"| S3
```

---

## 阶段一：移动四孔板闭环自动标定（`SDD-059` / `SDD-061` / `SDD-063`）

![标定与监控工作台](../../artifacts/verification/sdd063-semantic-map-ui-20261127/console-calibration-and-monitor.png)

- **自然语言入口**：`请帮我标定当前传感器`（无需输入任何关节角或坐标）。
- **核心机制**：
  1. 本地 `Qwen3` 模型消费带来源的语义场景切片（`semantic_scene`），调用 `plan_capture_views` v6 在 ROAM 安全走廊内规划覆盖远近与左右视差基线的候选观测位姿。
  2. 底盘经 `edge_adapter_wheeled` 平滑换位并由 `edge_core` 确认完全静止后，录制相机与双 Livox MID-360 同步点云帧。
  3. 自动去重求解外参（及可选相机内参/软件时钟偏移），并在**未参与拟合的独立留出样本（Holdout Set）**上核验四孔板圆心重投影误差。
- **Gazebo 闭环实测结果**：8 次自主换位全部一次停稳，留出集圆心 **RMS `5.80 mm`**，相对 SDF 物理安装真值平移误差 **`5.25 mm`**、旋转误差 **`0.132°`**。[查看实测摘要](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-calibration-summary.json)

---

## 阶段二：零先验空白地图自主探索与语义晋升（`SDD-058` / `SDD-067`）

![阶段二 空白地图自主探索与发布](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage2-blank-map-published.png)

- **自然语言入口**：`自主探索当前区域并发布地图`
- **核心机制**：
  1. 启动前自动调用 `/edge/survey/reset_mapping` 清空历史残余栅格，从纯空白状态出发。
  2. `exploration/frontier.py` 在累计占据图上提取未知前沿簇，结合车体净空与信息增益选择下一观测点。
  3. 行进途中同步收集语义观测候选，仅当跨视点基线夹角与命中次数达标时晋升为 `confirmed` 语义地标，最终原子化导出标准 `map.pgm`、`map.yaml`、`occupancy.json` 与 `manifest.json`。[查看发布清单](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json)

---

## 阶段三：新建地图多站巡访、口语化长程接力与拓扑绕圈（`SDD-064` – `SDD-067`）

| 空白探索新图多站连续导航到达 | 口语化园区大模型多站巡航到达 |
|---|---|
| ![新图多站到达](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3a-fresh-map-multistop-arrived.png) | ![口语化园区到达](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3b-colloquial-llm-campus-arrived.png) |

| 顺时针绕教学楼整圈重返无 GPS 门厅（`185.82 m`） | 逆时针绕八道运动场跑一圈（`435.83 m`） |
|---|---|
| ![绕教学楼闭环](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/04-teaching-loop-arrived.png) | ![运动场跑圈闭环](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/05-stadium-loop-arrived.png) |

- **超长程滚动子走廊接力**：面对 `400 m+` 跨区路线，系统不会一次性构建巨型稠密栅格，而是沿全局拓扑路径按滚动局部窗口分段生成四通道 ROAM 子走廊，单次不重启完成 **`414.61 m`** 连续巡航。
- **室内外无缝消漂交接**：室外段利用单天线 RTK 运动航向与位置观测平滑修正 `map -> odom`（消除 `8.89 m` 注入漂移，消漂率 **`97.5%`**）；进入教学楼门厅 GPS 遮挡区自动切换 `INDOOR_ODOM_HOLD`，实现 **`0.111 m`** 世界真值闭环归位。
- **零误动作安全边界**：遇到不存在的房间、偏离路网的野地经纬度或死胡同建筑环绕请求，系统在 `0.00 m` 位移处即时拦截并输出结构化诊断（见 [边界拦截截图](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage3a-boundary-blocked.png)）。

继续阅读下一章：**[异构机器人 ROS 控制适配层与 SLAM 无关架构 →](Heterogeneous-ROS-Adapter-and-SLAM.md)**
