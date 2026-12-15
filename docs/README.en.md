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
  <a href="https://sustechwla.github.io/edge-agent-ros/survey/raw.html">▶ Watch FAST-LIVO2 and ROAM in simulation</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/atlas/index.html">Floor coverage</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/explore/index.html">3D map</a>
</p>

The site combines outdoor LAS scans with reconstructed interiors. In two 5 Wh simulations with raw sensor input on version 3.0.4, the robot gained coverage after its first recharge, then stopped at the dock after its second return yielded no new cells. The 3.0.0 runs are reported separately. None achieved full coverage. [Inspect the separate 207.65 km simplified simulation](https://sustechwla.github.io/edge-agent-ros/survey/index.html#results) or [review a separate navigation run](https://sustechwla.github.io/edge-agent-ros/missions/index.html).

## Verify a replay

Node.js 22 or newer can check the recorded trajectory, video hashes, and coverage against the public maps.

```sh
git clone --depth 1 https://github.com/SUSTechWLA/edge-agent-ros.git
cd edge-agent-ros
node --test tests/site_survey_contract.mjs tests/site_missions_contract.mjs tests/site_atlas_contract.mjs
```

[Simulation report](testing/sdd141-missions.md) · [Developer guide](handbook.md)

## Contribute

Pick a [starter task](community.md#english), [build a plugin](plugin-development.md) or [report a reproducible problem](https://github.com/SUSTechWLA/edge-agent-ros/issues/new/choose). Before opening a PR, read the [contribution guide](../CONTRIBUTING.md).

[Roadmap](community.md) · [Contributors](https://github.com/SUSTechWLA/edge-agent-ros/graphs/contributors)

## Software licensing

Commercial use is permitted under the applicable terms. The core and official plugins use [AGPL-3.0-only](LICENSE.md). The public contracts in `edge_contracts/` and `src/edge_interfaces/` use [Apache-2.0](Apache-2.0.txt). See [source obligations and third-party notices](licensing.md#english).
