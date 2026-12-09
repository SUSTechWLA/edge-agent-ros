# Edge First Deployment & Heterogeneous Robot Self-Test Guide (English)

> [返回 Wiki 首页](Home.md) · [简体中文版（默认）](Edge-First-Deployment-and-Self-Test-Guide.md)

This guide walks any developer from a fresh Linux edge board (NVIDIA Jetson, industrial mini-PC, or SBC) to a verified, running **DSH Edge Agent ROS** (`deploy/robot`) installation — ending with an automated ROS 2 bringup self-test before issuing natural-language tasks.

---

## 1. Minimum & Recommended Hardware / Software Resources

| Tier | CPU / GPU | RAM | Free Disk | OS / ROS 2 / Docker | What You Can Run |
|---|---|---|---|---|---|
| **Minimum (Read-Only + Cloud Brain)** | 4-core ARM64 or x86_64 | **8 GiB** *(13 Edge Agent containers use ~0.4–1.0 GiB; OS + drivers ~2.5–3.0 GiB)* | **20 GiB** | Ubuntu 22.04 + ROS 2 Humble *(or 24.04 + Jazzy)*, Docker 24+, Docker Compose v2 | Full `edge-agent-ros` 13-container stack, ROS 2 telemetry/control, Console UI, Cloud Frontier Brain (`Claude` / `GPT-Astra` / `Gemini` / `DeepSeek`) |
| **Recommended (Real-Robot Field Autonomy)** | **NVIDIA Jetson Orin NX 16 GB** *(or Orin AGX / x86_64 + GPU)* | **16 GiB** *(Field-verified on Orin NX Super: OS + LingAo + D435 + all 13 `edge-agent-ros` containers = **3.7 GiB used / 11 GiB free**)* | **64 GiB+ NVMe** | Ubuntu 22.04.5 + JetPack 6 (`L4T R36.x`) + ROS 2 Humble + `nvidia-container-toolkit` | Dual Mid-360 3D SLAM + RealSense RGB-D + RTK-GNSS + 6-layer ROAM map + optional local small LLM (`Ollama / Qwen3`) |

### Supported Heterogeneous Robot Morphologies
The same `edge-agent-ros` deployment and bringup self-test support four morphologies out of the box:
- **`wheeled`** — Differential / Ackermann rovers (e.g., LingAo 4WD + Orin NX)
- **`quadruped`** — Legged quadrupeds (e.g., Unitree Go1 / Go2)
- **`humanoid`** — Bipedal humanoids (requires `/joint_states` + `/imu` + `/odom`)
- **`uav`** — Multirotor drones (ground rotor-safety interlock automatically skips ground micro-pulse)

---

## 2. Architecture Principle: Host Drivers vs. Edge Agent Containers

Keep your board clean and maintainable by strictly separating two layers:
1. **Host OS owns hardware drivers & physical safety arbitration**: chassis serial/CAN driver (e.g., `/dev/lingao`), `/vehicle_mode_mux` (E-Stop & teleop preemption), LiDAR/camera/RTK ROS 2 drivers.
2. **Docker Compose (`network_mode: host`) owns `edge-agent-ros`**: zero host Python/ROS dependency pollution, single-command upgrades via `deploy/robot`, and non-bypassable 20 Hz `SafetyShield` over standard ROS 2 topics.

```text
~/edge-agent-ros/     # Managed Git clone of deploy/robot (never hand-edit)
~/edge-site/          # Site-specific config & secrets (outside Git, survives upgrades)
  ├── site.env        # ROS_DOMAIN_ID, RMW_IMPLEMENTATION, topics, mirrors
  ├── compose.site.yaml
  ├── secrets/        # Optional cloud API keys (chmod 700)
  └── data/           # Persistent logs / snapshots
```

---

## 3. Five-Step First Deployment

