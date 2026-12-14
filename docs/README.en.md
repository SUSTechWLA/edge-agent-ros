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
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#window-9">▶ XLeRobot trials</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/player/index.html#so-4">72 h simulation replay</a> ·
  <a href="https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Supplement">Research summary</a>
</p>

## Inspect a failed grasp

Use Node.js 22 or newer. This reads a frozen simulation log locally. No packages, ROS installation, GPU or robot are required.

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node docs/site-src/inspect.cjs 4
```

Window 4 reports `FAILED / grip_lost / trigger`. Only one finger touched the part at closure. The lift reached 28.69 mm, below the 35 mm threshold. This triggered practice. Change `4` to `5` to see the first verified delivery after the policy update.

The replay pairs the local map and base path with joint and contact records. The original frames were not saved. We re-rendered the front, wrist and external views in MuJoCo by replaying the recorded SO-101 commands.

![Simulated charge and delivery history across 216 windows](assets/showcase/mission.svg)

This single-station simulation covered 72 scheduled hours with 4,061 seconds of active physics. All 216 placements passed the final check. Only 212 also passed the grasp and lift checks. The windows share state. The public [data](site/mission-windows.csv) and [checks](../tests/site_contract.mjs) support inspection of the run. The training pipeline and raw survey assets are outside this snapshot.

## Run the simulator

Use Docker with Linux containers and Compose v2. The stack runs ROS 2 Jazzy and Gazebo Harmonic. From the repository root run `sh scripts/deploy.sh sim up` on Linux or `.\scripts\start.ps1` in PowerShell. Open `http://127.0.0.1:8765/` and try `去庭院巡检` (inspect the courtyard). Check the activity log, then stop this stack with `docker compose stop`.

[English setup guide](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Edge-First-Deployment-and-Self-Test-Guide-EN) · [Engineering handbook](handbook.md)

## Contribute

Pick a [starter task](community.md#english), [build a plugin](plugin-development.md) or [report a reproducible problem](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose). Before opening a PR, read the [contribution guide](../CONTRIBUTING.md).

[Roadmap](community.md) · [Contributors](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)

## Software licensing

Commercial use is permitted under the applicable terms. The core and official plugins use [AGPL-3.0-only](LICENSE.md). The public contracts in `edge_contracts/` and `src/edge_interfaces/` use [Apache-2.0](Apache-2.0.txt). See [source obligations and third-party notices](licensing.md#english).
