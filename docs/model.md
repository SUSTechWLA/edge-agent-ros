# 在 Docker 中使用本地和云端语言模型

[查看三种路由配置](wiki/Cloud-Frontier-Brain-and-Direct-Control.md) · [自主委托实测](testing/sdd194-missions.md)。常规部署、Orin NX Docker 限额仿真和[独立任务实验](../research/trek-194/README.md)使用各自的模型配置。混合实验仅在明确授权后将规划冲突或选品冲突发往 DeepSeek Flash，常规部署不会自动开启云端。

部署本地 Qwen、接入 DeepSeek 或在运行中的 Agent 上切换模型，可使用独立的 Model Adapter。规划器、设计作者和编码作者继续使用原有 Ollama 请求格式；只有明确选择云模型的调用才进入云端。已有部署直连本地 Ollama 的方式见下文。[快速安装、切换与恢复](perception-model-quickstart.md) · [适配器协议与错误码](../model_provider/README.md) · [实际工作台验证](evidence/workbench-model-routing.json)

从工作台提交“帮我瞧瞧这台小车眼下朝向哪边、停在什么地方，把当前的测量结果告诉我就好”。Agent 将当前可用能力及参数传给模型，检查模型返回的计划，再从 ROS 话题读取实际测量值。任务详情中的 `provider` 能区分固定指令解析（`local`）和 Ollama 推理（默认模型为 `ollama/qwen3.5:2b`）。坐标、朝向和速度都应能追溯到步骤的 `evidence`。

## 在哪个入口选择模型

| 使用场合 | 路由与权限 |
|---|---|
| 普通桌面仿真 | 默认本地 Qwen3.5-2B（`qwen3.5:2b`，保留 `qwen3:1.7b` 显式别名），经 Ollama 提供服务。下节给出普通 Compose 的启动命令。 |
| [Orin NX 桌面限额仿真](testing/sdd192-llama.md) | 默认直连 llama.cpp 加载预置 Q8_0 文本权重（`qwen3.5:2b`，跳过视觉投影器，8192 上下文、2 线程，内存峰值约 2,877 MiB；仍支持 `EDGE_OLLAMA_MODEL=qwen3:1.7b`）。需要 Ollama 时显式设 `EDGE_ORIN_BACKEND=ollama`。此选择不改变实机服务。 |
| [自主委托独立研究目录](../research/trek-194/README.md) | 受信部署方在独立站点的 `MissionRouting` 中选 `local`、`cloud` 或 `hybrid`。普通模型启动命令不会启用这个站点或批准云请求。 |

[双路配置示例](../model_provider/llamacpp/qwen3.5/mission/routes.json)登记本地 `qwen3.5:2b` 和 `deepseek-flash`。受信站点逐次核对出站内容和任务授权。发起复核前已知断网时，混合模式保留本地复核。已发出的请求如果结果不明，先核对原调用号。凭据保存在仓库外，仅供 Adapter 读取。退回本地模式前先停止接单、核清在途请求，再用[本地路由](../model_provider/llamacpp/qwen3.5/routes.json)重建实例。模型建议不能授予取物、交付或运动权限。[端云对照报告](testing/sdd194-missions.md)分列使用真实模型的合成任务、断网组和离线回放。
## 部署与复启

