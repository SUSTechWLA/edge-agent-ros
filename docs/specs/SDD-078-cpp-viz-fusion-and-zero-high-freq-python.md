# SDD-078 C++20 高频感知外参融合下沉与 Python 零高频裸流数据面

## 背景与价值

- **当前版本与实测问题**：在实车 Jetson Orin NX（`192.168.0.144`，`edge-agent-ros/hardware:v1.1.1-live`）上，C++20 感知节点 `edge_perception_node` 占用仅 `10.7%–12.4%` CPU / `35.9 MiB` 内存，但存在两项生产级隐患：
  1. `edge_perception_node` 使用 `SensorDataQoS()`（`BEST_EFFORT`）订阅 Livox Mid-360（`519 KB/帧 × 2 @ 10 Hz`，发布端为 `RELIABLE`）与 D435 深度图，导致后雷达丢帧严重、局部地图偶尔缺源。
  2. Python `console` 进程直接订阅了全部高频裸传感器流（`30 Hz` 未压缩 RGB `27.6 MB/s` + `30 Hz` 深度 `18.4 MB/s` + `200 Hz` IMU + 双 `10 Hz` Mid-360 `10.4 MB/s` ≈ `56 MB/s`）并在 Python 内执行静止体素累积、外参真彩投影与图像缩放，导致单核 Python GIL 长期顶满 **`97.5%–98.3%`**，反复饿死激光回调并在 25 帧抽检中引发 **`18/25` 帧 RGB 图像消失与点云闪烁**。
