# SDD-070 云端前沿大模型协同：多厂商路由、边缘受阻自主修复与有界直接控制安全护盾

## 背景与价值

随着 Anthropic Claude（Computer/Robot Use）、OpenAI GPT-Astra、Google Gemini Robotics 与 DeepSeek 等前沿基础模型在长程空间常识、复杂故障归因与视觉-动作直觉上的跃升，“通用前沿大模型推理 + 物理机器人闭环”正演化出两条互补的技术主线：

1. **云边快慢脑协同与自主异常修复（System 1 Edge + System 2 Cloud Self-Healing）**：
   - 正常工况下（99% 控制周期），边缘端 C++20 `edge_core` / `ros_adapter`（`10–50 Hz`）与本地轻量模型 `Qwen3`（`50–300 ms`，`think=false`）配合四通道 ROAM `A*` 即可低延迟完成任务；
   - 但当机器人遇到**边缘端本地算力或静态规则无法独立化解的异常**——如复杂语义歧义（`planner.unsupported` / `mapless_semantic_unknown`）、局部走廊连续受阻（`corridor_blocked` / `repeated_local_replan_stall`）、前沿耗尽但覆盖率不足（`frontier_exhausted_below_target`）、语义先验过期或非致命 SLAM 退化（`slam_degraded`）——云端高智商大模型虽然单次延迟较高（`1–8 s`），却能在驻车安全保持态（`SafeHold`）下综合传感器摘要、六层地图切片与历史失败轨迹，生成**受契约约束的自修复方案**（改道绕行子目标、主动转头多视角重观测、调整软语义权重/降级滚动窗口，或唤醒既有 0-Tool 软件算子作者）。
2. **前沿大模型直接控制机器人（Frontier Direct Embodied Control）的物理延迟与安全鸿沟**：
   - 学术界与工业界大量探索让 Claude、GPT-Astra 等模型直接输出机器人动作（速度脉冲、机体系微步相对位姿或机械臂/四足动作原语）；
   - 然而云端大模型推理存在 **`300 ms – 5000 ms` 的慢周期与网络抖动**，而物理底盘看门狗要求 **`10–20 Hz`（`250–500 ms`）高频保活与避障**。若让慢速大模型直发开环 `/cmd_vel`，要么被看门狗频繁切断产生顿挫，要么因放宽看门狗在云端卡顿时“盲开撞墙”。

本次交付在不破坏既有 DSH 双轨架构、包导入单向边界与原厂遥控仲裁的前提下，落地 **三项核心能力**：
1. 扩展 [`model_provider/`](../../model_provider/README.md) 原生支持 **`claude-*`（Anthropic Messages API）、`gpt-*` / `astra-*`（OpenAI Chat API）、`gemini-*`（Google Gemini API）与 `deepseek-*`** 统一非流式 JSON Schema 路由与零密钥泄漏审计；
2. 新增零依赖公共契约 [`edge_contracts/frontier_brain.py`](../../edge_contracts/frontier_brain.py) 与边缘升级自修复协调器 [`agent/cloud_escalation.py`](../../agent/cloud_escalation.py)，在边缘受阻且底盘处于安全驻留时按预算请求云端智脑修复，同时**严格禁止绕过急停锁死（`ESTOP_LATCHED`）、未确认停稳（`RECOVERY_REQUIRED`）或硬件时钟失步等硬安全红线**；
3. 在 [`ros_adapter/frontier_direct_control.py`](../../ros_adapter/frontier_direct_control.py) 实现 **`20 Hz` 本地高频安全护盾 + 有界时域微步执行器（`FrontierDirectControlSession`）**，通过“有界脉冲/相对微步执行 → 自动平滑驻留（`Move-Settle-Think`）→ 实时激光净空单调硬否决（`SafetyShield`）”彻底解决慢速云端大模型直接控制实车时的超时与碰撞风险。

## 设计与契约

### 1. Definition / Provider / Consumer 与单向边界