以下命令在项目根目录执行。[Orin NX 桌面限额仿真](testing/sdd191-qwen-orin.md)使用独立 Compose 项目。普通仿真启动后可打开工作台。[开发工作台](http://127.0.0.1:8765/)

1. 在新机器上先启动模型容器并下载权重，再按部署指南启动仿真。Ollama 只在 Compose 网络提供服务。镜像版本固定为本次验证的 0.40.16。`EDGE_MODEL_IMAGE` 可覆盖镜像引用。[部署指南](deployment.md) · [Ollama Docker](https://docs.ollama.com/docker) · [Qwen 模型卡](https://ollama.com/library/qwen3.5:2b)

   ```sh
   docker compose --profile model up -d model
   docker compose exec -T model ollama pull qwen3.5:2b
   docker compose exec -T model ollama show qwen3.5:2b
   ```

2. Windows 主机能通过 VPN 访问模型仓库，而容器下载卡在 `TLS handshake timeout` 时，保留已启动的容器，改在 PowerShell 7 运行以下命令。默认模型 `qwen3.5:2b` 的清单摘要固定为 `0689d44085e06d165161a8a9a1731344278cfb5aade63a3c3dbdb48ab54b130a`。脚本从同一官方 registry 分段下载，核对已固定的 manifest 以及各权重、模板、系统提示和许可证的 SHA-256，再导入 Docker 卷。成功后清理主机临时权重。下载、组装时请在系统临时目录留出约 5 GB，在 Docker 存储中为模型另留约 3 GB。镜像空间另计。[导入脚本](../scripts/import-qwen.ps1)

   ```powershell
   ./scripts/import-qwen.ps1
   ```

3. 以下为仿真默认值，无需写入 `.env`。旧站点若已设置模型，先核对 `planner-profile.json` 和环境覆盖。显式空 `EDGE_OLLAMA_URL=` 可关闭默认入口。模型保存在名为 `models` 的 Compose 卷内。以后用 `./scripts/start.ps1 -SkipBuild` 或 `sh scripts/deploy.sh sim start` 启动系统时，脚本识别该 URL 并自动启动模型容器。已缓存的模型推理不需要访问互联网。

   ```dotenv
   EDGE_OLLAMA_URL=http://model:11434
   EDGE_OLLAMA_MODEL=qwen3.5:2b
   ```

4. 用工作台提交本节开头的句子。点击任务步骤查看 `status` 的证据，或用任务 ID 筛选日志。成功的状态读取应包含 `/odom`、测量时刻 `stamp_ns`、坐标系以及 `x/y`（米）、`yaw`（弧度）、`speed`（米/秒）。设备的朝向只能相对于消息的 `frame` 解释。模型请求使用 Ollama 的结构化 JSON 输出并由 Agent 校验参数。[Ollama Chat API](https://docs.ollama.com/api/chat)

## 本机的真实任务记录

以下保留原 Qwen2.5 实验结果。Qwen3 运行记录见[新报告](testing/sdd191-qwen-orin.md)。

下面是同一模型回答不同口语请求的结果。耗时从客户端提交算到首次轮询到终态，轮询间隔为 0.5 秒。其中包括规划、执行和取证。每条任务的原句、ID、事件时刻和步骤证据均可核对。[实验原始记录](evidence/console/model.json)

| 规划器阶段 | 用户要求 | 终态与证据 | 端到端耗时 |
| --- | --- | --- | --- |
| 首次冷加载 | 问小车朝向和位置 | `BLOCKED`，模型选了巡检，参数校验发现原句没有给坐标，未执行 | 4.19 s |
| 同一版本，模型已加载 | 明确只读，问位置、朝向和速度 | `SUCCEEDED`，产生了 3 次重复 `status` 调用，均返回 `/odom` 测量 | 2.15 s |
| 排除不满足输入条件的工具 | 重问第一句 | `SUCCEEDED`，2 次 `status`，有位姿证据 | 2.14 s |
| 同一版本，测试缺失能力 | 拍照并保存 | **错误成功**。模型重复选用 `status` 16 次，最终只有里程计记录，没有照片 | 5.16 s |
| 当前版，按产物核对目标 | 再次问小车朝向和位置 | `SUCCEEDED`，本地模型生成 1 次 `status`，得到带坐标系和时间戳的 `/odom` 证据 | 2.14 s |
| 当前版，按产物核对目标 | 同一句拍照并保存 | `BLOCKED`，能力目录缺少 `image`，规划前即报告原因，工具调用 0 次 | 0.52 s |
| 当前版，测试复合目标 | 报告位置并拍照 | `BLOCKED`，缺少 `image`，工具调用 0 次，保留整个任务的未完成状态 | 0.53 s |

前两行说明参数校验可以阻止模型猜坐标。中间两行说明“每步调用有效”不足以判定整个任务完成。当前版为可识别的目标检查所需产物。相机任务需要图像，状态查询接受带坐标系和时间戳的里程计。这里对照了三个具体请求。对于新任务类型，仍需定义相应的产物、扩展适配器并验证口语覆盖率。

![工作台中的真实任务回执，含模型名称、里程计位置、朝向、速度与采样时刻](evidence/console/model-result.png)

## 换设备或模型时怎样验证

- 本次使用 Gazebo、Docker Desktop、CPU 推理、Qwen2.5 1.5B 的 Q4_K_M 权重，Agent 给模型的上下文上限是 4096 tokens。这个耗时不能直接作为 RK3588 或 Jetson 的性能指标。在目标板单独测首次加载、热启动延迟、内存、温度，以及满负荷推理期间 ROS 数据是否仍新鲜。
- 在硬件版 Compose 中，Agent 使用 host 网络。板上单独启动了 Ollama 时，地址可设为 `http://127.0.0.1:11434`。应以该设备上已安装的模型设置 `EDGE_OLLAMA_MODEL`（如 `qwen3:4b-instruct` 或 `qwen3:8b`）。针对 Qwen3 混合模型，Agent 默认发送 `"think": false` 并可通过 `EDGE_OLLAMA_KEEP_ALIVE=30m` 保持显存常驻；在 Jetson / GPU 服务端建议同时开启 `OLLAMA_FLASH_ATTENTION=1` 与 `OLLAMA_KV_CACHE_TYPE=q8_0`。如果换成其他规划器，可按项目的 HTTP 适配器契约接入。[硬件部署](deployment.md)
- 看任务的成功率，同时核查**结果是否匹配要求**。状态查询需要实际里程计证据。拍照需要相机图像回执，只读坐标不能证明拍到了照片。给每个模型固定一组口语改写、缺失能力、复合目标与歧义用例，统计错误成功、错误拒绝和额外调用次数，再决定模型是否足以接管相应任务。
