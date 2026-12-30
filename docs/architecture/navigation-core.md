# 具身智能导航核心架构与模块实现全景（L4 → L0）

本页按五层结构介绍 Trek 的导航模块（覆盖 [`SDD-051`](../specs/SDD-051-unified-navigation.md)、[`SDD-058`](../specs/SDD-058-rover-indoor-mapping-navigation.md)、[`SDD-061`](../specs/SDD-061-semantic-costmap-corridor.md)、[`SDD-064`](../specs/SDD-064-campus-long-horizon-agentic-navigation.md)、[`SDD-065`](../specs/SDD-065-fastlivo2-rtk-semantic-map-fusion.md)、[`SDD-066`](../specs/SDD-066-llm-topological-loop-and-roam-patrol.md)、[`SDD-067`](../specs/SDD-067-ros-control-adapter-and-autonomous-closed-loop.md) 与 [`SDD-068`](../specs/SDD-068-six-layer-interactive-map-workbench.md)），说明系统如何将已支持的自然语言指令（自动标定、空白建图、单点前往、多站巡访、WGS84 经纬度下发、绕建筑顺/逆时针转一圈、园区全站点遍历）转化为经过物理安全见证的自主移动闭环。排查具体进程和阈值时，参阅[系统排障手册](system-study-and-troubleshooting.md)。

[空图探索与仿真选版](exploration-and-release.md)说明机器人如何选择未扫区域，以及如何给新实验选择已核验的构建。下图中的路网吸附和多站接力用于已有目标的导航。L2 向会话和规划层提供定位信息，L1 负责计算走廊。

![Trek 五层具身智能导航架构](navigation-architecture.svg)

---

## 1. 为什么采用「拓扑/语义 AI 推理 + 确定性走廊与物理权威」分层架构？

在百米至千米级室内外混合园区中，若直接让大语言模型输出 `(x, y)` 或 `(lat, lon)` 浮点轨迹点，必然面临三大工程失效：**穿墙切角幻觉**（不理解精细碰撞包络）、**忽略底盘越障能力**（轮式底盘驶入高路缘/台阶）以及**长程漂移失配**（室内外切换时里程计累积数米漂移）。

因此，本系统将导航栈严格拆分为职责正交的五层（`L4 → L0`）：

| 层级 | 核心职责 | 状态/安全所有者 | 源码核心模块 |
|---|---|---|---|
| **L4 意图与拓扑空间推理层** | 解析单点、多站、经纬度、环绕巡圈与区域遍历；调用 LLM 在统一拓扑场景图（`walk_graph + structures`）上输出节点 ID 序列，经 **DSH 有向环绕核验器**硬校验 | `agent` + `survey-readonly` (`sdd058.topology`) | [`agent/planning.py`](../../agent/planning.py) · [`navigation/topological_patrol.py`](../../navigation/topological_patrol.py) |
| **L3 长程会话与走廊接力层** | 将 `≤ 24` 个目标锚点沿可通行拓扑边切分为 `≤ 17 m` 子走廊段，结合实时 `T_map_odom` 动态投影子图，编排多站打卡、动态障碍驻车复查与零误动作边界上报 | `survey-session` + `corridor_review` | [`exploration/survey_session.py`](../../exploration/survey_session.py) · [`exploration/corridor_review.py`](../../exploration/corridor_review.py) |
| **L2 室内外双帧地图与定位层** | 离线由 `FAST-LIVO2` 彩色点云 + `/rtk/gngga` 构建 `map (ENU)` 栅格与语义层；在线实时解算 `T_map_odom` 消除长程漂移，卫星修正中断时保留已对齐变换；隔离非对称双 MID-360 职责 | `rtk-livo-bridge` + `perception` + `survey-maps` | [`perception/livo_map_builder.py`](../../perception/livo_map_builder.py) · [`perception/slam_gnss_bridge.py`](../../perception/slam_gnss_bridge.py) · [`perception/node.py`](../../perception/node.py) · [`edge_contracts/gnss_enu.py`](../../edge_contracts/gnss_enu.py) |
| **L1 ROAM 四通道语义走廊层** | 在 `0.10–0.15 m` 局部走廊子图上融合 `risk / traversable / preferred / steppable` 四通道代价，严格执行几何障碍一票否决、底盘形态 `min_steppable` 门禁与滚动激光 `observed_prefix` 截断 | `survey-route` (`sdd058.route`) | [`edge_contracts/semantic_costmap.py`](../../edge_contracts/semantic_costmap.py) · [`navigation/grid_corridor.py`](../../navigation/grid_corridor.py) · [`exploration/survey_route.py`](../../exploration/survey_route.py) |
| **L0 C++20 运动权威与异构 ROS 适配层** | `edge_core` + `edge_gateway` 独占运动委托账本、包络扫掠净距核验、TTC 制动与 `≤ 0.12 m + 3 帧` 静止证明；底层经 `ros_adapter`（首个示范实例 `edge_adapter_wheeled`）按 `EmbodimentManifest` 执行速度/加速度钳位、`250 ms` 断联 `SafeHold` 锁存与五类异构机体交接 | `edge_core` + `edge_gateway` (C++20) + `ros_adapter` | [`src/edge_core/`](../../src/edge_core/) · [`src/edge_gateway/`](../../src/edge_gateway/) · [`ros_adapter/`](../../ros_adapter/README.md) |

