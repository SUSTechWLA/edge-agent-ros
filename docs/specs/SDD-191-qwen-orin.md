# SDD-191 本地 Qwen3-1.7B 与 Orin NX 桌面限额仿真

## 背景与价值

基线 edea5c3 中 Agent、作者、站点与嵌入式部署选用不同文本默认值，qwen3:1.7b 还需要临时路由。旧桌面配置共用宿主网络并声明值守实车。希望无选型覆盖时走同一本地模型，能从 Docker 在隔离资源限制下验证真实调用。

## 设计与契约

- Definition 沿用 SDD-021 的模型接口和现有配置入口，Ollama 标签为 `qwen3:1.7b`。Provider 为本地 Ollama 和现有 Model Adapter。新增静态别名，不改变协议。Consumer 为 Agent、作者与站点文本模型调用者。显式 profile、URL、模型及旧路由继续可用，独立视觉、必须显式批准的角色和冻结对照不自动切换。SDD-074 调用条件不变，不向高频流程增加推理。
- 配置由部署方持有。Adapter 保留请求快照和原账本，沿用 task、trace、operation、request 和父事件关联，不保存用户正文到公开证据。模型服务只提建议。模型未装、超时或断连走原拒绝或降级路径，不自动出站、重发或更改运动权限。
- 本地 Compose 使用独立项目、隔离网络、独立持久状态，禁止实车授权。限制实时、控制及推理容器 CPU、内存、交换、进程数，记录实际镜像与 cgroup。桌面限额不代表 ARM 指令、统一内存、板卡时延或热功耗。
- 首装先备好镜像及权重，检查模型标签、路由与实际响应。换版、停接及卸载先停止接收新任务并核对未决调用，排空后重建容器，不承诺容器热迁移。崩溃后按原 ID 核对事件和副作用，旧 binding 不重绑。原始报告只留本地，公开精选脱敏摘要，容量及清理归运维。

## 验收与证据

| AC | 输入与预期 | 入口 |
|---|---|---|
| AC-1 | 无覆盖的本地文本选型一致，旧别名和显式选型有效 | 配置、路由、规划和消费者测试 |
| AC-2 | Docker 实际限额、网络隔离、模拟权限、可复用模型缓存 | Compose 渲染、inspect 和容器内探测 |
| AC-3 | 真实 Qwen 经 Adapter 应答，识别错误模型和缺失依赖，无自动云回退 | 服务回执、离线错误和旧消费者回归 |
| AC-4 | 旧数据可读，常规技能无新增调用，原接口和选择器可用 | 规划、技能与选测回归 |

## 迁移与回退

使用新版镜像或源挂载，在独立 Compose 项目试运行。退出时仅停止本项目，保留卷。恢复原 profile、显式旧模型及上一版 Compose/镜像，核对路由、健康、未决事件与副作用。设备发布仍走不可变 OCI 流程。

## 变更记录

2026-12-20 在公开基线使用[最小夹具](../../tests/fixtures/fixed-rover-geometry.xacro)复测，`tests/test_fixed_rover_geometry.py -v` 直接执行及 unittest 发现均为 3/3，覆盖标定板离地、IMU 安装差异和错误 Ollama 标签。该用例已加入 `repository`。运行 `tests/test_selection.py -v` 通过 34 项，`tests/test_calibration_station_cli.py -v` 和 `tests/test_model_readiness.py -v` 各通过 5 项。此处未加载历史整车 Xacro，未启动 Gazebo。

2026-12-20 复核 AC-1、AC-4 时，固定标定见证的几何测试直接运行未执行用例，使用 unittest 发现时又因缺少历史整车 Xacro 失败。登记改用可分发的单元夹具，车轮尺寸取自 [URDF_SPEC.wheels](../../console/web/lingao-urdf-model.js)，前雷达位姿取自[静态感知示例](../../examples/stationary-perception/jetson-rover.json)，IMU 相对位姿由[移动标定示例](../../calibration/station/lingao-orin-nx-mobile.example.json)的安装值换算。对照独立 Gazebo 配置检查四轮、标定板与 IMU，并在模型标签不匹配时拒绝提交。存在原始整车文件时追加复验。夹具只用于离线单元测试，不替代部署模型。

2026-12-20 基线 edea5c3，先登记 AC-1 至 AC-4，计划更新默认选型、路由、模拟编排及消费方验证。

2026-12-20 AC-1 至 AC-4。更新模型目录、作者、Agent、站点、OCI 文本默认值及开发仿真。保留显式 profile 和旧模型。离线测试显式关闭默认入口。新增 Docker 真实模型探测，选择器与 repository 入口纳入渲染检查。[复测命令与报告](../testing/sdd191-qwen-orin.md)及[镜像、限额与真实模型证据](../evidence/sdd191/orin.json)。三项 Compose 测试、四项 SDD-085、十五项规划契约通过，真机与云端未验。

2026-12-21 默认本地文本模型升级至 **Qwen3.5-2B**（`qwen3.5:2b`，`Q8_0`，`sha256:e8bf47d40c5ba68baf8f3e503ee36710da6e8641cb0a670a508cff5b3f0cfbf7`，清单摘要 `0689d44085e06d165161a8a9a1731344278cfb5aade63a3c3dbdb48ab54b130a`），同步更新 `agent/planning.py`、`agent/author_tool.py`、`frontier_harness/router.py`、`navigation/topological_patrol.py`、`scripts/{calibration_station.py,import-qwen.ps1,orin_oci_release.py}`、`model_provider/config/routes.json` 与全部 Compose 默认值，保留 `qwen3:1.7b` / `qwen2.5:1.5b` 显式兼容别名及历史 SDD-191/192/194 冻结归档不变。隔离 Orin NX 限额（`1.5 CPU / 3,800 MiB / no-swap`）实机探针 `tests/system/orin_qwen_probe.py` 通过（`llamacpp / qwen3.5:2b` 耗时 `10.75 s`；确定性查询零调用；缺失路由与过期里程计均拦截）；70 任务混合基准（本地 `qwen3.5:2b` 优先 + `deepseek-flash` 复核）在原始 54 项达成 **50/50 正例 + 4/4 负例全通**（0 错误，0 审计违例）。复测命令：`python -B model_provider/test_provider.py && python -B -m unittest tests/test_sdd191_qwen_orin.py tests/test_sdd192_llama.py tests/test_trek194_offline.py tests/test_model_readiness.py`（全部通过）。回退只需显式设置 `EDGE_OLLAMA_MODEL=qwen3:1.7b`。真机板端 NPU/GPU 与功耗待板端验收。
