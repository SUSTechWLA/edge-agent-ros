#!/bin/sh
# Field rollback for the installed writable-layer profile. Run while the robot is idle.
set -eu
driver=edge-livox-driver2
profile=/opt/edge/DEFAULT_FASTRTPS_PROFILES.xml
expected=c0dc5fd40cc97a496982ec0c231ce892a6f6d64cbff23b997f82fa5baab56349

case "${1:-}" in
    ""|--check) ;;
    *) echo "Usage: sh rollback.sh [--check]" >&2; exit 2 ;;
esac
printf '%s  %s\n' "$expected" "$profile" | docker exec -i "$driver" sha256sum -c -
if [ "${1:-}" = "--check" ]; then exit 0; fi
docker exec "$driver" mv "$profile" "$profile.livox-transport1.disabled"
docker restart -t 8 "$driver"