- **本次交付**：确立“**Python 严禁处理高频/大带宽传感器裸流（`>= 20 Hz` 或 `> 1 MB/s`）**”的硬架构红线，将双 Mid-360 静止体素稳定、基于 `active_calibration.json` 的深度门控外参真彩融合、RGB 缩略图编码、D435 深度 3D 预览以及 `200 Hz → 5 Hz` IMU 摘要全部下沉至 C++20 `edge_perception_cpp`；Python `console` 仅订阅 `5 Hz` 轻量预编码预览话题（`< 0.5 MB/s`），前端 RGB 预览与点云同步解耦永不黑屏。
- **明确不解决**：本次不引入新第三方通信框架（如 WebRTC/MediaMTX），也不在本步合并车上全部 25 个历史容器（容器收口沿用 SDD-077 与独立复审 R1–R7 路线推进）。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 复用现有 ROS 2 感知节点 `edge_perception_node`（参数开关 `enable_viz_fusion` / `cloud_reliable_qos`）与 `console/server/cockpit_streams.py`（环境变量开关 `EDGE_USE_CPP_VIZ=1`）；不新建平行框架 |
| Definition | 1) `/edge/perception/viz_preview`（`std_msgs/String`，`RELIABLE`，`KeepLast(2)`，默认 `5 Hz`）：包含 `schema_version=1`、`stamp_ns`、`stationary`、`hotspots`、`d435_sectors_m`、`perimeter_m`、`cloud_3d`、`cloud_3d_b64`（`<= 7,050` 点 `<hhhh`）、`rgb_preview`（独立实时 `160×120` BMP base64）、`colored_lidar_cloud`（`registration="calibrated_extrinsic"`，`<= 2,400` 深度门控真彩点）、`lidar_color_image` 及 `calibration_meta`；单帧上限 `<= 256 KB`。<br>2) `/edge/perception/imu_summary`（`sensor_msgs/Imu`，`RELIABLE`，`KeepLast(2)`，节流 `5 Hz`）：供 `console/observer.py` 替代 `200 Hz` 原始 IMU。 |
| Provider | `src/edge_perception_cpp/include/edge_perception_cpp/viz_fusion.hpp`（纯 C++20 算法头，零 ROS 依赖）与 `src/edge_perception_cpp/src/edge_perception_node.cpp`（`edge_perception_cpp` 节点进程），只读挂载 `/var/lib/edge-calibration/active_calibration.json` |
| Consumer | `console/server/cockpit_streams.py`（当 `EDGE_USE_CPP_VIZ=1` 时停订全部原始 RGB/Depth/PointCloud2，仅消费 `/edge/perception/viz_preview`）；`console/server/observer.py`（通过 `-r /imu:=/edge/perception/imu_summary` 消费 `5 Hz` IMU）；`console/web/cockpit.js` 与 `console/web/map.js`（消费 `rgb_preview` 解耦回退与外参融合层）。当 `EDGE_USE_CPP_VIZ` 未启用或话题缺失时，保留旧 Python 兼容路径 |
| 状态所有者 | 局部占用地图、融合 `/scan`、静止体素与外参融合结果由 `edge_perception` 独占写入；`active_calibration.json` 由标定服务独占写入，`edge_perception` 仅只读热加载（按文件 `mtime` 轮询） |
| 上下文与证据 | 保留原始传感器 `header.stamp`（`stamp_ns`）、`source_frame`、`topic`、`calibration_revision` 与 `calibration_history_count`；缺样时明确置 `fresh: false` / `null`，绝不伪造帧或沿用过期外参 |
| 宿主变更 | 仅在既有 `edge_perception_node.cpp` 增量扩展可选参数（`enable_viz_fusion` 默认 `false`、`cloud_reliable_qos` 默认 `false`），不改变任何既有仿真或控制节点契约 |

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 安装 / 首次发现 | `edge_perception` 启用 `enable_viz_fusion:=true` 与 `cloud_reliable_qos:=true` 后发布 `/edge/perception/viz_preview` 与 `/edge/perception/imu_summary` | 不影响 `core`/`gateway`/`agent` 在途导航任务 | `edge_perception` 仅新增 1 组 5 Hz 定时器与 `<= 32,000` 个定界体素槽（`< 2 MiB` 内存） |
| 依赖缺失 / 冲突 / 断连 | 若 D435 或某侧 Mid-360 断连，对应 `hotspots.*.fresh` 置 `false` 且剔除该源点云；若无标定文件，`colored_lidar_cloud` 为 `null`，`rgb_preview` 仍独立保持实时 | 局部地图 `/edge/perception/map` 仍由剩余在线传感器独立维持 10 Hz | 明确上报 `reason_code` 与 `active_scan_sources`，不虚报融合 |
| draining / 卸载 | 关闭 `EDGE_USE_CPP_VIZ` 与 `enable_viz_fusion` 即可撤回 | 无持久化副作用或任务状态写操作 | 释放所有订阅句柄与内存体素表 |
| 换版 / 旧 binding | 更新 `active_calibration.json` 后 `<= 2 s` 内热加载新 `calibration_revision` 并写入每帧 `colored_lidar_cloud.calibration_revision` | 不中断感知与局部地图 | 标定版本号全程透传至前端核验 |
| 超时 / 崩溃 / 重启 | `edge_perception` 重启后 3 s 内重新累积静止体素并恢复 `5 Hz` 预览；`console` 重启零丢失历史状态 | 感知无运动控制副作用，幂等重连 | `console` 订阅 `viz_preview` 超时 `> 3.0 s` 即标记传感器离线，不展示陈旧画面 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | C++20 `viz_fusion.hpp` 纯算法：有效 `active_calibration.json` + Mid-360 + D435 RGB/Depth（含遮挡点）与静止/移动切换 | 静止 4 cm EMA 体素收敛无抖动、移动即清零；深度门控正确剔除遮挡点；真彩投影与 BMP/base64 编码高效完成 | `src/edge_perception_cpp/test/perception_core_test.cpp`（Jetson Orin NX ARM64 `g++ -std=c++20 -O3 -Wall -Wextra -Wpedantic`） | **通过**：`test_sdd078_cpp_viz_fusion_and_calibration_projection()` 全通过；`filter_20k_pts=0.68 ms`，`scan_fusion_plus_240x240_grid=0.39 ms`，零告警零错误 |
| AC-2 | Python `CockpitStreamHub` 开启 `EDGE_USE_CPP_VIZ=1` 接收 C++ `viz_preview`（含单源离线、标定热更新、无激光时独立 RGB 回退） | 不创建任何裸 RGB/Depth/PointCloud2 订阅；正常透传真彩云、3D 融合云与独立 `rgb_preview`；过期后清空不再伪造 | `tests/test_cockpit_and_local_fusion.py`、`tests/test_cockpit_colored_cloud.py`、`tests/test_cockpit_semantics.py`、`tests/map_semantic_workbench.test.mjs` | **通过**：Python 24/24（含 `test_sdd078_cpp_viz_consumer_zero_raw_subscriptions_and_rgb_decoupling`）、JS 12/12、包边界 2/2、`test_ros_control_adapter.py` 5/5、`test_hardware_autonomy_readiness.py` 9/9 全通过 |
| AC-3 | 实车 `192.168.0.144` 部署 + 持久化 `/etc/sysctl.d/99-edge-ros-dds.conf`（`rmem/wmem_default=8MB`, `max=26MB`）并连续 30 帧抽检 | `console-1` 订阅表含 0 条高频裸流、CPU 从 `98.25%` 显著下降；双 Mid-360 + D435 + 真彩点云 + RGB 图像 30/30 零闪灭 | 实车 `192.168.0.144` `ros2 node info /edge_console` + `docker stats` + `/api/state` 30 帧连续采样 | **通过**：`/edge_console` 零高频裸流订阅（`/imu` 已重映射至 5 Hz `/edge/perception/imu_summary`）；`console-1` CPU 从 `98.25%` 降至 `19.6%`（主线程）/ `33.3%`（含 4 Hz 高频压测 HTTP 响应）；30/30 帧 `tot=6560–7050`（`front=3710–4200`、`rear=2200`、`d435=650`）、`colored_lidar_cloud` `30/30`（`646–970` 真彩点，`cal.rev.670b16481eb53c82`）、`rgb_preview` **`30/30`（0 丢帧，原 `18/25` 丢帧）**、`map/scan/imu` `30/30` 新鲜；`C++ viz_proc_ms` 均值 `11.08 ms` |
| AC-4 | 默认关闭 `enable_viz_fusion` 与 `EDGE_USE_CPP_VIZ` 时原有仿真与单测回归 | 旧契约 100% 兼容，既有测试与 `check_sdd.py` 通过 | `tests/test_cockpit_and_local_fusion.py` + `tests/test_hardware_autonomy_readiness.py` + `scripts/check_sdd.py --base HEAD` | **通过**：全部既有测试通过，`SDD check passed.`、`git diff --check` 通过 |
| AC-5 | 实车感知插件四阶段在线热拔插（`perception` 单独停机 → 校验陈旧清零与无关服务不受影响 → 单独热换版 `edge_perception_cpp@2.1.0-hotplug` → 校验自动重连与 8 个同伴容器零重启） | 仅替换 `perception` 容器；`console`/`core`/`gateway`/`agent`/`slam-gnss-bridge`/`survey-session`/`edge-adapter-wheeled`/`edge-livox-driver2` 8 个容器 ID 与 `StartedAt` 保持严格一致；停机期间 `console` 持续 HTTP 200 且超 TTL 清零无幽灵帧；热插后 `< 5 s` 全自动恢复 | 实车 `192.168.0.144` 4 阶段热拔插验收脚本（校验 `docker inspect` ID/StartedAt 与 `/api/state`） | **通过**：Stage 1 停 `perception`（`0.31 s`）后 `console` 10/10 HTTP 200，`tot=0`/`rgb_preview=False`/`perc_fresh=False`（零幽灵帧），`/lingao/odom` 持续 `fresh=True`；Stage 2 仅热插 `perception` v2（`ef751de1...`，`9cad82ce7cc9 -> 8d0426dcc4b5`），**不重启任何其他容器**，`2.55 s` 自动发现新版本 `edge_perception_cpp@2.1.0-hotplug`，**`3.98 s` 恢复全部 3D/真彩/RGB/栅格/IMU**；Stage 3 全部 8 个同伴容器 ID 与 `StartedAt` **100% 保持原值**，复测 30/30 帧稳定 |

