# 按任务录制与回放

想保留一次故障、一次新场地测试或一次纯软件任务时，可以在下发任务前打开录制。日常启动不会启动录制服务、采集相机或生成视频。每次录制都有自己的 `recording_id`，绑定已有或即将创建的 `task_id`。对同一任务可以做多次录制。

## 看着机器人把陌生环境扫成地图

在下发任务前启动录制。例如在机器人上运行 `sh scripts/record-task.sh hardware start survey-01 take-01`。终端会打印本次录制的实时地图地址。打开页面就能看到第一份观测何时到来、机器人新认识了多少面积，以及重访时改写了多少已知格。没有相机时仍能看到这些变化。地图服务绑定在部署机的回环地址；远程查看可以转发该机的录制端口。校园项目使用自己的端口，以终端实际打印的地址为准。

| 使用场景 | 可选的图像来源 | 建图来源 |
|---|---|---|
| 仿真，想展示机器人与环境的相对位置 | `--overview /实际的Gazebo图像话题`，可同时选择车载 ROS 相机 | 机器人发布的占据栅格 |
| 工厂或走廊，无架设相机 | 直接开始录制；有车载 ROS 图像可另选 `--camera /实际的ROS图像话题` | 相同的占据栅格 |
| 现场已有获准提供全景画面的采集服务 | `--external-overview`，由该服务提交有来源、话题、角色和时间戳的图像 | 相同的占据栅格 |

导出录制后使用下方原有渲染命令，并加 `--layout map`。打开结果目录中的 `map.html` 可以拖动时间轴，切到“整图”或检查一条原始修订。打开 `maps/segment-1/index.html` 可脱机查看已保存的地图，无需重跑任务。重新生成独立查看页面可执行以下命令，将摘要替换为该次 `video.json` 中相应地图段的 `manifest_sha256`。

```sh
python -m task_recorder.map_view --saved-map maps/segment-1 --manifest-sha256 <SHA256> --out saved-map.html
```

地图处在任务声明的坐标系内。传感器短暂看不到某一格时，仍可保留先前观测；新观测可以修正原值。感知节点重锚、地图发布者变化或两张图无法对齐时，页面保留两个可独立查看的段。历史文件的浏览与跨会话续图有不同要求。续图必须显式选择底图、提供可信清单摘要，并确认站点、机器人、标定、地图与发布源仍在相同基准。实机需要独立的定位来源提供这些事实。[坐标与时间契约](../docs/specs/SDD-048-exploration-map.md)

## 从开始到拿到视频

在运行 Edge Agent 的同一个 Docker Compose 项目中操作。先选定任务 ID，再开始录制，随后按原有 Agent 接口用相同 ID 下发任务。下面的例子将任务 `patrol-07` 录为 `take-07`。Windows PowerShell 在项目根目录运行以下命令。

```powershell
# 按需选填已发布的 ROS sensor_msgs/Image 话题；省略时只录任务与 ROS 状态
$env:EDGE_RECORD_CAMERA = '/camera/color/image_raw'
.\scripts\record-task.ps1 sim start patrol-07 take-07
.\scripts\record-task.ps1 sim status take-07
# 使用默认 Console 端口向已有 Agent 提交同一个 ID；这里仅查询状态
$body = @{ id = 'patrol-07'; text = '查询机器人当前位置' } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8765/agent/tasks -Method Post -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body))
# 观察到任务终态后自动结束录制，随后导出
.\scripts\record-task.ps1 sim export take-07 artifacts/recordings/take-07
```

在 Linux 板端将入口写作 `sh scripts/record-task.sh hardware`，后面使用相同的操作和参数。纯软件任务设置 `EDGE_RECORD_SOFTWARE_ONLY=1` 并清除 `EDGE_RECORD_CAMERA`。多套系统并存时使用原系统的 `COMPOSE_PROJECT_NAME`、镜像、插件目录与 ROS 域配置。相机话题名随驱动和现场命名空间配置。

