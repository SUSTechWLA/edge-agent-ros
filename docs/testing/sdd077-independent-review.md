# SDD-077 独立复审与实车准入（2026-12-04）

结论：保留并继续验证进程合并、C++ 热路径和二进制栅格的优化方向；**当前双容器候选不放行实车自主探索**。可以在实体急停有效、车辆停稳的前提下上电做静态预检。先修复下面的运行契约回归，再验证低速探索、返回起点与地图导航。

审查对象为 `D:/project/edge-agent-ros` 当前共享工作树，HEAD 为 `c936f6c32489b1fcc3a5efb722b29bc832b55b10`，大量更新尚未提交，不能用 HEAD 或 `v1.1.1` 标签代表候选源码。原件分别记录源码/镜像 SHA。本次只运行开发机单测、回环 HTTP、Compose 渲染及 `--network none` 的隔离 ROS/C++ 反例；未连接实车、未部署、未发起真实任务。运行代码未修改。

## 可确认的进展和验证范围

- C++ 组件化与 Python 共享宿主已存在实际实现，资源统计包含真实 C++ 进程。原 LAS 实验报告了 x86_64/Jazzy 环境内双核心进程峰值 RSS 141.21 MiB、容器峰值 172.62 MiB、位姿间隔 p95 22.44 ms。这些数字不包含真实 FAST-LIVO2、物理传感器驱动和 Orin 并发负载，不能直接推算板端余量。
- 栅格使用紧凑字节表示，旧列表与 UI 展开路径保留。`pack_grid_wire` 仍同时编码 base64；`grid_cells_view` 和共享内存读取存在复制，因此“零拷贝”需限定到实际满足条件的调用段，不能推广为整条链。
- 目录的 draining 和调用后 binding 核对仍在；不同地址的独立 HTTP 提供者可以替换。下面的问题集中于新增同地址进程内缓存及执行预算。
- 原实验用真实 LAS 点云构造仿真环境，先发布和注册现成地图，再进行合成传感器闭环。没有证明当前室内环境从空图起步、不进房间、全局地图累积、回到起点和用户控制扫描结束的实车行为。

原范围见[实验报告](sdd077-real-field-comprehensive-experiment-report.md)与[历史 JSON](../../artifacts/verification/sdd077-orin-nx-real-field-20261203/summary.json)。本报告保留它们，不将本轮反例结果写入旧 PASS。

## 必须先处理的发现

