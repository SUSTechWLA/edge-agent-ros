# 参与 Edge Agent ROS 开发

仓库用 Git 留存每次实现，用 SDD（Specification-Driven Development，规格驱动开发）描述行为、契约和验收证据。以“导航失败时保留可查询原因”为例，改动的交付物是具体错误事件、兼容的读取接口、能复现失败的测试，以及关联它们的一份规格。团队成员及其使用的各类 AI 编码助手（Antigravity、Claude Code、Cursor、Codex、GitHub Copilot 等）均须遵守 **[代码仓工程规范（代码分层·分支治理·版本 Tag·多 AI 准则）](docs/engineering-governance.md)** 与 [AGENTS.md](AGENTS.md)。

## 从问题到 PR

1. **复现并定位。** 记录版本、平台、输入、预期与实际结果。现场任务优先带上任务 ID、操作 ID、脱敏错误事件。检查已有 issue 和 [规格目录](docs/specs/)。
2. **先写验收，再改实现。** 从 [SDD 模板](docs/specs/TEMPLATE.md) 建立 `docs/specs/SDD-NNN-short-name.md`。沿用同一契约的修复也可更新已有规格。按[插件开发规范](docs/plugin-development.md)选择接入口，写出 Definition / Provider / Consumer、能复测的 `AC-1` 等条件、装卸边界、失败时机、旧任务和旧数据如何处理。每次功能变更都更新「变更记录」，写明改动原因、路径、验证和残余范围。
3. **在短期分支提交。** 从目标分支新建 `feat/sdd-NNN-slug`、`fix/sdd-NNN-slug` 或 `docs/slug`。提交名和 PR 标题用 Conventional Commit，如 `fix(gateway): preserve stop timeout evidence`。提交正文写 `Spec: SDD-NNN`，涉及多个规格则逐一列出。配置自己的仓库 Git 身份。保留既有提交作者及 issue/PR 关联。
4. **复测。** 本地先执行下方快速检查；涉及 ROS 或机器人行为时再执行容器验收。为每个 AC 在规格中关联命令、输入、观测结果及证据路径。仿真、指令集模拟和物理板测试分开记录。原始仓库检出应能够找到已签入的证据。大体积的新运行日志可留在 CI artifact 并引用 run。
5. **发起 PR。** 在 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md) 写明对应 SDD 编号、验收结果和兼容性。PR 审查核对每个功能改动是否由相应规格覆盖。CI 会检查实现差异、规格变更记录和 PR 引用；行为是否满足规格由测试和评审确认。

```sh
git switch main
git switch -c fix/sdd-003-navigation-timeout
# 更新关联规格，例如 docs/specs/SDD-003-simulation-system-tests.md
python3 scripts/check_sdd.py --base main
python3 tests/repository_contract.py -v
python3 tests/planning_contract.py -v
git diff --check
# git add 选择本次改动；提交后核查完整差异
git diff --stat main...HEAD
```

Windows PowerShell 可通过 `scripts/project-python.ps1` 或已核验的本地 Python 3 解释器运行上述命令。提交前运行 `python3 tests/system_suite.py --changed-since origin/main --plan`，将所改文件、选中的消费者和验收条件逐一对照。去掉 `--plan` 即可在本机执行选中的隔离容器测试。在新增跨模块依赖或调整 [`compose/`](compose/README.md) 覆盖层时，同一条 PR 里同步更新 [`tests/test_selection.py`](tests/test_selection.py) 的选择规则和断言。云端 GitHub Actions 在每次 PR 与主分支推送时运行确定性契约、包边界、全部 Console Node 测试、`deploy/robot` 投影及 `--stages repository planner` 校验；完整 3D Gazebo 多容器仿真套件可在本机执行，或在 Actions 页面通过 `workflow_dispatch` 勾选 `full_gazebo=true` 在工作流配置的标准 Ubuntu 运行器上触发。需要真实模型时，在本机显式传入模型缓存卷并保留报告。[选测实例与故障矩阵](docs/testing/single-edge.md) · [工作流](.github/workflows/ci.yml)

```powershell
# 使用独立 Compose 项目，在临时机器人上测试停车、重启与控制链路故障
./scripts/verify.ps1
docker run --rm --network none edge-agent-ros:v0.1 python3 -m unittest discover -v -s /opt/edge/console/server
python tests/console_resilience.py
```

## 插件变更怎样评审

[插件开发规范](docs/plugin-development.md)是接入和装卸的详细约定；[AGENTS.md](AGENTS.md)约束 Coding Agent，PR 使用相同标准：