### AC-6 实车双雷达持续接收与真彩显示

在底盘静止、两台 Mid-360 均持续发送、D435 在线且已有有效外参时，对照网卡入站、ROS 驱动发布、感知插件收帧和浏览器渲染。Livox 提供者拥有两路原始 PointCloud2 的发布端。复用该进程已有的 Fast DDS 发布配置入口，按站点版本单独重启提供者。感知插件、Console 和导航继续使用原有接口。切换前核实无在途运动任务。驱动短时不可用时，消费者按原采样过期时间降级。

验收时在真实浏览器连续观察至少三分钟，记录独立采集时间戳、三个来源的渲染点数和有效真彩点数。同时核验感知侧双雷达的原始帧计数持续推进，及配套服务没有重启。回退应可恢复该提供者的原配置与版本。

### AC-7 一键启动雷达提供者与传感器质量验收

灵遨站点从同一启动入口加载经验证的发布端配置。驱动容器缺失时由版本化 Compose 创建，每次创建均以只读方式挂载传输配置、厂商库及设备绑定。已有健康实例可重复启动；并发调用须串行化。迁移既有非受管实例时，在无活动运动且车身静止时交接，保留原实例以供回退；不会同时启用两个设备所有者。宿主启动入口复用现有相机、感知与 Console 的所有者。现场路径、镜像和 ROS 域来自站点配置。