在本项目已有的**校园工作台**，把操作中的 `sim` 换成 `campus`，向校园 Console 提交任务（本机当前端口为 8766）。校园入口会读取运行中的主 Agent 的镜像、ROS 域和实际插件卷。要看车载画面，可以将 `EDGE_RECORD_CAMERA` 设为 `/model/edge_rover/rgbd/image_raw`。RGB 接受 rgb8、bgr8 和 mono8。设置 `EDGE_RECORD_REQUEST_TEXT=1` 可将自然语言原话的脱敏版本也保存到录制中。适合演示，默认关闭。

| 要做什么 | 操作 | 产生的效果 |
|---|---|---|
| 提前开始 | `start TASK_ID RID` | 启用服务，安装现有插件管理器可识别的 `task.record` 服务描述，启动这一次的只读采集 |
| 查看是否正在采集 | `status RID` | 查看来源、已收条数、最近接收时间、一直未到达的来源 |
| 提前结束 | `stop RID` | 只关闭这次录制，任务继续，其他录制独立运行 |
| 取出数据 | `export RID NEW_DIR` | 将已经结束的录制从 Docker 存储复制到指定的新目录 |
| 准备卸载 | `drain`，然后 `disable` | 拒绝新录制，已有录制可以完成。活动数量降为零后才允许卸载 |
| 再次使用 | `enable` | 重新开放接收新录制 |

在开发机离线成片，需要 Python 3.11+、Pillow、FFmpeg、FFprobe 和可显示中文的字体。先导出，再执行下列命令。输出目录含 `index.html`、`task.mp4`、封面和可核查的视频索引。纯软件任务也能生成状态时间线视频。

两段真实回放展示不同的数据源。校园片能看到小车、地图和故障停车。软件片刻意在任务结束后才查询，Agent 单次状态查询只看到成功，录制器仍从持久账本恢复了九条事件，可查看工具发起、响应和验收。[校园任务](../artifacts/verification/unknown-campus/mission-02/video/index.html) · [纯软件工具回放](../artifacts/verification/task-recorder/fast-tool-01/video/index.html)

```powershell
python -m task_recorder.render --recording artifacts/recordings/take-07 --out artifacts/recordings/take-07/video --font C:/Windows/Fonts/msyh.ttc
```

## 把现场、传感器与任务事件剪进同一张画面

选择 `--layout showcase`，一边看真实相机和地图，一边观察最近四秒的采样。校园片优先显示激光最近回波、IMU 实测角速度和下发线速度。速度指令、融合位置和实际传感器回波各有自己的单位与时间戳。感知暂停时，保留的旧地图会显示帧龄，超时的通道会断线。事件卡注明可查的父事件、同一操作或同一任务段；仅在时间上相邻的事件单独标明。

```sh
python -m task_recorder.render --recording <封存目录> --out <新的成片目录> --layout showcase --font <中文字体路径>
```

每条事件都显式标注相同仿真时钟域的校园录像可附加 `--axis stamp_ns --guide tests/system/unknown_campus_video.json`。旧归档缺少域标识，或混录了软件日志和仿真时钟时，使用默认接收时间。打开输出目录的 `index.html` 可以跳章，`opening.png` 和 `cover.png` 分别是片头和中段原帧。核对时间线或引用的源样本时查看 `video.json` 的 `showcase.chapters`。实机的传感器事实由已获设备权限的采集进程提交，视频工作站只读取归档。

### 接入自己的数值通道

以下例子用一个软件任务计算 SHA-256，每处理一块数据便提交累计字节数。这样可以在开发机验证第三方来源如何进入录像。有现成录制服务时直接使用它的地址。独立试用可在第一个终端执行 `python -m task_recorder.service --state artifacts/recordings/showcase-demo`，在第二个终端的 Python 中运行以下代码。

