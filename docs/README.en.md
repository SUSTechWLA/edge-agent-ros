[![Edge Agent ROS · XLeRobot dual-arm viewer](assets/showcase/orbit.webp)](https://sustechwla.github.io/edge-agent-ros/)

**Edge Agent ROS translates language into ROS 2 tasks, reuses verified skills and checks outcomes against sensor evidence.**

[XLeRobot trials](https://sustechwla.github.io/edge-agent-ros/player/index.html#xl-004-high) · [72 h replay](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-4) · [English setup guide](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Edge-First-Deployment-and-Self-Test-Guide-EN) · [Research summary](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Supplement) · [中文](../README.md)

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

[Engineering handbook](handbook.md) · [Contributing](../CONTRIBUTING.md) · [Report a problem](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose)

Original project software is available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md). See [scope and third-party notices](licensing.md#english) for research materials, external code and assets.
