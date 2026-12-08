# ARM64 首次上板

现场包包含运行于 CPU 的 linux/arm64 硬件镜像、同一提交的源码、`IMAGE`（镜像标签）、`REVISION`（完整提交号）和 `SHA256SUMS`。在装有 Linux Docker Engine 的 RK3588 和 Jetson Orin 上使用相同镜像。板端需有厂商 BSP 和可发布 ROS 2 消息的驱动。x86-64 工控机可在本机从源码构建 amd64 镜像。[板型与加速器说明](deployment.md)

## 已部署的灵遨车一键启动传感器

在灵遨站点双击桌面上的「传感器启动与质量检查」，或运行 `~/.local/bin/edge-sensors`。安装了本版车端投影的机器也可运行 `sh scripts/robot.sh sensors`。启动器复用现有相机和监控服务，根据站点声明恢复缺失的 Livox 驱动，再连续检查 15 秒。前后雷达实际收帧率均须达到 8 Hz，D435 深度、RGB、标定版本与真彩配对须全部通过。终端显示结果，站点目录的 `last-sensor-quality.json` 保存最近一次质量验收。

首次配置使用现有板端工作树和站点目录，在车身静止且没有活动运动任务时执行下列命令。安装器保留旧驱动，验收成功后启用用户级 `edge-sensors.service`。此站点使用已启用的用户驻留服务，开机可直接运行。

```sh
sh capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/install.sh
```

安装器默认使用 `~/edge-agent-ros`、`~/edge-site` 与现有厂商软件目录。可通过 `EDGE_SITE_CHECKOUT`、`EDGE_SITE_DIR`、`EDGE_LIVOX_DRIVER`、`EDGE_LIVOX_SDK`、`EDGE_LIVOX_CONFIG` 指定实际路径。用户单元日志可通过 `journalctl --user -u edge-sensors.service -b` 查看。[现场验收与回退](specs/SDD-078-cpp-viz-fusion-and-zero-high-freq-python.md)

## 1　在板端的包目录加载

把整个包目录复制到板端，进入一个还没有 `edge-agent-ros/` 子目录的位置。以下命令在一个 shell 中运行，`cd` 之前的位置就是 `SHA256SUMS` 所在目录。可先检查 `uname -m` 显示 `aarch64` 并确认 Docker 使用本地 Linux 引擎。

```sh
docker compose version
sha256sum -c SHA256SUMS
export EDGE_HARDWARE_IMAGE="$(cat IMAGE)"
expected_revision="$(cat REVISION)"
docker load -i hardware-linux-arm64.tar.gz
test "$(docker image inspect "$EDGE_HARDWARE_IMAGE" --format '{{.Os}}/{{.Architecture}}')" = linux/arm64
test "$(docker image inspect "$EDGE_HARDWARE_IMAGE" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" = "$expected_revision"
tar -xzf edge-agent-ros-source.tar.gz
cd edge-agent-ros
docker compose -f compose.hardware.yaml -f compose/hardware-observe.yaml config --quiet
```

校验、镜像检查或 Compose 解析任何一项失败，先修复后再继续。源码包是固定提交的快照，离线模式直接使用 `IMAGE` 中的标签即可。后续命令都在刚解压的 `edge-agent-ros/` 下执行；新开 shell 时重新导出上面的镜像标签和下面的现场配置。

## 2　确认输入后再开放任务

用板端实际参数替换下面的示例，读取状态页的是板端回环地址。可在开发电脑运行 `ssh -L 8765:127.0.0.1:8765 用户名@板端地址`，再打开 `http://127.0.0.1:8765/`。

```sh
export EDGE_ROBOT_ID=rover-01 EDGE_ROS_DOMAIN_ID=36
export EDGE_ODOM_TOPIC=/robot01/odom EDGE_IMU_TOPIC=/robot01/imu EDGE_SCAN_TOPIC=/robot01/scan
export EDGE_ODOM_FRAME=odom EDGE_BASE_FRAME=base_link EDGE_IMU_FRAME=base_imu EDGE_LASER_FRAME=front_laser
sh scripts/deploy.sh hardware observe
mkdir -p artifacts/verification/field
sh scripts/deploy.sh hardware preflight > "artifacts/verification/field/$(date -u +%Y%m%dT%H%M%SZ)-inputs.json"
```

观察模式启动感知、Console 和 `task-facts`。控制 Agent 停机时，仍可从工作台的任务列表和运行复盘读取这台机器已保存的任务与步骤。只有事实服务以只读方式挂载任务卷。它在板端回环地址监听，默认端口 8091，可通过 `EDGE_FACTS_PORT` 调整。

退出码 0 表示选定话题、坐标系和连续采样达到现场预检条件。只接里程计时可以先运行 `sh scripts/deploy.sh hardware preflight odom`。查看故障与时钟偏差的解释，请从解压后的源码打开 `docs/deployment.md`。

如果 `observe` 最后显示 `Connection refused`，记下当时的端口、机体 ID 和版本，保留容器与数据卷。在同一目录、同一组环境变量下运行以下指令，区分容器退出、工作台仍在启动、端口未监听和传感器缺失。

```sh
sh scripts/deploy.sh hardware status
sh scripts/deploy.sh hardware logs console perception
sh scripts/deploy.sh hardware observe
sh scripts/deploy.sh hardware preflight
```

看到 `Console ready` 后，再查看预检报告中的 `task_proxy_mode`、`robot_id`、`ros_domain_id` 与 `issues`。例如在未连接驱动的台架上，工作台就绪后仍应报告 `odom.missing`、`imu.missing` 和 `scan.missing`。在确认身份和输入前保持只读。

