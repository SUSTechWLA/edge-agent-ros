# 实车交接、部署核验与版本治理

[返回 Wiki 首页](Home.md) · [部署与自检](Edge-First-Deployment-and-Self-Test-Guide.md) · [工程规范](../engineering-governance.md) · [自主委托实验](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions)

## 1. 先核对实车与运行版本

历史 `v1.0.0` 的[六节点 ROS 2 容器预演](../../artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/rehearsal-summary.json)记录了当时的接口检查。旧版 13 容器自检、Gazebo 试验和 [SDD-194 离线研究](../../research/trek-194/README.md)均无法替代当前机体的值守验收。研究目录不会自动注册到现场 Agent。

以 LingAo 轮式底盘和 Jetson Orin NX 为例。按以下顺序交接，每项保留核验时间与现场责任人。

1. **核对机体。** 检查底盘驱动、传感器标定、DDS 发现、QoS、TF 与连续采样时间。核对里程计、前后雷达及实际工作台使用的坐标系。
2. **核对控制链。** 从原始速度输出追到受限适配器和底盘仲裁，检查遥控接管、急停与制动。停接新任务并按原操作号核清在途结果，独立确认已停稳。仅在独立台架运行会发送速度消息的自检。
3. **核对不可变制品。** 使用经批准的 ARM64 镜像、同版站点清单、参数文件与部署脚本。旧 `deploy/robot` 远端源码分支已退役。公开仓[标签工作流](../../.github/workflows/ci.yml)的站点草稿使用示例镜像标识，部署前需以真实构建产物及其镜像 ID 为准。
4. **按站点授权启用。** 初检应显式选择 `observe_only`。生成器默认 `attended_local`，需要操作者值守。核对 `realtime`、`control-plane`、`console` 状态，以及更新中的里程计和感知证据。模型服务健康、任务受理和实际到达分别取证。

默认文本模型为本地 Qwen3-1.7B。普通桌面仿真使用 Ollama，[Orin NX 桌面限额仿真](../testing/sdd192-llama.md)默认直连 llama.cpp。实车按审核后的适配器路由、权重和可用资源单独验收。未经外发许可，不将指令或现场数据发送到云端。

## 2. 故障与回退

激活或健康检查失败时停止派发，保持现场接管，使用[部署脚本](../../scripts/orin_site_deploy.sh)的 `status` 对照当前版本与实际容器。结果未知时先查原操作，不能换号重发。若需回退，重新核对停稳和控制权，再选取已核验的上一版目录。保留当前数据卷、地图、任务账本和回滚镜像。步骤及脚本退出码见[部署手册](Edge-First-Deployment-and-Self-Test-Guide.md)。

## 3. 代码、版本与 Wiki

- [贡献约定](../../CONTRIBUTING.md)与 [AGENTS.md](../../AGENTS.md)规定先写 SDD、按消费者回归、通过短期分支和 PR 合入 `main`。仓库根目录维持九个受管文件，Compose 覆盖层归入 [compose](../../compose/README.md)。契约、内核与提供者保持单向依赖，传感器和控制实现遵守[插件边界](../plugin-development.md)。
- 正式附注标签采用 `vMAJOR.MINOR.PATCH`，与各 ROS 包版本同步。以[版本校验脚本](../../scripts/check_release.py)核对标记、提交和包版本。插件版本、论文版本和现场发布版本分开记录。
- 工程页源稿位于 `docs/wiki/`，论文、下载、图片与导航由 Wiki 仓独立维护。发布前先取得最新 Wiki，按页核对差异、图片和链接。避免用批量导出覆盖同名研究页或导航。
