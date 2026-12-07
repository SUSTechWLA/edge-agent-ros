# SDD-075 独立审查与升级验收（2026-12-03）

关联[规格](../specs/SDD-075-outdoor-gnss-relocalization-and-manual-hd-map.md)。结论：连续局部坐标、GNSS 全局纠偏、确定性 Skill 和有界地图的方向合理；当前实现及历史测试不足以支持“全工况已完成、Orin 实时预算已达标”。修复与实车验证进行中。

审查基于共享工作树，Git 基线为 `c936f6c32489b1fcc3a5efb722b29bc832b55b10`；该树含未提交的 SDD-075、扫描 3.1 和显式 tracking manifest 的开发工作，不能用 HEAD 代表现场源码。各复现 JSON 记录实际源码 SHA-256。下表定位逻辑反例使用原默认路径，没有启用未完成的 tracking manifest。所有故障注入均为合成输入或隔离 ROS 容器，不向实车发送动作。

## 已复现的问题

| 编号 / 优先级 | 触发与实际结果 | 定位 / 需要的修复 |
|---|---|---|
| R1 / P1 | 全未知栅格，仅一束前方有效激光仍规划前进 1.05 m；完全无扫描时报告 16 m 净空。此结果可被 Survey 派发；不据此断言底层一定放行。 | `edge_contracts/gnss_relocalization.py` 的 `plan_safe_bootstrap_motion`：要求观测覆盖及完整扫掠足迹已知自由，不能将未知、越界或缺测视作自由。 |
| R2 / P1 | 原地调头 180°，单天线仅移动 0.16 m，重启一帧 GNSS 即恢复旧 0° 航向，报告标准差 2.5°。 | `GnssSlamFusionEngine.observe_rtk` warm cache 分支仅验位置。旧航向须有独立扫描、可靠航向或足够运动基线证实。 |
| R3 / P1 | 标准 NavSatFix `status=2`、未知协方差变成 RTK_FIXED/3 cm，并填入输入未提供的卫星数、HDOP、差分龄。 | `edge_contracts/gnss_enu.py:parse_navsatfix_observation`：GBAS 不证明载波固定，未知精度不可提升。 |
| R4 / P1 | 静止时交替输入 ±4.8 m 的 RTK 野值，第 5 次起被采纳；10 次后变换偏移 0.24 m，却自报 1.14 cm 标准差。 | `GnssSlamFusionEngine._ekf_update_gnss` 仅计拒绝次数，没有实现注释声称的连续一致性。协方差扩张须经独立恢复判据。 |
| R5 / P1 | 里程计仅发一帧，3.6 s 后仍 `aligned=true`。新 GGA 与旧里程计算残差，野值计数增长；本例更新被拒、mode 仍为 PRIOR_ALIGNED。 | `perception/slam_gnss_bridge.py:_active_tracking_odom` 缺少默认缓存 TTL。拒绝陈旧观测配对，并区分历史对齐与当前可用位姿。 |
| R6 / P1 | 50 Hz 轮速、10 Hz LIO，以 0.2 m/s 行驶，LIO 在 0.2–1.2 s 间缺帧，恢复后永久少算 0.108 m。 | `EpochContinuousOdomFuser` 在超时前丢弃轮速增量。必须按统一时间窗交接，或显式失效，不能宣称无损。轮速不得成为异构平台的默认必需定位源。 |
| R7 / P1 | `aligned=true` 与 `[1,"invalid",3]` 被消费者转成单位变换，发出 verified 并填入 0.04 m / 0.9°。 | `exploration/survey_session.py:_active_t_map_odom/_is_global_aligned/_ensure_global_relocalized`：严格检查变换、来源、地图与坐标系；不得生成无来源的精度。 |
| R8 / P1 | 已运行的导航任务 ID 与导入地图 ID 一致，注册成功后 Survey 持久行变为 map_import，原 active operation 丢失。 | `Survey.register_hd_map` 共用 `self.rows` 命名空间且直接覆盖。分离地图登记及任务身份，注册重投幂等；这不表示 Core 自身账本被删除。 |
| R9 / P1 | 删除标定的 GNSS 杆臂，严格模式仍编译成功，用默认 (-0.08,0) 和 66 个 GNSS 锚点生成地图。 | `edge_contracts/hd_map_tiles.py:compile_fastlivo2_gnss_hd_map` 应验证所需标定分量及坐标系，不得用相机外参 verified 替代天线标定。 |
| R10 / P1 | 默认现场桥读取 `/edge/perception/pose` 且不重发融合 pose；验收显式读取轮速并重发该 pose，控制消费者接线不同。 | 对照 `compose/hardware-autonomy.yaml` 和 `tests/system/outdoor_reloc_end_to_end_sim.py:launch_bridge`，统一实际位姿所有者后按消费者重验。 |
| R11 / P2 | 资源采样取 `ros2 run` 的父 PID，漏掉真实 Core/Gateway C++ 子进程。 | 测试 `_monitor_orin_nx_resources` 改进程树或 cgroup 采样，记录实际硬限额与 OOM/throttling；原 0.239 核不能作完整 CPU 结论。 |
| R12 / P2 | 跨坐标地图消费硬编码 map/odom；现场 explore_odom 即使已对齐也不通过。 | `Survey._frames_compatible` 使用公开定位契约，验证真正的源帧与地图，不放宽成任意同名/任意已对齐。 |
| R13 / P1 | 无任何点云的 8 m 轨迹仍生成 1791 个自由格，离轨 1.4 m 处也为 free；一束顶棚或低离群将未知格改为 free。 | `hd_map_tiles` 的轨迹带填充、地点入口填充及高度分类不能作为可通行证据。真实射线观测与地面支持应独立记录。 |
| R14 / P1 | 0.15 m 的单个已知障碍格，在 0.60 m 裁剪视图中因五点抽样遗漏变成 free。 | 粗化输出保守聚合全部覆盖细格，保留占据与未知，不用少数采样代替足迹范围检查。 |