---

## 2. 坐标系链路与实车传感器对齐（`SDD-065`）

针对实车 **LingAo Vehicle-1**（机载计算单元为 **NVIDIA Jetson Orin NX Super 16GB**，外形 `467 × 329 × 190 mm`，`base_foot` 中心）的真实传感器拓扑，系统建立了四级坐标转换链：

```mermaid
flowchart LR
    WGS["WGS84 经纬度<br/>/rtk/gngga (单天线 JSON)"] -->|"lla_to_enu(origin_lla)"| MAP["map 全局地图系 (ENU)<br/>正东 +X · 正北 +Y · 天顶 +Z"]
    MAP <-->|"T_map_odom (SE2 低通平滑对齐)<br/>RTK_FIXED 更新 / 保持 INDOOR_ODOM_HOLD"| ODOM["odom 局部连续里程计系<br/>后端经适配器输出局部位姿"]
    ODOM -->|"TF / 刚体运动"| BASE["base_foot 车体坐标系<br/>4WD 差速包络 + 杆臂补偿 (-0.08m)"]
```

### 2.1 非对称双 Livox MID-360 与 D435 分工（[`perception/slam_gnss_bridge.py`](../../perception/slam_gnss_bridge.py)）
- **前向传感器组（`slam_eligible: true`）**：`front_mid360`（`192.168.123.210`，安装于 `(+0.215, 0.0, +0.200) m`，向下俯仰 `+40°`）与前向 `RealSense D435` 具有充分视场交叠，共同输入 `FAST-LIVO2` 生成紧耦合彩色点云与高频里程计，同时精细扫描车前近场路缘、台阶与坑洼（生成 `steppable` 通道）。
- **后向雷达（`obstacle_only: true`）**：`rear_mid360`（`192.168.123.211`，安装于 `(-0.170, +0.110, +0.250) m`，朝后 `yaw = 180°`）与前向相机/雷达**零视场重合**。系统在架构上严禁其进入全局点云建图，仅经外参变换并内缩 `5 cm` 安全裕度（`extrinsic_margin_m = 0.05`）合并入局部 `360°` 避障激光，彻底消除未精标后向雷达造成的全局地图重影。

### 2.2 单天线 RTK 航向解算与定位保持（[`edge_contracts/gnss_enu.py`](../../edge_contracts/gnss_enu.py)）
- 单天线 `/rtk/gngga` 在静止时仅提供位置、不提供航向角。`SingleAntennaRtkAligner` 仅采纳 `fix_quality == 4`（`RTK Fixed`）且 `HDOP ≤ 2.0` 的样本，扣除天线杆臂偏移后，在行驶轨迹跨度 `≥ 1.20 m` 时通过 2D SVD Procrustes 配准锁定初始偏航角与平移 `T_map_odom`。
- 已对齐后，局部控制持续读取 `odom`。有合格观测时更新 `T_map_odom`，丢失修正时保留已有对齐。浮动解（`fix_quality=5`）对应 `RTK_FLOAT_HOLD`，无有效解（例如 `0`）可进入 `INDOOR_ODOM_HOLD`。尚未初始化时不能据此假定全局位置已知。旧记录里的 `INDOOR_LIVO_HOLD` 是兼容名称。
- **定位状态无法单独证明机器人位于室内。** 树荫或高楼遮挡也会削弱卫星信号。核查 [GNSS 融合状态](../../edge_contracts/gnss_relocalization.py)、局部地图和运动观测后，再判断是否可继续。

