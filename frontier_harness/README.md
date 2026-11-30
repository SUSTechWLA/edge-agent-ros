# Frontier Agentic Takeover Harness（第二路径：云端超强模型自主编程控车与 MCP 桥）

本模块实现 **`SDD-070` 的独立第二条执行路径（Path 2: 受限自由接管路径）**，与本仓的框架结构化主路径形成清晰分工：

> **核心分界原则：云端大模型（Claude / GPT-Astra / Gemini / DeepSeek）是全系统共享的通用底座能力，并非路径二独占！两条路径的真正区别在于「给模型开放多大的行动自由度」：**

1. **路径一（默认框架结构化主路径 `EDGE_NATIVE_PATH`）**：**既可调用边缘本地 `Qwen3`，也可直接调用云端大模型**完成高层地点解析、拓扑绕圈推理（如 `deepseek-flash` / `claude-sonnet-4-5`）与语义权重打分。只要问题能在既有注册 `Tool` 与六层确定性 ROAM 走廊框架内解决，一律走路径一受控管线执行。
2. **路径二（框架超纲后的受限自由接管路径 `frontier_harness/`）**：当且仅当**既有框架的固定工具与走廊算法本身无法解决当前问题**（如异形死胡同脱困、临时手写路牌/未建模视觉目标伺服、特殊多自由度配合），才在 **`TakeoverPolicy` 五重严格限制** 下向强模型开放更高自由度的自主探索与现场写脚本能力：
   - **限制 ① 分级权限与实车值守门禁（`FreedomTier`）**：支持 `DISABLED`（关闭）、`PRIMITIVES_ONLY`（仅放开受控动作原语，禁止写脚本）与 `SANDBOXED_SCRIPT`（允许沙箱临时脚本）；实车环境强制要求在场安全员确认（`require_attended_hardware_ack=true`）。
   - **限制 ② 局部空间电子围栏（Spatial Tether Geofence）**：以接管起点为圆心锁定最大活动半径 `max_spatial_radius_m`（默认 `5.0 m`），试图越界漫游立即触发 **`SHIELD_VETO_GEOFENCE`** 归零停稳，脱困后必须交回路径一主框架。
   - **限制 ③ 时间、轮次与连续违规熔断器（Circuit Breaker）**：硬限制单次接管总时长 `max_wall_time_s`、最大推理轮数 `max_turns`；若模型或脚本连续 `N` 次（默认 `3` 次）下发不合理指令触发护盾否决，立即触发 **`CIRCUIT_BREAKER_TRIPPED`** 吊销控制租约并锁入 `SafeHold`。
   - **限制 ④ AST 静态沙箱 + 防死循环计步 + 宿主只读隔离**：禁止 `import`、`open`、反射与系统调用，自动截断超长循环，临时脚本只驻留内存沙箱，严禁直接修改宿主插件目录或任务账本。
   - **限制 ⑤ `20 Hz` 动力学降额与方向性碰撞硬兜底（`ros_adapter.SafetyShield`）**：降额至低速包络，无条件拦截 `NaN/Inf` 与失控速度（`SHIELD_VETO_UNREASONABLE_COMMAND`）、按运动方向扇区硬否决近距障碍碰撞（`SHIELD_VETO_OBSTACLE`，允许向安全空旷后方倒车脱困），脉冲结束自动归零驻留，始终服从 `:7070` 物理遥控器最高抢占。

相关规格与文档：[SDD-070](../docs/specs/SDD-070-cloud-frontier-escalation-and-direct-control.md) · [云端智脑与直接控车 Wiki](../docs/wiki/Cloud-Frontier-Brain-and-Direct-Control.md)
