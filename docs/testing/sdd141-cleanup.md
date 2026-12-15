# SDD-141 · 外场场景范围与历史证据

[验收规格](../specs/SDD-141-sensor-missions.md) · [三维环境](https://sustechwla.github.io/edge-agent-ros/explore/index.html) · [探索与导航回放](https://sustechwla.github.io/edge-agent-ros/missions/index.html)

本轮 XLeRobot 仿真使用自采外场 LAS 衍生场景。室内为模拟布局，点云补全和仿真观测均有别于现场传感器记录。旧实验不参与本轮的覆盖率、定位误差或恢复统计。

## AC-5 清理范围

2026-12-15 首批清理移除 131 个异场景旧文件，合计 104,626,327 字节。该数值是版本树中文件的原始字节数，Git 历史仍可查阅。

| 位置 | 移除内容 | 文件数 |
| --- | --- | ---: |
| `artifacts/verification/` | 2026-11-24 校园六组记录、SDD-058 早期办公室与动态走廊、SDD-064/066 绕楼和巡航、旧版任务录像、未知校园及统一校园验收 | 111 |
| `docs/evidence/` | 旧场景专用的 8 份 JSON 和 6 张控制台截图 | 14 |
| `docs/testing/` | 校园平滑导航、长程巡航、拓扑巡检、未知校园、旧办公室探索和动态恢复报告 | 6 |

合计包含 16 段 MP4、34 张 PNG 与 3 份 ZIP。同步撤销 111 条逐文件跟踪例外和 9 条历史大文件豁免，保留原有大小限制。展示入口改为自采外场任务。历史规格和变更记录中的原始证据链接固定到[清理前的公开版本](https://github.com/SUSTechWLA/edge-agent-ros/tree/6e752df19af74e3178c97cb280854e240b4d37f6)。

另行撤下固定工单的专用站点内容，并移除两份运行数据、一份规格与一份测试报告。上述首批统计不含这次撤下的内容。共用的 XLeRobot 本体、地图资源和独立验证程序保留。另清退两套历史计时箱运输录像、路线、固定事件、文档及其生成依赖。开门和推箱各有独立接触记录，保留两项实验的 240 个采样与四份媒体，生成器不再读取旧路线。

## 保留范围与回查

- [旧场景插件](../../scene/campus_large/README.md)及其离线测试资源仍由地图、机体和部署契约使用。保留[机体视角](campus-robot-view.md)与[插件边界](campus-plugin.md)复测手册。
- SDD-065 与 SDD-067 的组合证据涉及定位融合、标定、控制适配和空图发布。控制台契约仍读取地图清单。这些内容单独保留。
- 本地另将可独立恢复的旧版固定工单离线展示包移入回收站。原始 LAS、共享三维场地、机器人模型与本轮验收原件保留。
- 离线回查可用 `git show 6e752df19af74e3178c97cb280854e240b4d37f6:docs/testing/campus-long-horizon-navigation.md`。如需复测旧版，在独立检出中使用该版本的报告、原件及对应跟踪规则，避免混入新场景。

## 复核

在 Windows PowerShell 7 中运行以下检查。离线资源契约只核对保留的输入，不会启动旧场景或累加新的导航里程。

```powershell
./scripts/project-python.ps1 -B tests/document_contract.py
./scripts/project-python.ps1 -B tests/test_campus_real_site.py
git diff --check
git diff --cached --check
```

2026-12-15 复核通过。当前分支文档契约 4/4，离线资源契约 4/4。新增页面检查逐一验证本地海报与媒体均已跟踪。变更选测计划、SDD 检查和两项 Git 差异检查均通过。