## 证据与复跑

- [引擎反例代码](../../artifacts/verification/sdd075-independent-review-20261203/audit_counterexamples.py) / [连续野值与异步断流结果](../../artifacts/verification/sdd075-independent-review-20261203/engine-counterexamples.json)：R4、R6。
- [GNSS / DDS 复跑代码](../../artifacts/verification/sdd075-independent-review-20261203/reproduce.py) / [Humble 结果](../../artifacts/verification/sdd075-independent-review-20261203/rerun.json)：R2、R3、R5。
- [规划及资源审计代码](../../artifacts/verification/sdd075-independent-review-20261203/navigation-review/reproduce.py) / [结果](../../artifacts/verification/sdd075-independent-review-20261203/navigation-review/result.json)：R1、R10、R11；独立空闲进程检查只证明父子身份，不替代原负载峰值。
- [消费者及编图复跑代码](../../artifacts/verification/sdd075-independent-review-20261203/exploration-review/reproduce.py) / [结果](../../artifacts/verification/sdd075-independent-review-20261203/exploration-review/summary.json)：R7、R8、R9、R12。

Windows 本地原 6 项用 `scripts/project-python.ps1 -m unittest discover -s tests -p test_outdoor_gnss_relocalization.py -v` 重跑通过。无 ROS 的引擎反例可用 `scripts/project-python.ps1 artifacts/verification/sdd075-independent-review-20261203/audit_counterexamples.py`；含 DDS 的脚本在隔离 Humble 容器复跑。反例 JSON 的 `bug_reproduced=true` 表示缺陷复现，不代表安全验收通过。

