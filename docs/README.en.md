<h1 align="center">Trek</h1>

<p align="center">Language-driven embodied autonomy for complex, long-horizon tasks in open worlds.</p>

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
    <img width="100%" src="assets/showcase/orbit.webp" alt="Trek · Explore the XLeRobot concept with a fixed MID-360 and RGB pair and a separate RGB-D grasping gimbal">
  </picture>
</a>

<p align="center">
  <a href="architecture/xlerobot-sensor-rig.md">Sensor mount design (中文)</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/?lang=en#showcase">Replay three building inspections</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/survey/raw.html">▶ Watch FAST-LIVO2 and ROAM in simulation</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/atlas/index.html">Floor coverage</a> ·
  <a href="https://sustechwla.github.io/edge-agent-ros/explore/index.html">3D map</a>
</p>

The site combines outdoor LAS scans with simulated interiors. Compare a [stalled return](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-f) with a [run that reached the dock](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-i). In two further 5 Wh runs with the same seed, [six productive rejoins](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-j) dropped to [two with an extended budget](https://sustechwla.github.io/edge-agent-ros/survey/raw.html?run=dock-extended). Full-site mapping from raw observations remains unverified. The [207.65 km replay](https://sustechwla.github.io/edge-agent-ros/survey/index.html#results) uses simplified inputs.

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
