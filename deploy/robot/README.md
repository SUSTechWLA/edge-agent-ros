# Edge Agent ROS · 机器人部署版

在装有 Docker Engine 和 Compose v2 的 Linux 计算单元运行。该分支由研发仓库生成。`ROBOT_SOURCE` 记录对应的完整研发提交。本地标定和任务数据分别保存在每台车的工厂卷和 Compose 卷。

## 第一次启动

ARM64 离线包可在 RK3588 或 Jetson 的 Linux 系统上按下列步骤展开。镜像包含 CPU 运行时；GPU 加速与具体板卡驱动按现场配置。已有部署代码与镜像的板子直接运行下一组启动命令。

```sh
sha256sum -c SHA256SUMS
git clone -b deploy/robot edge-agent-ros-robot.bundle edge-agent-ros
docker load -i hardware-linux-arm64.tar.gz
cd edge-agent-ros
```

```sh
export EDGE_ROBOT_ID=rover-001 EDGE_ROS_DOMAIN_ID=72
sh scripts/robot.sh observe
sh scripts/robot.sh preflight
```

第一条启动命令在本地镜像缺失时构建它，仅开启观测服务；首次构建需要可用的 ROS 基础镜像与软件源。离线工位可事先加载**同一源码版本**对应架构的镜像并设置 `EDGE_HARDWARE_IMAGE`。工作台默认在板端回环地址的 8765 端口。ROS 驱动运行在板端或兼容的 host-network 容器内，设备话题、frame 和 ROS 域按车配置。基础预检默认检查二维扫描、里程计和 IMU；三维雷达和相机由工厂采集程序分别验证。车上尚无二维扫描时可先运行 `sh scripts/robot.sh preflight odom imu`。

## 在台架验证插件组合

默认的 `sh scripts/robot.sh observe` 启动 Console、感知和只读任务事实服务。控制 Agent 离线时，可在工作台复盘历史任务。需要验收软件插件时，可在同版硬件镜像上增加下列步骤。`profiles/observe.json` 选择零个插件，`profiles/bench.json` 选择 `capabilities/soft-pilots/pack.json` 中的 Session、证据查询和数列计算。先确定部署分支的提交和 `ROBOT_SOURCE`，再将工位目录指定在代码仓外。以下命令使用已验收的本地镜像、Docker Compose v2 和 Python 3 标准库。

```sh
export EDGE_HARDWARE_IMAGE="edge-agent-ros/hardware:robot-$(cut -c1-12 ROBOT_SOURCE)"
sh scripts/robot.sh build
export EDGE_SOFT_SITE="$HOME/edge-sites/bench-001"
python3 scripts/prepare_soft_pilots.py --image "$EDGE_HARDWARE_IMAGE" --source-commit "$(cat ROBOT_SOURCE)" \
  --profile profiles/bench.json --site "$EDGE_SOFT_SITE"
# 将上一条命令输出的 lock 与版本记录一起保存；以下使用该工位批准的 64 位十六进制值。
export EDGE_PACK_LOCK='<approved lock>'
sh scripts/robot.sh plugins check
sh scripts/robot.sh plugins bench
sh scripts/robot.sh plugins status
```

软件台架验收完成后，执行 `sh scripts/robot.sh plugins start`。该命令核对活动插件、锁定清单和任务账本，在同一配置中启动 Agent 并开启 Console 的任务提交接口。可在工作台下发“求输入数列的平均值 [2,4,6]”，检查任务终态、`derived.series_mean` 的执行证据和数值 4。该启动路径只拉起 Console、Agent 与只读事实桥，软件提供者沿用台架实例，底盘 Core 和设备驱动保持原有状态。发现已有 Agent、Core 或未交接任务时，应核对原任务与设备状态，再在原部署完成交接。

