<div align="center">

# Edge Agent ROS (`v1.1.1`)

### Bridging Vision-Language Reasoning, Multi-Layer Semantic Costmaps, 3D Digital Twin Cockpit, and Verifiable Embodied Control on Real Robots

**自然语言任务规划 · 3D URDF 数字孪生驾驶舱与人机协同 · 六层交互式 ROAM 语义图谱 · 异构底盘与 SLAM 无关适配 · 实车自主闭环就绪**

[**ROAM 风格交互主页**](../project-page/index.html) · [**全景架构技术分享 Deck**](../architecture/team-sharing.html) · [**边缘端首次部署与自检 QA**](Edge-First-Deployment-and-Self-Test-Guide.md) · [**系统核心架构**](Architecture-and-DSH-Harness.md) · [**六层语义地图与 ROAM 对比**](Six-Layer-Semantic-Atlas-and-ROAM.md) · [**三阶段全自主闭环**](Three-Stage-Autonomy-Closed-Loop.md) · [**异构 ROS 与 SLAM 适配**](Heterogeneous-ROS-Adapter-and-SLAM.md) · [**云端智脑自修复与直接控车**](Cloud-Frontier-Brain-and-Direct-Control.md) · [**实车上车与工程规范**](Real-Robot-Field-Bringup-and-Governance.md)

</div>

---

## 一句话读懂本项目

**Edge Agent ROS** 是一套面向单机边缘计算单元（如 **NVIDIA Jetson Orin NX** / RK3588）的生产级具身智能机器人系统。它将 *Science Robotics* **ROAM（Robust Open-world Autonomous Mobility）** 的“**语义-空间解耦委托**”思想与 **dsh（DeepSeek Harness）/ Cordis** 的**可验证双轨运行时架构**深度融合：大模型仅负责高层拓扑推理与低频语义规则委托，高频几何避障、双帧在线消漂（`SLAM + RTK`）与连续停稳见证由确定性 C++20/ROS 2 内核与异构 `ros_adapter` 闭环执行，既支持**室外无预建图在线滚动/GPS 导航**，也支持**室内外零先验空白探索与六层语义地图晋升**。

![Edge Agent ROS 核心架构全景](../architecture/core-architecture.png)

---

## 核心定量指标（`v1.1.1` 实测基线）