ROS 对 [NavSatStatus](https://raw.githubusercontent.com/ros2/common_interfaces/humble/sensor_msgs/msg/NavSatStatus.msg) 的 GBAS 定义及 [NavSatFix](https://raw.githubusercontent.com/ros2/common_interfaces/humble/sensor_msgs/msg/NavSatFix.msg) 的未知协方差定义支持 R3 判据。

## 原验收可以支持什么

[原三阶段原件](../../artifacts/verification/sdd075-outdoor-gnss-reloc-20261203/summary.json) 记录了实际 ROS/C++ 控制链与确定性 Skill 集成。阶段一直接构建 `verified=True` 的标定夹具，阶段二轨迹/点云合成，阶段三仿真器发布 LIVO 里程计；未运行完整 FAST-LIVO2 视觉、激光、IMU 估计链。容器实际为 linux/amd64、Jazzy、3.5 CPU / 2 GiB 限额。限额真实存在，但不等价于 Orin 的指令效率、内存带宽、GPU、热状态及驱动负载。

原 pose 平均 47.35 Hz，p95 间隔 80.84 ms，最大 335.15 ms；控制最大间隔 302.89 ms。平均帧率不能证明控制截止时间，需按消费者 TTL 统计超限、停机及恢复。当前 GNSS 算法在已输出的局部位姿之外更新 SE(2) 全局变换，应称位姿层融合；不能仅因 FAST-LIVO2 内部紧耦合，就称 GNSS 已进入其原始测量联合估计。

## 插件与升级边界

沿用既有 Tool/Skill/Service 入口是合理的；原子操作通过 Core 控制，无须引入平行插件框架。只读 `map.load` 在调用期间进入 draining，消费者会拒收结果；地图 publish 已有 operation/revision 去重。这两点已有源码及小范围复验。

SDD-075 原验收未证明地图发布成功后注册应答丢失、以及 `/reloc/1` 在途换版和重启时，副作用次数保持一次。重定位引擎、地图编译器仍装配在既有进程内，当前不能宣称任意运动期间透明热替换。更新须停止受影响的新请求、对账在途操作、验证停稳、持久化身份和状态，再换提供者；控制源/定位代次改变应明确切换或拒绝，不能悄悄复用旧地图代次。

本次初审只新增证据与报告，无业务代码回退需求。随后修复必须逐项记录版本、测试和现场发布收据，不能把旧运行的成功记录更新成新版本通过。实车 GPS 锁定、移动 LIVO 精度、室内外长环、热插拔中的原运动操作计数尚待验。

## 修复与车端发布进度（2026-12-03）

上述表格和复现 JSON 保留修复前结果。本节记录随后修复，不将历史反例改写为通过，也不将已构建候选视为已部署。

| 规格 / 问题 | 实现与验收 | 车端状态 |
|---|---|---|
| SDD-065、SDD-075 AC-1 / R1–R6 | `gnss_enu.py`、`gnss_relocalization.py`、`slam_gnss_bridge.py`、`tracking_gnss.py`；未知 GNSS 精度不升级、旧航向不直接复用、连续野值拒收、陈旧里程计拒配、异步窗口交接；bootstrap 须覆盖已知自由的完整车体扫掠范围。Humble 联合回归 22 项通过，包含实际 DDS 注入。 | 车端为 1.0.0；包含完整 bootstrap 修复的 1.0.1 仅在本地冻结。自动 GNSS 重定位关闭，主动工具未装，不能使用旧版主动换位。 |
| SDD-058、SDD-075 AC-2/3 / R7–R9、R12–R14 | Survey 严格检查有限变换、帧、地图、来源与代次；地图登记不覆盖同 ID 的在途任务；地图编译要求所需 GNSS 杆臂；轨迹、地点或顶棚不作为自由地面证据；粗化保守聚合全部细格。新增独立反例回归，SDD-075 共 10 项通过。 | Survey 3.1、地点导航 6.1、地图读写 1.1.0 已安装。站点 bounds 仍为空，三个 commissioned bindings 仍为空。未启动扫描或导航。 |
| SDD-069 / R10 与连续局部位姿 | 实车只从注册的 FAST-LIVO2 corrected IMU pose 经车体安装变换产生 `explore_odom`；轮速仅作独立停稳见证。感知节点唯一发布控制消费的 pose/map/scan。短断流保留同来源地图代次，换源明确换代。 | 单一发布者接线已观察；旧位姿适配器 1.0.1 后报 `BLOCKED / lio_recovery_moved`，故没有继续运动。1.0.2 已通过 Humble/Jazzy 各 10 项测试，尚未换到车上。 |
| SDD-069 AC-11 / Orin 性能 | 保留逐点采样时间、去除无云消费者时的稠密点云构建、减少热路径锁和复制、2 线程及 MID-360 噪声标签过滤。板端 14 项 gtest 通过；同一停车实包三轮对照，p95 输出等待由 57–116 ms 改善至 45–53 ms。 | ARM64 候选已在独立目录编译、回放；生产估计器仍为旧版。相机未进入估计器 (`img_en=0`)，不能称完整视觉 LIVO 验收。 |
| SDD-075 AC-4 / R11 | `tests/system/outdoor_reloc_end_to_end_sim.py` 现在按 PID + 启动时间统计服务进程树，900 MiB 门槛取同一时刻总 RSS；实际读取 cgroup CPU/RAM/swap/PID 限额。新增真实 Linux 孙进程、重启/退出/PID 复用及 `ros2 run` C++ 子进程检查。 | 3 项隔离 Linux 回归与 25 项选择器测试通过；未重跑完整三阶段，也未以新口径测实车预算。历史资源数字保持原范围。 |

GNSS 修复对应 [发布清单](../../artifacts/verification/sdd065-gnss-upgrade-20261203/release-1.0.1.json)、[22 项回归原件](../../artifacts/verification/sdd065-gnss-upgrade-20261203/humble-regression-1.0.1.txt) 和 [bootstrap 修复后输入输出](../../artifacts/verification/sdd065-gnss-upgrade-20261203/bootstrap-after.json)。[实际后端部署收据](../../artifacts/verification/sdd058-lingao-survey-20261203/commissioned-backend.json) 记录源码 SHA、镜像、绑定与卷备份；Agent 的原 38 项任务状态计数在重启前后保持一致，扫描目录为空。

后端[回退脚本](../../artifacts/verification/sdd058-lingao-survey-20261203/rollback-backend.py) 会核验原镜像、当前配置与清单，在停服务后再次核对任务；同步恢复真实启动入口，避免下次启动误装新版，并保留数据库与地图卷。[本地证据](../../artifacts/verification/sdd058-lingao-survey-20261203/rollback-local-verification.json) 覆盖正常回退、停后中断、部分重建和第三方清单变更；实际本地 Docker 核对了配置哈希及退役 profile。脚本未上传、未在实车执行，本次现场中断不构成自动回退理由。

最终回退候选还在写入、停服务前后、事务重进及启动前核验独立控制所有者的原升级锁、精确操作身份、零未结算操作和原厂急停。7 个回退场景及 7 个控制状态异常用例通过；锁缺失、异常字段或失联不放行。完整锁操作 ID 来自本次会话记录，仍须恢复连接后与车端原始回执核对，不得修改现场锁来迁就脚本。HTTP 锁状态不替代现场物理停稳见证。

资源采样的[修复后回执](../../artifacts/verification/sdd075-independent-review-20261203/navigation-review/r11-corrected.json) 在同次真实 ROS CLI 启动中分别记录 Core/Gateway C++ 与 Python 启动器；实际预算正例为 amd64、3.5 CPU / 2048 MiB / 0 swap / 512 PID，另一个较小预算会被拒绝冒充目标。低于采样间隔的短命进程可能漏采，进程 RSS 含共享页重复计算；因此另外保留容器内存指标，不能相加不同时刻的服务峰值或将 amd64 上限当作 Orin 性能。

位姿恢复的 [65 秒实车停稳观测](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/field-stationary-65s.json) 发现：一次约 0.4 秒空档后 LIO 估计速度达 40.7 mm/s，而位姿变化最大 5.8 mm，独立轮速全程最大 0.36 mm/s。旧故障时刻缺逐帧数值，不能断言它的精确原因。1.0.2 遇到瞬时速度冲突会停发，要求至少 2 秒连续、多帧、双源停稳见证后才可在原锚点恢复；实际位移、长断流或身份变更仍锁定。参见 [Humble DDS 结果](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/disputed-twist-humble.json) 和 [启动、持久代次与回退](../../artifacts/verification/sdd069-fast-livo2-pose-20261203/pose-1.0.2-release.md)。

### 加速与过滤的适用边界

[Orin 性能报告](../../artifacts/verification/sdd069-orin-lio-perf-20261203/README.md) 区分了计算、传输及消费者负载。原始前雷达约 10 Hz，本轮降低处理等待，未通过重复时间戳声称提高传感器帧率。无稠密云消费者时候选有收益；增加稠密云订阅后，两版仍均出现尾延迟，尚未证明稳定改善。标签过滤删除几何有效点的 0.59%，只作用于估计器输入，避障输入独立保留。停车点面残差相近只能支持未观察到该指标显著恶化，不能证明动态建图质量提升。

同窗 40 秒只读 DDS 对照中，默认接收端得到 307 帧并有 325 个 socket 丢包，显式 loopback UDP transport 得到 400 帧且无丢包，实际接收缓冲从 212,992 B 增至 4,194,304 B。此结果针对前雷达接收探针；Console、publicscope、后雷达与相机的收益尚待测。未改全局网络缓冲或功耗模式。下一次停车换代可使用已验证的进程级 XML，随后须重测全链路新鲜度。

当前可交付的是 CPU/DDS 优化，不是 CUDA 实现。后续 GPU 候选应沿现有 SLAM 提供者与版本边界交付，先根据完整视觉更新、点云处理的实际耗时选热点，再比较端到端延迟、传输开销、轨迹误差与地图保真；保留 CPU 回退及同等数据准入要求。现有实测不足以保证 GPU 改写一定获益。

### 现场中断与下一次接续

约 16:17 +08:00，SSH 和监控页面同时不可访问。最后已观察状态是原厂软件急停与升级锁有效、Core idle、速度为零、无新探索任务；这不能代表断连后的实时状态。随后目标地址邻居解析未完成，绑定物理 WLAN 的只读 TCP 探测也超时。尚不能判断为供电、车端或网络故障，已向现场请求确认通电和停稳。[接续记录](../../artifacts/verification/sdd075-independent-review-20261203/field-upgrade-handoff.json)

恢复连接后先重新确认现场 boot/进程、制动、锁、任务与操作账本，再在停稳交接点切换 LIO 与位姿提供者。保留 epoch claim 目录，建立新 LIO boot 与新 pose epoch，感知和地图消费者明确接受新来源。GNSS 1.0.1 须同时更新 Survey 消费者和诊断桥，不能只替换桥而遗留旧的动作规划。站点参数、语义公共区域观测和净空都必须取新鲜实测，再开启正常 Agent Skill。用户定义扫描开始和结束；自主回到起点不自动结束整张地图。

室内外 GNSS 接续仍未实车验收：现场无 GPS/GGA 发布者，已识别的额外串口是独立 IMU，不是 RTK。未经确认不得占用底盘串口，也不能把无数据源标成室内 `NO_FIX`。原地静态优化、升级安装、前相机与前雷达外参通过，均不等于本层自主探索、返回、语义导航或动态闭环建图已经完成。