| 角色 | 模块落点 | 公开契约与状态所有权 |
|---|---|---|
| **Definition（Layer 0 零依赖契约）** | `edge_contracts/frontier_brain.py` | 仅使用 Python 标准库定义：`CLOUD_PROVIDER_PREFIXES`、`EscalationTrigger`、`NON_BYPASSABLE_FAULTS`、`IncidentSnapshot`、`RepairProposal`（5 类受控修复原语 + JSON Schema）、`DirectControlCommand`（`BOUNDED_TWIST_PULSE` / `BODY_DELTA_POSE` / `MORPHOLOGY_ACTION` + JSON Schema）与 `DirectControlReceipt` |
| **Provider A（多云前沿模型网关）** | `model_provider/provider.py`、`model_provider/upstream.py`、`model_provider/config/routes.json` | 持有 `/run/secrets/{deepseek,anthropic,openai,gemini}-api-key` 只读凭据与 `model_provider_pending` 账本；对外保持既有 Ollama 兼容 `/api/chat`、`/api/generate`、`/api/tags`、`/health` 接口，强制执行 `structured.matches` 本地 JSON Schema 核验 |
| **Provider B（边缘受阻云端自修复协调器）** | `agent/cloud_escalation.py` | 持有单任务升级重试预算（默认 `max_escalations_per_task=2`）与 `ModuleJournal` 中的 `escalation.requested / repaired / vetoed / fallback` 因果事件链；**不持有运动控制权**，产出的修复步骤仍须经既有规划验证与 `edge_core` / `ros_adapter` 执行核验 |
| **Provider C（前沿大模型直接控制护盾）** | `ros_adapter/frontier_direct_control.py` | 在 `ros_adapter` 层持有 `direct_control` 会话租约（`lease_id` + `operation_id`），以 `20 Hz` 高频本地步进消费低频（`0.2–2 Hz`）大模型动作原语，叠加 `EmbodimentManifest` 限幅与实时激光周界净空硬否决（`SHIELD_VETO_OBSTACLE`），脉冲到期自动平滑回落至 `SafeHold` |
| **Consumer** | `agent/planning.py`（规划受阻升级）、`exploration/survey_session.py`（探索/长程走廊受阻自修复）、外部或机载 Claude / GPT-Astra VLA 控制回路、`capabilities/frontier-brain/` 与 `compose/frontier-brain.yaml` | 默认关闭云端自动升级与直接控制租约；仅在站点配置或环境变量显式启用且云路由可用时激活，断网或无密钥时确定性回退至本地原有诊断 |

### 2. 多厂商云端路由协议映射契约（扩展 `SDD-021`）

| 路由别名前缀 | `provider` | 固定官方 HTTPS 端点 | 独立凭据挂载路径 | 协议转换与 Schema 强制校验 |
|---|---|---|---|---|
| 无特定云前缀（如 `qwen3:8b`） | `ollama` | `${EDGE_MODEL_LOCAL_URL}/api/{chat,generate}` | 无（内网/回环） | 原生透传 `format`、`think`、`keep_alive` |
| `deepseek-*` | `deepseek` | `https://api.deepseek.com/chat/completions` | `/run/secrets/deepseek-api-key` | `Bearer` 鉴权，`response_format: json_object` + `structured.matches` 二次核验 |
| `claude-*` | `anthropic` | `https://api.anthropic.com/v1/messages` | `/run/secrets/anthropic-api-key` | `x-api-key` + `anthropic-version: 2023-06-01`；提取 `system` 消息至顶层 `system` 字段，支持 `thinking` 开关，自动剥离可选代码块围栏后执行 `structured.matches` 强校验 |
| `gpt-*` 或 `astra-*` | `openai` | `https://api.openai.com/v1/chat/completions` | `/run/secrets/openai-api-key` | `Bearer` 鉴权，`response_format: json_object` + `structured.matches` 强校验 |
| `gemini-*` | `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions` | `/run/secrets/gemini-api-key` | `Bearer` 鉴权，`response_format: json_object` + `structured.matches` 强校验 |

所有上游 HTTPS 请求均禁止跟随 `30x` 重定向、禁止将 Prompt/密钥/上游错误正文写入 `ModuleJournal`，单次超时硬上限 `75 s`。

### 3. 边缘受阻升级与五类有界自修复动作（`CloudEscalationCoordinator`）

1. **不可绕过的硬安全红线（`NON_BYPASSABLE_FAULTS`）**：
   - 当故障码属于 `estop_latched`、`recovery_required_unsettled`、`inter_sensor_stamp_skew`、`stale_sensor_frame`、`hardware_ack_missing` 或物理租约占用冲突时，协调器**立即本地拒绝升级（`ESCALATION_FORBIDDEN_SAFETY_LATCH`）**，绝不允许云端大模型用“推理”掩盖传感器失真或急停锁死。
