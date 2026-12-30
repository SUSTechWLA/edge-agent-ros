# 代码仓工程规范：代码分层、分支治理、版本 Tag 与多 AI 协作准则

本规范适用于 Trek 的工程开发。无论由人类工程师直接编写，还是通过各类 Coding Agent（Antigravity、Claude Code、Cursor、Codex、GitHub Copilot、Windsurf、Cline 等）辅助生成代码，**所有改动均须严格遵循本规范并通过自动化契约门禁**。

关联入口：[Coding Agent 顶层入口](../AGENTS.md) · [贡献与发版流程](../CONTRIBUTING.md) · [插件开发规范](plugin-development.md) · [SDD 规格模板](specs/TEMPLATE.md) · [全系统精读手册](architecture/system-study-and-troubleshooting.md)

**长期架构原则是“尽量一切皆插件”。** 新模块按现有插件契约设计与开发，旧模块在后续迭代中逐步改进职责、状态和生命周期边界。实现使用已有注册与服务发现路径，保留最小稳定内核和物理安全所有者。当前实机阶段先完成稳定闭环，旧模块的大范围改造单独规划与验收；不能因这一原则在现场任务中自动开展无关重构。具体要求见 [AGENTS 第 1 条](../AGENTS.md) 与 [插件开发规范](plugin-development.md)。

---

## 一、多 AI Coding Agent 协作强制铁律（AI Agent Enforcement）

为避免不同协作者使用的 AI 工具破坏具身安全边界、造成目录膨胀、滥用高延迟 LLM 或“无证据口头宣称通过”，任何 AI 在本仓执行任务时必须遵守以下 **11 条不可逾越的红线**：