---

## 3. 核心导航模块与执行流水线详解

```mermaid
sequenceDiagram
    participant U as 操作员 / Console
    participant A as Agent (planning.py)
    participant T as survey-readonly (topological_patrol)
    participant M as model-provider (deepseek-flash)
    participant S as survey-session (L3 走廊接力)
    participant R as survey-route (L1 ROAM A*)
    participant G as edge_core + edge_gateway (L0 C++)

    U->>A: 自然语言指令（如“顺时针绕教学楼转一圈再回门厅”）
    A->>S: 绑定 navigate_survey_place v5 (保留原 operation_id)
    S->>T: POST /topological-patrol (walk_graph + structures + min_steppable)
    T->>M: 结构化拓扑图摘要 + JSON Schema 约束
    M-->>T: ordered_nodes + winding + 中文 rationale
    T->>T: DSH 环绕核验 (连通性 + |ΣΔθ|≥315° + 有向面积符号)
    alt 环路断开或地形不可达
        T-->>S: state=blocked (topology_loop_disconnected)
        S-->>U: 0.00 m 零误动作拦截 + #boundary-panel 处置建议
    else 核验通过
        T-->>S: 已核验锚点序列 (≤24 站)
        loop 逐段滚动接力 (每段 ≤ 17 m)
            S->>S: 读取实时 T_map_odom，加载并旋转 0.10~0.15m 四通道 ROAM 子图
            S->>R: POST /route (published_subgrid + rolling_live_grid + semantic_layers)
            R-->>S: 满足单调安全铁律与 observed_prefix 的连续路径点
            S->>G: 派发连续路径委托 (op = task/leg/k)
            G-->>S: 包络扫掠跟踪 + TTC 防护 + 0.12m & 3帧静止回执
        end
        S-->>U: SUCCEEDED (完整轨迹、实走里程与消漂证据落盘)
    end
```

### 3.1 高层拓扑环路/遍历推理与 DSH 环绕核验（[`navigation/topological_patrol.py`](../../navigation/topological_patrol.py)）
- **支持意图**：
  1. `perimeter_loop`（外围闭环绕行）：识别“绕着…转一圈/跑一圈”“顺时针/逆时针绕…”等指令。
  2. `zone_coverage`（区域全站点覆盖）：识别“遍历巡检…所有站点”等指令，求解覆盖区域全部可达节点的低代价访问序列。
- **DSH 确定性几何环绕校验（`verify_topological_plan`）**：
  - 对候选序列自动沿 `steppable >= min_steppable` 子图展开最短可行边，拒绝任何虚构节点或断连跳变；
  - 提取不含折返柄的简单闭合环（`len(set(sub[:-1])) == len(sub) - 1`），计算相对建筑中心 `(cx, cy)` 的累积有向环绕角 $\sum \Delta\theta = \sum \operatorname{atan2}(\mathbf{v}_i \times \mathbf{v}_{i+1}, \mathbf{v}_i \cdot \mathbf{v}_{i+1})$ 与 Shoelace 有向面积 $A = \frac{1}{2}\sum (x_i y_{i+1} - x_{i+1} y_i)$；
  - 强制要求 $|\sum \Delta\theta| \ge 315^\circ$ 且 $|A| \ge 40\text{ m}^2$（杜绝在断头路上“原路去原路回”伪造 `0°` 假闭环），并核对顺时针（$\sum\Delta\theta < 0, A < 0$）与逆时针（$\sum\Delta\theta > 0, A > 0$）方向严格一致；
  - 未挂载大模型时自动启用**角度提升图最短环搜索（Angle-Lifted Dijkstra）**确定性求解器，零网络依赖仍保持完整环路规划能力。

