# SDD-199 诊断仿真选版与重试（公开验收摘要）

## 背景与价值

实验 A 绑定旧构建后，维护者批准了新版。新实验 B 应能选用它，A 的重试仍需能复现原计划。公开范围包括独立组件和合成输入，不含站点启动器、原始回执或开发版控制库。

## 设计与契约

- 调用方提供有序的 `Release` 列表或查询函数、校验器、计划工厂和可写登记目录。每个请求有独立 `run`，同一标识对应完全相同的输入。工厂须确定且无副作用。
- [ExperimentPlans 1.0.0](../../scripts/sdd199_experiment_release.py) 读入受信的回执摘要，核对诊断范围、镜像标识、源码清单、库与证据，调用注入的校验器复核源码。预览默认不登记，`bind=True` 时用同目录硬链接独占创建登记。已有登记只允许按原请求、原回执和原计划复核。
- 实验创建者保管本机登记和证据，按存储预算管理保留期。每个实验保留一份 JSON，含输入和本地路径。登记期间禁止清理所引用的构建。组件不执行任务，不发布镜像，不改变运行中的控制器。

## 验收与证据

| 编号 | 预期行为 | [合成测试](../../tests/test_sdd199_experiment_release.py) |
|---|---|---|
| AC-1 | 新请求可读取更新的候选表，预览不落盘。撤回后只让新请求回退，重启后原请求仍可核验 | `test_refresh_drain_restart_and_rollback` |
| AC-2 | 源码、库、清单或证据变化时拒绝旧登记。新请求可改选下一合格构建，全部失效时拒绝登记 | `test_evidence_drift_never_rebinds` |
| AC-3 | 同一请求并发 12 次只有一份登记。登记损坏时保留原件并报错 | `test_concurrent_registration_and_tamper` |
| AC-4 | 拒绝空列表、重复版本及非法实验标识 | `test_missing_and_conflicting_providers` |

AC-5　公开摘要与原规格使用相同的标题、五节、验收编号、变更记录和 PR 引用检查。缺少变更记录、重复编号或缺少 PR 引用时拒绝。运行 `python3 -B tests/repository_contract.py -v` 复核 [SpecCheck](../../tests/repository_contract.py)。

## 迁移与回退

显式接入才生效。用 `draining` 标记停止接纳新请求，保留原条目和证据供已登记请求核验。撤回与首次登记没有共用事务，严格停接需由创建者串行化。停止使用选版组件前先结清在途登记，再恢复原计划入口。

## 变更记录

2026-12-30　增加独立选版组件、[选测规则](../../tests/test_selection.py)和仓库阶段回归。复测命令为 `python3 -B -m unittest discover -s tests -p test_sdd199_experiment_release.py -v`。AC-1 至 AC-4 的四项合成测试通过。AC-5 已通过，公开摘要纳入 [SDD 检查](../../scripts/check_sdd.py)。未验证真实派发、全园覆盖或实车。详见[调用示例及架构图](../architecture/exploration-and-release.md)。