启动后从感知实际消费的双雷达计数和监控接口核验质量。有限时间内需要持续的新点云、深度、图像及与活动标定匹配的真彩帧。单侧断流、计数停滞、相机或配对失效应返回失败并指出来源。质量检查不下发运动、修改标定或重启健康插件。现场验证首次交接、容器从声明创建、重复启动、质量退化的测试输入及回退入口。

## 迁移与回退

- AC-7 使用独立的 [Livox Compose 服务](../../compose/livox-driver.yaml) 与[站点安装器](../../capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/install.sh)。安装器固定本机镜像 ID，渲染站点 Compose，记录板端工作树并安装用户单元和桌面入口。双雷达交接后，驱动重建时会自动挂载同一份 DDS XML。旧实例以 `edge-livox-driver2.pre-sensor-start` 名称保留。当前站点如需撤回本次接管，静止且无运动任务时运行 `~/.local/bin/edge-sensors --rollback`，启动器会关闭本次开机入口并还原旧容器。该旧实例仍含 AC-6 已验证的传输配置。
- AC-7 质量验收复用 `/edge/perception/lidar_quality` 与 `/api/state`。默认总等待上限 90 秒，要求有连续 15 秒的合格窗口，双侧平均收帧率均至少 8 Hz，计数持续前进且采样间隔至多 2 秒。报告核验每个来源实际点数、D435 新鲜度、图像及真彩时间戳、话题、深度门控和标定版本。换版预热可重采，超过总时限返回非零状态和原因。深度新鲜度来自提供者，当前接口没有独立深度采集时间戳。

- AC-6 的站点发行配置为 [livox-1.2.6-transport1](../../capabilities/hardware-autonomy/releases/livox-1.2.6-transport1/transport.xml)，适用于本机回环 ROS 域的 Fast DDS 2.6。两路点云共用发布进程的 32 MiB 共享内存段，回环 UDP 收发缓存各 4 MiB。驱动从工作目录读取 `DEFAULT_FASTRTPS_PROFILES.xml`。本次配置保存在车端 `/home/cas/edge-site/releases/livox-1.2.6-transport1/transport.xml`，并已装入现存驱动容器。重建容器时将该文件只读挂载到 `/opt/edge/DEFAULT_FASTRTPS_PROFILES.xml`；新驱动进程启动后生效。原厂二进制和标定由各自提供者继续持有。
- 本次车端原配置使用中间件默认值。需要撤回时，在底盘静止且没有在途运动任务时执行 `sh /home/cas/edge-site/releases/livox-1.2.6-transport1/rollback.sh`。脚本核对当前配置摘要，只撤回本版本并重启独立的 `edge-livox-driver2`。