### 3.2 ROAM 四通道单调语义代价与轮/足解耦（[`edge_contracts/semantic_costmap.py`](../../edge_contracts/semantic_costmap.py) & [`navigation/grid_corridor.py`](../../navigation/grid_corridor.py)）
- **四通道像素级语义层**：
  - `risk ∈ [0, 1]`（碰撞/环境风险，`≥ 0.85` 硬否决）、`traversable ∈ [0, 1]`（通行度，`< 0.25` 硬否决）、`preferred ∈ [0, 1]`（路面偏好，引导走铺装步道而非砾石边缘）、`steppable ∈ [0, 1]`（2.5D 台阶/路缘可越障度）。
- **底盘运动学形态参数化（`LOCOMOTION_PROFILES`）**：
  - `lingao_wheeled`（灵遨四轮差速，最小离地间隙 `57 mm`）：要求 `min_steppable = 0.70`，遇到台阶（`curb_step = 0.48`）在规划期即零误动作拦截并上报 `locomotion_terrain_boundary`。
  - `quadruped_legged`（如 Unitree Go1 四足机器人，抬腿越障 `~150 mm`）：仅需 `min_steppable = 0.35`，在完全相同的地图与上层代码中可合法通过路缘与缓阶。
- **单调安全铁律（`monotonic_cell_admitted`）**：任何几何占据或膨胀障碍格（`cells[i] > 49` 或不满足车身净距）无条件否决，任何语义高分绝不能覆盖物理障碍；当 `now_ns > valid_until_ns` 时语义层自动失效退回纯几何规划。

### 3.3 滚动感知窗口与超长程子走廊接力（[`perception/node.py`](../../perception/node.py) & [`exploration/survey_session.py`](../../exploration/survey_session.py)）
- **局部栅格平滑重锚（`Grid.recenter_if_needed`）**：传统固定原点栅格在机器人驶出 12 米后即越界失效。开启 `rolling: true` 后，局部 `24 m × 24 m`（`0.10 m`）栅格在车体偏离中心超过窗口跨度 `30%` 时按整格平移缓冲区并保留重叠区已知障碍证据，内存占用恒定 $O(1)$，支持无限距离行驶。
- **分段子走廊动态裁剪**：`survey-maps` 按需生成当前 `≤ 17 m` 航段包络盒的 `0.10–0.15 m` 四通道子图（LRU 缓存），`survey-route` 在 `allow_live_window=True` + `observed_prefix=True` 模式下用发布子图引导全局方向，同时将单次下发给 `edge_gateway` 的连续路径严格截断在实时激光已观测净空区内部。

---

## 4. 关键异常与任务边界零误动作矩阵

| 边界类型 (`boundary_kind`) | 触发条件 | 系统物理行为 | 前端 `#boundary-panel` 表现 |
|---|---|---|---|
| `topology_loop_disconnected` | 目标建筑周边仅有单侧/断头路或存在轮式不可越障台阶缺口，无法构成 `≥315°` 闭环 | **零速度输出**，立即 `BLOCKED` | 展示断环原因、建筑中心坐标与可闭环建筑/区域遍历替代指令按钮 |
| `locomotion_terrain_boundary` | 目标路线必经 `steppable < min_steppable` 路段（如轮式底盘遇台阶） | **零速度输出**，立即 `BLOCKED` | 提示当前底盘离地间隙与越障门限，说明切换四足 profile 的准入条件 |
| `gnss_off_network` | 下发的 WGS84 经纬度投射至 `map (ENU)` 后距最近可通行步道 `> 12.0 m` | **零速度输出**，严禁直线横穿楼宇/草坪 | 显示投射坐标与偏离距离，列出最近已核验语义地标快捷指令 |
| `localization_unaligned` | 开启强制全局对齐时，`RTK` 尚未完成 `1.2 m` 航向初始化且无室内先验初值 | **零速度输出**，等待定位收敛 | 提示当前定位状态（如 `UNALIGNED`）与收敛操作步骤 |
| `ambiguous_place` / `unknown_place` | 地点别名匹配多个候选（如“等候点”）或不在已发布地图中 | **零速度输出**，立即 `BLOCKED` | 渲染消歧候选按钮（一键重发）或提示先执行探索建图 |
| `dynamic_obstacle_hold` | 行进途中激光聚类检测到行人横穿或前方净距 `< 0.55 m` | **安全刹停**，进入 `RECHECKING_CLEARANCE` | 实时显示连续净空复查帧数，通道清空 `≥ 650 ms` 自动续跑 |

