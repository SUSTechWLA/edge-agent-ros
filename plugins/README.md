# 热加载的能力清单

本目录主要描述模型可选的 **Tool**，不是全部 Plugin 的清单。无 Tool 的共享服务登记在 `runtime/`，高频确定性标准流程（0-LLM）沉淀为声明式 Skill Workflow 放在 `skills/`（[SDD-074](../docs/specs/SDD-074-deterministic-skill-workflows.md)），事件消费者也可独立运行。新增能力先读[插件开发指南](../docs/plugin-development.md)，明确 Definition、Provider、Consumer 与装卸边界，再选本页的工具协议。

已有里程计字段的单位换算和阈值判断可由 AI 直接生成只读定义，验收后发布到本目录的 `derived/` 子目录。Agent 自动发现新版本。引用新传感器、运行通用代码或产生物理动作时，使用下述独立提供者。[模型起草、发布、验证与回退](../docs/plugin-authoring.md)

将 JSON 文件放入本目录，下一次规划时会重新读取。插件以独立服务运行，端点由部署者配置。下面的示例约定提供者实现 HTTP POST，接收 `operation_id`、`version` 和 `arguments`。相同操作 ID 在提供者重启后仍须复用同一执行结果。有副作用的能力仅在提供者具备持久化幂等和按 ID 对账能力时登记为 idempotent。

```json
{"id":"read_temperature","version":"1","description":"读取室温","effect":"read","parameters":{},"outcomes":{"temperature":"celsius"},"endpoint":"http://temperature:8092/invoke"}
```

成功回执形如 `{"operation_id":"example/step/1","state":"SUCCEEDED","evidence":{"celsius":23.4}}`。进行中的操作返回 RUNNING。输入契约支持 string、number、boolean。新文件用临时文件写好后原子改名，删除清单即可撤销后续调度。纯软件服务、传感查询和硬件网关均可独立封装。端点地址只从本机配置读取。

若需替换内置的状态读取或巡检能力，清单可使用对应 ID，保持原参数和 effect 契约。`status` 是 read、无参数；`inspect` 是 idempotent，参数为 `{"points":"xy_list"}`。服务可以用不同语言、不同导航栈在本地或可达设备上实现。

每个新规划保存能力 ID、版本、参数、effect 和提供者端点的绑定摘要。更新清单后新任务可以采用新实现，在途任务仍要求原绑定；缺失时先退避。如果要切换正在执行的能力，应先等它返回可核查的结果。更换同一 URL 后面的服务仍需升级版本，并让新旧部署共用原操作账本或提供旧版本端点。稳定操作 ID 的去重和结果查询需要提供者履约。

处理用户文本的只读 Tool 可设 `verbatim_argument: true`，声明一个 string 参数和带有首尾界符的完整调用语句。例如 `统计 robot 词频【{text}】` 中的正文原样传递，保留标点、全半角、空白以及作为数据出现的“去 (1,2) 拍照”。匹配到多个解释会要求明确选择。成功回执的 `evidence` 需要包含结果 `value`、`definition_version`、原文 UTF-8 字节的 `input_sha256`。Agent 按本次操作、绑定版本和原输入独立核对，数值零或空字符串都是有效结果。算法正确性由验收样本覆盖。[完整示例与验收条件](../docs/specs/SDD-014-authored-software-provider.md)

可用 `GET /agent/capabilities` 检查当前目录。独立测试会动态安装提供者，首次调用注入 503，随后核对重试的操作 ID、证据，最后卸载能力。[运行测试](../tests/console_resilience.py)

### 让产物参与任务验收

`outcomes` 把任务要求的产物映射到回执里的证据字段。上面的测温插件要求 `evidence.celsius`。相机可声明 `"outcomes":{"image":"image_uri"}`。SDD-006 起，此类步骤必须绑定独立服务 `verify.image`。相机报告成功后，运行时保存候选；验收器读取实际产物，返回独立证据，全部必需验收通过才会写入任务成功。现场可用 `verification-policy.json` 为其他工具或产物登记必需验收器。[服务目录与生命周期](../docs/harness-extensions.md) · [清单、协议与启动命令](../examples/result-verifiers/README.md)

新领域还可声明 `"outcome_terms":{"soil_moisture":["土壤含水量","土壤湿度"]}` 与 `"outcomes":{"soil_moisture":"volumetric_percent"}`。原请求命中这些词时，计划须含能提供该产物的步骤。内置规则（`agent/planning.py` `OUTCOME_TERMS`）已覆盖 12 类常见高风险或需专用外设的产物需求（`image`、`video`、`grasp`、`temperature`、`battery`、`audio`、`recognition`、`actuation`、`errand`、`aerial`、`communication`、`data_destruction`），即使相应模块尚未安装，也能在规划期零运动拦截并明确指出缺少哪类能力；新插件注册对应 `outcomes` 后即自动接管放行。提供者还可在回执 `evidence.presentation` 中直接返回 [`edge.task_presentation.v1`](../docs/specs/SDD-092-console-query-task-result-workbench.md) JSON 以定制观测台动态卡片展示。[拍照误报的修复与实测](../docs/model.md)