## 3　启用任务与退回观察

### LingAo / Orin NX 的现场接线与任务范围

当前发布投影的根 README 来自 `deploy/robot/README.md`。其中“启动完整 Agent 与实车自主闭环”描述的是基础多服务组合，段落内的 `ready: true` 只覆盖基础图检查。它没有安装从 D435 图像识别语义设施的来源，也没有核对新旧控制权和账本卷。“空白场地自主探索与六层语义地图晋升”仍须通过下列现场见证。已部署的旧版本保留原手册，按 `cat ROBOT_SOURCE` 对照同版源代码与镜像，再选择对应入口。

只读检查继续使用 `sh scripts/robot.sh observe`。基础自主组合 `compose.hardware.yaml` 加 `compose/hardware-autonomy.yaml` 启动独立服务。已交接的收敛站点使用下面的双容器入口。两种配置均依赖现场底盘驱动、感知、定位和停稳见证的正确归属；双容器还由外部站点提供 Console、传感器、融合位姿及既有控制保护链。工作台与 Survey 的启动成功只证明服务在监听。

**设施识别。** 基础图探针检查里程计、扫描、地图等 ROS 拓扑。新建场地语义图还需要已部署的视觉识别源。当前公开组合没有启动从 D435 图像识别设施的提供者。`perception.semantic_local_bridge` 默认关闭视觉后端，其 `offline_facility_sign` 后端接收上游检测/OCR/标签、时间与图像来源，结合深度及标定定位目标。配置完成后，在同一 ROS 域和镜像内运行以下只读检查；自定义话题应替换命令中的话题名。

```sh
python3 -B -m ros_adapter.graph_inspector --require-tf --require-semantic-topic /edge/semantic/observation
```

基础多服务站点可通过 `docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml exec -T ros-graph-probe python3 -B -m ros_adapter.graph_inspector --require-tf --require-semantic-topic /edge/semantic/observation` 在其镜像内执行。收敛站点在下述启动和交接完成后，使用 `docker compose --project-directory . -f compose/orin-nx-embedded.yaml exec -T control-plane python3 -B -m ros_adapter.graph_inspector --require-tf --require-semantic-topic /edge/semantic/observation`。新版选项可先通过 `python3 -B -m ros_adapter.graph_inspector --help` 核对。

输出 `readiness_scope=ros_graph` 且 `ready=true` 代表所选图拓扑满足要求。现场再以独立辨认的设施，检查新鲜观察的图像来源、标定、深度、多个视角和地图中确认的实体与入口；该步骤通过后才开放“自主发现设施并导航”。既有已发布地图上的只读试算可以独立验收。

**Orin 收敛站点。** 在板端包根目录导出既有站点环境。使用与 `ROBOT_SOURCE` 一致的 ARM64 `EDGE_HARDWARE_IMAGE`、已核准的 `EDGE_SURVEY_CALIBRATION_ID`、`EDGE_SURVEY_SITE_DIR`（含 `site.json`）、`EDGE_PLUGINS_DIR`、`EDGE_HARDWARE_AUTONOMY_DIR`、`EDGE_MODEL_ROUTES_DIR`。外部卷由该站点原部署交接，核对 `EDGE_CORE_STATE_VOLUME`、`EDGE_TASK_STATE_VOLUME`、`EDGE_SURVEY_STATE_VOLUME`、`EDGE_SURVEY_MAP_VOLUME`、`EDGE_MODEL_JOURNAL_VOLUME` 和 `EDGE_CALIBRATION_STATE_VOLUME` 对应原卷。先执行配置检查：

```sh
sh scripts/robot.sh orin config --services
```

应只列出 `realtime`、`control-plane`。保存旧 Compose 配置、镜像摘要、原卷名、停车锁及在途 operation ID。由原控制器停稳并交接账本，确认端口及运动出口各有唯一所有者，外部感知、GNSS、Body Runtime、guard、mux、原厂遥控和急停按本站配置在线。现场负责人批准有人值守切换后执行：

```sh
EDGE_HARDWARE_AUTONOMY_ACK=1 sh scripts/robot.sh orin start
sh scripts/robot.sh orin status
```

回退时先由原运动所有者停车、核对原操作与双轴零速见证，再用同一环境运行 `sh scripts/robot.sh orin stop`。恢复备份镜像与配置，绑定同一组账本和地图卷，再检查原任务终态与停车锁。恢复只读观察前先交接该模式所需的端口与设备。容器停止命令保留外部卷。需要诊断进程内调用时，在原站点环境设置 `EDGE_DISABLE_INPROCESS_PROVIDERS=1` 或 `EDGE_DISABLE_BINARY_GRID=1`，停稳并按上述步骤重建控制面后生效。

### 其他板端配置

1. 核对机器人 ID、在途任务账本和实际 ROS 域。保持机体执行器未使能，运行 `sh scripts/deploy.sh hardware start`，向工作台下发“报告当前位置”。比对 ROS 里程计与任务 Session 的采样时间、frame、位置和 trace。
2. 真机移动需另行安装与机体匹配的控制驱动，实现 `edge_interfaces/action/NavigateTo` 的网关，接入机体侧限速、通信失联停车和物理急停。在批准的现场条件验证取消、停稳和人工接管，再开放短距离运动。上板包没有为所有底盘提供通用运动控制器。
3. 退回观察时，先用机体控制器取消运动并独立确认停稳，再执行 `sh scripts/deploy.sh hardware stop core agent` 和 `sh scripts/deploy.sh hardware observe`。设备制动及急停由机体负责；关闭容器只会停止软件进程。
