# 英文单点导航和实验性路线检索

[SDD-177](../../../../../docs/specs/SDD-177-human-commands.md) 的两个显式本地入口均无设备执行权限。没有修改默认 Skill 目录、普通 Agent 的模型回退或中文规则。

## 单点请求

管理员准备一份每行一个小写英文别名的 UTF-8 文件。系统不从请求或评分标签学习别名。每个别名 1–4 个单词，单词长度 2–24，整项最多 64 字符，总共 1–256 项，拒绝重复、非英文字母和保留词。测试列表仅作研究，部署前需另核实站点实际存在和唯一性。

```powershell
$newDir = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
./scripts/project-python.ps1 -B -m plugins.skill_packs.english_navigation.profile tests/system/tro_human/places.txt $newDir
```

生成器要求目录不存在，复制完整原目录并将 semantic_navigation 的英文地点规则从 1.6.0 升为 2.0.1。输出为该 Skill 摘要。受控消费者在隔离进程中将 `EDGE_SKILL_DIR` 指向新目录，启用 `EDGE_SKILL_WORKFLOWS=1`，使用已认证的工具表和受信配置中的期望摘要调用 `profile.propose(text, caps, expected_digest, trace=trace)`。只接受 1–160 字符的可打印 ASCII。整句命中英文地点规则后，由现有 Agent 再次读取并检查绑定，返回待处理提案。超出范围、依赖缺失或摘要改变时抛出 Refused，无回退模型。对普通 Agent 只更换目录不能获得严格入口的拒绝保证。

2.0.1 在规划前后检查已注册的 V1 HTTP 工具。默认期望绑定由 [navigate_survey_place 6.2.3 清单](../../../capabilities/hardware-autonomy/tools/navigate-survey-place.json) 与 `edge_contracts.descriptor.binding` 产生。其他兼容站点可以用 `expected_binding=` 从单独批准的部署配置传入预期绑定。不要从待检工具或请求原文临时生成批准值。缺少显式状态字段的已有 V1 清单仍可参与规划，若快照中出现停接、离线、不可用或错误契约，专用入口拒绝提案。未增加远端探活，未宣称健康检查或物理执行已获授权。调用方仍需在真正派发前按当前状态复核。旧 2.0.0 目录需停接后重新构建并核对新摘要。

原任务、操作号、确认和权限由调用方持有。版本切换时停接并让在途核验结束，再重启指向已验目录。载入失败或回退则停用新消费者并恢复原目录，不热替换、不迁移操作。测试和局限见[验收记录](../../../../../docs/testing/tro-human.md)。

## 实验性路线检索

`routes.RouteIndex(demonstrations)` 1.0.0 只供受控仿真。输入是一组唯一的有向简单路线和对应的完整英文示范。调用 `index.propose(start, text)` 给出四个对照方法的视点序列。缺少示范、英文词项、已登记起点或有效路径则拒绝。候选只来自当前起点。检索固定选出最相似项，即使输入与库中语义无关也可能选到错误路线，禁止直接用于运动控制。已知图只由示范有向边构成，不含公制距离、真实姿态或安全验证。

只有 [SDD-177 仿真消费者](../../../tests/system/tro_human/walk.py) 将候选转换成模拟工单。它使用已绑定的公开站点接口，模拟操作由各自工单及单独站点持有。停接后核清现有工单，退出进程即卸载索引。版本切换另建进程与只读示范库，不修改在途状态。