- **改动范围合理。** 新业务放在提供者中，消费者依公开契约接入。复用既有入口；确需改宿主时，说明为何已有扩展点不足、影响哪些已上线模块。
- **可替换性有证据。** 检查新旧请求、依赖缺失、断连、换版、卸载和恢复。不要把“描述符可读”写成“服务健康”，或把进程重启写成透明热替换。
- **旧行为能继续。** 独立观察原操作调用次数、任务/归档身份和无关任务结果。版本绑定不包含提供者二进制，行为变化必须更换版本并记录实现身份。
- **选测覆盖消费者。** PR 列出消费者与测试夹具依赖，记录选测计划及实测结果。新增依赖同步更新选择规则和断言；公共执行契约、未知路径与发布候选遵守扩大回归要求。
- **可部署、可撤回、可追溯。** 提供具体命令、数据保留方式、回退后的检查与 AC 证据。新增术语遵循[术语映射](docs/harness-extensions.md#团队共用的术语)，目标能力与当前实现分开写。

## 只改文档时

纯 README、规范、模板或注释性说明变更可执行以下检查，并在变更记录说明没有运行代码差异：

```sh
python tests/document_contract.py -v
python tests/repository_contract.py -v
python scripts/check_sdd.py --base <开发基线>
git diff --check
```

仍查看选测计划。当前选择器对 `.github/PULL_REQUEST_TEMPLATE.md` 等未分类路径会保守地选全量；若仅为人工阅读模板，可记录差异审查后采用文档检查，不必为此改测试规则或操作日常机器人。**CI workflow、提示、工具清单、现场策略、部署配置不属于这一例外**。本地减测理由不能替代 PR 已要求的检查，也不能推断运行行为已重新验收。

## 分支、评审和回移

日常使用同一个 `edge-agent-ros` 目录。远端仅长期保留唯一主干分支 `main`。需要独立评审时，在该目录用 `git switch -c` 创建临时分支，合入开发线后删除。实机边缘交付采用不可变多阶段 OCI 镜像制品（`docker/Dockerfile.orin-runtime` + `scripts/orin_oci_release.py` + `scripts/orin_site_deploy.sh`），板端不再克隆源码仓或依赖已退役的 `deploy/robot` 源码分支；`scripts/release_robot.py` 仅保留作为离线源码投影校验工具。本地运行日志进入 `.ci-results/`，可共享的证据和复测入口留在 `main`。

| 引用 / 制品 | 职责 | 更新方式 |
|---|---|---|
| `main` | 唯一常驻研发真源主干：完整源码、研发文档、仿真、测试与精选验收证据 | 短期特性分支通过 PR 与门禁后合入，合入后删除短期分支 |
| `vMAJOR.MINOR.PATCH` + OCI 镜像 | 不可变边缘交付制品（`edge-agent-ros/orin-runtime:vX.Y.Z` `@sha256`）与离线 `.tar.gz+.sha256` 包 | 从已验收的 `main` 附注 Tag 构建多阶段 `linux/arm64` 镜像并由 `scripts/orin_site_deploy.sh` 原子切换 |

2026-11-19 整理前的分支头与独立验收快照保存在 `archive/2026-11-19/` 标签下。使用 `git tag -l 'archive/2026-11-19/*'` 查找，用 `git show <标签>:<路径>` 读取当时的文件。

单维护者模式的默认规则要求 PR、CI 和讨论解决，独立批准数为 0。团队有第二位维护者时，可把规则中的 `required_approving_review_count` 提高为 1。合并后从 issue/PR → SDD → 容器证据可查测试，从 `git log --follow -- docs/specs/SDD-001-runtime-trace.md` 或 `git log --all --grep=SDD-001` 可查契约演变。

## 连接 GitHub 与启用保护

将项目推至组织或个人指定的仓库后，设置默认分支为 `main`，并在仓库中启用 Actions。先让两个检查在正常 PR 或手工运行中出现，再启用保护。[GitHub rulesets API](https://docs.github.com/en/rest/repos/rules)

具有仓库管理权限的维护者可以在 **Settings → Rules → Rulesets** 导入下列两份 JSON，也可用已认证的 GitHub CLI 调用 API。先用 `gh repo view --json nameWithOwner` 核对目标仓库。以下命令在项目根目录执行一次。后续更新相应规则时对其现有 ID 用 `PUT` 以避免重复创建。

```sh
gh api 'repos/{owner}/{repo}/rulesets' --paginate --jq '.[] | [.id, .name, .enforcement] | @tsv'
gh api --method POST 'repos/{owner}/{repo}/rulesets' --input .github/rulesets/branches.json
gh api --method POST 'repos/{owner}/{repo}/rulesets' --input .github/rulesets/tags.json
gh api 'repos/{owner}/{repo}/rules/branches/main'
```

[单维护者分支保护配置](.github/rulesets/branches.json)固定两个来自 GitHub Actions 应用的检查，限制删除及强推；团队具备第二位维护者时，应切换为[双人独立批准与关键路径 Code Owner 保护配置](.github/rulesets/branches-team-review.json)（配合 [`CODEOWNERS`](.github/CODEOWNERS) 对运动授权 `src/edge_{core,gateway}`、`ros_adapter/`、不可变 OCI 镜像与 `scripts/orin_{oci_release.py,site_deploy.sh}` 强制独立复核）。[标签保护配置](.github/rulesets/tags.json)限制修改和删除发布标签。公开发布前由项目所有者确定适用的许可证与数据分发范围。机器人现场消息、真实运行卷和密钥均应留在部署环境。

主代码仓位于 `ChaosOrderAI/dsh-edge-agent-ros`（同步镜像 `SUSTechWLA/edge-agent-ros`，均保持唯一常驻分支 `main`）。若所在组织或私有仓套餐暂不支持规则集 API 或云端账单运行器受限，维护者应在本地及镜像验证仓完成 `SDD and contracts` 与 `ROS and Gazebo` 两项检查后再合并；拥有受支持套餐时，可应用上面配置启用服务器强制约束。

## 版本号与 Git Tag 里程碑治理（Major / Minor / Patch）

自系统具备全栈自主闭环与实车就绪能力（`v1.0.0`）起，仓库采用 **SemVer 2.0 附注标签（`vMAJOR.MINOR.PATCH`）+ 不可变 ARM64 OCI 站点制品包** 管理每次迭代（历史 `deploy/robot` 远端源码分支已退役，`scripts/release_robot.py` 仅作离线文件白名单校验）：

| 标签级别 | 命名格式 | 适用范围 | 示例 |
|---|---|---|---|
| **大版本里程碑（Major Tag）** | `vMAJOR.0.0` | **重大阶段性跨越（大更新必用大 Tag）**：全新系统级自主闭环落地、跨形态物理控制代际演进或公共契约不兼容升级 | `v1.0.0`（轮式全栈自主闭环、异构 `ros_adapter`/`slam_adapter` 与实车就绪）、`v2.0.0`（规划：多形态真机闭环或跨机协同） |
| **次版本特性包（Minor Tag）** | `vMAJOR.MINOR.0` | 向下兼容的完整 `SDD-NNN` 特性包、新增传感器/SLAM 后端或一整轮实车外场调优沉淀 | `v1.1.0`、`v1.2.0` |
| **补丁修正版（Patch Tag）** | `vMAJOR.MINOR.PATCH` | 实车联调缺陷修复、时间偏斜/安全阈值微调、构建与文档修正（不引入新破坏性契约） | `v1.0.1`、`v1.2.3` |
| **辅助运维命名空间** | `field/*` · `archive/*` · `baseline/*` | 外场实车试验快照与历史归档（不触发正式 Release 构建；历史 `robot/v*` 标签仅作归档只读保留） | `field/lingao-01/20261201-first-run`、`baseline/v0.1.0` |

发版前在开发分支对齐全部 `src/**/package.xml` 的 `<version>`、`CHANGELOG.md` 发行说明和 SDD 变更记录。PR 合并入 `main` 后切换到精确提交创建附注标签，并构建与校验不可变 ARM64 OCI 站点包（以下以 `v1.2.3` 为例）：

```sh
git fetch origin --tags
git switch --detach origin/main
git tag -a v1.2.3 -m "Edge Agent ROS v1.2.3: Pre-launch safety parity & immutable OCI hardening"
python3 scripts/check_release.py v1.2.3
python3 scripts/orin_oci_release.py build --release-id v1.2.3-arm64 --render-site-dir ./dist/releases/v1.2.3-arm64 --export-dir ./dist
python3 scripts/orin_oci_release.py verify ./dist/releases/v1.2.3-arm64
git push origin refs/tags/v1.2.3
```

推送 `refs/tags/v*.*.*` 会自动触发 GitHub Actions。两个检查通过后，发布任务运行 `scripts/check_release.py` 与 `scripts/orin_oci_release.py render-site / verify`，校验 `compose.orin.yaml`、`realtime-params.yaml`、`release-manifest.json` 完整性并打包上传至 **Draft Release**。已推送的 `v*.*.*` 标签受 `.github/rulesets/tags.json` 保护，严禁删除或强推覆盖；实车激活与一键回滚统一通过板端 `bash /home/cas/edge-site/orin_site_deploy.sh activate|rollback` 执行，后续修复按新的补丁版本发布。GitHub Wiki 页面源稿统一维护在 [`docs/wiki/`](docs/wiki/Home.md)，可通过 `python3 scripts/publish_wiki.py --wiki-repo <本地.wiki克隆目录>` 一键转换并同步至 GitHub Wiki。[完整版本与分支规范](docs/engineering-governance.md) · [GitHub CLI 发布行为](https://cli.github.com/manual/gh_release_create)
