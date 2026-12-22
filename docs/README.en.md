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

## How Trek chooses what to deliver

Two simulated missions began with the same request to check every first-aid station and deliver missing registration supplies. The planner proposed an inspection, a delivery and a return. Only after receiving the inspection records could it choose labels in one run and a marker in the other. The executor checks permission and handles exploration, charging and receipts.

DeepSeek Flash and a hybrid configuration with local Qwen3-1.7B proposals each completed **49/50 original positives and 5/10 additional positives** (and a subsequent upgrade to the new default local **Qwen3.5-2B** `qwen3.5:2b` model completed **50/50 original positives and 4/4 original negatives** under hybrid review). The previous cloud policy completed 8/10 additional positives. On all 54 original requests, including four negatives, hybrid review reduced cloud calls from 73 to 23. Median latency rose from 1.53 to 9.56 seconds. A separate long mission used two model consultations across 380 simulated actions, including 28 recharges. This study used synthetic instructions and static graphs. Hardware validation remains open.

[Explore the results](https://sustechwla.github.io/edge-agent-ros/?lang=en#adaptive) · [Run the isolated study offline](../research/trek-194/README.md) · [Per-task data](../research/trek-194/docs/evidence/sdd194/tasks.csv) · [Report in Chinese](testing/sdd194-missions.md)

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