### Step 1: Check Your Host ROS 2 Domain & RMW
Before starting containers, confirm what `ROS_DOMAIN_ID`, `ROS_LOCALHOST_ONLY`, and `RMW_IMPLEMENTATION` your host robot drivers use:
```bash
source /opt/ros/humble/setup.bash
echo "ROS_DOMAIN_ID=${ROS_DOMAIN_ID:-0} RMW=${RMW_IMPLEMENTATION:-rmw_fastrtps_cpp}"
ros2 node list
ros2 topic list | head -n 30
```
> **Important:** Native ROS 2 Humble defaults to `rmw_fastrtps_cpp`. Your container `EDGE_RMW` **must match** the host RMW or containers will not see host topics.

### Step 2: Build (or Export) the Immutable ARM64 OCI Release Bundle
Production edge robots use **zero-source immutable OCI images + atomic site release directories** (the legacy `deploy/robot` remote source branch is retired):
```bash
# On a release workstation (or ARM64 Buildx host) checked out on `main`:
python3 scripts/orin_oci_release.py build \
  --release-id v1.2.3 \
  --access-mode attended_local \
  --render-site-dir ./dist/releases/v1.2.3-arm64 \
  --export-dir ./dist
python3 scripts/orin_oci_release.py verify ./dist/releases/v1.2.3-arm64
```

### Step 3: Prepare `~/edge-site` Persistent Volumes & Access Posture on the Robot
Copy `v1.2.3-arm64/` (`compose.orin.yaml`, `realtime-params.yaml`, `release-manifest.json`), `edge-orin-v1.2.3-arm64.tar.gz` (plus `.sha256`), and `orin_site_deploy.sh` to `~/edge-site/` on the robot:
```bash
mkdir -p ~/edge-site/releases ~/edge-site/data ~/edge-site/secrets
chmod 700 ~/edge-site/secrets
# Site posture modes:
# - --access-mode observe_only   : Zero motion authority, read-only Console
# - --access-mode attended_local : Attended motion + Hardware Survey enabled, Console bound to 127.0.0.1 (SSH tunnel)
# - --access-mode attended_lan   : LAN Console bind (requires explicit --operator-network-ack on an isolated robot LAN)
```

### Step 4: Atomically Activate the `edge-agent-ros` Stack (with Verified Health & Rollback)
```bash
bash ~/edge-site/orin_site_deploy.sh load-bundle \
  ~/edge-site/edge-orin-v1.2.3-arm64.tar.gz \
  ~/edge-site/edge-orin-v1.2.3-arm64.tar.gz.sha256
bash ~/edge-site/orin_site_deploy.sh activate ~/edge-site/releases/v1.2.3-arm64

docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
# One-command rollback to a previous verified release if ever needed:
# bash ~/edge-site/orin_site_deploy.sh rollback ~/edge-site/releases/<prev-release>
```
Open the Edge Console via SSH port forwarding (`ssh -L 8765:127.0.0.1:8765 cas@<ROBOT_IP>` → `http://127.0.0.1:8765/`), or `http://<ROBOT_IP>:8765/` on a dedicated `attended_lan` robot network. (For developer bench debugging against a `main` checkout, `compose.hardware.yaml` + `compose/hardware-autonomy.yaml` remain available.)

---

## 4. Basic Function Verification: Universal Bringup Self-Test

Run this script after **initial deployment** and after **every robot reboot** before issuing natural-language tasks. It validates:
1. **Sensor Perception (`sensors`)** — Required & optional ROS 2 sensor topics and freshness for your morphology.
2. **Heartbeat (`heartbeat`)** — Live ROS 2 graph nodes + `edge-agent` Console / Graph Probe / Survey HTTP heartbeats.
3. **Encapsulated Velocity Control (`motion_control`)** — Proves the 20 Hz `SafetyShield` vetoes wild (`99 m/s`) and `NaN` commands, confirms an active velocity subscriber (`/edge/cmd_vel_raw` or `/cmd_vel`), and latches a zero-twist `SafeHold`.
4. **Natural-Language Task Gate (`NL Tasks: READY | BLOCKED`)** — Exit code `0` means safe to accept NL tasks; exit code `2` means `BLOCKED` with exact fix hints.

