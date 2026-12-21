# 系统核心架构与 DSH 双轨具身运行时

[自主委托的规划和签收](Adaptive-Missions.md)使用独立模拟站点的 Agent。规划和现场选品共享模型服务，动作权限、原号核对及补能由执行器与站点把关。

[返回 Wiki 首页](Home.md) · [源码级全系统精读手册](../architecture/system-study-and-troubleshooting.md) · [插件开发规范](../plugin-development.md)

---

## 一、为什么传统「LLM 直连 ROS」无法上实车？

在学术原型与早期开源脚本中，常见的做法是把所有传感器读取、路径规划与 `/cmd_vel` 下发写成扁平的 Python Tool 塞进大模型上下文。一旦部署到几百米园区或真实四驱底盘上，会立刻暴露出四大工程硬伤：

1. **工具列表爆炸与推理失焦**：日志查询、后置校验、状态监控与动作工具混杂，Prompt 迅速膨胀，且依赖大模型“自觉调用验证函数”。
2. **把“接口返回 200”误判为“物理到位”**：HTTP 请求返回成功或 Action 刚受理就被记为完成；遇到网络超时直接重发，导致机器人重复前冲或二次采样。
3. **热升级与在途动作串扰**：运行期直接重载 Python 模块或重启进程，导致正在执行的导航步骤参数错位、DDS 订阅泄漏。
4. **告警事件越权触发运动**：监控节点收到传感器波动事件后直接往 `/cmd_vel` 发速度，绕过控制权租约与遥控急停仲裁。

---

## 二、DSH（DeepSeek Harness）× Cordis 具身工程四支柱

**Edge Agent ROS** 将 **dsh** 的可组合 Harness 思想与 **Cordis** 的 `Context / Fiber` 生命周期模型落地为严格解耦的 Python + C++20/ROS 2 原生系统：

![Edge Agent ROS 核心架构蓝图](../architecture/core-architecture.png)

### 1. `Plugin ≠ Service ≠ Tool` 三元能力解耦
- **`Plugin`（装卸与隔离单元）**：声明依赖、版本、配置 Schema 与资源边界。
- **`Tool`（模型可见动作集）**：仅向 LLM 暴露极简、语义正交的高层意图入口（如 `survey_area`、`navigate_place`、`topological_patrol`）。
- **`Service` & `0-Tool Consumer`（内部契约与独立守护）**：`session.read`、`verify.*` 后置见证、`Watchdog` 巡检与能力自演进均对大模型暴露 **0 个 Tool**，由内核按契约确定性调用，彻底杜绝幻觉跳过核验。

### 2. `SoftRuntime` vs `Physical Lease` 软硬件双轨分治（`SDD-045`）
- **纯软件轨（`agent/soft_runtime.py`）**：会话、证据 SQL、数值算子运行在无设备权限的隔离宿主中，支持冻结已预约 `binding`、`draining` 排空与 `Fiber` 逆序清理热换版。
- **物理设备与运动轨（`agent/physical_controller.py` + `src/edge_core`）**：底盘控制与原始传感器采集强制持有独占租约（Lease）与 `epoch` 围栏，**严禁运行期热替换运动代码**，升级或回退必须先完成停稳见证与租约交接。

### 3. 唯一 `operation_id` 账本与后置独立见证（`Post-Execute Witness`）
- 每一步物理动作生成全局唯一 `operation_id` 持久化于 SQLite WAL（`tasks.db` + `edge.db`），跨网络抖动与进程重启均按原 `operation_id` 幂等对账，绝不重复下发同一位移。
- 工具返回仅标记为 `candidate`；必须经 C++20 `edge_core` 独立核验**到点误差 `≤ 0.12 m` 且连续静止样本（零线速度/角速度）达标**后，任务终态才允许写入 `SUCCEEDED`。若停止阶段里程计失鲜，内核立即锁死底盘转入 `RECOVERY_REQUIRED`。

### 4. 四个互不越权的状态所有者

| 状态域 | 唯一状态所有者 | 严禁越权红线 |
|---|---|---|
| **语言任务与步骤终态** | `agent/kernel/`（`tasks.db`） | 观测面板、录制器与模型 Adapter 均无权直接改写任务终态 |
| **物理底盘控制权与停稳证明** | C++20 `edge_core` + `edge_gateway` + `ros_adapter` | 发布 `EventBus` 事件绝不授予执行权；前端与规划器不直发 `/cmd_vel` |
| **软件引用计数与硬件租约** | `SoftRuntime` / `physical_controller` | `ready` 描述符不等于健康；`draining` 期间拒绝新绑定 |
| **历史事实流与审计回放** | `ModuleJournal` + `Console history.db` | 源端先落盘再投递、按持久游标去重，只读投影不反向触发控制副作用 |

---

## 三、五层具身导航与控制栈（`L4 → L0`）

![Edge Agent ROS 五层具身导航与控制栈（L4 → L0）](../architecture/wiki-l4-l0-stack.png)

继续阅读下一章：**[六层交互式语义图谱与 ROAM 论文深度对比 →](Six-Layer-Semantic-Atlas-and-ROAM.md)**
