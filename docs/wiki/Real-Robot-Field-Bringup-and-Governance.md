# 实车上车指南、分支版本 Tag 治理与多 AI 开发规范

[返回 Wiki 首页](Home.md) · [板端操作手册](../../deploy/robot/README.md) · [代码仓工程规范总纲](../engineering-governance.md)

---

## 一、实车硬件就绪确认与一键上车流程（LingAo 4WD + Jetson Orin NX）

当前 `v1.0.0` 已针对目标实车平台完成全链路对齐与 6 节点 ROS 2 容器闭环预演（[查看预演回执](../../artifacts/verification/sdd069-hardware-autonomy-readiness-20261129/rehearsal-summary.json)）：

- **计算与系统基线**：NVIDIA Jetson Orin NX Super 16GB · Ubuntu 22.04 ARM64 · 原生 **ROS 2 Humble**（`EDGE_ROS_DISTRO=humble`） · `ROS_DOMAIN_ID=61` · `ROS_LOCALHOST_ONLY=1`（防止园区 Wi-Fi 多机 DDS 广播风暴）。
- **传感器与底盘仲裁链**：
  - 双 Livox MID-360（`.210` 前视、` .211` 后视，支持 `PointCloud2` 与 `livox_ros_driver2/CustomMsg` 自动识别实时切片为 360 束 `/scan`，同时兼容底盘 `/obstacle_scan` 透传）；
  - 双 RealSense D435i RGB-D 相机 + 底盘里程计 `/lingao/odom`（`odom -> base_foot`）；
  - **绝不旁路原厂遥控安全链**：`edge_adapter_wheeled` 输出标准 `/cmd_vel` 接入原厂 `vehicle_mode_mux -> vehicle_web_remote (:7070)`，**现场安全员拨动物理遥控手柄或点击 `:7070` 急停可毫秒级无条件夺回底盘控制权**。

### 实车启动四步曲

```sh
# Step 1 · 构建与宿主机 ROS 2 Humble 同构的板端镜像
EDGE_ROS_DISTRO=humble EDGE_ROS_DOMAIN_ID=61 \
  docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml build core

# Step 2 · 确认底盘架空或开阔场安全员持遥控器就位，显式传入 attended_hardware 双重确认启动全栈
EDGE_ROS_DISTRO=humble \
EDGE_ROS_DOMAIN_ID=61 \
EDGE_ROS_LOCALHOST_ONLY=1 \
EDGE_HARDWARE_AUTONOMY_ACK=1 \
EDGE_OLLAMA_URL="http://127.0.0.1:11434" \
  docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml up -d

# Step 3 · 运行 ROS 2 计算图、QoS、Service 与 TF 预检（须返回 "ready": true）
docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml \
  exec edge-adapter-wheeled python3 -B -m ros_adapter.graph_inspector

# Step 4 · 打开 http://<板端IP>:8765/exploration-mission.html（顶栏显示「实车在线」）开始测试！
```

### 一键回退至零运动权限观察模式

```sh
docker compose -f compose.hardware.yaml -f compose/hardware-autonomy.yaml down
sh scripts/robot.sh observe
```

---

## 二、代码仓治理规范（面向全员与多 AI Coding Agent）

完整细则维护于 **[代码仓工程规范总纲](../engineering-governance.md)**，以下为核心摘要：

### 1. 代码分层与根目录整洁红线
- **根目录严格限制为 9 个受管文件**（3 个 Git/Docker 点文件 + `AGENTS.md` / `CHANGELOG.md` / `CONTRIBUTING.md` / `README.md` + `compose.yaml` / `compose.hardware.yaml`），所有专项 Compose 覆盖层统一放入 [`compose/`](../../compose/README.md)。
- **单向包边界（`tests/test_package_boundaries.py`）**：`edge_contracts/`（仅标准库）← `agent/kernel/` ← 各业务提供者；纯算法模块禁止顶层 `import rclpy`。
- **多 AI 自动接入**：根目录 [`AGENTS.md`](../../AGENTS.md) 与 [`.github/copilot-instructions.md`](../../.github/copilot-instructions.md) 自动约束 Antigravity、Codex、GitHub Copilot、Cursor、Claude Code 等工具遵循先写 SDD、按消费者回归、附实测证据与回退入口的交付标准。

### 2. 单常驻分支 `main` + 短期 PR 分支 + 不可变 OCI 制品规范
- **`main`**：唯一研发真源分支，只接受来自 `feat/sdd-NNN-*`、`fix/sdd-NNN-*`、`docs/*` 短期分支且通过 `check_sdd.py` 与契约门禁的 PR。
- **不可变 ARM64 OCI 站点制品（替代已退役的 `deploy/robot` 远端分支）**：实机生产部署通过 `python3 scripts/orin_oci_release.py` 生成自包含镜像包与站点目录（`compose.orin.yaml`、`realtime-params.yaml`、`release-manifest.json`），并由板端 `scripts/orin_site_deploy.sh` 原子校验、激活与回滚（`scripts/release_robot.py` 仅保留作离线文件白名单兼容检查）。

### 3. 语义化版本与大/小 Tag 管理规范
- **大版本里程碑 Tag（`v1.0.0`、`v2.0.0`…）**：每次重大能力闭环跨越、跨本体代际升级或公共契约大演进必打大 Tag（当前 `v1.0.0` 标志轮式全栈自主闭环与实车就绪完成）。
- **次版本特性 Tag（`v1.1.0`、`v1.2.0`…）**：向下兼容的新 SDD 特性包、新 SLAM/传感器适配或整轮实车外场调优沉淀。
- **补丁版本 Tag（`v1.0.1`、`v1.2.3`…）**：实车现场 Bug 修复与参数安全微调。
- **外场与归档命名空间 Tag**：`field/<robot-id>/<date>-<slug>`（外场路测留档）、`baseline/*` 与 `archive/*`（只读历史快照）。所有正式 `v*.*.*` 附注标签由 `python3 scripts/check_release.py` 强制校验与 `src/**/package.xml` `<version>` 完全一致，并触发 GitHub Actions 自动核验 OCI 站点包后生成 Draft Release。

---

## 三、如何将 `docs/wiki/` 一键发布到 GitHub Wiki 页面？

在 GitHub 仓库的 **Settings → Features** 中勾选开启 **Wikis**（首次在网页点一次 *Create the first page* 初始化 `.wiki.git` 仓库），随后在本地执行：

```sh
git clone https://github.com/<owner>/<repo>.wiki.git ../edge-agent-ros.wiki
python3 scripts/publish_wiki.py --wiki-repo ../edge-agent-ros.wiki
cd ../edge-agent-ros.wiki
git add -A && git commit -m "docs(wiki): sync Edge Agent ROS wiki and bundled images" && git push
```

`scripts/publish_wiki.py` 会自动从 `../edge-agent-ros.wiki` 的 Git `origin` 远端识别 `<owner>/<repo>`，并将全部引用图片（PNG）自包含拷贝至 `<wiki-repo>/images/` 目录下生成原生 `[[/images/...]]` 标签，兼容公开仓与私有仓。