- **部署**：在 `192.168.0.144` 上于 `edge-agent-ros/hardware:v1.1.1-live` 容器内编译产出版本化二进制 `/home/cas/edge-site/releases/cpp-viz-fusion-20261204-v2/edge_perception_node`（SHA-256 `ef751de1fb38a6bf27396d744df29b0d788b027b5f120678e6addd24d98bdaba`），连同 `cockpit_streams.py` / `cockpit.js` / `map.js` 通过只读卷挂载到 `/home/cas/edge-site/compose.site.yaml`（已备份 `/home/cas/edge-site/compose.site.yaml.pre-cpp-viz-20261204.bak`），并持久化 `/etc/sysctl.d/99-edge-ros-dds.conf`；仓库内同步更新 `compose/hardware-autonomy.yaml` 与 `ros_adapter/edge_adapter_wheeled/ros_node.py`（消除 `--passive-monitor` 100 Hz 空转）。
- **回退**：恢复 `/home/cas/edge-site/compose.site.yaml.pre-cpp-viz-20261204.bak` 并执行 `docker compose -p edge-agent-hardware --env-file /home/cas/edge-site/site.env -f compose.hardware.yaml -f compose/hardware-autonomy.yaml -f /home/cas/edge-site/compose.site.yaml up -d --force-recreate --no-deps perception console` 即可无损切回上一版；单独回退感知插件 v1→v2 仅需将 `perception` 卷指向 `cpp-viz-fusion-20261204/edge_perception_node` 并 `--no-deps perception` 热换。

## 变更记录

- **2026-12-04，AC-7 传感器一键启动。** 车端安装 `lingao-sensor-start-1.0.0`，由单独的 `edge-livox-sensors` Compose 项目管理双雷达提供者。核实四项只读绑定、镜像 ID、D435 所有者与现有 15 个同伴容器。首次交接从空的受管项目创建驱动；手工和 systemd 重复启动期间，全部健康容器的 ID 和启动时间一致。停止驱动后，实测 Windows 桌面快捷方式使用受限的 SSH 专用密钥免密恢复驱动，质量达标后打开监控。四次 15 秒验收均合格；恢复后前后各 150 帧，实际均 10 Hz。真实浏览器随后连续 60 秒的 137 个快照全部显示双雷达、D435 与配对真彩。开机用户单元已启用并执行成功，整机断电重启未实测。[现场验收](../../artifacts/verification/sdd078-sensor-one-click/site-acceptance.json) · [浏览器回执](../../artifacts/verification/sdd078-sensor-one-click/browser-after-start.json)

- **2026-12-04，AC-6 实车双雷达断续处理。** 升级前，监控接口 120 次采样仅 65 次三源及真彩齐全，前雷达掉出 40 次；同一故障窗口中网卡在 40 秒内收到前后雷达各约 8.33 万个点包，驱动输入 socket 丢包增量为零。感知插件在 34 秒仅收到前 36、后 55 帧。额外的 ROS 订阅者切到回环 UDP 仍可复现。现场实际中间件为 Fast DDS 2.6.12。
- 单独装入 `livox-1.2.6-transport1` 发布端配置并重启 `edge-livox-driver2` 后，`/edge/perception/lidar_quality` 连续 304 次报告中，前后雷达每个一秒区间各新增 10 帧，各累计 3,030 帧。其余 15 个容器的 ID 与启动时间全部一致。在独立网络和 ROS 域中，两路同尺寸合成输入用新旧配置均达到 10 Hz，现场证据支持此次配置与驱动重启的联合效果。
- 实车静止时运行 `node artifacts/verification/sdd078-monitor-lidar-continuity/browser-check.cjs --duration 300`。真实 Edge 浏览器的 766 个快照全部显示前后雷达、D435 与配对真彩，真彩 518–1,148 点，时间戳向前更新 763 次，零回退。75 秒独立几何抽检的三源原始预览始终为 4,200 / 2,200 / 650 点。覆盖范围为本次静止工位和当前驱动容器，未执行整车重启或道路运动验收。[浏览器回执](../../artifacts/verification/sdd078-monitor-lidar-continuity/browser-after.json) · [网卡、感知收帧与几何稳定性](../../artifacts/verification/sdd078-monitor-lidar-continuity/field-summary.json)