---

## 5. 校园大场景闭环实测指标汇总

| 验证规格 | 实跑任务与距离 | 核心技术验证点 | 实测结果与独立真值误差 |
|---|---|---|---|
| **SDD-058** | 教学楼室内门厅 ↔ 室外露台往返（`~22 m`）+ 行人横穿动态让行 | 连续路径跟踪、门口中心势场、动态行人刹停与净空复查续跑 | `SUCCEEDED`，终点真值误差 **`5.96 cm`**，零碰撞（[报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/campus-smooth-navigation.md)） |
| **SDD-064** | 全校 5 站跨地形超长程巡航（`414.61 m` / 单次不重启连续运行 `53.45 min`） | 滚动局部栅格、子走廊接力、铺装/砾石/街面四通道 `steppable`、前端实时跟车与 `PromoStudio` 录制 | `SUCCEEDED`，`77` 段走廊接力全部核验，终点真值误差 **`6.50 cm`**，零碰撞（[报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/campus-long-horizon-navigation.md)） |
| **SDD-065** | 室内无 GPS 门厅 → 室外广场 → WGS84 经纬度目标（`51.37 m`）+ 偏离路网 GPS 拦截 | `FAST-LIVO2 + 单天线 /rtk/gngga` 在线消漂、室内外切换、非对称双 MID-360 分工 | 偏离路网 GPS `0.00 m` 拦截；在线消除 `1.205 m` 注入漂移至 **`2.3 mm`** 定位精度，终点误差 **`0.115 m`**（[报告](../testing/fastlivo2-rtk-semantic-fusion.md)） |
| **SDD-066 (AC-3)** | 真实 `deepseek-flash`：顺时针绕教学楼 360° 整圈并返回室内门厅（`185.82 m`）+ 断头塔楼拦截 | LLM 拓扑图环路推理、DSH 有向环绕核验（`-360°`）、穿门返回无 GPS 室内切换 `INDOOR_LIVO_HOLD` | 断环塔楼 `0.00 m` 拦截；绕教学楼 `10/10` 站 `SUCCEEDED`，消除 `4.221 m` 漂移后回门厅世界真值误差 **`0.111 m`**（[报告](https://github.com/SUSTechWLA/edge-agent-ros/blob/6e752df19af74e3178c97cb280854e240b4d37f6/docs/testing/llm-topological-patrol.md)） |
| **SDD-066 (AC-4)** | 真实 `deepseek-flash`：逆时针绕八道运动场 400m 标准椭圆跑道一圈（`435.83 m`） | 大尺度设施逆时针拓扑闭环（`+360°`、`11,828 m²`）、`80` 段弯/直道走廊接力、长程漂移抑制 | `14/14` 站 `SUCCEEDED`，`RTK_FIXED` 在线消除 **`8.889 m`** 累积漂移，终点世界真值误差 **`0.223 m`**（消漂率 `97.5%`） |
| **SDD-067** | 异构 ROS 适配层 `edge_adapter_wheeled` 封装下的「自动标定 → 空白探索建图 → 口语多站导航」三阶段连续自然语言闭环 | 12 视角移动四孔板自标定（留出 RMS `10.83 mm`）→ `calibration_id` 溯源注入零预置空白地图探索（覆盖率 `98.01%`、双路牌多视角确认 + `Return-to-Staging`）→ 新图零重启口语多站往返与异常零位移拦截 | 三阶段全绿，新图往返终点真值误差 **`6.38 cm`**，`watchdog_trips = 0`（[报告](../testing/end-to-end-autocal-explore-nav.md)） |
| **SDD-068** | 六层多模态地图前端直观卡片切换与实时交互工作台 | `Survey.show()` 导出 `map_atlas` 六层只读投影；前端支持占据净距探针、多视角视线扇区、双环车身碰撞探针、ROAM 轮式 `LingAo` ↔ 四足 `Go1` 实时越障切换、正射叠透滑块与拓扑建筑点击生成绕楼指令 | Node VM `5/5` + 浏览器 CDP 实测 `pageErrors = []`（[规格](../specs/SDD-068-six-layer-interactive-map-workbench.md)） |