锁定清单包含每个插件的 semver、实际代码／镜像摘要、配置摘要和策略。可通过 `--override /站点目录/override.json` 对同一 profile 派生新的工位目录。例如 `{"disable":["evidence.query_evidence"]}` 会关闭 SQL 插件。配置按描述符校验，禁止新增未知 ID、扩大效果类别、替换执行入口或取消强制审批。应先核对新旧锁并确认原任务完成；已有活动版本不一致时，整批准入失败并保留原来活动的版本。变更以新目录发布，旧目录、原镜像和任务数据卷保留，方便回退。回退到上版锁同样需完成原任务、排空、确认卸载后再按上版清单接纳。

台架启动器在既有 Core 或 Agent 运行时拒绝切换。台架只启动感知、只读 Console、经过锁定的软件提供者和 GET 事实网关；不能通过 Console 提交机器人任务。调用注册表的 `soft-admin` 无外网且不挂载设备。软件提供者仅加入内部网络，GET allowlist 通过 Unix socket 读取板端回环 Console 的公开会话/事实。台架上用户看到“已接纳”后还应检查 Fiber 就绪、独立健康探测和本机观测。实际车上需要运动或读取原始设备的能力，应在相应 physical 提供者部署后，通过现场独立验收、停止协议、设备租约和原操作对账交接。为软件插件签发锁不会授予设备访问权。

### 相机与独立验收器

相机台架使用单独的站点目录。相机进程订阅站点批准的 ROS Image 话题，验收器通过独立证据核验，控制器保存租约、停止记录和原操作账本。板端交付包不附模拟相机发布器。首先用实际板端镜像生成独立的相机部署批准并留下打印的摘要。

```sh
CAMERA_APPROVAL="$HOME/edge-sites/camera-approval-001"
python3 scripts/prepare_physical_camera.py --image "$EDGE_HARDWARE_IMAGE" --source-commit "$(cat ROBOT_SOURCE)" \
  --source-id camera.front --topic /physical/camera/image --ros-domain-id 161 --site "$CAMERA_APPROVAL"
export EDGE_SOFT_SITE="$HOME/edge-sites/combined-bench-001"
python3 scripts/prepare_soft_pilots.py --image "$EDGE_HARDWARE_IMAGE" --source-commit "$(cat ROBOT_SOURCE)" \
  --physical-site "$CAMERA_APPROVAL" --profile profiles/bench-camera.json --site "$EDGE_SOFT_SITE"
export EDGE_PACK_LOCK='<approved combined pack lock>'
sh scripts/robot.sh plugins check
sh scripts/robot.sh plugins bench
sh scripts/robot.sh plugins camera-check
sh scripts/robot.sh plugins camera-bench
sh scripts/robot.sh plugins camera-status
```

需要让 Agent 使用这个相机时，在同一组合站点和锁上完成上述两组台架核查，然后执行 `sh scripts/robot.sh plugins camera-start`。此入口把软件与相机的 Unix socket 一起交给 Agent。它会检查原相机控制器处于 `ACTIVE`、旧操作已对账，且切换完成后原控制器容器身份一致。启动命令本身不会提交采集或运动任务。站点缺驱动、独立见证或停稳确认时，先检查 `camera-status` 的状态与原操作；保留原进程和数据卷进行核对。

`camera-check` 对照实际 Docker 平台镜像、部署提交、相机和验收器入口、传感器标识、ROS 话题、域、挂载及网络隔离。只有 `camera-bench` 明确下达后才启动相机台架，并再次核对已启动容器。站点须在板端提供正确的设备驱动、时间线和独立见证；缺项会使采集保持未证实。未装驱动时可以执行只读检查并查看台架状态。镜像不一致或活动控制服务占用当前项目时，请先查原部署与未完成租约。回退先执行 `sh scripts/robot.sh plugins camera-drain`，等待 `camera-status` 显示已确认停止，再执行 `sh scripts/robot.sh plugins camera-stop`。该命令依次释放租约、停止原相机进程、登记 Docker 退出证据。原操作保持原绑定。已锁定的 physical 条目只交给 P2 部署通道；soft 管理器不能安装它。

## 传感器外参自动标定（Edge Agent 驱动）

