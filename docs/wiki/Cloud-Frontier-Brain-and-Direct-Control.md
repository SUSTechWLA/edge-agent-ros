# 云端前沿大模型协同：多厂商路由、边缘受阻自修复与有界直接控制护盾

[返回 Wiki 首页](Home.md) · [`model_provider` 手册](../../model_provider/README.md) · [`SDD-070` 规格书](../specs/SDD-070-cloud-frontier-escalation-and-direct-control.md)

---

## 一、核心原则：云端大模型是通用底座，双路径的分界是「框架结构化执行」vs「受限开放自由度」

首先明确一条关键架构共识：**云端大模型（Claude / GPT-Astra / Gemini / DeepSeek）是全系统共享的通用能力底座，路径一同样可以直接调用云端大模型！** 两条路径的本质区别不在于“本地还是云端”，而在于 **“问题能否在既有固定框架内解决，以及向模型开放多大的行动自由度”**：

1. **路径一 · 框架内结构化执行路径（`EDGE_NATIVE_PATH`）**：
   - **模型选择自由**：既可用边缘本地 `Qwen3`（低延迟离线），**也可直接配置云端 `claude-sonnet-4-5`、`gpt-astra`、`deepseek-flash`** 做复杂口语理解、拓扑绕楼推理与语义代价评估。
   - **严格受框架约束**：模型只能选择已注册 `Tool` 并填入 Schema 参数，物理运动 100% 走既有的六层 ROAM 走廊 `A*` 与 C++20 `edge_core` 确定性管线，不允许自创动作逻辑。
2. **路径二 · 框架超纲后的受限高自由度接管路径（[`frontier_harness/`](../../frontier_harness/README.md)）**：
   - **触发条件**：只有当**既有框架的工具集或走廊算法本身无法解决当前物理困境**（例如异形死胡同卡死、需要识别未建模临时目标做视觉伺服对准、特殊多自由度协同），才切换至路径二向强模型开放更高自由度（多轮自主探测、微步试探、现场编写 `def run_skill(obs, robot)` Python 控制脚本，或供外部 Codex CLI / Claude Code 经 MCP 挂载）。
3. **开放高自由度时的「五重硬性限制（`TakeoverPolicy`）」**：
   - **① 自由度分级与实车值守门禁（`FreedomTier`）**：分设 `DISABLED`、`PRIMITIVES_ONLY`（仅准调用微步原语，严禁写脚本）与 `SANDBOXED_SCRIPT`；实车环境未获在场安全员确认（`hardware_operator_ack`）一律禁止进入自由接管。
   - **② 局部空间电子围栏（`SHIELD_VETO_GEOFENCE`）**：以接管起点锁定局部活动半径 `max_spatial_radius_m`（如 `5.0 m`），一旦试图漫游越界立即硬否决归零，脱困后必须交回路径一主框架。
   - **③ 时长、轮次与连续违规熔断器（`CIRCUIT_BREAKER_TRIPPED`）**：限制单次接管总时长 `max_wall_time_s` 与最大轮数；连续 `3` 次下发不合理指令触发底层护盾否决即刻熔断、吊销自由控制租约并锁死 `SafeHold`。
   - **④ AST 静态沙箱 + 循环计步截断 + 宿主只读隔离**：禁止一切 `import`、文件/网络/Shell 调用，自动打断死循环，临时脚本严禁修改宿主插件目录或任务账本。
   - **⑤ `20 Hz` 降额动力学与方向性碰撞硬兜底（`SafetyShield`）**：降速限幅运行，毫秒级拦截 `NaN/Inf` 与超界速度（`SHIELD_VETO_UNREASONABLE_COMMAND`）、按运动方向扇区硬否决碰撞（`SHIELD_VETO_OBSTACLE`，允许向安全后方倒车脱困），每步结束自动归零驻留，始终服从 `:7070` 物理遥控器最高抢占。

---

## 二、架构全景：三道不可旁路的具身安全边界

