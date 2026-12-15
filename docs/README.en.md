<h1 align="center">Edge Agent ROS</h1>

<p align="center">Turn natural language into ROS 2 tasks, reuse skills and verify results with sensor data.</p>

<p align="center">
  <a href="#inspect-a-failed-grasp">Quick start</a> ·
  <a href="README.md">Docs</a> ·
  <a href="community.md"><strong>Contribute</strong></a> ·
  <a href="licensing.md#english"><strong>Licensing</strong></a> ·
  <a href="../README.md">中文</a>
</p>

<p align="center">
  <a href="LICENSE.md">Core · AGPL-3.0-only</a> ·
  <a href="Apache-2.0.txt">Interfaces · Apache-2.0</a>
</p>

<a href="https://sustechwla.github.io/edge-agent-ros/">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="assets/showcase/poster.png">
    <img width="100%" src="assets/showcase/orbit.webp" alt="Edge Agent ROS · Open the interactive XLeRobot viewer">
  </picture>
</a>

<p align="center">
  <a href="https://sustechwla.github.io/edge-agent-ros/lab.html">▶ Door and delivery trials</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#perception">XLeRobot point cloud replay</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#perception-reuse">Skip to the second order</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/#learning">Compare transfer results</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Supplement">Research summary</a>
</p>

Follow one XLeRobot through four minutes of continuous simulation over our outdoor RGB point cloud (LAS). A local model proposes the first plan. The robot detours around a roadblock, retracts after early contact and retries the grasp. After four deliveries, it saves the inspection steps as a skill. On the next order it revisits two stations without calling the model or picking up the parts again.

## Inspect a failed grasp

Use Node.js 22 or newer to read a local log from a separate grasp experiment. No packages, ROS installation, GPU or robot are required.

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node docs/site-src/inspect.cjs failure
```

The first attempt returned all seven action receipts. The gripper made contact too early and closed without holding the part. After four consecutive failures the agent tried a different approach height. All eight independent validation layouts passed.

Run the same command with `report` to see where the adjustment failed. Each row below shows eight candidate trials for one station and object type. Orange marks a failed trial. The two affected groups retained the prior policy.

![XLeRobot candidate trials by station and object type](assets/showcase/mission.svg)

The [mission replay](evidence/sdd122/mission.json) combines route planning on a field scan with archived manipulation trials. Road closure and process interruption were injected to check recovery. No continuous physical run or onboard performance is claimed. [Evaluation details](research.md) · [Automated checks](../tests/site_contract.mjs)

## Run the simulator

Use Docker with Linux containers and Compose v2. The stack runs ROS 2 Jazzy and Gazebo Harmonic. From the repository root run `sh scripts/deploy.sh sim up` on Linux or `.\scripts\start.ps1` in PowerShell. Open `http://127.0.0.1:8765/` and try `去庭院巡检` (inspect the courtyard). Check the activity log, then stop this stack with `docker compose stop`.

[English setup guide](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Edge-First-Deployment-and-Self-Test-Guide-EN) · [Engineering handbook](handbook.md)

## Contribute

Pick a [starter task](community.md#english), [build a plugin](plugin-development.md) or [report a reproducible problem](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose). Before opening a PR, read the [contribution guide](../CONTRIBUTING.md).

[Roadmap](community.md) · [Contributors](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)

## Software licensing

Commercial use is permitted under the applicable terms. The core and official plugins use [AGPL-3.0-only](LICENSE.md). The public contracts in `edge_contracts/` and `src/edge_interfaces/` use [Apache-2.0](Apache-2.0.txt). See [source obligations and third-party notices](licensing.md#english).