在静止锁死底盘的前提下，可使用四孔 ArUco 标定板由 Edge Agent 自动驱动观测诊断、缺姿提示、样本录制、去重、外参求解与独立留出验证：

```sh
# 1. 复制硬件配置模板到仓库外工位目录，按实测靶板尺寸（单位：米）与传感器话题填写
cp calibration/station/hardware-four-hole.example.json "$HOME/edge-sites/installed-sensors.json"

# 2. 设置实机 DDS 域、宿主机网关与本地 Ollama 地址（Jetson Ollama 服务端建议开启 OLLAMA_FLASH_ATTENTION=1 与 OLLAMA_KV_CACHE_TYPE=q8_0），执行上线前预检
export EDGE_CAL_HOST_GATEWAY=172.17.0.1
export EDGE_CAL_ROS_DOMAIN=61
export EDGE_CAL_OLLAMA_URL="http://172.17.0.1:11434"
export EDGE_CALIBRATION_CONSOLE_BIND=0.0.0.0
python3 scripts/calibration_station.py preflight \
  --mode hardware \
  --profile "$HOME/edge-sites/installed-sensors.json" \
  --ollama-model qwen3:4b-instruct \
  --check-live

# 3. 启动实机标定工位，访问 http://<板端IP>:8911 下发「请帮我标定当前传感器」
python3 scripts/calibration_station.py up \
  --mode hardware \
  --profile "$HOME/edge-sites/installed-sensors.json" \
  --ollama-model qwen3:4b-instruct

# 4. 标定验收完成后停止工位（标定状态卷保留）
python3 scripts/calibration_station.py down \
  --mode hardware \
  --profile "$HOME/edge-sites/installed-sensors.json"
```

若现场 Livox MID-360 尚未在宿主机发布原生坐标系点云，可附加 `--passive-livox` 并配置 `EDGE_CAL_HW_OBSERVER_IMAGE`、`EDGE_CAL_LIVOX_IFACE`、`EDGE_CAL_LIVOX_DEST`、`EDGE_CAL_LIVOX_IP`、`EDGE_CAL_LIVOX_ID`、`EDGE_CAL_LIVOX_FRAME` 启动只收点云桥。需要同步标定传感器时间偏移时附加 `--with-clock`。

## 工厂标定

把 `calibration/station/*.example.json` 复制到独立工位目录，分别命名为 `profile.json` 和 `bindings.json`。用实际测量和实物序列号填写空值，给 `EDGE_FACTORY_DIR` 设置该目录的绝对路径。工装适配器可选提供 `targets.json`，运行 `sh scripts/robot.sh fit-targets` 求一个传感器的安装外参并交由工位核对。随后执行

```sh
sh scripts/robot.sh factory
sh scripts/robot.sh calibration-status
```

标定版本与机体、设备身份和工装观测绑定。更换支架或传感器后重新采集。查阅同一研发提交的 `docs/rover-commissioning.md` 可以获得工位文件格式、探索仿真及真机接入说明。首次运动需安装并验收本车定位、导航和急停适配。此版本默认交付硬件只读启动。

## 启动完整 Agent 与实车自主闭环（LingAo + Jetson Orin NX）

现场只读验收通过后，`sh scripts/robot.sh start` 启动基础 Core、Agent、工作台、Session 与取证服务。可用 `sh scripts/robot.sh status` 和 `sh scripts/robot.sh logs` 查看所选部署。停稳并完成任务交接后，可执行 `sh scripts/robot.sh stop` 停止服务，数据卷保留。切换回只读观测时重新执行 `observe`。

当实车（如灵遨四驱底盘 + NVIDIA Jetson Orin NX，Ubuntu 22.04 + ROS 2 Humble，`ROS_DOMAIN_ID=61`、`ROS_LOCALHOST_ONLY=1`）已启动原厂底盘驱动、双 Livox MID-360 与相机驱动，需要开启**空白探索建图、六层交互式语义地图工作台与 ROAM 自然语言导航**时，叠加 `compose/hardware-autonomy.yaml` 启动实车自主闭环栈：

