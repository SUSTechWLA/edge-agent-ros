#!/bin/sh
# Install from the project tree (or the same release layout in a field bundle).
set -eu
src=$(dirname "$(readlink -f "$0")")
project=$(cd "$src/../../../.." && pwd -P)
site=${EDGE_SITE_DIR:-$HOME/edge-site}
checkout=${EDGE_SITE_CHECKOUT:-$HOME/edge-agent-ros}
name=lingao-sensor-start-1.0.0
transport_src="$src/../livox-1.2.6-transport1"
release="$site/releases/$name"
[ -f "$site/site.env" ] && [ -f "$site/compose.site.yaml" ] && [ -f "$checkout/compose.hardware.yaml" ] ||
    { echo "缺少现有灵遨站点配置或车端工作树" >&2; exit 1; }
mkdir -p "$site/releases" "$HOME/.local/bin" "$HOME/.config/systemd/user"
exec 8>"$site/.sensor-install.lock"
flock -w 120 8 || exit 1
tmp=$(mktemp -d "$site/releases/.sensor-install.XXXXXX")
trap 'rm -f "$tmp"/*; rmdir "$tmp"' EXIT
for f in start.sh rollback.sh; do install -m 755 "$src/$f" "$tmp/$f"; done
install -m 644 "$src/edge-sensors.service" "$tmp/edge-sensors.service"
install -m 644 "$transport_src/quality.py" "$tmp/quality.py"
install -m 644 "$transport_src/transport.xml" "$tmp/transport.xml"
printf '%s  transport.xml\n' c0dc5fd40cc97a496982ec0c231ce892a6f6d64cbff23b997f82fa5baab56349 > "$tmp/transport.sha256"
(cd "$tmp" && sha256sum --check --status transport.sha256)

# Pin the verified runtime once. Reinstalling the same release keeps its pin.
if [ -f "$release/runtime.image-id" ]; then
    img=$(cat "$release/runtime.image-id")
else
    img=$(docker image inspect -f '{{.Id}}' "${EDGE_LIVOX_BASE_IMAGE:-edge-agent-ros/hardware:v1.1.1-live}")
fi
export EDGE_LIVOX_IMAGE="edge-site/livox-runtime:${img#sha256:}"
export EDGE_LIVOX_DRIVER=${EDGE_LIVOX_DRIVER:-$HOME/humble_ws/install/livox_ros_driver2}
export EDGE_LIVOX_SDK=${EDGE_LIVOX_SDK:-$site/deps/livox-sdk2-install}
export EDGE_LIVOX_CONFIG=${EDGE_LIVOX_CONFIG:-$HOME/humble_ws/install/nav_bringup/share/nav_bringup/config/lingao_multi_mid360_user_config.json}
export EDGE_LIVOX_TRANSPORT="$release/transport.xml"
if [ -z "${EDGE_ROS_DOMAIN_ID:-}" ]; then
    # Read only the declared ROS domain; site.env may hold unrelated credentials.
    EDGE_ROS_DOMAIN_ID=$(docker compose --env-file "$site/site.env" -f "$checkout/compose.hardware.yaml" \
        -f "$checkout/compose/hardware-autonomy.yaml" -f "$site/compose.site.yaml" config --format json |
        python3 -c 'import sys,json; print(int(json.load(sys.stdin)["services"]["perception"]["environment"]["ROS_DOMAIN_ID"]))')
fi
export EDGE_ROS_DOMAIN_ID
test -x "$EDGE_LIVOX_DRIVER/lib/livox_ros_driver2/livox_ros_driver2_node"
test -d "$EDGE_LIVOX_SDK/lib"
test -s "$EDGE_LIVOX_CONFIG"
docker image tag "$img" "$EDGE_LIVOX_IMAGE"
printf '%s\n' "$img" > "$tmp/runtime.image-id"
printf '%s\n' "$checkout" > "$tmp/checkout.path"
docker compose -p edge-livox-sensors -f "$project/compose/livox-driver.yaml" config > "$tmp/livox-driver.yaml"
if [ -d "$release" ]; then
    for f in "$tmp"/*; do cmp -s "$f" "$release/${f##*/}" ||
        { echo "已安装同名发行内容不同，保留原版本：${f##*/}" >&2; exit 1; }; done
else
    mv "$tmp" "$release"
    trap - EXIT
fi

link="$HOME/.local/bin/edge-sensors"
if [ -e "$link" ] || [ -L "$link" ]; then
    [ "$(readlink -f "$link")" = "$release/start.sh" ] || { echo "已有其他启动器 $link" >&2; exit 1; }
else
    ln -s "$release/start.sh" "$link"
fi
unit="$HOME/.config/systemd/user/edge-sensors.service"
if [ -e "$unit" ]; then cmp -s "$release/edge-sensors.service" "$unit" || { echo "已有其他传感器用户单元" >&2; exit 1; }
else install -m 644 "$release/edge-sensors.service" "$unit"; fi
desktop=$(xdg-user-dir DESKTOP 2>/dev/null || printf '%s/Desktop' "$HOME")
if [ -d "$desktop" ] && [ "$desktop" != "$HOME" ]; then
    python3 - "$src/edge-sensors.desktop" "$desktop/edge-sensors.desktop" "$link" <<'PY'
from pathlib import Path
import sys
src, dst, launcher = sys.argv[1:]
arg = launcher.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
data = Path(src).read_text().replace("@LAUNCHER@", '"' + arg + '"')
p = Path(dst)
if p.exists() and p.read_text() != data:
    raise SystemExit("桌面已有其他同名启动器")
p.write_text(data)
p.chmod(0o755)
PY
    gio set "$desktop/edge-sensors.desktop" metadata::trusted true 2>/dev/null || :
fi
systemctl --user daemon-reload
# Enable boot startup only after quality has passed on the adopted hardware.
"$link" --adopt
systemctl --user enable edge-sensors.service
