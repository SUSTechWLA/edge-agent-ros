# 参与 Edge Agent ROS 开发

[文档导航](docs/README.md) · [查看已有问题](https://github.com/SUSTechWLA/edge-agent-ros/issues) · [只改文档](#只改文档时) · [插件评审](#插件变更怎样评审) · [分支与发布](#分支评审和回移)

- 发现错误或希望改变运行行为？请用[行为改进或缺陷](https://github.com/SUSTechWLA/edge-agent-ros/issues/new?template=behavior.md)，写明版本、最小输入、预期与实际结果。
- 发现页面链接失效、图注不清或实验数字对不上？请用[文档勘误或实验复核](https://github.com/SUSTechWLA/edge-agent-ros/issues/new?template=evidence.yml)，附公开链接、章节或窗口号。无需先搭建机器人环境。
- 准备提交更改？向 [SUSTechWLA/edge-agent-ros 的 main](https://github.com/SUSTechWLA/edge-agent-ros/tree/main) 提交 PR。没有写权限时，可使用自己的 Fork。请核对上游提交号，研究手稿、Wiki 和公开代码各自维护版本。

> [!IMPORTANT]
> [新手任务与路线图 / English](docs/community.md) · 请确认有权按[目标目录的许可](docs/licensing.md)提交代码，保留第三方来源与声明。论文、数据、模型另行核权。

## 从问题到 PR

每次改动围绕一个可验证的行为。比如“导航失败后还能查到原因”，应给出错误事件、读取方式和复现测试。用 SDD（规格驱动开发）记录这些契约与验收证据。人工和 AI 辅助开发遵循同一份[工程规范](docs/engineering-governance.md)、[插件规范](docs/plugin-development.md)和 [AGENTS.md](AGENTS.md)。

1. **复现并定位。** 记录版本、平台、输入、预期与实际结果。现场任务优先带上任务 ID、操作 ID、脱敏错误事件。检查已有 issue 和 [规格目录](docs/specs/)。
2. **先写验收，再改实现。** 从 [SDD 模板](docs/specs/TEMPLATE.md) 建立 `docs/specs/SDD-NNN-short-name.md`。沿用同一契约的修复也可更新已有规格。按[插件开发规范](docs/plugin-development.md)选择接入口，写出 Definition / Provider / Consumer、能复测的 `AC-1` 等条件、装卸边界、失败时机、旧任务和旧数据如何处理。每次功能变更都更新「变更记录」，写明改动原因、路径、验证和残余范围。
   若详细规格含非公开信息，请保留在本地，在 `docs/acceptance/SDD-NNN-short-name.md` 提交同编号的[公开验收摘要](docs/acceptance/SDD-199-experiment-plans.md)。沿用模板五节，写明可复测的输入、判据、结果和回退。公开仓的每个编号只保留一份记录。已有公开规格继续维护原文件。

3. **在短期分支提交。** 从目标分支新建 `feat/sdd-NNN-slug`、`fix/sdd-NNN-slug` 或 `docs/slug`。提交名和 PR 标题用 Conventional Commit，如 `fix(gateway): preserve stop timeout evidence`。提交正文写 `Spec: SDD-NNN`，涉及多个规格则逐一列出。配置自己的仓库 Git 身份。保留既有提交作者及 issue/PR 关联。
4. **复测。** 本地先执行下方快速检查。涉及 ROS 或机器人行为时再执行容器验收。为每个 AC 在规格中关联命令、输入、观测结果及证据路径。仿真、指令集模拟和物理板测试分开记录。确保签入的证据可随代码检出。大体积的新运行日志可留作 CI 产物，并在报告中引用对应运行号。
5. **发起 PR。** 在 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md) 写明对应 SDD 编号、验收结果和兼容性。PR 审查核对每个功能改动是否由相应规格覆盖。CI 会检查实现差异、规格变更记录和 PR 引用。行为是否满足规格由测试和评审确认。

以下示例从已同步的 `main` 创建短期分支，在仓库根目录执行。

```sh
git switch main
git switch -c fix/sdd-003-navigation-timeout
# 更新关联规格，例如 docs/specs/SDD-003-simulation-system-tests.md
python3 scripts/check_sdd.py --base main
python3 tests/document_contract.py -v
python3 tests/repository_contract.py -v
PYTHONPATH="$PWD" python3 tests/planning_contract.py -v
python3 tests/system_suite.py --changed-since HEAD --plan
git diff --check
# git add 选择本次改动。提交后核查完整差异
python3 tests/system_suite.py --changed-since main --plan
git diff --stat main...HEAD
```

Windows 请在 PowerShell 7 中用 `.\scripts\project-python.ps1 -B` 代替 `python3`，该脚本会校验解释器和运行库签名。核对未提交改动时用 `HEAD`，审查完整 PR 时用最新目标分支作为基线。检查选中的消费者和验收条件，去掉 `--plan` 后才会实际运行隔离容器测试。新增跨模块依赖或更改 [Compose 覆盖层](compose/README.md)时，同步更新[选测规则和断言](tests/test_selection.py)。

[默认 CI](.github/workflows/ci.yml)运行契约、包边界、Console Node 测试、离线源码投影兼容检查和 `--stages repository planner`。要运行完整 Gazebo 多容器套件，可在本机执行 `python3 tests/system_suite.py`，也可从 Actions 手动触发 `full_gazebo=true`。验证真实模型需要在本机显式传入缓存卷并保留报告。详见[选测与故障矩阵](docs/testing/single-edge.md)。

```powershell
# 使用独立 Compose 项目，在临时机器人上测试停车、重启与控制链路故障
./scripts/verify.ps1
docker run --rm --network none edge-agent-ros:v0.1 python3 -m unittest discover -v -s /opt/edge/console/server
.\scripts\project-python.ps1 -B tests/console_resilience.py
```

## 插件变更怎样评审

[插件开发规范](docs/plugin-development.md)规定了接入和装卸的详细约定。评审时逐项检查以下内容。

- **改动范围合理。** 新业务放在提供者中，消费者依公开契约接入。复用既有入口。确需改宿主时，说明为何已有扩展点不足、影响哪些已上线模块。
- **可替换性有证据。** 检查新旧请求、依赖缺失、断连、换版、卸载和恢复。不要把“描述符可读”写成“服务健康”，或把进程重启写成透明热替换。
- **旧行为能继续。** 独立观察原操作调用次数、任务/归档身份和无关任务结果。版本绑定不包含提供者二进制，行为变化必须更换版本并记录实现身份。
- **选测覆盖消费者。** PR 列出消费者与测试夹具依赖，记录选测计划及实测结果。新增依赖同步更新选择规则和断言。公共执行契约、未知路径与发布候选遵守扩大回归要求。
- **可部署、可撤回、可追溯。** 提供具体命令、数据保留方式、回退后的检查与 AC 证据。新增术语遵循[术语映射](docs/harness-extensions.md#团队共用的术语)，目标能力与当前实现分开写。

## 只改文档时

纯 README、规范、模板或注释性说明变更可执行以下检查，并在变更记录中说明未改变运行行为。示例假定本地 `main` 已同步到 PR 的目标分支。

```sh
python3 tests/document_contract.py -v
python3 tests/repository_contract.py -v
python3 scripts/check_sdd.py --base main
python3 tests/system_suite.py --changed-since main --plan
git diff --check
```

仍查看选测计划。选择器对 `.github/PULL_REQUEST_TEMPLATE.md` 等未分类路径会保守地选全量。若仅为人工阅读模板，可记录差异审查后采用文档检查，不必为此改测试规则或操作日常机器人。**CI workflow、提示、工具清单、现场策略、部署配置不属于这一例外**。本地减测理由不能替代 PR 已要求的检查，也不能推断运行行为已重新验收。

### 官网和 Wiki 的修改路径

- [交互官网](https://sustechwla.github.io/edge-agent-ros/)由 [Pages 工作流](.github/workflows/project-pages.yml)从 `docs/site/` 单独发布。改脚本、播放器或数据时，按[构建说明](docs/site-src/README.md)更新产物并运行 `node --test tests/site_contract.mjs`。同时检查窄屏、键盘和禁用 WebGL 时的阅读体验。
- [在线 Wiki](https://github.com/SUSTechWLA/edge-agent-ros/wiki)的首页、导航、研究手稿和下载独立维护。需要转换[历史源稿](docs/wiki/Home.md)时，请先将下列命令的输出写入全新的暂存目录。逐项对比目标页面和资源，避免覆盖独立内容。导出后仍需通过 Wiki 仓库单独发布。

```sh
python3 scripts/publish_wiki.py --repo SUSTechWLA/edge-agent-ros --wiki-repo .ci-results/wiki-preview
```

## 分支、评审和回移

本仓库仅保留 `main` 一个常驻分支。在本地用 `git switch -c` 创建短期分支，PR 合入后删除。实机边缘交付采用不可变多阶段 OCI 镜像制品（`docker/Dockerfile.orin-runtime` + `scripts/orin_oci_release.py` + `scripts/orin_site_deploy.sh`），板端不再克隆源码仓或依赖已退役的 `deploy/robot` 源码分支。`scripts/release_robot.py` 仅保留作为离线源码投影校验工具。本地运行日志进入 `.ci-results/`，可共享的证据和复测入口留在 `main`。

| 引用 / 制品 | 职责 | 更新方式 |
|---|---|---|
| `main` | 公开仓库唯一常驻主干，维护公开源码、文档、仿真、测试与精选验收证据 | 短期特性分支通过 PR 与门禁后合入，合入后删除短期分支 |
| `vMAJOR.MINOR.PATCH` + OCI 镜像 | 不可变边缘交付制品（`edge-agent-ros/orin-runtime:vX.Y.Z` `@sha256`）与离线 `.tar.gz+.sha256` 包 | 从已验收的 `main` 附注 Tag 构建多阶段 `linux/arm64` 镜像并由 `scripts/orin_site_deploy.sh` 原子切换 |

历史归档可能仅保存在创建它的仓库中。可用 `git tag -l 'archive/2026-11-19/*'` 查本地已取得的分支头与验收快照，执行 `git show <标签>:<路径>` 读取当时的文件。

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

[单维护者分支保护配置](.github/rulesets/branches.json)固定两个来自 GitHub Actions 应用的检查，限制删除及强推。团队具备第二位维护者时，应切换为[双人独立批准与关键路径 Code Owner 保护配置](.github/rulesets/branches-team-review.json)（配合 [`CODEOWNERS`](.github/CODEOWNERS) 对运动授权 `src/edge_{core,gateway}`、`ros_adapter/`、不可变 OCI 镜像与 `scripts/orin_{oci_release.py,site_deploy.sh}` 强制独立复核）。[标签保护配置](.github/rulesets/tags.json)限制修改和删除发布标签。发布软件时请随附许可原文或其官方链接，保留适用的通知，并逐项检查第三方依赖与数据分发范围。机器人现场消息、真实运行卷和密钥均应留在部署环境。

维护者应在目标仓库核对 `SDD and contracts` 和 `ROS and Gazebo` 两项检查及未解决的讨论。若服务器暂不支持规则集，仍需核对同一提交的检查结果，不能以其他仓库的运行代替。

## 版本号与 Git Tag 里程碑治理（Major / Minor / Patch）

仓库使用 SemVer 2.0 附注标签（`vMAJOR.MINOR.PATCH`）和不可变 ARM64 OCI 站点制品包管理发布。版本号表示代码演变，实机验收范围以对应平台的测试记录为准。下表是命名示例，实际发布以[仓库标签](https://github.com/SUSTechWLA/edge-agent-ros/tags)为准。

| 标签级别 | 命名格式 | 适用范围 | 示例 |
|---|---|---|---|
| **大版本里程碑（Major Tag）** | `vMAJOR.0.0` | 重大阶段性跨越须使用大版本，包括全新系统级自主闭环落地、跨形态物理控制代际演进或公共契约不兼容升级 | `v1.0.0`（轮式全栈自主闭环、异构 `ros_adapter`/`slam_adapter` 适配）、`v2.0.0`（多形态机体或跨机协同规划） |
| **次版本特性包（Minor Tag）** | `vMAJOR.MINOR.0` | 向下兼容的完整 `SDD-NNN` 特性包、新增传感器/SLAM 后端或一整轮实车外场调优沉淀 | `v1.1.0`、`v1.2.0` |
| **补丁修正版（Patch Tag）** | `vMAJOR.MINOR.PATCH` | 实车联调缺陷修复、时间偏斜/安全阈值微调、构建与文档修正（不引入新破坏性契约） | `v1.0.1`、`v1.2.3` |
| **辅助运维命名空间** | `field/*` · `archive/*` · `baseline/*` | 外场实车试验快照与历史归档（不触发正式 Release 构建，历史 `robot/v*` 标签仅作归档只读保留） | `field/lingao-01/20261201-first-run`、`baseline/v0.1.0` |

发版前在开发分支对齐全部 `src/**/package.xml` 的 `<version>`、`CHANGELOG.md` 发行说明和 SDD 变更记录。PR 合并入 `main` 后切换到精确提交创建附注标签，并构建与校验不可变 ARM64 OCI 站点包。以下示例假定 `origin` 指向发布仓库，拟发布版本是 `v1.2.3`。

```sh
git fetch origin --tags
git switch --detach origin/main
git tag -a v1.2.3 -m "Edge Agent ROS v1.2.3: Pre-launch safety parity & immutable OCI hardening"
python3 scripts/check_release.py v1.2.3
python3 scripts/orin_oci_release.py build --release-id v1.2.3-arm64 --render-site-dir ./dist/releases/v1.2.3-arm64 --export-dir ./dist
python3 scripts/orin_oci_release.py verify ./dist/releases/v1.2.3-arm64
git push origin refs/tags/v1.2.3
```

推送 `refs/tags/v*.*.*` 会触发 [GitHub Actions](.github/workflows/ci.yml)。两个检查通过后，发布任务运行 `scripts/check_release.py` 与 `scripts/orin_oci_release.py render-site / verify`，校验站点配置和清单并上传站点包到草稿 Release。CI 渲染使用占位镜像摘要。部署前仍须核对实际构建的 ARM64 镜像和部署清单，不能把草稿包直接作为实机放行依据。

已推送的 `v*.*.*` 标签按[标签保护规则](.github/rulesets/tags.json)禁止删除或强推覆盖。板端激活或回滚时，按[部署脚本](scripts/orin_site_deploy.sh)的 `activate` 或 `rollback` 子命令传入核验过的目标版本目录。修复需发布新版本。详见[完整版本与分支规范](docs/engineering-governance.md)和 [GitHub CLI 发布行为](https://cli.github.com/manual/gh_release_create)。