2. **允许升级的边缘瓶颈（`ESCALATABLE_FAULTS`）**：
   - `planner.unsupported`、`mapless_semantic_unknown`、`corridor_blocked`、`repeated_local_replan_stall`、`frontier_exhausted_below_target`、`steppable_veto`、`slam_degraded`、`capability_missing`。
3. **五类结构化修复原语（`RepairProposal.kind`）**：
   - `REPLAN_SUBGOALS`：给出最多 4 个局部过渡航点 `detour_waypoints_xy` 或替代语义目标 `fallback_place`（例如绕开局部拥堵门洞改走侧门，后续仍须通过 ROAM 几何占据硬否决）；
   - `ACTIVE_PERCEPTION_SCAN`：下发原地安全低速转角重观测序列 `scan_yaw_offsets_deg`（`[-90°, +90°]`，最多 3 个朝向），重新采集遮挡门牌或窄门深度；
   - `ADAPT_TRAVERSABILITY`：在允许范围内调整软偏好权重或切换无预建图滚动模式（如 `switch_to_rolling_window: true`、`relax_preferred_weight: true`，**严禁修改物理碰撞半径或轮式 `allow_steppable=False` 硬约束**）；
   - `DELEGATE_CAPABILITY_AUTHOR`：针对纯软件算子缺口生成结构化需求摘要，交由既有 DSH 0-Tool 软件作者流水线（`SDD-014`）候选验证；
   - `SAFE_ABORT_WITH_DIAGNOSIS`：确认现场物理条件确实不可达（如锁死玻璃门、全封闭死胡同），保持 `0.00 m` 安全停驻并输出高可读中文根因与人工处置建议。

### 4. 前沿大模型有界直接控制契约与 `20 Hz` 安全护盾（`FrontierDirectControlSession`）

为解决慢速云端推理（`0.2–2 Hz`）与高频底盘安全（`20 Hz`）的失配，定义三类直接动作原语：
1. **`BOUNDED_TWIST_PULSE`**：`{linear_x_mps, linear_y_mps, linear_z_mps, angular_z_radps, duration_ms}`，单脉冲时长强制约束于 `[100, 1500] ms`，单步最大预测位移 `<= 0.50 m`。脉冲执行完毕后，若下一帧大模型指令尚未返回，本地适配器**自动平滑减速至 `SafeHold`（`ZERO_TWIST_LATCH` / `STAND_LOCK` / `HOVER_HOLD`）静默等待**，既不触发异常断连锁死，也绝不盲目滑行。
2. **`BODY_DELTA_POSE`**：`{dx_m, dy_m, dz_m, dyaw_deg, max_speed_mps}`（单步 `|dx|, |dy| <= 0.60 m`，`|dyaw| <= 60°`），由本地 `20 Hz` P-限幅闭环控制器对照实时里程计精确走完微步后自动停稳。
3. **`MORPHOLOGY_ACTION`**：面向四足/人形/无人机/机械臂的离散安全姿态或末端微调（如 `stand_height_delta_m`、`gripper_open_ratio`），严格受 `EmbodimentManifest` 自由度白名单校验。

**`20 Hz` 实时安全护盾（`SafetyShield`）不变式**：
- 每个 `50 ms` 步进周期独立检查：① 里程计与周界测距新鲜度（超时立即 `SHIELD_VETO_STALE_TELEMETRY`）；② 运动方向扇区最小障碍净距 `< min_stop_clearance_m`（默认按车体包络半径 + 制动余量，立即 `SHIELD_VETO_OBSTACLE` 并输出零速）；③ 速度与斜率限幅；④ 外部遥控器抢占或急停（`ESTOP_LATCHED`）。每次原语结束均向大模型返回带实测位移、最小净距与终端状态的 `DirectControlReceipt`。

### 生命周期与热插拔边界

| 阶段 | 对新请求的影响 | 对在途任务的影响 | 状态与证据归属 |
|---|---|---|---|
| 安装 / 首次发现 | `routes.json` 原子新增 `claude-*` / `gpt-astra` / `gemini-*` 后立即可通过 `/api/tags` 发现 | 已受理请求固定原 `route_sha256` 快照执行 | `model_provider` `ModuleJournal` |
| 云凭据缺失 / 断网 | 云端升级自动捕获 `key_unavailable` / `upstream_unavailable`，记录 `escalation.fallback` 后退回边缘原有确定性结果 | 不阻塞本地 `Qwen3` 或确定性导航任务 | `agent/cloud_escalation.py` |
| 直接控制租约排空 / 释放 | `release_lease()` 后拒绝新的直接控制原语 | 当前微步立即平滑归零进入 `QUIET` / `SAFE_HOLD` 后释放租约 | `FrontierDirectControlSession` |
| 实车急停 / 遥控抢占 | 物理遥控器经 `:7070 vehicle_mode_mux` 优先接管，或触发 `ESTOP_LATCHED` | 立即切断大模型速度输出，未显式复位前拒绝后续直接控制 | `ros_adapter` + 原厂底盘仲裁 |