| 编号 | 严重度 | 触发、实测结果与影响 | 代码及修复边界 |
|---|---|---|---|
| R1 | P1 | `body_runtime=true`，四节点进程收到正确 `String("stop")` 后退出 `SIGSEGV (-11)`，不需要导航任务。Body 分支未创建旧速度发布器，急停回调仍使用它。 | [Gateway 急停](../../src/edge_gateway/src/edge_gateway_node.cpp)、`legacy_velocity`。必须按当前命令所有者发停令，不能依赖空的 legacy 发布器；验证运行中的线/角速度、锁存及独立停稳。 |
| R2 | P1 | C++ 位姿桥接收时间戳 0、错误 frame 的一帧轮速，在没有 LIO/相机输入时发布 `READY`、`last_stamp_ns.lio` 和相机新鲜。按现有 IMU 安装变换构造车体中心不动、只转 90° 的输入，输出虚假平移 **0.27785 m**。这会影响纯室内建图与局部避障。 | [C++ 节点](../../src/edge_perception_cpp/src/slam_gnss_bridge_node.cpp) `on_odom`、`on_livo_odom`、`emit_pose`、健康发布。须保留已验证位姿适配器的来源、采样时间、安装变换与代次契约；轮速不能冒充 LIO。 |
| R3 | P1 | C++ GNSS 重新出现旧反例：单点恢复旧 0° 航向而实际已转 180°；±4.8 m 矛盾野值第 7 次被接受；NavSatFix GBAS+未知协方差被填成 RTK_FIXED/4 cm/14 星/HDOP 0.7。里程计断流 3.4 s 后仍可用新 GNSS 完成对齐。异步断流序列最终少算 0.048 m。 | [C++ 引擎](../../src/edge_perception_cpp/include/edge_perception_cpp/slam_gnss_bridge_core.hpp) 与 `on_navsat`。应对照 SDD-065/075 已修 Python 路径做同输入一致性验证，不以移植后正常样例替代原负例。 |
| R4 | P1 | 文档给定 Compose 合并命令实际展开 **9 个服务**，旧 Core/Agent/Perception 与新进程并存；旧 Agent 与共享宿主争用端口和任务卷。按完整渲染参数运行新实时进程还因缺扫描标定身份/安装外参退出。默认 Gateway 直接写 `/cmd_vel`，没有进入昨日已核验的 body lease/独立 guard 入口。 | [双容器配置](../../compose/orin-nx-embedded.yaml)与[启动文档](orin-nx-consolidation-and-real-las-field.md)。需生成唯一所有者的实际部署方案、交接旧卷和参数。默认仍经原厂 mux/HMI，不能据此宣称物理急停被绕过。 |
| R5 | P1 | 同一个 URL 已有 v2 HTTP 提供者，清单也改成 v2；新请求记录 v2，却调用进程内 v1 函数。禁用优化后同地址立即得到 v2。另慢函数在 HTTP 于 4.544 s 超时后仍阻塞，直到测试显式释放才返回。 | [Survey.service](../../exploration/survey_session.py)及[进程内宿主](../../scripts/embedded_control_plane.py)。缓存需关联真实实现代次、支持受管撤回/重绑；进程内调用须保留有界失败与对其他任务的隔离。 |
| R6 | P1 | 新默认目录仅装 `survey_area` v2，`manage_scan_session` 与 `navigation.public_scope` 缺失，站点 `uncalibrated`；“探索可达公共区域并建图”实际被拒。仅换成 v3.1 也因缺站点授权拒绝。技能目录 ready 不代表任务可执行。 | [默认站点](../../capabilities/hardware-autonomy/site-default.json)、[已存在的公共区域发布包](../../capabilities/hardware-autonomy/releases/floor-survey-v3/)。需沿已安装能力装配，不应另写探索主循环。 |
| R7 | P1 / P2 | 合成平面留出 **1 m × 1 m 无观测区域**，LAS 编译器把其内部格子标成 free。输入没有树木、建筑或相机观测，仍生成 5 个 confirmed 地标，写入虚构 cam0/cam1、多视角时间、0.96/0.95 置信度。前者影响导航准入，后者使语义证据失真。 | [LAS 导入器](../../perception/las_field_importer.py) 地面/树冠判定与补洞，及 `_make_evidenced_landmark`。无观测应保持未知；几何推断可以保留为候选，不能伪装为独立相机见证。 |

### 急停原验收为何没发现 R1

T6 向 `/stop_cmd_vel` 发布 `Twist`，实际 Gateway 订阅 `String`。隔离复验中，Twist 匹配订阅数为 0、停车事件数为 0、锁存为 false；但读取原本空闲的线速度仍是 0，原成功条件因而成立。正确 String 在 legacy 模式能置位/复位锁存，在 Body Runtime 模式则暴露 R1。此处需修测试输入和独立判据，不能把空闲零速度视为制动验收。[原测试](../../tests/system/real_field_las_orin_nx_sim.py)

新 Compose 的 `adapter_max_*`、`adapter_estop_distance_m` 参数也不对应 C++ 声明。实际输出受其他限幅与原厂链影响，不能根据这些未生效参数宣称已保留昨日的 0.18 m/s、0.25 rad/s 试验上限；本审查没有观察到真实超速。

## SDD → 实现 → 测试与原件