```python
import hashlib, json, time, uuid
from pathlib import Path
from urllib.request import Request, urlopen

rid = "hash-" + uuid.uuid4().hex[:8]
def post(path, body):
    req = Request("http://127.0.0.1:8188/recordings/" + path,
                  data=json.dumps(body).encode(), headers={"Content-Type":"application/json"})
    with urlopen(req, timeout=5) as response:
        return json.load(response)

post("start", {"task_id":rid, "recording_id":rid, "sources":["hash_progress", "mission"]})
def emit(kind, **fields):
    post(rid + "/events", dict(task_id=rid, event_id=uuid.uuid4().hex, stamp_ns=time.time_ns(),
                               clock_domain="demo_unix", kind=kind, **fields))

digest, total = hashlib.sha256(), 0
emit("mission", phase="started", title="开始计算摘要")
for block in [b"edge" * 4096] * 6:
    digest.update(block)
    total += len(block)
    emit("hash_progress", metrics={"bytes":total})
    time.sleep(.3)
emit("mission", phase="finished", title="已完成摘要", detail=digest.hexdigest())
post(rid + "/finish", {"task_id":rid, "status":"COMPLETE", "reason":"hash loop finished"})
folder = Path("artifacts/recordings/showcase-demo") / rid
guide = {"showcase":{"signals":[{"source":"hash_progress", "field":"metrics.bytes",
          "label":"已处理数据", "unit":"B", "max_age_s":0.7}]}}
(folder / "guide.json").write_text(json.dumps(guide, ensure_ascii=False), encoding="utf8")
print(folder)
```

用打印的目录作为 `--recording`，加入 `--guide <打印目录>/guide.json` 即可成片。展示配置最多选择三条数值通道。字段可以使用 `metrics.temperature_c` 等键路径；单位和超时阈值由来源提供方指定。选择过但没有收到样本会显示“等首样”。显式配置的未选来源会显示“未选录”。证据索引保留样本原值、消息时间和接收时间。[设计与验收](../docs/specs/SDD-046-showcase-recording.md)

## 插件怎样接入系统

`compose/task-recorder.yaml` 将服务放在 `recording` profile。可在仓库根目录比较默认配置和启用录制后的服务清单。

```sh
docker compose -f compose.yaml -f compose/task-recorder.yaml config --services
docker compose -f compose.yaml -f compose/task-recorder.yaml --profile recording config --services
```

契约验收在网络隔离的 Linux ROS 容器内运行，需要空闲的回环端口 8090、可写的临时目录和已加载的项目 ROS 环境。在板端镜像内，按仓库结构将 `tests/` 和 `task_recorder/` 只读挂入 `/opt/edge/`，运行以下命令。

```sh
python3 -B /opt/edge/tests/test_plugin_conformance.py --out /tmp/plugin-conformance.json
```

夹具通过原生接口建立录制、采集任务状态与事件并结束录制。随后通用 conformance CLI 对 `task.record` 只读调用 `GET /health` 和 `GET /recordings/{id}`，使用同一录制验证重试、超时及服务进程重启。报告同时保存 evidence Tool 的持久回执、原生 status 的已执行任务回执，以及录制开启和关闭时三项任务的终态、operation ID 和派发次数。里程计样本由隔离 ROS 域中发布的 `/odom` 提供。

两轮任务分别启动生产 Agent 入口和新的里程计发布者。测试观察线程从该 Agent 的 ROS executor 读取 `Robot.odometry()`，等到它返回本轮发布的时间戳再提交成功场景。报告的 `native_odometry_readiness` 保存这两次真实接收的样本。重启检查直接使用原生产启动命令。

已有测试归档时也可以单独验证服务。下面的用例要求测试服务保存已结束的 `status-observation`，它属于已成功的任务 `wp5-status`。对外部已运行的进程，CLI 在报告中将进程重启项记为未执行。

```sh
fixtures=tests/fixtures/plugin-conformance
python3 -m edge_contracts.conformance --manifest "$fixtures/recorder.manifest.json" \
  --url http://127.0.0.1:8188 --cases "$fixtures/recorder.cases.json"
```