### Safe Zero-Motion Self-Test (Default on Boot / First Deploy)
```bash
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=61 ROS_LOCALHOST_ONLY=1

# Wheeled rover (with manifest)
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py \
  --manifest ~/edge-agent-ros/ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id 61

# Or by morphology preset for quadruped / humanoid / uav:
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology quadruped --ros-domain-id 61
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology humanoid  --ros-domain-id 61
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py --morphology uav       --ros-domain-id 61
```

### Optional Attended Closed-Loop Micro-Motion Check
Only when the robot is in a clear area with an operator holding the physical E-Stop, run a bounded `0.3 s` linear + angular micro-pulse and verify closed-loop odometry delta:
```bash
python3 ~/edge-agent-ros/scripts/robot_bringup_selftest.py \
  --manifest ~/edge-agent-ros/ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id 61 \
  --motion-mode micro_pulse --allow-motion --ack
```

Example healthy output (verified live on LingAo + Jetson Orin NX):
```text
=== Edge-Agent Heterogeneous Robot Bringup Self-Test (DEGRADED) ===
Embodiment : lingao.orin_nx.wheeled (wheeled)
ROS Domain : 61 | Motion Mode: dry_run
NL Tasks   : READY

  [WARN] sensors         - All 1 required sensors active; 3/7 optional sensors offline
  [PASS] heartbeat       - ROS 2 graph alive (4 nodes) and all 3 HTTP heartbeats OK
  [PASS] motion_control  - Dry-run velocity control verified on /cmd_vel (2 subscriber(s), SafetyShield active, zero-twist latched)
```

---

## 5. Inside the 13 Containers, DSH Plugin Philosophy & Extending with New Tools/Sensors

### 5.1 Why 13 Containers Instead of One Monolith?
All 13 containers share the **exact same base image** (`edge-agent-ros/hardware:v1.1.0`) and add only **~0.4 GiB RAM total** on Jetson Orin NX (`3.3 GiB` idle host → `3.7 GiB` with all 13 containers running). Splitting them provides:
- **Least-privilege fault isolation**: most containers run with `read_only: true` and `cap_drop: [ALL]` and have **zero chassis write access**; a crash in Console, Session, or Exploration cannot take down `core` / `gateway` / `edge-adapter-wheeled` physical safety.
- **Independent hot-swap & draining**: any plugin provider can be upgraded, drained, or restarted without interrupting in-flight motion or resetting the core ledger.

| Layer | Container | Role & Responsibility |
|---|---|---|
| **1. Motion & Physical Safety (3)** | `core` | C++20 `edge_core_node`: owns task terminal states, physical motion lease, navigation Action, and SQLite ledger. |
| | `gateway` | C++20 `edge_gateway_node`: high-frequency local obstacle/settle gate outputting raw `/edge/cmd_vel_raw`. |
| | `edge-adapter-wheeled` | Heterogeneous embodiment adapter (`ros_adapter`): enforces manifest kinematic limits & `SafeHold`, outputs `/cmd_vel` to host `/vehicle_mode_mux`. |
| **2. Perception & ROS Graph (3)** | `perception` | Rolling local occupancy grid & pose publisher (`/edge/perception/map`, `/edge/perception/pose`). |
| | `slam-gnss-bridge` | Online SLAM + RTK-GNSS dual-frame fusion (`INDOOR_ODOM_HOLD`) + dual Mid-360 pointcloud-to-`/scan` slicer. |
| | `ros-graph-probe` (`:8137`) | Read-only ROS 2 topic/node/TF/freshness inspector powering bringup self-test & diagnostics. |
| **3. Cognitive Planning & Exploration (3)** | `agent` (`:8090`) | Natural-language planner, tool/plugin router, retry/recovery coordinator, and cloud escalation entry. |
| | `survey-providers` (`:8138`) | Frontier exploration, multi-view semantic landmark confirmation, map publish/load, and corridor review provider. |
| | `survey-session` | Long-horizon blank-map exploration & multi-waypoint patrol orchestrator. |
| **4. Console, Session & Evidence (4)** | `console` (`:8765`) | Web mission workbench & 6-layer interactive ROAM semantic map UI (`http://<ROBOT_IP>:8765/`), replay & archive. |
| | `task-facts` (`:8091`) | Read-only task ledger query server (`task-state:ro`), isolating external reads from `agent` writes. |
| | `session` | Low-noise, token-budgeted session summary plugin for humans and LLMs. |
| | `evidence` | On-demand provenance & audit query plugin tracing `task_id` / `operation_id` back to raw sensor receipts. |