## 验收与证据

| AC | 输入 / 故障场景 | 可独立观察的预期行为 | 测试入口 | 实测结果 |
|---|---|---|---|---|
| AC-1 | 向 `model_provider` 分别提交 `claude-sonnet-4-5`、`gpt-astra`、`gemini-2.5-pro` 与 `deepseek-flash` 结构化 JSON 请求，及缺密钥/Schema 违约/代码块包裹响应 | 正确转换为 Anthropic Messages（`x-api-key` + 顶层 `system`）与 OpenAI/Gemini JSON 请求；剥离代码块并通过 `structured.matches` 校验；缺密钥报 `503 model.key_unavailable`；日志零密钥与零正文泄漏 | [`model_provider/test_provider.py`](../../model_provider/test_provider.py)、[`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过 |
| AC-2 | 边缘端遭遇可升级瓶颈（如 `corridor_blocked` / `mapless_semantic_unknown`），云端模型返回 `REPLAN_SUBGOALS` 或 `ADAPT_TRAVERSABILITY` | 协调器构造脱敏 `IncidentSnapshot`，校验云端返回符合 Schema 且不违反轮式 `allow_steppable=False` 硬约束，登记 `escalation.repaired` 因果事件并推进恢复；超出单任务预算（`>2` 次）自动拦截 | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过 |
| AC-3 | 边缘端遭遇硬安全锁死（`estop_latched` / `inter_sensor_stamp_skew` / `recovery_required_unsettled`），或云端离线不可达 | 硬安全故障 `0` 次发起云调用并直接返回 `ESCALATION_FORBIDDEN_SAFETY_LATCH`；云端离线时无崩溃退回本地安全受阻回执（`escalation.fallback`） | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过 |
| AC-4 | 慢速云端大模型（模拟 `2.5 s` 推理间隔）下发 `BOUNDED_TWIST_PULSE`（`duration_ms=500`）与 `BODY_DELTA_POSE`（`dx_m=0.35, dyaw_deg=15`）直接控制轮式与四足机体 | 本地 `20 Hz` 循环精确执行 `500 ms` 脉冲后在剩余 `2.0 s` 思考空窗期平滑驻留 `0.0 m/s`（零盲开滑行、零看门狗误锁死）；`BODY_DELTA_POSE` 闭环走完目标微步停稳并返回实测 `DirectControlReceipt` | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过 |
| AC-5 | 前沿大模型在直接控制中产生幻觉，向正前方 `0.28 m` 障碍物下发前冲指令，或运行中途里程计失鲜 / 触发急停 | `20 Hz` `SafetyShield` 在碰撞前毫秒级硬否决（输出 `0.0 m/s`），返回 `SHIELD_VETO_OBSTACLE` / `SHIELD_VETO_STALE_TELEMETRY` 及实测最小净距供下一轮模型修正 | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过 |
| AC-6 | 常规任务 vs 死胡同受阻任务经过 `DualPathTaskRouter` 路由，切入 `frontier_harness` 第二路径由 `gpt-astra` 现场编写 Python 硬件控制脚本（`synthesize_and_run_skill`） | 常规任务 100% 走边缘主路径零云端调用；受阻任务自动切入第二路径，当第一版脚本尝试向 `0.26 m` 前墙推进或下发 `4.5 m/s` 不合理速度时，底层 `SafetyShield` 立即硬否决归零（`SHIELD_VETO_OBSTACLE` / `SHIELD_VETO_UNREASONABLE_COMMAND`），模型据此在第二轮改写向后方 `2.40 m` 空旷区倒车转向脚本成功脱困并经独立见证归档至 `SkillExperienceStore` | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过（`test_ac6_and_ac7_*`） |
| AC-7 | 恶意/错误脚本（`import os`、`__class__`、`open()`、`while True` 死循环）进入 `SandboxedSkillRunner`，以及外部 Codex CLI / Claude Code 调用 `EdgeRobotMCPServer` | 越权语法在执行前被 `AST_REJECTED`；死循环在计步上限处被切断并强制进入 `SafeHold`（`BUDGET_EXCEEDED_SAFE_HELD`）；JSON-RPC 2.0 MCP `initialize` / `tools/list` / `tools/call` 闭环通过 | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过（`test_ac8_*`） |
| AC-8 | 路径一直接配置云端模型（如 `claude-sonnet-4-5`）执行框架内任务，以及路径二 `TakeoverPolicy` 五重自由度限制（实车值守 `hardware_operator_ack`、`PRIMITIVES_ONLY` 禁写脚本、`max_spatial_radius_m` 局部电子围栏 `SHIELD_VETO_GEOFENCE` 与连续 3 次违规 `CIRCUIT_BREAKER_TRIPPED` 熔断） | 路径一正常使用云端模型完成框架任务且不开启路径二；实车缺值守确认拒绝进入路径二；`PRIMITIVES_ONLY` 拦截脚本合成但放行受控微步；越出局部围栏立即归零并在连续 3 次违规后自动吊销租约熔断 | [`tests/test_frontier_brain_and_direct_control.py`](../../tests/test_frontier_brain_and_direct_control.py) | 通过（`test_ac9_*`） |
| AC-9 | 检查包导入单向边界（含新模块 `frontier_harness/`）、`deploy/robot` 纯净投影、根目录 9 文件纪律、消费者选测规则与全仓文档/Wiki 链接 | `edge_contracts/frontier_brain.py` 仅依赖标准库；`frontier_harness` 严格遵守 `PLUGIN_ROOTS` 单向边界并纳入 `release_robot.py` 与 `.dockerignore`；全部契约与链接门禁零告警通过 | `tests/test_package_boundaries.py`、`tests/test_selection.py`、`tests/test_robot_release.py`、`tests/document_contract.py`、`scripts/check_sdd.py` | 通过 |

## 迁移与回退

1. **按需启用云端前沿模型与自修复（仿真或实车）**：
   ```sh
   # 挂载所需厂商 API Key（按实际使用的模型二选一或多选：anthropic / openai / gemini / deepseek）
   docker compose -f compose.yaml -f compose/model-provider.yaml -f compose/frontier-brain.yaml up -d
   ```
   实车叠加 `-f compose.hardware.yaml -f compose/hardware-autonomy.yaml -f compose/frontier-brain.yaml`，并在站点配置或环境变量设置 `EDGE_CLOUD_ESCALATION_MODEL=claude-sonnet-4-5`（或 `gpt-astra`、`deepseek-reasoner`）。
2. **一键无损回退**：
   - 移除 `-f compose/frontier-brain.yaml` 或将 `EDGE_CLOUD_ESCALATION_ENABLED=0`、`EDGE_DIRECT_CONTROL_ENABLED=0` 置零，系统立即 100% 恢复纯边缘本地规划与确定性 ROAM 导航，历史任务账本与事件卷完全兼容。

## 变更记录

- `2026-11-30`：新建 `SDD-070`；实现零依赖契约 `edge_contracts/frontier_brain.py`，扩展 `model_provider/` 原生支持 `claude-*`（Anthropic）、`gpt-*`/`astra-*`（OpenAI）与 `gemini-*`（Google Gemini）结构化路由，新增独立第二执行路径模块 `frontier_harness/`（双路径路由器 `DualPathTaskRouter`、AST 与计步受限在线 Python 硬件控制脚本沙箱 `SandboxedSkillRunner`、多轮闭环接管引擎 `FrontierTakeoverAgent`、技能归档 `SkillExperienceStore` 与面向 Codex CLI / Claude Code 的标准 JSON-RPC 2.0 `EdgeRobotMCPServer`），新增 `agent/cloud_escalation.py` 及 `ros_adapter/frontier_direct_control.py`（`20 Hz` 方向性激光净空硬否决、不合理超速/`NaN` 硬拦截与微步自动归零驻留 `SafetyShield`），将全部 `src/**/package.xml` 升级至 `1.1.0`，同步更新 `.dockerignore`、`scripts/release_robot.py`、`tests/test_selection.py`、`tests/test_package_boundaries.py`、核心文档与 GitHub Wiki；全套单元测试与仓库契约门禁通过；真实云端商业 API 账单调用与实车外场 VLA 闭环列为现场选配验收项。
