# Qwen3-1.7B 与 Orin NX 本地 Docker 验证

[SDD-191](../specs/SDD-191-qwen-orin.md) · [独立 Compose](../../compose/emulate-orin-nx.yaml) · [运行回执和 cgroup 实测](../evidence/sdd191/orin.json) · [探测程序](../../tests/system/orin_qwen_probe.py)

复现本页历史配置时先设置 `$env:EDGE_ORIN_BACKEND="ollama"`。新版独立模拟栈的默认后端及适用条件见 [SDD-192 实测](sdd192-llama.md)。

## 实测结果

2026-12-20 在 linux/amd64 开发镜像上运行 C++ Core、嵌入式控制平面和 CPU 版 Ollama 0.40.16。模型标签为 `qwen3:1.7b`，Q4_K_M，8192 token 上下文。标签与权重身份由 `/api/tags`、`/api/ps` 和调用回执交叉检查，清单 SHA-256 为 `8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`。沿用已有缓存，本轮未从零下载整个模型。

| 容器 | CPU 配额 | 内存上限 | 进程上限 | 实测 |
|---|---:|---:|---:|---|
| realtime | 0.65 | 224 MiB | 96 | 无交换、无 OOM、无重启 |
| control-plane | 0.45 | 384 MiB | 128 | 无交换、无 OOM、无重启 |
| model | 1.50 | 3800 MiB | 128 | 无交换、无 OOM、无重启 |

| 验收 | 独立观察 |
|---|---|
| AC-1 默认值与覆盖 | 渲染仿真、硬件和受限栈，验证 3 个作者、模型路由、显式替换和空 URL。旧路由仍可选 |
| AC-2 隔离 | 内部网络，不映射宿主端口，不启用实车 ACK。实际读取容器 cgroup，`memory.swap.max=0`。启用模拟域，关闭 Gateway 和感知，仅由试验夹具发布静止里程计 |
| AC-3 自由问句 | 询问速度与朝向，Agent 经 Model Adapter 调用本地 Qwen 一次，`think=false`。提示 202 token，生成 40 token，单次模型交互 10.34 秒。仅执行一次 `status` 并成功 |
| AC-3 缺失与过期 | 不存在的模型别名返回 `model.route_missing`。停止里程计后 Core 返回 503 和 `tool.odom_stale` |
| AC-4 确定性对照 | “现在在哪里”由本地解析完成，模型调用 0 次，唯一工具为 `status` |

公开版 Adapter 回执记录上游目标，未提供单独的 `reported_model` 字段，证据中该项为 null。实际加载权重另查 Ollama 运行接口。本机默认地址池已满，本次另为隔离网络指定空闲 /24。

## 复跑

在仓库根目录使用 Docker Compose，需支持卷子目录和 `start_interval`。先用 `./scripts/build.ps1` 或 `sh scripts/deploy.sh sim build` 构建本地开发镜像。只在新环境联网准备权重，已备好的离线环境跳过前两条命令。

```sh
docker compose --profile model up -d model
docker compose exec -T model ollama pull qwen3:1.7b
docker compose -f compose/emulate-orin-nx.yaml up -d --wait
docker compose -f compose/emulate-orin-nx.yaml exec -T control-plane /usr/local/bin/edge-entrypoint python3 -B /opt/edge/tests/system/orin_qwen_probe.py
docker compose -f compose/emulate-orin-nx.yaml down
```

仿真只读挂载 Ollama 主目录卷中的 `models` 子目录。默认卷为 `edge-agent-ros_models`，可用 `EDGE_ORIN_MODEL_VOLUME` 指向独立副本，`EDGE_EMULATE_IMAGE` 指定本次构建镜像。本次使用单独复制的模型卷，未写入其他实验的模型卷。缺卷或缺权重时先补齐，健康检查通过后再试。只在空闲、无其他里程计发布者的独立项目执行探测。运行期间用 `docker compose -f compose/emulate-orin-nx.yaml ps` 及 `docker inspect` 核对状态。退出保留项目数据卷，先排空再换版。

```powershell
./scripts/project-python.ps1 -B tests/test_sdd191_qwen_orin.py -v
./scripts/project-python.ps1 -B tests/test_planner_model_selection.py -v
./scripts/project-python.ps1 -B model_provider/test_provider.py -v
./scripts/project-python.ps1 -B -m unittest tests.test_sdd085_edge_consolidation
./scripts/project-python.ps1 -B tests/test_selection.py -v
```

普通仿真用 `./scripts/start.ps1` 或 `sh scripts/deploy.sh sim up`。外部规划器、现有 profile 及显式模型覆盖继续生效。已有板端站点先核对批准的路由文件包含本地别名，并备好 Ollama 权重。硬件基础配置仍需显式接入端点。视觉角色及云端访问权限单独管理。回退时恢复原镜像、profile、URL 和原模型，例如 `EDGE_OLLAMA_MODEL=qwen2.5:1.5b`。核对未决任务和模型事件后再接新单。

桌面容器的预算无法重现 Jetson 统一内存、ARM 指令、GPU 性能和热功耗。单条问句的时延不用于评估吞吐或长程任务成功率。未在实机运行，未调用云端或执行完整发行套件。

## 2026-12-21 默认文本模型升级至 Qwen3.5-2B

按 [SDD-191 变更记录](../specs/SDD-191-qwen-orin.md)，默认本地文本模型由 `qwen3:1.7b` 升级至 **`qwen3.5:2b`**（`Q8_0`，文本 GGUF SHA-256 `e8bf47d40c5ba68baf8f3e503ee36710da6e8641cb0a670a508cff5b3f0cfbf7`，清单 SHA-256 `0689d44085e06d165161a8a9a1731344278cfb5aade63a3c3dbdb48ab54b130a`），保留 `qwen3:1.7b` 与 `qwen2.5:1.5b` 显式路由兼容别名及本页上文全部 `qwen3:1.7b` 历史归档记录不变。

- **隔离 Orin NX 限额探针**：在相同 `1.5 CPU / 3,800 MiB / memory.swap.max=0` 隔离栈执行 [orin_qwen_probe.py](../../tests/system/orin_qwen_probe.py)，`llamacpp / qwen3.5:2b` 自由状态问句单次交互 `10.75 s`（仅执行一次 `status`），确定性问句 `0` 次模型调用，缺失路由返回 `model.route_missing`，停止里程计返回 `tool.odom_stale`。参见 [SDD-192 直连内存对照](sdd192-llama.md)。
- **70 单混合自主委托复测**：在 [SDD-194](sdd194-missions.md) 混合配置（本地 `qwen3.5:2b` 首答 + `deepseek-flash` 冲突复核）下，原 54 单达成 **50/50 正例 + 4/4 负例**（本地 85 次、云端 27 次，`0` 错误，`0` 审计违例）。回退仅需显式设置 `EDGE_OLLAMA_MODEL=qwen3:1.7b`。