| 自主能力维度 | 实测任务场景 | 关键定量结果 | 可复查原始证据 |
|---|---|---|---|
| **实机 3D 驾驶舱与 C++20 稳态感知（`SDD-071`）** | Orin NX 实机双 Mid-360 + D435 四层静止去抖与 3D URDF 驾驶舱渲染 | 滤噪 **`0.42 ms`**、栅格 **`85 µs`**（`10.1 Hz`）；`/scan` 闪烁 **`-95.0%`**，地图闪烁 **`-94.6%`**；激光真彩 **`2,759`** 点逐点匹配 | [1440×900 3D 驾驶舱真彩](../../artifacts/verification/monitor-desktop-20261130/desktop-1440x900.png) · [SDD-071 规格](../specs/SDD-071-interactive-digital-twin-cockpit-and-uncalibrated-local-fusion.md) |
| **人机协同中心与任务暂停锁车（`SDD-072/073`）** | Orin NX 实机标定倾角 SVG 指引、自由文本问答与运行中一键暂停锁车 | 跨页签提醒条/语音/SVG 抽屉 `0` 报错，审计事件完整归档；暂停即时锁车保留已完成样本并静默提醒 | [SDD-072 规格](../specs/SDD-072-universal-human-in-the-loop-interaction.md) · [SDD-073 规格](../specs/SDD-073-task-pause-and-resume.md) |
| **阶段一：传感器移动自标定** | 本地 `Qwen3` 驱动灵遨差速车围绕四孔板自主换位 8 次、去重求解并留出核验 | 留出孔心 **RMS `5.80 mm`**；相对安装真值误差 **`5.25 mm / 0.132°`** | [Gazebo 自标定回执](../../artifacts/verification/sdd061-roam-autocal-20261127/summary.json) · [阶段一汇总](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage1-calibration-summary.json) |
| **阶段二：空白地图前沿探索** | 零先验启动 `survey_area` v2，自主前沿探索 + 多视角语义地标确认 + 发布标准地图 | 自动剔除单帧伪影，固化 `map.pgm` + `manifest.json` + 多视角确认地标 | [已发布空白探索地图](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/published-blank-map/manifest.json) · [探索成图画面](../../artifacts/verification/sdd067-autocal-explore-nav-20261128/stage2-blank-map-published.png) |
| **阶段三：超长程跨地形接力** | 园区多站连续指令（门厅 → 广场 → 西草坪 → 林带砾石口…）单次不重启接力 | 连续自主行驶 **`414.61 m`**，跨草坪/步道/门廊全段零碰撞到达 | [长程巡航宣传片](../../artifacts/verification/sdd064-campus-long-horizon-20261127/campus-long-horizon-showcase.mp4) · [世界真值核验](../../artifacts/verification/sdd064-campus-long-horizon-20261127/truth-witness-final.json) |
| **LLM 拓扑绕楼与跑圈巡检** | 「顺时针绕教学楼一圈回室内门厅」与「逆时针绕八道运动场跑一圈」 | 绕楼 **`185.82 m`**（终点真值误差 **`0.111 m`**）；跑圈 **`435.83 m`**（消除 `8.89 m` 漂移，消漂率 **`97.5%`**） | [绕教学楼宣传片](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/teaching-loop-showcase.mp4) · [运动场跑圈宣传片](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/stadium-loop-showcase.mp4) |
| **物理安全单调否决边界** | 断头路建筑环绕、偏离路网野地 GPS、轮式底盘遇楼梯台阶 | **`0.00 m` 零误动作安全拦截**，前端 `#boundary-panel` 即时解释受阻原因 | [断环零动作截图](../../artifacts/verification/sdd066-llm-topological-patrol-20261127/01-deadend-tower-boundary.png) · [轮式台阶硬否决](../../artifacts/verification/sdd068-six-map-workbench-20261128/04a-map-roam-steppable-wheeled-veto.png) |
| **实车硬件闭环就绪（`SDD-069`）** | `LingAo 4WD + Jetson Orin NX` 6 节点 ROS 2 容器闭环预演（`base_foot` + 双 MID-360 切片） | `graph_inspector` 预检通过，跨出旧 `4 m` 限制闭环输出 `41` 帧 `/cmd_vel` 并停稳 `SUCCEEDED` | [6 节点实车预演回执](../../artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/rehearsal-summary.json) · [C++ 停稳契约](../../artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/navigation-contract.json) |

---

## 新一代 3D 数字孪生驾驶舱与人机协同 UI（`#monitor` · `SDD-071` ~ `073`）

主观测台（`:8765/#monitor`）已全面升级为零构建原生 **3D URDF 数字孪生驾驶舱**：一屏整合精确建模的灵遨四驱本体、6 处可点击拖拽的传感器实时浮窗（RGB/深度/高密 Mid-360 3D 点云/RTK/IMU/底盘）、三模式点云着色（相机真彩优先 / 传感器来源 / RViz 20 段高程）、统一规划路径与 ROAM 扫掠走廊叠加、跨页签语音/SVG 人机协同抽屉（`SDD-072`）、全视图一键暂停锁车恢复（`SDD-073`）以及按需隔离的独立 `#calibration` 标定页签：

| 3D 驾驶舱 · 相机真彩投色与空间语义标签（1440×900） | 3D 驾驶舱 · 传感器来源着色（双 Mid-360 + D435） |
|---|---|
| ![3D 驾驶舱相机真彩投色](../../artifacts/verification/monitor-desktop-20261130/desktop-1440x900.png) | ![3D 驾驶舱传感器来源着色](../../artifacts/verification/monitor-desktop-20261130/desktop-source-1440x900.png) |
| **URDF 车体 + 6 传感器热点 + 四向净空 + 同帧 RGB 预览** | **同帧几何无缝切换着色，配合 C++20 `-O3` 静止闪烁 `-95%`** |

---

## 视觉速览：六层交互式语义地图工作台（`#six-map-deck`）

不同于仅有一张黑白占据栅格的传统 ROS `rviz` 界面，本系统在 Web 任务台（`:8765` / `:8910`）内建了 **6 层语义-几何联动地图**，每一层均可鼠标悬停探针拾取、切换形态越障门限或点击下发拓扑环绕指令：