| 组件 | 输入 | 输出与用途 |
|---|---|---|
| 录制服务 | 显式开始命令、已声明来源、绑定任务的事件与附件 | 保存 SQLite 事务记录。按 `GET /recordings?task_id=…` 找回录制，按游标读取事件 |
| Agent 观察器 | 原系统的任务状态查询与按序事件分页接口 | 记录看到的状态和步骤数；从序号 0 分页补收已留存的工具调用、响应、验收等事件的类型与标识。可按源序号回到任务账本查原件 |
| ROS 来源 | 选择的相机、在线地图、融合位姿、速度指令、当前任务相关的事件总线消息 | 写入带源时戳的抽样。地图和位姿是当前机器人数据；并行任务共用机器人的物理观测 |
| 其他模块 | HTTP POST 到 `/recordings/RID/events`，携带 `task_id`、`event_id`、`kind`、`stamp_ns` 和业务字段 | 可加入新的阶段、测量或诊断来源。相同事件 ID 重投去重，内容冲突有显式错误 |
| 离线渲染 | 导出的 `recording.json`、`media/mission/timeline.jsonl`、图像与栅格 | 生成视频和可点击的章节；不参与运动控制和任务验收 |

相机、地图等现场观测从启用时开始。要保留完整过程，请先开始录制再提交任务。已结束任务仍可补收 Agent 账本里留存的工具事件，使用同样的开始命令。托管入口默认开启 `agent_trace`，可用 `EDGE_RECORD_AGENT_TRACE=0` 关闭。请求原文、工具参数与返回正文各有不同的保留范围，参见 [CLI 记录字段](CLI.md)。

未选择相机时仍有状态和地图证据；选择相机却一直收不到帧，会在 `missing_sources` 中看到 `rgb`。已收到过的来源可按时间线和 `stream_timing` 查中途断流。记录既保留各来源的采集时间，也保留服务接收时间。软件观察器与 ROS 仿真时钟混用时默认按接收时间渲染；所有来源都使用同一时钟才选择 `--axis stamp_ns`。

服务每次录制默认限额 256 MiB，可用 `EDGE_RECORDING_MAX_MIB` 配置。达到限额标记 `LIMIT_REACHED`，进程重启后把此前仍活动的录制标记为 `INTERRUPTED`。两种情况都能导出已提交的数据。导出和视频另占空间，部署者需根据相机码率、任务时长与保留周期准备磁盘。本版长时间任务需提前规划容量，尚无分段滚动归档。精确回放全部原始激光、IMU 包或零丢帧录像，需要专门的数据源和相应的存储预算。[HTTP 和纯软件观察器用法](CLI.md) · [设计和验收契约](../docs/specs/SDD-044-task-recorder.md)

完整的教学楼门厅演示按任务展示激光、IMU、控制指令、规划与故障恢复。下载原始归档可重新选择布局，按时间线序号核对具体一帧。[播放器](../artifacts/verification/recording-showcase/mission-01/index.html) · [原始归档与复现命令](../artifacts/verification/recording-showcase/mission-01/README.md)

## 宣传大片与全链路多视角导播插件（`recorder.promo-studio`）

面向大型校园长程巡航、传感器自标定与新任务演示，`task_recorder.promo_studio` 提供零运动控制权的实时多视角导播服务（`showcase.promo_record`），自动同步捕获机器人运动轨迹、全局正射/跟车/局部三维/校园三维数字孪生/ROAM 四通道语义图层切换、边界诊断上报与事件流转，并一次生成 **`task-full.mp4`（1× 完整归档片，内嵌章节）**、**`task-promo.mp4`（关键节点原速 + 长直道自动倍速精剪宣传片）** 与 **`showcase.html` 交互播放器**：

```powershell
python -m task_recorder.promo_studio record `
  --url http://127.0.0.1:8912/exploration-mission.html `
  --preset campus-tour `
  --out artifacts/verification/sdd064-campus-long-horizon-20261127/promo-run
```