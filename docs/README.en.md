[![Edge Agent ROS · A wheeled manipulator concept](assets/showcase/orbit.webp)](https://sustechwla.github.io/edge-agent-ros/)

**Edge Agent ROS translates language into ROS 2 tasks, reuses verified skills and checks outcomes against sensor evidence.**

[3D replay](https://sustechwla.github.io/edge-agent-ros/player/index.html#window-4) · [English setup guide](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Edge-First-Deployment-and-Self-Test-Guide-EN) · [Research summary](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Paper-Supplement) · [中文](../README.md)

## Inspect a failed grasp

Use Node.js 22 or newer. This reads a frozen simulation log locally. No packages, ROS installation, GPU or robot are required.

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node docs/site-src/inspect.cjs 4
```

Window 4 reports `FAILED / grip_lost / trigger`. The controller recovered a missing receipt, but the gripper lost the object. Change `4` to `5` to see the first verified delivery after the policy update.

![Simulated charge and delivery history across 216 windows](assets/showcase/mission.svg)

This single-station run covered 72 scheduled hours with 4,061 seconds of active physics. It produced 212 verified deliveries in 216 attempts. The windows share state. They are neither independent trials nor hardware results. The public [data](site/mission-windows.csv) and [checks](../tests/site_contract.mjs) support inspection of the published run. The training pipeline and raw survey assets are outside this snapshot.

## Run the simulator

Use Docker with Linux containers and Compose v2. The stack runs ROS 2 Jazzy and Gazebo Harmonic. From the repository root run `sh scripts/deploy.sh sim up` on Linux or `.\scripts\start.ps1` in PowerShell. Open `http://127.0.0.1:8765/` and try `去庭院巡检` (inspect the courtyard). Check the activity log, then stop this stack with `docker compose stop`.

[Engineering handbook](handbook.md) · [Contributing](../CONTRIBUTING.md) · [Report a problem](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose)

The source tree has no repository-wide license. Check permissions before reuse. The bundled renderer includes the [Three.js license](site/LICENSE-three.txt).