| ① 二维占据与车体净距探针 | ② 多视角核验语义地标图 |
|---|---|
| ![二维占据与净距探针](../../artifacts/verification/sdd068-six-map-workbench-20261128/01-map-occupancy-clearance-probe.png) | ![多视角核验语义地标图](../../artifacts/verification/sdd068-six-map-workbench-20261128/02-map-multiview-semantic-landmarks.png) |
| **实时激光射线投射 + 鼠标任意点障碍净距拾取** | **跨视点基线夹角核验（`confirmed` vs `candidate`）防单帧幻觉** |

| ③ 安全膨胀包络与外参标定溯源 | ④ ROAM 四通道：轮式台阶否决 vs 四足准入 |
|---|---|
| ![安全包络与标定溯源](../../artifacts/verification/sdd068-six-map-workbench-20261128/03-map-safety-envelope-provenance.png) | ![四足台阶准入对比](../../artifacts/verification/sdd068-six-map-workbench-20261128/04b-map-roam-steppable-quadruped-admitted.png) |
| **底盘半径膨胀硬禁区 + 外参标定 SHA/RMS 溯源徽章** | **同一 `steppable` 台阶层：轮式硬拦截 vs 四足绿松石走廊放行** |

| ⑤ 真彩正射底图与局部 3D RGB-D 点云 | ⑥ 室内外拓扑路网与建筑有向环绕 |
|---|---|
| ![局部 3D RGB-D 点云](../../artifacts/verification/sdd068-six-map-workbench-20261128/05b-map-local-3d-rgbd-pointcloud.png) | ![拓扑路网建筑环绕](../../artifacts/verification/sdd068-six-map-workbench-20261128/06-map-topology-building-loop.png) |
| **室外航拍正射对齐 + 室内外机载真彩三维点云旋转检视** | **点击建筑一键生成顺/逆时针闭合环路（`\|ΣΔθ\| ≥ 315°`）** |

---

## Wiki 章节导航

1. **[系统核心架构与 DSH 双轨运行时](Architecture-and-DSH-Harness.md)**：深入理解 `Plugin / Service / Tool` 三元解耦、`SoftRuntime` vs `Physical Lease`、`Post-Execute Witness` 后置独立见证与四个互不越权的状态所有者。
2. **[六层交互式语义图谱与 ROAM 论文深度对比](Six-Layer-Semantic-Atlas-and-ROAM.md)**：为什么 ROAM 原论文在野外无需预建图？为什么室内外一体化机器人采用“三级渐进地图策略”？详解四通道代价数学公式与多视角语义晋升机制。
3. **[三阶段全自然语言自主闭环实录](Three-Stage-Autonomy-Closed-Loop.md)**：从传感器移动自标定、空白场地探索建图到口语化园区长程与拓扑环绕巡检的完整复现指南。
4. **[异构机器人 ROS 控制适配层与 SLAM 无关架构](Heterogeneous-ROS-Adapter-and-SLAM.md)**：`BaseRosControlAdapter`（五类本体形态）、`SafeHoldStateMachine`、`BaseSlamAdapter`（`FAST-LIVO2 / LIO-SAM / RTAB-Map / slam_toolbox` 零侵入切换）与 `graph_inspector` 在线自省。
5. **[云端前沿大模型协同：受阻自修复与有界直接控制护盾](Cloud-Frontier-Brain-and-Direct-Control.md)**：原生接入 Claude、GPT-Astra、Gemini 与 DeepSeek；当边缘端遇到瓶颈时自动升级云端智脑自修复，并通过 `20 Hz` `SafetyShield` + `Move-Settle-Think` 微步脉冲支持慢速前沿模型安全直接控车。
6. **[实车上车指南、分支版本 Tag 治理与多 AI 开发规范](Real-Robot-Field-Bringup-and-Governance.md)**：`LingAo 4WD + Jetson Orin NX`（ROS 2 Humble）一键上车清单、遥控器 `:7070` 仲裁安全链、`v1.0.0` 大版本 Tag 规范以及面向团队所有 AI Agent 的工程硬红线。
