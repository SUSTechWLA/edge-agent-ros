#!/bin/sh
# LingAo site owner. The driver and camera have separate lifecycles.
set -eu
release=$(dirname "$(readlink -f "$0")")
site=$(cd "$release/../.." && pwd -P)
driver=edge-livox-driver2
backup=edge-livox-driver2.pre-sensor-start
project=edge-livox-sensors
mode=${1:-start}
case "$mode" in start|--adopt|--rollback|--desktop) ;; *) echo "Usage: edge-sensors [--adopt|--rollback|--desktop]" >&2; exit 2;; esac
if [ "$mode" = --desktop ]; then
    if "$release/start.sh"; then xdg-open 'http://127.0.0.1:8765/#monitor' >/dev/null 2>&1; else
        printf '启动失败。按回车关闭。\n'; read -r answer || :; exit 1
    fi
    exit
fi

# A reboot can start the desktop, systemd and an SSH client at the same time.
exec 9>"$site/.sensor-start.lock"
flock -w 120 9 || { echo "另一次传感器启动尚未结束" >&2; exit 1; }
cd "$release"
dc() { docker compose -p "$project" -f "$release/livox-driver.yaml" "$@"; }
exists() { docker container inspect "$1" >/dev/null 2>&1; }
running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
owner() { docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}/{{index .Config.Labels "com.docker.compose.service"}}' "$1"; }
die() { echo "$*" >&2; exit 1; }
require_idle() {
    python3 - <<'PY'
import json, math, urllib.request
s = json.load(urllib.request.urlopen("http://127.0.0.1:8765/api/state", timeout=4))
o = s.get("sources", {}).get("odom", {})
v = o.get("data") or {}
if ("active_operation" not in s or s["active_operation"] or not o.get("fresh")
        or not all(math.isfinite(v.get(k, math.inf)) and abs(v[k]) <= lim for k, lim in (("v", .02), ("w", .04)))):
    raise SystemExit("现场运动或任务状态未确认空闲，稍后再交接雷达")
PY
}
restore() {
    exists "$backup" || die "未找到交接前保留的雷达实例"
    if exists "$driver"; then
        [ "$(owner "$driver")" = "$project/livox" ] || die "同名雷达由其他服务持有，不能回退"
        docker stop -t 8 "$driver"
        docker rm "$driver" # This version's configuration and driver assets are read-only binds.
    fi
    docker rename "$backup" "$driver"
    docker start "$driver"
}
if [ "$mode" = --rollback ]; then
    require_idle
    exists "$backup" || die "没有待恢复的旧雷达"
    systemctl --user disable edge-sensors.service
    restore
    exit
fi

# During boot the user manager can precede the system Docker daemon.
tries=0
until docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; do
    tries=$((tries + 1)); [ "$tries" -lt 30 ] || die "Docker 在 60 秒内未就绪"
    sleep 2
done
expected=$(cat runtime.image-id)
image=$(dc config --images)
[ "$(docker image inspect -f '{{.Id}}' "$image")" = "$expected" ] || die "雷达运行镜像与站点记录不符"
sha256sum --check --status transport.sha256 || die "雷达传输配置摘要不符"
systemctl --user start vehicle1-d435.service
if ! running edge-agent-hardware-perception-1 || ! running edge-agent-hardware-console-1; then
    repo=$(cat checkout.path)
    docker compose -p edge-agent-hardware --env-file "$site/site.env" \
        -f "$repo/compose.hardware.yaml" -f "$repo/compose/hardware-autonomy.yaml" -f "$site/compose.site.yaml" \
        up -d --no-build --no-deps --no-recreate perception console
fi

adopted=0
if exists "$driver" && [ "$(owner "$driver")" != "$project/livox" ]; then
    [ "$mode" = --adopt ] || die "发现原有独立 Livox 驱动。首次交接请使用 edge-sensors --adopt"
    exists "$backup" && die "备份名称已占用，保留现有驱动"
    [ "$(docker inspect -f '{{index .Config.Cmd 0}}' "$driver")" = /opt/livox_ros_driver2/lib/livox_ros_driver2/livox_ros_driver2_node ] || die "同名容器未运行预期的 Livox 驱动"
    require_idle
    docker stop -t 8 "$driver"
    if ! docker rename "$driver" "$backup"; then docker start "$driver"; exit 1; fi
    adopted=1
fi
if exists "$backup" && running "$backup"; then die "旧雷达仍在占用设备"; fi
if ! dc up -d --no-build --no-deps --no-recreate livox; then
    if [ "$adopted" -eq 1 ]; then restore; fi
    exit 1
fi
verify_binding() {
    [ "$(docker inspect -f '{{.Image}}' "$driver")" = "$expected" ] &&
    [ "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/livox/transport.xml"}}{{.Source}} {{.RW}}{{end}}{{end}}' "$driver")" = "$release/transport.xml false" ]
}
if ! verify_binding; then
    if [ "$adopted" -eq 1 ]; then restore; fi
    die "运行中雷达的镜像或只读传输配置与站点发行不符"
fi

echo "正在检查双雷达、D435 深度与真彩的连续 15 秒数据…"
report=$(mktemp "$site/.sensor-quality.XXXXXX")
trap 'rm -f "$report"' EXIT
if python3 "$release/quality.py" --json > "$report"; then ok=1; else ok=0; fi
if [ -s "$report" ]; then
    mv "$report" "$site/last-sensor-quality.json"
    python3 - "$site/last-sensor-quality.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8"))
if r["ok"]:
    print(f"传感器质量通过。前雷达 {r['lidar']['front']['hz']} Hz，后雷达 {r['lidar']['rear']['hz']} Hz，"
          f"D435 深度至少 {r['point_minima']['depth']} 点，真彩配对 {r['distinct_paired_rgb_stamps']} 帧。")
else:
    print("传感器质量未通过。" + r["reason"], file=sys.stderr)
PY
fi
if [ "$ok" = 0 ]; then
    if [ "$adopted" -eq 1 ]; then restore; fi
    exit 1
fi
