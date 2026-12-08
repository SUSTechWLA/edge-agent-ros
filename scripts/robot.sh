#!/bin/sh
# Single-board Docker entrypoint. Site configuration and evidence stay outside the checkout.
set -eu
cd "$(dirname "$0")/.."
action=${1:-observe}
if [ "$#" -gt 0 ]; then shift; fi
if [ "$action" = sensors ]; then
  launcher=${EDGE_SENSOR_LAUNCHER:-$HOME/.local/bin/edge-sensors}
  if [ ! -f "$launcher" ] || [ ! -x "$launcher" ]; then
    echo "Sensor launcher not installed at $launcher. Install the site release with capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/install.sh, or set EDGE_SENSOR_LAUNCHER to the installed executable." >&2
    exit 2
  fi
  exec "$launcher" "$@"
fi
if [ -f ROBOT_SOURCE ]; then
  EDGE_REVISION=$(cat ROBOT_SOURCE)
else
  EDGE_REVISION=${EDGE_REVISION:-$(git rev-parse HEAD)}
fi
export EDGE_REVISION
short=$(printf '%.12s' "$EDGE_REVISION")
export EDGE_HARDWARE_IMAGE=${EDGE_HARDWARE_IMAGE:-edge-agent-ros/hardware:robot-$short}
check_image() {
  actual=$(docker image inspect "$EDGE_HARDWARE_IMAGE" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
  if [ "$actual" != "$EDGE_REVISION" ]; then
    echo "Image/source revision mismatch ($actual vs $EDGE_REVISION). Build this release first." >&2
    exit 2
  fi
  if [ -n "${EDGE_HARDWARE_IMAGE_DIGEST:-}" ]; then
    digests=$(docker image inspect "$EDGE_HARDWARE_IMAGE" --format '{{.Id}} {{range .RepoDigests}}{{.}} {{end}}')
    case " $digests " in
      *"$EDGE_HARDWARE_IMAGE_DIGEST"*) ;;
      *)
        echo "Image digest mismatch ($digests vs $EDGE_HARDWARE_IMAGE_DIGEST). Refusing unverified image." >&2
        exit 2
        ;;
    esac
  fi
}
check_orin_agent_mode() {
  agent_mode=${EDGE_AGENT_MODE:-python_embedded_control_plane}
  if [ "${EDGE_USE_CPP_SUPERVISOR:-0}" = 1 ] || [ "$agent_mode" != python_embedded_control_plane ]; then
    echo "Orin structured map entity_binding requires Python Agent (python_embedded_control_plane via scripts/embedded_control_plane.py); C++ Supervisor mode ($agent_mode) is blocked and will not silently degrade to text navigation." >&2
    exit 2
  fi
}
check_arm64_platform() {
  platform=$(docker image inspect "$EDGE_HARDWARE_IMAGE" --format '{{.Os}}/{{.Architecture}}')
  if [ "$platform" != linux/arm64 ]; then
    echo "The Orin site requires a linux/arm64 image, found $platform." >&2
    exit 2
  fi
}
case "$action" in
  orin)
    mode=${1:-config}
    if [ "$#" -gt 0 ]; then shift; fi
    case "$mode" in
      config)
        echo 'Orin config checks the two-service topology. The base board README graph check does not verify a fresh visual facility observation; validate the site source and map receipt separately.' >&2
        set -- config "$@" ;;
      status) set -- ps "$@" ;;
      stop) set -- stop ;;
      preflight)
        observe_only=0
        if [ "${1:-}" = "--observe-only" ]; then
          observe_only=1
          shift
        fi
        if [ "$observe_only" != 1 ] && [ "${EDGE_HARDWARE_AUTONOMY_ACK:-0}" != 1 ]; then
          echo 'Orin attended motion requires EDGE_HARDWARE_AUTONOMY_ACK=1 after handover. Pass --observe-only for static preflight without motion acknowledgement.' >&2
          exit 2
        fi
        check_image
        check_arm64_platform
        check_orin_agent_mode
        docker compose --project-directory . -f compose/orin-nx-embedded.yaml config --quiet
        digest_checked=false
        if [ -n "${EDGE_HARDWARE_IMAGE_DIGEST:-}" ]; then digest_checked=true; fi
        printf '{"passed":true,"recipe":"compose/orin-nx-embedded.yaml","image":"%s","platform":"%s","revision":"%s","digest_checked":%s,"agent_mode":"python_embedded_control_plane","agent_entrypoint":"scripts/embedded_control_plane.py","entity_binding_supported":true,"ack":"%s"}\n' \
          "$EDGE_HARDWARE_IMAGE" "$platform" "$EDGE_REVISION" "$digest_checked" "${EDGE_HARDWARE_AUTONOMY_ACK:-0}"
        exit 0 ;;
      start)
        if [ "${EDGE_HARDWARE_AUTONOMY_ACK:-0}" != 1 ]; then
          echo 'Orin attended motion requires EDGE_HARDWARE_AUTONOMY_ACK=1 after handover. Use observe for read-only startup.' >&2
          exit 2
        fi
        check_image
        check_arm64_platform
        check_orin_agent_mode
        set -- up -d ;;
      *) echo 'Usage: sh scripts/robot.sh orin [config|preflight|status|start|stop]' >&2; exit 2 ;;
    esac
    exec docker compose --project-directory . -f compose/orin-nx-embedded.yaml "$@" ;;
  plugins) check_image; exec sh scripts/robot-plugins.sh "$@" ;;
  build) exec sh scripts/deploy.sh hardware build ;;
  observe)
    if ! docker image inspect "$EDGE_HARDWARE_IMAGE" >/dev/null 2>&1; then
      sh scripts/deploy.sh hardware build
    fi
    check_image
    exec sh scripts/deploy.sh hardware observe ;;
  preflight)
    echo 'Base preflight checks configured sensor inputs. For new facility discovery verify the site visual source, fresh observation and map receipt (docs/board-first-boot.md in the source checkout).' >&2
    exec sh scripts/deploy.sh hardware "$action" "$@" ;;
  status|logs) exec sh scripts/deploy.sh hardware "$action" "$@" ;;
  start)
    check_image
    exec sh scripts/deploy.sh hardware start ;;
  stop) exec sh scripts/deploy.sh hardware stop ;;
  factory|calibration-status|fit-targets)
    : "${EDGE_ROBOT_ID:?set EDGE_ROBOT_ID to this robot}"
    image=$EDGE_HARDWARE_IMAGE
    check_image
    case "$EDGE_ROBOT_ID" in *[!a-zA-Z0-9_-]*|'') echo 'Invalid EDGE_ROBOT_ID' >&2; exit 2;; esac
    case "$action" in
      calibration-status)
        exec docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
          -e PYTHONDONTWRITEBYTECODE=1 --mount "type=volume,src=edge-factory-$EDGE_ROBOT_ID,dst=/factory,readonly" \
          "$image" python3 -m calibration.factory status --state /factory --environment hardware --robot-id "$EDGE_ROBOT_ID" ;;
    esac
    : "${EDGE_FACTORY_DIR:?set EDGE_FACTORY_DIR to the station input directory}"
    station=$(cd "$EDGE_FACTORY_DIR" && pwd -P)
    case "$action" in
      factory) set -- python3 -m calibration.ros_capture --profile /station/profile.json --identity /station/bindings.json --state /factory --robot-id "$EDGE_ROBOT_ID" "$@" ;;
      fit-targets) set -- python3 -m calibration.targets /station/targets.json "$@" ;;
    esac
    exec docker run --rm --init --network host --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
      -e ROS_DOMAIN_ID="${EDGE_ROS_DOMAIN_ID:-72}" -e RMW_IMPLEMENTATION="${EDGE_RMW:-rmw_cyclonedds_cpp}" \
      -e ROS_LOG_DIR=/tmp/ros-logs -e PYTHONDONTWRITEBYTECODE=1 \
      --mount "type=bind,src=$station,dst=/station,readonly" --mount "type=volume,src=edge-factory-$EDGE_ROBOT_ID,dst=/factory" \
      "$image" "$@" ;;
  *) echo 'Usage: sh scripts/robot.sh [build|observe|sensors|preflight|plugins|status|logs|fit-targets|factory|calibration-status|start|stop|orin]' >&2; exit 2 ;;
esac