```mermaid
flowchart TB
    subgraph CLOUD["云端高智商慢脑 (model_provider · 0.2–1 Hz · 严格 JSON Schema)"]
        CL["Anthropic Claude (claude-sonnet-4-5 / claude-opus-4-6)"]
        OA["OpenAI GPT-Astra / GPT-4o (gpt-astra / gpt-*)"]
        GM["Google Gemini Robotics (gemini-2.5-pro)"]
        DS["DeepSeek (deepseek-reasoner / deepseek-flash)"]
    end

    subgraph HEAL["轨道 A · 边缘受阻升级与自主修复 (agent/cloud_escalation.py)"]
        GATE["硬安全门禁 (NON_BYPASSABLE_FAULTS)<br/>E-Stop / 时钟失步 / 未停稳对账 严禁云端覆盖"]
        PROP["5 类受控修复原语 (RepairProposal)<br/>REPLAN_SUBGOALS · ACTIVE_PERCEPTION_SCAN · ADAPT_TRAVERSABILITY · DELEGATE_CAPABILITY_AUTHOR · SAFE_ABORT"]
    end

    subgraph DIRECT["轨道 B · 前沿模型直接控制微步执行器 (ros_adapter/frontier_direct_control.py)"]
        PRIM["3 类有界控制原语 (DirectControlCommand)<br/>BOUNDED_TWIST_PULSE (100–1500ms) · BODY_DELTA_POSE (≤0.6m) · MORPHOLOGY_ACTION"]
        SHIELD["20 Hz 本地硬件安全护盾 (SafetyShield)<br/>里程计新鲜度 + 动态制动净空硬否决 (SHIELD_VETO_OBSTACLE) + 脉冲结束自动归零驻留"]
    end

    CHASSIS["5 类异构机器人本体 + 原厂 :7070 遥控器最高优先级抢占<br/>LingAo 轮式 · Unitree Go1 四足 · G1 人形 · Crazyflie 无人机 · 移动机械臂"]

    CLOUD --> GATE --> PROP --> CHASSIS
    CLOUD --> PRIM --> SHIELD --> CHASSIS
```

---

## 三、多厂商前沿模型统一路由表（`model_provider`）

所有上层调用者无需修改任何业务代码，统一通过 `http://model-provider:8134/api/chat` 访问，由 [`model_provider/`](../../model_provider/README.md) 完成协议转换、代码块剥离、`structured.matches` 本地 JSON Schema 二次强校验与零密钥泄漏审计：

| 路由别名前缀 | 上游厂商 | 官方 HTTPS 端点 | 容器只读凭据路径 |
|---|---|---|---|
| `qwen*`（无云前缀） | 本地边缘 Ollama | `${EDGE_MODEL_LOCAL_URL}/api/chat` | 本地回环，无需云密钥 |
| `claude-*` | Anthropic Claude | `https://api.anthropic.com/v1/messages` | `/run/secrets/anthropic-api-key` |
| `gpt-*` / `astra-*` | OpenAI / GPT-Astra | `https://api.openai.com/v1/chat/completions` | `/run/secrets/openai-api-key` |
| `gemini-*` | Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions` | `/run/secrets/gemini-api-key` |
| `deepseek-*` | DeepSeek | `https://api.deepseek.com/chat/completions` | `/run/secrets/deepseek-api-key` |

---

## 四、如何解决「慢速大模型直接控制机器人」的延迟与碰撞风险？

若让 `2–4 秒` 才返回一次的云端大模型直接往 `/cmd_vel` 发连续速度，要么在等待下一次回复期间触发 `250 ms` 底盘看门狗急停顿挫，要么放宽看门狗导致网络卡顿时盲开撞墙。

[`ros_adapter/frontier_direct_control.py`](../../ros_adapter/frontier_direct_control.py) 采用 **`Move-Settle-Think` 微步脉冲 + `20 Hz` `SafetyShield`** 机制：

1. **有界时域脉冲（`BOUNDED_TWIST_PULSE`）**：每次脉冲强制限制在 `100–1500 ms` 且单步预测位移 `≤ 0.50 m`。本地以 `20 Hz` 跟踪完脉冲后，**立即自动平滑归零进入 `SafeHold`（`0.0 m/s` / 四足阻尼站立 / 无人机悬停）保活等待大模型下一轮推理**——既不断连报错，也绝不多滑行一厘米。
2. **闭环微步位姿（`BODY_DELTA_POSE`）**：大模型只需给出机体系相对微步（如 `dx_m=0.35, dyaw_deg=-15`），本地 `20 Hz` 控制器对照里程计闭环到位停稳，并回传实测位移 `DirectControlReceipt` 供模型下一轮视觉闭环修正。
3. **毫秒级激光净空单调否决（`SHIELD_VETO_OBSTACLE`）**：哪怕大模型产生幻觉要求向正前方 `0.28 m` 的障碍物前进，`20 Hz` 护盾在首个 `50 ms` 周期即拦截为 `0.0 m/s` 并返回受阻回执。

---

## 五、快速启用方式

```sh
# 配置所需云端模型密钥文件路径（仓库外安全目录），叠加 frontier-brain.yaml 启动
export EDGE_ANTHROPIC_KEY_FILE="$HOME/.edge-secrets/anthropic.key"
export EDGE_OPENAI_KEY_FILE="$HOME/.edge-secrets/openai.key"
export EDGE_CLOUD_ESCALATION_MODEL="claude-sonnet-4-5"

docker compose -f compose.yaml -f compose/model-provider.yaml -f compose/frontier-brain.yaml up -d
```

实车叠加 `-f compose.hardware.yaml -f compose/hardware-autonomy.yaml -f compose/frontier-brain.yaml` 即可在保持 `:7070` 物理遥控最高抢占权的前提下开启云端自修复与有界直接控制。