```sh
# 1. 以与宿主机一致的 ROS 2 Humble 发行版构建板端镜像（离线车端可直接 docker load 已构建镜像）
EDGE_ROS_DISTRO=humble EDGE_ROS_DOMAIN_ID=61 \
  docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml build core

# 2. 确认底盘遥控器处于可随时抢占档位（:7070 vehicle_mode_mux -> vehicle_web_remote 保持在线），显式确认 attended_hardware 后拉起全栈
EDGE_ROS_DISTRO=humble \
EDGE_ROS_DOMAIN_ID=61 \
EDGE_ROS_LOCALHOST_ONLY=1 \
EDGE_HARDWARE_AUTONOMY_ACK=1 \
EDGE_OLLAMA_URL="http://127.0.0.1:11434" \
  docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml up -d

# 3. 执行 ROS 2 计算图、QoS、服务与 TF 在线自省预检（或访问 http://127.0.0.1:8137/graph）
docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml \
  exec edge-adapter-wheeled python3 -B -m ros_adapter.graph_inspector
```

预检输出 `"ready": true` 后，打开 `http://<板端IP>:8765/exploration-mission.html`（页面顶栏显示 `实车在线`）：
- **无预建图在线导航（类似 ROAM 野外模式）**：直接下发局部相对坐标或室外 WGS84 经纬度指令（如 `前往 经纬度: 30.26381, 120.12154`），系统在 `live-rolling-window` 实时滚动栅格上边避障边推进。
- **空白场地自主探索与六层语义地图晋升**：在室内或园区首次进场时下发 `自主探索当前区域并发布地图`，`survey-session` 自动执行前沿探索、多视角语义地标确认并持久化标准地图，随后即可直接下发纯自然语言地点与绕楼拓扑巡检指令。
- **任意 SLAM 后端零侵入切换**：上层导航不耦合具体 SLAM 节点，默认读取 `ros_adapter/slam_manifests/fast_livo2.json`，亦可通过 `--slam-backend lio_sam|rtabmap|slam_toolbox|wheel_imu_local` 切换。
- **云端高智商大模型自修复与有界直接控车（可选）**：叠加 `-f compose/model-provider.yaml -f compose/frontier-brain.yaml` 并提供对应厂商密钥文件（`EDGE_ANTHROPIC_KEY_FILE` / `EDGE_OPENAI_KEY_FILE` / `EDGE_GEMINI_KEY_FILE` / `EDGE_DEEPSEEK_KEY_FILE`），可在边缘端遇到复杂受阻时请求 Claude / GPT-Astra / Gemini 生成受控修复方案，或在 `20 Hz` 本地 `SafetyShield` 激光净空硬否决与脉冲自动驻留保护下启用前沿大模型直接控制。
- **一键急停与安全回退**：遥控手柄拨杆或 `:7070` 急停优先抢占底盘；软件侧执行 `docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml down` 后运行 `sh scripts/robot.sh observe`，即可撤下全部运动与网关容器，回到零控制权只读观测模式。

## 在板端录制一个任务

若相机或激光已经由现场批准的设备插件管理，录制器可以接收该插件提供的观测摘要。开启方式示例为 `sh scripts/record-task.sh hardware start visit-lobby lobby-01 --external-sensor laser_scan --external-sensor imu`。采集插件向该录制的 `/recordings/lobby-01/events` 提交与任务匹配的时间、来源和物理量。核对 `counts` 和 `missing_sources` 后再导出。部署账号需为生产者提供受控的归档连接。`--laser-scan` 与 `--imu` 是 Gazebo 实验专用选项。视频在开发工作站从已封存的导出目录渲染，板上可专注于采集。

先按现场配置启动 Agent，取一个你准备提交或已经提交的任务 ID。例如，以下命令为 `visit-lobby` 创建独立录制 `lobby-01`。录制器从第一个命令开始观察。提交任务仍使用现有工作台或 Agent 接口。