| 覆盖项 | 独立复跑入口 | 本次原件 |
|---|---|---|
| SDD-077 AC-1：R1/R4、急停输入、唯一控制出口 | [rerun.ps1](../../artifacts/verification/sdd077-independent-review-20261204/control/rerun.ps1)，在本地既有候选镜像中运行 [stop_probe.py](../../artifacts/verification/sdd077-independent-review-20261204/control/stop_probe.py) | [control/results.json](../../artifacts/verification/sdd077-independent-review-20261204/control/results.json)：镜像、ELF、源码 SHA、启动失败、消息正反例、进程退出码 |
| SDD-065/069/075 与 SDD-077 AC-1：R2/R3 | [DDS 合成输入](../../artifacts/verification/sdd077-independent-review-20261204/gnss/probe.py)、[纯 C++ 输入](../../artifacts/verification/sdd077-independent-review-20261204/gnss/probe_core.cpp) | [dds-result.json](../../artifacts/verification/sdd077-independent-review-20261204/gnss/dds-result.json)、[core-result.json](../../artifacts/verification/sdd077-independent-review-20261204/gnss/core-result.json) |
| SDD-058/074 与 SDD-077 AC-2/4：R4/R5/R6 | [真实消费者+本机回环 HTTP](../../artifacts/verification/sdd077-independent-review-20261204/exploration/reproduce.py) | [findings.json](../../artifacts/verification/sdd077-independent-review-20261204/exploration/findings.json)、[逐项源码位置](../../artifacts/verification/sdd077-independent-review-20261204/exploration/source-locations.json) |
| SDD-077 AC-3：R7 | `scripts/project-python.ps1 artifacts/verification/sdd077-independent-review-20261204/probe_las.py` | [合成输入代码](../../artifacts/verification/sdd077-independent-review-20261204/probe_las.py)、[las-result.json](../../artifacts/verification/sdd077-independent-review-20261204/las-result.json) |

原定向测试复跑仍通过：新增 SDD-077 5 项、SDD-075 10 项、包边界 2 项；探索复审另外运行 scan_store 3 项、survey_floor 15 项、survey_session 10 项。它们覆盖正常路径和部分契约，不覆盖上述负例；测试数量不能抵消已重现的故障。没有重跑完整三阶段或真实运动验收。

## 插件原则与接续顺序

插件边界由公开契约、状态所有者、版本和生命周期定义，多个插件可以共享进程。合并后需要明确故障影响范围：当前 C++ 四组件共生共死，Python 提供者替换不能默认保持 Agent 与其他任务独立运行。这应作为受限部署模式记入规格，不能声称任意模块仍可独立热替换。当前没有必要为此引入另一套插件框架。

先修复并隔离验证 R1–R6；LAS 导入器的 R7 也须修复后才可作为已确认地图/语义来源。优先保留昨日已核验的位姿适配器、独立运动 guard 和原厂接管链，让性能优化逐项接入。修正后的同一发布候选应依次验证：缺测/时间回退/来源变更拒绝、运动中急停与控制进程退出、按原 operation 对账、不重发副作用、同地址换版、插件异常时无关任务继续。

上电后在实体急停有效的状态下重新读取实际 boot、源码/镜像、标定版本、传感器时钟和唯一发布者；不能假定 12 月 3 日的锁与服务状态仍成立。接着检查新鲜定位与完整足迹净空，再由正常 Edge Agent Skill 执行低速小范围探索、原路返回和已建地图导航。扩大到所有可达公共区域以前核对房门禁入与失联停车。用户定义一次扫描的开始/结束，自主返程不自动封存整张地图。

## 回退入口与未验项

本次只增加审查说明、反例与证据，无业务实现需要回退。若现场已装 SDD-077，保持锁止，先查实际版本与账本，再按既有现场快照交接；不能直接运行原文“切回 Compose”命令而让两个控制所有者并存。[12 月 3 日安装与卷身份记录](../../artifacts/verification/sdd058-lingao-survey-20261203/commissioned-backend.json)可用作核对线索，不是当前状态。旧回退脚本只针对其特定安装，不自动适用于新双容器部署。

Orin/Humble 当前候选、真实 FAST-LIVO2 行驶精度、物理制动、当前场地空图探索、长时资源和 GPS 室内外接续均未在本轮实测。小车仍未连接，本报告不证明任何当前现场状态。
