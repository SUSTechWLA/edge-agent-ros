# First deployment and ROS 2 self-test on an edge device

[Wiki home](Home.md) · [简体中文版](Edge-First-Deployment-and-Self-Test-Guide.md) · [Field handoff](Real-Robot-Field-Bringup-and-Governance.md) · [Architecture](Architecture-and-DSH-Harness.md)

**Review mission results offline without a robot or cloud account.** [SDD-194](https://github.com/SUSTechWLA/edge-agent-ros/wiki/Adaptive-Missions) uses an [isolated research directory](../../research/trek-194/README.md) for synthetic missions. The planner and the executor can consult a model separately. The simulated station checks delivery. Ordinary desktop simulation uses local Qwen3-1.7B via Ollama by default. [Orin NX desktop emulation](../testing/sdd192-llama.md) defaults to direct llama.cpp inference. Neither setup grants motion authority or turns on cloud review for a robot.

## 1. Start with passive checks

The [OCI builder](../../scripts/orin_oci_release.py) and [deployment script](../../scripts/orin_site_deploy.sh) target Jetson Orin NX. The old 13-container rehearsal and the `deploy/robot` source projection are historical. Production boards use immutable ARM64 images without a source checkout.

Check Linux ARM64, Docker Engine, Compose v2, Bash, Python 3, disk space and clocks. Retain the previous image and release directory, task ledgers and maps. The host owns drivers, the remote controller, emergency stop and chassis arbitration. Load the ROS 2 environment and check actual topics. Adjust the velocity topic for the platform.

~~~bash
ros2 node list
ros2 topic list
ros2 topic info -v /cmd_vel
~~~

Verify the drivers and containers agree on domain, RMW and discovery scope. Inspect QoS, TF, sensor timestamps and odometry. Keep checks passive while the robot is active or a motion outcome is unknown.

## 2. Verify the artifacts on the build host

The [public tag workflow](../../.github/workflows/ci.yml) attaches a site archive and checksum to the draft. It derives a placeholder image identifier from a commit. Obtain an approved image and its matching site directory before deployment. To build an observation candidate, use a clean, verified checkout on a Linux ARM64 build host. Set a unique release ID, the absolute site directory on the board, robot ID and ROS domain.

~~~bash
set -eu
: "${RELEASE_ID:?}" "${EDGE_SITE_DIR:?}" "${ROBOT_ID:?}" "${ROS_DOMAIN_ID:?}"
OUT="./dist/$RELEASE_ID"
test ! -e "$OUT"
python3 scripts/orin_oci_release.py build \
  --platform linux/arm64 --revision "$(git rev-parse HEAD)" \
  --release-id "$RELEASE_ID" --tag "edge-agent-ros/orin-runtime:$RELEASE_ID" \
  --site-dir "$EDGE_SITE_DIR" --robot-id "$ROBOT_ID" --ros-domain-id "$ROS_DOMAIN_ID" \
  --access-mode observe_only --render-site-dir "$OUT/site" --export-dir "$OUT"
python3 scripts/orin_oci_release.py verify "$OUT/site"
docker compose -f "$OUT/site/compose.orin.yaml" config --quiet
(cd "$OUT" && sha256sum -c "edge-orin-$RELEASE_ID-arm64.tar.gz.sha256")
~~~

Inspect the revision, actual image ID, platform, access mode and both YAML digests in `site/release-manifest.json`. Transfer the image archive, its checksum, the entire `site` directory and the matching `scripts/orin_site_deploy.sh` through a trusted channel. Verify the source and contents again on the board.

| Mode | Behavior |
|---|---|
| `observe_only` | Select explicitly for a read-only Console with hardware Survey authorization disabled. It still renders three services. Verify physical standstill independently. |
| `attended_local` | Generator default. Operator present, Console on loopback, separate site approval required. |
| `attended_lan` | Operator present on a protected network. Requires `--operator-network-ack`. |

## 3. Prepare the board and complete handoff

The three services are `realtime`, `control-plane` and `console`. Check `site.env`, calibration, model routes, secret mounts and the eight external volumes against the rendered configuration. If an existing volume is missing, reconcile backups and robot identity before proceeding. The control plane requests `qwen3:1.7b` through a local Adapter. Supply the local server and weights separately. The `deepseek-flash` vision alias grants no export permission. Only supply cloud credentials when the site authorizes data export.

Stop accepting tasks, reconcile pending operations, verify standstill and hand control to the operator. Set absolute paths for the site directory produced above (`RELEASE_DIR`), image archive (`IMAGE`) and deployment script (`DEPLOY`). Match `EDGE_SITE_DIR` to the rendered value.

~~~bash
set -eu
: "${EDGE_SITE_DIR:?}" "${RELEASE_DIR:?}" "${DEPLOY:?}" "${IMAGE:?}"
export EDGE_SITE_DIR
test -f "$IMAGE.sha256"
docker compose --env-file "$EDGE_SITE_DIR/site.env" -f "$RELEASE_DIR/compose.orin.yaml" config --quiet
bash "$DEPLOY" load-bundle "$IMAGE"
bash "$DEPLOY" status
~~~

Check the loaded image ID, architecture and revision label. Once approved, repeat handoff checks, run `bash "$DEPLOY" activate "$RELEASE_DIR"` and inspect `bash "$DEPLOY" status`. Switching releases recreates services. An unreachable previous Console can allow the script to proceed without proof of standstill.

- Inspect Console `/api/state`, Agent `/agent/skills`, Core `/v1/odometry` and Survey `/status`. The health check accepts a Core 503 with a JSON error code as a sign of liveness. Verify fresh odometry separately.
- If startup or health checks fail, retain logs and verify recovery. Exit 6 requires intervention. Exit 7 indicates detected motion or an active operation. After draining and repeating the handoff, run `bash "$DEPLOY" rollback "${PREVIOUS_DIR:?}"` with the verified path of the prior release. Image rollback preserves the current ledgers. For port conflicts, inspect `docker ps -a` and `ss -ltnp`. Preserve the volumes and rollback image.

## 4. Use an isolated ROS 2 bench for self-tests

The [self-test implementation](../../ros_adapter/bringup_selftest.py) has wheeled, quadruped, humanoid and UAV presets. The default `dry_run` sends a zero velocity command for about 0.1 seconds when a subscriber is detected. It may affect active control. Run the [entry point](../../scripts/robot_bringup_selftest.py) from a Linux bench checkout only after handoff and isolation. This example uses the wheeled manifest.

~~~bash
python3 scripts/robot_bringup_selftest.py \
  --manifest ros_adapter/manifests/lingao_orin_nx_wheeled.json \
  --ros-domain-id "${ROS_DOMAIN_ID:?}" --json
~~~

`--skip-http` only skips HTTP probes. A `DEGRADED` report can still return exit code 0. Review subscribers, advancing samples, control ownership and brakes independently. `READY` grants no motion permission. A nonzero pulse requires a separately approved, attended test with an emergency stop.