1. **开工必读上下文**：修改任何代码前，AI 必须先阅读 [`AGENTS.md`](../AGENTS.md)、本规范、[`docs/plugin-development.md`](plugin-development.md) 以及覆盖目标模块的最新 `docs/specs/SDD-*.md`。禁止把远期概念图（如未落地的跨机调度器）当作已存在 SDK 调用。
2. **先落 SDD，再改实现**：任何非纯文档改动（含 Python、C++20、JS、Compose、工具清单、Prompt、测试夹具、`package.xml`）必须新增或更新对应 `docs/specs/SDD-NNN-slug.md` 或[同编号的公开验收摘要](../CONTRIBUTING.md#从问题到-pr)的 `## 变更记录`，并写明 `AC-1..N` 可复测判据。`python3 scripts/check_sdd.py --base main` 会在本地和 CI 强拦截无规格覆盖的代码变更。
3. **根目录九文件零膨胀纪律（`SDD-062`）**：仓库根目录**仅允许保留 9 个受管文件**（`.dockerignore`、`.gitattributes`、`.gitignore`、`AGENTS.md`、`CHANGELOG.md`、`CONTRIBUTING.md`、`README.md`、`compose.yaml`、`compose.hardware.yaml`）。禁止在根目录新建临时脚本、`compose.*.yaml`、`CLAUDE.md`、`.cursorrules` 或测试日志；所有 Compose 覆盖层统一放入 [`compose/`](../compose/README.md)，临时实验脚本放入仓库外或忽略目录。
4. **严格包导入单向依赖（`SDD-049`）**：严禁反向导入或跨插件读写私有账本，`python3 tests/test_package_boundaries.py -v` 必须零违规通过。
5. **物理控制权与事实流绝对正交**：发布 `EventBus` 事件、返回 HTTP `200` 或输出模型 JSON **绝不等于物理运动授权或执行成功**。底盘速度只能经 `edge_core -> edge_gateway -> ros_adapter -> 底盘仲裁器` 链路输出，且终态 `SUCCEEDED` 必须具备独立后置见证（`Post-Execute Witness`）。
6. **SLAM 与本体硬件解耦（`SDD-067` / `SDD-069`）**：上层 Agent、探索与规划模块严禁硬编码特定 SLAM 节点名（如 `fast_livo2`）或特定底盘驱动细节；定位状态统一使用 SLAM 无关枚举（如 `INDOOR_ODOM_HOLD`），新增 SLAM 后端走 [`ros_adapter/slam_adapter.py`](../ros_adapter/slam_adapter.py) + `slam_manifests/*.json`，新增机器人本体走 [`ros_adapter/`](../ros_adapter/README.md) + `manifests/*.json`。
7. **纯算法内核与 ROS 节点壳分离**：所有计算逻辑（几何走廊、代价融合、图就绪评估、坐标转换、状态机）必须写成**零 `rclpy` 顶层导入**的纯 Python / C++ 函数或类，`import rclpy` 仅放在节点入口或运行期包装层，确保宿主机无 ROS 容器时仍可在数秒内跑通单元测试。
8. **同步维护消费者选测矩阵**：新增模块、跨模块依赖或 `compose/*.yaml` 文件时，必须在同一提交中更新 [`tests/test_selection.py`](../tests/test_selection.py) 的规则与单测断言。
9. **严禁绕过门禁或伪造通过**：禁止使用 `--no-verify`、删除失败断言、放宽安全阈值掩盖 Bug，或把 `descriptor ready` 当成“服务健康”。未在真机/Gazebo 实跑的部分必须诚实列为“待验范围”。
10. **标准交付闭环格式**：每次任务结束必须向协作者输出可点击追溯链：**`SDD 规格 → 代码实现路径 → AC 对应测试 → 实测证据路径 → 一键回退入口 → 未验证边界`**，严禁仅回复“测试已通过”。
11. **确定性优先与 LLM 必要性铁律（`SDD-074`）**：凡是能用确定性算法、状态机或声明式 Skill Workflow（[`plugins/skills/`](../plugins/skills/) + [`edge_contracts/skill_workflow.py`](../edge_contracts/skill_workflow.py)）可靠完成的任务与步骤，**严禁走 LLM 逐步编排**；高频任务（标定、自主探索、常规语义/拓扑导航等）必须沉淀为 0-LLM Skill，同时保持原子工具在 `/agent/capabilities` 中完整开放。**调用 LLM 必须具备明确必要性**（如自由意图理解、跨领域复合任务编排、模糊消歧或未覆盖异常诊断），新增 LLM 调用须在对应 SDD 中说明为什么无法用确定性代码/Workflow 解决。

> [!TIP]
> **给团队成员的 AI 工具配置建议**
> - **Antigravity / Codex / OpenHands / Cline**：自动加载根目录 [`AGENTS.md`](../AGENTS.md)，无需额外配置。
> - **VS Code / GitHub Copilot**：自动加载 [`.github/copilot-instructions.md`](../.github/copilot-instructions.md)。
> - **Claude Code / Cursor / Windsurf**：在个人会话首句提示 `@AGENTS.md @docs/engineering-governance.md 请严格按本仓工程规范执行`（切勿向仓库根目录提交未纳管的私有规则文件）。

---

## 二、代码规范与五层架构边界（Code & Layer Standards）

### 2.1 模块依赖分层（由 `tests/test_package_boundaries.py` 强制守护）

```mermaid
flowchart TB
    L0["Layer 0 · 零依赖公共契约层<br/>edge_contracts/ (仅允许 Python 标准库)"]
    L1["Layer 1 · DSH 任务内核层<br/>agent/kernel/ (仅依赖标准库 + edge_contracts/)"]
    L2["Layer 2 · 插件、感知、规划与异构适配层<br/>ros_adapter/ · navigation/ · exploration/ · calibration/ · perception/ · model_provider/ · sessions_plugin/ · evidence/ · task_recorder/"]
    L3["Layer 3 · C++20 运动控制与高频感知层<br/>src/edge_interfaces · src/edge_core · src/edge_gateway · src/edge_perception_cpp"]
    L4["Layer 4 · 只读观测台与交互图谱层<br/>console/server/ · console/web/"]

    L1 --> L0
    L2 --> L0
    L4 --> L0
    L2 -.->|"公开 HTTP / ROS 2 Action·Service·Topic 契约"| L3
    L4 -.->|"只读事实投影 + 任务反向代理"| L2
```

| 层级 | 目录范围 | 允许导入 | 严禁行为 |
|---|---|---|---|
| **Layer 0** | `edge_contracts/` | 仅 Python 标准库（`dataclasses`、`typing`、`math`、`json` 等） | 严禁导入 `rclpy`、`numpy`、`agent`、`navigation`、`perception` 或任何第三方库 |
| **Layer 1** | `agent/kernel/` | Python 标准库 + `edge_contracts/` | 严禁导入具体插件目录、ROS 2、Web 框架或硬编码插件 ID 分支 |
| **Layer 2** | `ros_adapter/`、`navigation/`、`exploration/`、`calibration/`、`perception/`、`model_provider/` 等 | `edge_contracts/` + 本模块内部实现；跨模块通过公开 `Service` / `Tool` / 标准 ROS 消息通信 | 严禁直接读写其他插件的 SQLite 账本或导入其他提供者的私有内部模块 |
| **Layer 3** | `src/edge_interfaces/`、`src/edge_core/`、`src/edge_gateway/`、`src/edge_perception_cpp/` | C++20 标准库、`rclcpp`、`rclcpp_action`、`sqlite3`、`json-c`、标准 ROS 消息 | 严禁写死仿真专属坐标系或场地硬限制（须通过 `odom_frame_id`、`base_frame_id`、`scan_frame_id`、`site_bounds_xyxy_m` 参数化） |
| **Layer 4** | `console/server/`、`console/web/` | 标准 ES Module、Canvas 2D、Three.js、公开只读 API | 严禁由前端直接发布运动控制话题或绕过 Agent 内核篡改任务终态 |

### 2.2 各语言编码细则

- **Python（`>= 3.10`，容器与宿主机统一 `python3 -B`）**：
  - 优先使用 `from __future__ import annotations`、`@dataclass(frozen=True)`、显式类型注解与具名错误码（如 `stale_sensor_frame`、`mapless_semantic_unknown`）。
  - 所有时间戳与新鲜度判断必须同时兼容仿真时钟（`/clock`）与实车系统墙钟（`clock=None`），显式检测跨传感器时间戳偏斜（`inter_sensor_stamp_skew`）。
  - Windows 环境统一通过 `scripts/project-python.ps1` 或经 PSF 签名核验的 Python 解释器带 `-E -s` 执行，防止全局第三方污染。
- **C++20（`src/edge_core`、`src/edge_gateway`、`src/edge_perception_cpp`）**：
  - 遵循 `ament_cmake` + `-Wall -Wextra -Wpedantic`，无未初始化成员、无裸指针资源泄漏。
  - 任何涉及物理移动的 Action 必须校验：里程计新鲜度、激光扫描新鲜度、前向净空、场地边界以及到点后的**连续多帧零速静止见证（Stop Witness）**；在状态未知（`UNKNOWN`）时必须锁死底盘进入 `RECOVERY_REQUIRED` 并保留原 `operation_id`。
  - 必须同时兼容 **ROS 2 Jazzy（仿真默认）** 与 **ROS 2 Humble（Jetson Orin NX Ubuntu 22.04 实车板端，`EDGE_ROS_DISTRO=humble`）** 编译。
- **前端 JavaScript / HTML / CSS（`console/web/`）**：
  - 使用原生 ES Module，纯几何投影、代价栅格拾取与模式状态转换抽离为无 DOM 强耦合函数，并在 `tests/map_*.test.mjs` 中编写 `node --test` 单元测试。
  - 地图与观测界面必须如实呈现数据新鲜度（TTL 过期自动降级告警）、仿真/实车运行态（`simulation` vs `hardware`）以及零误动作拦截原因（`#boundary-panel`）。
- **Docker、Compose 与路径规范**：
  - 新增源码顶层包若需进入板端镜像，必须同步检查 `.dockerignore` 白名单（`!<pkg>/**`）与 [`scripts/release_robot.py`](../scripts/release_robot.py) 投影列表（`FILES` / `DIRS`）。
  - 所有文本文件保持 UTF-8 无尾随空格与冲突标记，提交前强制执行 `git diff --check`。
  - 所有 Markdown 相对链接必须在干净检出树中可解析（由 `python3 tests/document_contract.py -v` 全仓扫描验证）。

---

## 三、分支管理规范（Branch Governance）

代码仓采用 **“单常驻主干（`main`）+ 短期特性分支 PR 合入 + 不可变 OCI 制品发布”** 的精简拓扑，拒绝多套长生命周期并行开发分支造成的合并漂移（历史 `deploy/robot` 远端源码投影分支已于 `SDD-094` 退役，实机端改用多阶段不可变 ARM64 OCI 镜像零源码交付）。

```mermaid
gitGraph
   commit id: "baseline/v0.1.0"
   branch feat/sdd-069-hw-ready
   checkout feat/sdd-069-hw-ready
   commit id: "feat(ros_adapter): slam & hw ready (SDD-069)"
   checkout main
   merge feat/sdd-069-hw-ready id: "PR merge" tag: "v1.0.0"
   branch feat/sdd-094-oci-runtime
   checkout feat/sdd-094-oci-runtime
   commit id: "feat(deploy): immutable Orin OCI release (SDD-094)"
   checkout main
   merge feat/sdd-094-oci-runtime tag: "v1.2.2"
```

### 3.1 常驻分支与不可变交付边界

| 交付对象 | 定位与包含内容 | 允许的更新方式 | 严禁操作 |
|---|---|---|---|
| **`main`（唯一常驻分支）** | 本仓的源码、SDD 规格、Gazebo 仿真、自动化测试、精选验证证据（`artifacts/verification/`）、项目展示页与工程 Wiki 源稿（`docs/wiki/`）。研究手稿、下载及 Wiki 导航在独立 Wiki 仓维护。 | 仅通过短期分支发起 Pull Request，通过 `SDD and contracts` 等门禁审查后合入（Squash 或 Merge Commit 保留清晰历史），合入后删除短期分支 | 严禁向 `main` 强推（`git push -f`）、直接提交未经 SDD 覆盖的代码或签入 `.ci-results/` 大体积临时运行产物 |
| **不可变 OCI 镜像制品（替代原 `deploy/robot` 分支）** | 由 `docker/Dockerfile.orin-runtime` 构建的自包含 `linux/arm64` 镜像（实测 `779 MB`，零编译器/测试/仿真）与 `release-manifest.json`（含 `sha256` 摘要与 `source_revision`） | 仅从已验收的 `main` 提交运行 `scripts/orin_oci_release.py` 构建/导出，并由 `scripts/orin_site_deploy.sh` 在板端 `/home/cas/edge-site/` 原子激活与回退（`scripts/release_robot.py` 仅保留作离线源码投影兼容校验） | 严禁在实机板端克隆开发源码、挂载宿主机 `repo/` 覆盖运行代码，或绕过 `main` 直接在线热修容器内文件 |

### 3.2 短期工作分支命名规范

所有开发工作均从最新 `main` 切出短期分支，命名格式统一为 `<type>/<sdd-or-scope>-<kebab-slug>`：

| 分支前缀 | 适用场景 | 命名示例 | 是否要求更新 SDD `变更记录` |
|---|---|---|---|
| `feat/sdd-NNN-<slug>` | 新功能、新插件、新本体/SLAM 适配、新前端工作台能力 | `feat/sdd-070-unitree-go2-adapter` | **必须**（新建或更新对应 SDD） |
| `fix/sdd-NNN-<slug>` | 仿真回归缺陷、实车联调 Bug、安全边界与异常恢复修复 | `fix/sdd-069-livox-stamp-skew` | **必须**（追加至原契约 SDD 变更记录） |
| `refactor/sdd-NNN-<slug>` | 不改变外部契约的模块解耦、性能与结构治理 | `refactor/sdd-049-contract-split` | **必须** |
| `test/sdd-NNN-<slug>` | 新增验收夹具、故障注入用例、选测规则补强 | `test/sdd-069-humble-qos-probe` | **必须** |
| `docs/<slug>` | 纯文档、架构手册、GitHub Wiki、注释修订（零运行期代码改动） | `docs/wiki-and-governance` | 纯根文档/`docs/**`/`README.md` 免除代码门禁，但须过 `document_contract.py` |

### 3.3 Commit Message 与 PR 标题规范

统一采用 **Conventional Commits**，由 `scripts/check_sdd.py` 正则校验：

```text
<type>(<scope>): <concise imperative summary>

Spec: SDD-069
- 说明核心行为变化与状态所有者边界
- 记录复测命令与关键实测指标
```

- 允许的 `<type>`：`feat`、`fix`、`docs`、`test`、`refactor`、`perf`、`build`、`ci`、`chore`、`revert`。
- 常用 `<scope>`：`kernel`、`core`、`gateway`、`ros_adapter`、`slam_adapter`、`navigation`、`exploration`、`calibration`、`perception`、`console`、`recorder`、`deploy`、`wiki`。
- **强制关联**：只要涉及任何非纯文档改动，PR 标题或正文**必须显式写出所有受影响的 `SDD-NNN` 编号**（如 `Spec: SDD-069`）。

---

## 四、版本管理与 Git Tag 里程碑规范（Version & Tag Governance）

当前系统已完成从早期原型（`v0.1.0`）到**全栈具身自主闭环与实车就绪（`v1.0.0`）**的收敛。自 `v1.0.0` 起，代码仓全面启用**语义化版本（SemVer 2.0）+ Git 附注里程碑 Tag 严格治理**。

### 4.1 版本号单一真源（Single Source of Truth）

以下四处版本信息在每次打发行 Tag 时**必须严格同步**：
1. **Git 附注发行标签（Annotated Tag）**：`vMAJOR.MINOR.PATCH`（如 `v1.0.0`，必须用 `git tag -a` 创建，轻量标签会被 `scripts/check_release.py` 拒绝）。
2. **全部 ROS 2 包清单版本**：
   - [`src/edge_interfaces/package.xml`](../src/edge_interfaces/package.xml) → `<version>MAJOR.MINOR.PATCH</version>`
   - [`src/edge_core/package.xml`](../src/edge_core/package.xml) → `<version>MAJOR.MINOR.PATCH</version>`
   - [`src/edge_gateway/package.xml`](../src/edge_gateway/package.xml) → `<version>MAJOR.MINOR.PATCH</version>`
3. **变更日志**：[`CHANGELOG.md`](../CHANGELOG.md) 顶部的 `## vMAJOR.MINOR.PATCH (SDD-...)` 章节，完整记录新能力、兼容边界与证据链接。
4. **插件级独立 SemVer**：单个插件（`plugins/**/*.json`、`capabilities/**/pack.json`）在两个仓库大版本之间演进时，按自身行为变化递增其 `version` 字段并刷新 `content_digest` / `binding`。

### 4.2 大 Tag / 次 Tag / 补丁 Tag 划分标准

| 标签级别 | 格式 | 触发条件（何时打该级别 Tag） | 典型里程碑示例 |
|---|---|---|---|
| **大版本里程碑（Major Tag）** | **`vMAJOR.0.0`**<br/>（如 `v1.0.0`、`v2.0.0`） | **重大阶段性跨越（“大更新用大 Tag”）**：<br/>1. 系统完成全新闭环代际跃迁（如首次具备上实车全自主验证水平）；<br/>2. 新增跨形态物理控制范式或多机协同架构；<br/>3. 公共契约（`edge_interfaces` / `edge_contracts` / 账本 schema）发生不向下兼容的代际升级。 | • **`v1.0.0`**：轮式全栈自主闭环（移动自标定 + 空白探索与六层交互图谱 + ROAM 长程/拓扑语言导航 + 异构 `ros_adapter`/`slam_adapter` + LingAo 实车闭环就绪）<br/>• **`v2.0.0`（规划）**：四足/无人机/机械臂跨本体真机闭环或 SuperAgent 多机 `Router/Worker` 协同 |
| **次版本特性包（Minor Tag）** | **`vMAJOR.MINOR.0`**<br/>（如 `v1.1.0`、`v1.2.0`） | **向下兼容的重要功能演进**：<br/>1. 落地 1 个或多个完整的新 `SDD-NNN` 特性（如接入 `LIO-SAM` 实车包、新增动态障碍预测插件、新增语音或多相机环视插件）；<br/>2. 实车完成一整轮新场景外场验收并沉淀标准配置，且不破坏既有任务与配置锁。 | • `v1.1.0`：LingAo 园区室内外实车首轮路测调优包与离线回放增强<br/>• `v1.2.0`：Unitree Go1/Go2 四足真机 `steppable` 台阶越障适配包 |
| **补丁修正版（Patch Tag）** | **`vMAJOR.MINOR.PATCH`**<br/>（如 `v1.0.1`、`v1.0.2`） | **纯缺陷修复与现场安全微调**：<br/>1. 实车联调发现的话题延迟、TF 子帧兼容、QoS 抖动、边界阈值修正；<br/>2. 文档勘误、构建脚本修复，零新业务契约引入。 | • `v1.0.1`：修正实车双 MID-360 启动瞬态时间戳偏斜容差 |

### 4.3 辅助运维与历史归档命名空间 Tag

为避免污染 `v*.*.*` 正式发行流（GitHub Actions 仅对 `refs/tags/v*.*.*` 触发 Draft Release 与不可变 OCI 站点包构建），非正式发行快照统一使用带前缀命名空间：

- **`field/<robot-id>/<YYYYMMDD>-<slug>`**：实车外场重要实验留档标签（如 `field/lingao-01/20261201-campus-loop`），记录当次上车试验的确切代码状态。
- **`baseline/*` 与 `archive/YYYY-MM-DD/*`**：历史架构基线（如 `baseline/v0.1.0`）与退役 `robot/v*` 历史归档快照，受只读保护，禁止删除。

### 4.4 标准发版与不可变 OCI 交付 SOP（以 `v1.2.3` 为例）

```sh
# 1. 在开发分支确认 src/**/package.xml 版本号已对齐 1.2.3，CHANGELOG.md 与 SDD 变更记录已更新
python3 scripts/check_sdd.py --base origin/main
python3 tests/document_contract.py -v
python3 tests/repository_contract.py -v
python3 tests/test_package_boundaries.py -v
python3 tests/test_selection.py -v
python3 tests/system_suite.py --stages repository planner
git diff --check

# 2. PR 合并入 main 后，拉取远端最新 main 并在精确提交上创建附注 Tag
git fetch origin --tags
git switch --detach origin/main
git tag -a v1.2.3 -m "Trek v1.2.3: Safety parity, atomic OCI deploy & Console concurrency"

# 3. 执行官方发布溯源核验（校验 SemVer 格式、附注类型、origin/main 归属及全部 package.xml 版本一致性）
python3 scripts/check_release.py v1.2.3

# 4. 构建并核验不可变 ARM64 OCI 镜像与自包含站点目录（compose.orin.yaml + realtime-params.yaml + release-manifest.json）
python3 scripts/orin_oci_release.py build \
  --release-id v1.2.3-arm64 \
  --access-mode attended_local \
  --render-site-dir ./dist/releases/v1.2.3-arm64 \
  --export-dir ./dist
python3 scripts/orin_oci_release.py verify ./dist/releases/v1.2.3-arm64

# 5. 推送主干 Tag（远端仅保留唯一常驻分支 main；CI 自动核验并附带 OCI 站点清单创建 Draft Release）
git push origin refs/tags/v1.2.3

# 6. 板端零源码加载镜像包、原子激活与异常一键回滚（仅在无在途运动控制权且 4 端点健康核验通过后切换 current）
bash /home/cas/edge-site/orin_site_deploy.sh load-bundle \
  /home/cas/edge-site/edge-orin-v1.2.3-arm64-arm64.tar.gz \
  /home/cas/edge-site/edge-orin-v1.2.3-arm64-arm64.tar.gz.sha256
bash /home/cas/edge-site/orin_site_deploy.sh activate /home/cas/edge-site/releases/v1.2.3-arm64
# 如需回退上一健康版本：
# bash /home/cas/edge-site/orin_site_deploy.sh rollback /home/cas/edge-site/releases/<prev-release>
```

> [!WARNING]
> **Tag 不可变铁律（Tag Immutability）**
> 一旦 `vMAJOR.MINOR.PATCH` 推送至远端仓库，受 [`.github/rulesets/tags.json`](../.github/rulesets/tags.json) 保护，**严禁删除或 `git tag -f` 强行移动已发布的 Tag**！若发版后发现遗漏或实车小问题，必须走正常 PR 合并并发布下一个补丁 Tag（如 `v1.0.1`）。

---

## 五、提交与评审门禁速查清单（Pre-PR Gate Checklist）

每次向 `main` 提交 PR 前（无论是人类开发者还是 AI Agent），按改动类型跑通以下最小完备门禁：

| 改动类型 | 必跑本地门禁命令 |
|---|---|
| **纯文档 / Wiki / 报告更新** | `python3 tests/document_contract.py -v` && `python3 tests/repository_contract.py -v` && `python3 scripts/check_sdd.py --base main` && `git diff --check` |
| **Python 规划 / 适配 / 感知 / 插件改动** | 上述文档与 SDD 检查 + `python3 tests/test_package_boundaries.py -v` + `python3 tests/test_selection.py -v` + `python3 tests/system_suite.py --changed-since main --plan` + `python3 tests/system_suite.py --stages repository planner` |
| **前端地图与工作台改动（`console/web/`）** | 上述检查 + `node --test tests/map_planar.test.mjs tests/map_spatial.test.mjs tests/map_semantic_workbench.test.mjs` |
| **C++20 内核/网关、板端 Compose 或发版投影改动** | 上述检查 + `python3 tests/test_robot_release.py -v` + Docker 板端编译与 `navigation_contract.py` / `scripts/verify.ps1` |