```sh
EDGE_RECORD_CAMERA=/camera/color/image_raw sh scripts/record-task.sh hardware start visit-lobby lobby-01
sh scripts/record-task.sh hardware status lobby-01
sh scripts/record-task.sh hardware export lobby-01 /data/exports/lobby-01
```

相机为可选的 `sensor_msgs/Image` 话题。去掉第一个命令的环境变量，仍会采集时钟、融合地图、位姿、速度命令、该任务的总线事件和 Agent 状态。纯软件任务用 `EDGE_RECORD_SOFTWARE_ONLY=1` 开录。传入与板端部署相同的 `EDGE_ROS_DOMAIN_ID`，容器会将其设置为 `ROS_DOMAIN_ID`。同时录制时，位姿、地图、相机等是同一物理平台的观察，任务状态和带任务标识的事件才可归因到指定任务。

默认部署关闭录制。第一次 `start` 会发布 `task.record` 服务并为指定 ID 开启一个采集器。返回的 `sources` 是申请的来源；`counts` 和 `missing_sources` 说明哪些实际有数据。观察到任务终态后录制自动完成。也可 `sh scripts/record-task.sh hardware stop lobby-01` 提前停录；同车其他录制继续工作。对已关闭的录制使用 `export` 导出到新目录，查看 `recording.json`、`media/mission/timeline.jsonl` 与实际采集的图像。

下线时 `sh scripts/record-task.sh hardware drain` 会拒绝新录制。所有录制收尾后执行 `sh scripts/record-task.sh hardware disable` 撤销服务并停止归档进程，证据卷保留。在途任务会使 `disable` 返回代码 2，可等待自动收尾或按 ID 手工停录后重试。重新开放准入使用 `sh scripts/record-task.sh hardware enable`。复盘时分别查看 `status`（如 `FINISHED`）与 `task_status`（如 `SUCCEEDED` 或人工停录时的 `STOPPED`）。

## 目录和更新

| 路径 | 现场用途 |
|---|---|
| `scripts/robot.sh`、`compose.hardware.yaml`、`compose/`、`docker/` | 板端主入口、分层 Compose 覆盖文件（含 `compose/hardware-autonomy.yaml` 实车自主闭环层）、容器启动环境 |
| `scripts/calibration_station.py`、`compose/calibration-*.yaml` | 实机传感器自动标定预检与工位编排 |
| `src/`、`edge_contracts/`、`agent/`、`client/`、`ros_adapter/` | ROS 接口、零依赖公共契约、任务内核、插件管理及异构底盘/SLAM 标准适配层 |
| `navigation/`、`calibration/`、`exploration/`、`perception/` | 四通道 ROAM 走廊与拓扑路线规划、标定、空白探索会话与 SLAM/RTK 融合感知 |
| `console/`、`sessions_plugin/`、`evidence/` | 本机工作台（含六层交互式语义地图）、会话与取证 |
| `task_recorder/`、`scripts/record-task.sh`、`compose/task-recorder.yaml` | 可选的按任务录制、独立采集、实时累计地图与归档 |
| `capabilities/`、`profiles/`、`contracts/`、`policies/`、`model_provider/` | 站点能力包与锁（含 `capabilities/hardware-autonomy/`）、运行契约、恢复策略和模型适配 |

要在一次现场探索中看地图，先运行 `sh scripts/record-task.sh hardware start survey-01 take-01`，随后按正常授权入口提交同名任务。终端会显示实时地图地址；只读访问即可看到新发现、已知格修订与定位重置。没有外部相机时使用相同命令。车载图像可用 `--camera /现场图像话题` 选取，已授权的场地相机可用 `--external-overview` 单独加入。导出录制到工作站后，选择 `--layout map` 生成回放和各段地图。这些步骤不授予运动控制权限。

每次上板固定部署提交和镜像标签；SDK、研发资料与仿真验收留在研发分支。待设备停稳并完成在途操作交接后切换版本。回退选用先前的部署提交及配套镜像。现场配置在板外保存备份，保留设备数据卷。