> **Minimal 6-container subset:** If you only need basic navigation + Web Console without blank-map exploration, the minimal set is `core`, `gateway`, `edge-adapter-wheeled`, `perception`, `agent`, and `console`. On 16 GB boards, running all 13 is recommended (~400 MB total).

---

### 5.2 Where the DSH (DeepSeek Harness) Plugin Philosophy Shows Up
DSH's core architectural idea is **never turning the robot host into a monolithic "god process"** — instead, every capability follows three strict rules:
1. **Definition / Provider / Consumer separation**:
   - **Definition (Contract)**: declared in `edge_contracts/` and plugin/capability manifests (inputs, outputs, permissions, verification rules). The core never hardcodes `if plugin_id == ...` business branches.
   - **Provider**: an independent HTTP/ROS service (`session`, `evidence`, `survey-providers`, `model_provider`, `perception/sensor_health`) that owns its own private state and event journal; consumers never import its private internals or mutate its ledger.
   - **Consumer**: `agent`, `console`, and `survey-session` invoke providers solely via service discovery and public contracts.
2. **Hot-pluggable lifecycle boundaries**: every provider has explicit `install → discover → ready → draining → upgrade/rollback → uninstall` behavior; draining rejects new reads cleanly instead of silently serving stale data.
3. **Dual-track execution (SoftRuntime vs. Physical Lease)**: read-only/software tools run in isolated sandboxes, while anything with physical motion side effects must pass through `core` physical lease + `gateway` + `ros_adapter` 20 Hz safety shield + independent post-execute witness.

---