- **2026-12-04（SDD-078 立项）**：基于实车 `192.168.0.144` CPU 与话题审计（`console` 单核 `98.25%` 吃 `56 MB/s` 裸流、`25` 帧抽检 `18/25` 帧 RGB 消失），立项实施 C++20 高频融合预览下沉与 Python 零高频裸流数据面。
- **2026-12-04（实车部署、UDP 内核缓冲调优与四阶段感知热拔插验收完成）**：
  - 变更路径：`src/edge_perception_cpp/include/edge_perception_cpp/viz_fusion.hpp`、`src/edge_perception_cpp/src/edge_perception_node.cpp`、`src/edge_perception_cpp/test/perception_core_test.cpp`、`console/server/cockpit_streams.py`、`console/web/cockpit.js`、`console/web/map.js`、`ros_adapter/edge_adapter_wheeled/ros_node.py`、`compose/hardware-autonomy.yaml`、`tests/test_cockpit_and_local_fusion.py`。
  - 复测与实机证据：ARM64 `perception_core_test` 通过；Python/JS 回归全通过；实车 `192.168.0.144` 30/30 帧点云/真彩/RGB 零丢帧，4 阶段感知插件热拔插验证 8 个同伴容器 0 重启、`3.98 s` 全自动恢复。
- **2026-12-04（v3 `/dev/shm` 零丢包通道、粘滞体素防跳动、清理闲置标定容器与去黄框验收完成）**：
  - 根因定位：1）`200 KB` `/edge/perception/viz_preview` 走 CycloneDDS UDP 分片在遗留标定容器抢占回环缓冲时连续丢失超 3.5 s 引发三源同时“无新帧”；2）D435 深度 3D 预览未做静止体素 EMA（5 cm Jaccard 仅 `0.45`），且双 Mid-360 选点未加粘滞锁定（瞬态体素踢出稳定体素）；3）`#monitor` 在标定已完成后仍绘制历史四孔板黄色线框。
  - 修复路径：`viz_fusion.hpp`（`pinned_keys_` 粘滞锁 + 高命中优先）、`edge_perception_node.cpp`（`depth_body_voxels_` + 原子写入 `/dev/shm/edge_perception_viz.json` 并在 ROS 话题仅发 `< 250 B` 指针通知，`plugin_version=edge_perception_cpp@2.2.0-shm`，SHA-256 `b3f8416c...`）、`cockpit_streams.py`（SHM 指针按 `seq` 懒加载并保持 3.5 s TTL 清零）、`cockpit.js`（仅在标定进行中绘制黄色标定板线框）；实车按需停止 9 个闲置标定/观测容器。
  - 60 帧（15 s 连续）实车验收：**60/60** HTTP 200；D435 / 前 Mid-360 / 后 Mid-360 / map / scan / imu 全 **60/60 新鲜**；3D 点云锁死 **`7,050..7,050`**（前 `4,200` / 后 `2,200` / D435 `650`）；真彩融合 **60/60**（`808–843` 点）；RGB 画面 **60/60（0 丢帧）**；帧间 5 cm Jaccard 稳定性前雷达 `0.973` / 后雷达 `0.941` / D435 **`0.989`（原 `0.45`）**；C++ `viz_proc_ms` 均值降至 **`6.28 ms`**；15 s 内全机 **`UDP RcvbufErrors` 增量 = `+0`**（原 7.5 s 内 `+1,791`）。