### 5.3 How to Design a New Tool or New Sensor
Follow this 4-step pattern without modifying the host core:
1. **Define the contract first (don't touch `edge_core` / `agent` kernel)**:
   - For a **new sensor** (e.g., thermal camera, gas sensor, ultrasonic ring, millimeter-wave radar): confirm its standard ROS 2 message type (`sensor_msgs/*`), wall-clock freshness budget, TF frame, and state owner.
   - Keep the low-level hardware driver on the **host OS** (publishing standard ROS 2 topics on `ROS_DOMAIN_ID`), and build a dedicated **Provider** in `edge-agent-ros` (following `perception/sensor_health/` or `perception/map3d/`) that subscribes to the standard topic, validates calibration/freshness, and exposes structured facts or a registered read-only Tool.
   - For a **pure software tool** (data analysis, API lookup, math/planning helper with zero physical side effects): register it declaratively as a read-only/software plugin under `plugins/` or `capabilities/`, reusing `agent`'s existing tool routing.
2. **Declare its manifest & verification rule**: specify input/output schema, read-only vs. side-effect flag, and idempotent `operation_id` handling for retries.
3. **Wire it into bringup self-test**: add the sensor's topic as a `required` or `optional` check in `ros_adapter/bringup_selftest.py` (or your embodiment manifest).
4. **Verify isolation**: confirm that stopping or crashing the new plugin does **not** break unrelated tasks or motion safety.

---

### 5.4 Decision Matrix: When Do You Need a New Container?

| Scenario | Need a New Container? | Why / Recommended Pattern |
|---|---|---|
| **New hardware sensor with heavy perception / GPU model** (e.g., thermal detector, 3D pointcloud mapper, VLM worker) | **Yes** | Needs isolated `mem_limit`, GPU/CPU quota, `read_only` sandbox, and independent crash/restart boundary. |
| **New external-network or secret-bearing gateway** (e.g., cloud LLM adapter, MQTT/cloud bridge) | **Yes** | Keeps API keys and outbound network access strictly isolated from `core` and `gateway`. |
| **Need independent hot-upgrade / draining** without restarting `agent` or `core` | **Yes** | Dedicated plugin provider container (like `session`, `evidence`, `map3d`). |
| **New lightweight software tool or query** sharing the same trust/lifecycle domain | **No** | Add an endpoint/tool inside an existing provider (e.g., `survey-providers`) or run inside `frontier_harness` sandbox. |
| **New robot chassis limits, topic remapping, or cloud model route** | **No** | Declarative config only (`ros_adapter/manifests/*.json`, `~/edge-site/site.env`, `model_provider/config/routes.json`). |
| **Low-level board hardware driver** (chassis serial/CAN, Mid-360, RealSense, RTK) | **No** | Keep running natively on the host OS publishing standard ROS 2 topics. |

---

## 6. Common QA & Troubleshooting

### Q1: `docker compose build` times out on `registry-1.docker.io`
**Cause:** Direct Docker Hub access is slow or blocked in your network region.  
**Fix:** Set `EDGE_ROS_BASE=docker.m.daocloud.io/library/ros:humble-ros-base`, `UBUNTU_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports` (use `ubuntu` instead of `ubuntu-ports` on x86_64), and `ROS_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/ros2/ubuntu` in `~/edge-site/site.env`.

### Q2: Containers are `Up`, but `ros2 node list` or self-test cannot see host chassis/sensor topics
**Cause:** DDS mismatch between host drivers and containers.  
**Fix:** Check the running host driver's environment (`tr '\0' '\n' < /proc/<DRIVER_PID>/environ | grep -E 'ROS_|RMW_'`) and verify all three match in `~/edge-site/site.env`:
- `EDGE_ROS_DOMAIN_ID` (e.g., `61`)
- `EDGE_ROS_LOCALHOST_ONLY` (e.g., `1`)
- `EDGE_RMW` (`rmw_fastrtps_cpp` for default ROS 2 Humble, or `rmw_cyclonedds_cpp` if host uses CycloneDDS).

### Q3: `agent` container fails to start with `mkdirat .../etc/edge/plugins/runtime: read-only file system`
**Cause:** The parent `./plugins` directory is mounted read-only (`:ro`) and the nested `plugins/runtime` mountpoint directory did not exist on the host yet.  
**Fix:** Run `mkdir -p ~/edge-agent-ros/plugins/runtime` and re-run `docker compose ... up -d`.

### Q4: `edge-adapter-wheeled` restarts with `ValueError: unknown_operating_mode:...`
**Cause:** `EDGE_ADAPTER_MODE` in `site.env` is not declared in `ros_adapter/manifests/<profile>.json`.  
**Fix:** Use one of the manifest's valid operating modes: `attended_micro_motion` (safest initial mode), `campus_autonomy`, or `frontier_direct_control`.

### Q5: Board runs out of RAM or has port conflicts (`8765` / `8090` already in use)
**Cause:** Legacy experiment containers or old web-remote services are still running.  
**Fix:** Run `docker ps -a` and `ss -tlnp | grep -E '8765|8090'`, stop obsolete stacks, and run `docker system prune -af --volumes` to reclaim disk and RAM.

### Q6: How do I add Cloud Frontier Models (`Claude` / `GPT-Astra` / `Gemini` / `DeepSeek`) later?
Put your key files in `~/edge-site/secrets/` (`chmod 600`), add `EDGE_ANTHROPIC_KEY_FILE` / `EDGE_OPENAI_KEY_FILE` to `~/edge-site/site.env`, and append `-f compose/frontier-brain.yaml` to your `docker compose` command. See [[Cloud-Frontier-Brain-and-Direct-Control]].
