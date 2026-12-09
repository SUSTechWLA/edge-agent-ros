#!/usr/bin/env bash
# Atomic immutable OCI release deployment & verified rollback script for NVIDIA Jetson Orin NX (SDD-094 / SDD-095).
# Operates strictly on /home/cas/edge-site with zero git/source-clone dependencies.
#
# Exit codes:
#   1: usage error
#   2: host arch / release directory / artifact integrity violation
#   3: OCI image missing, digest mismatch, architecture mismatch, or revision mismatch
#   4: candidate docker compose startup failed (previous release restored & verified, or cleaned on first install)
#   5: candidate health check failed (previous release restored & verified, or cleaned on first install)
#   6: CRITICAL — candidate failed AND rollback to previous release also failed
#   7: active physical motion operation in flight (handoff required before switching unless --force)
set -euo pipefail

SITE_DIR="${EDGE_SITE_DIR:-/home/cas/edge-site}"
CONSOLE_STATE_URL="${EDGE_DEPLOY_STATE_URL:-http://127.0.0.1:8765/api/state}"
AGENT_SKILLS_URL="${EDGE_DEPLOY_AGENT_URL:-http://127.0.0.1:8090/agent/skills}"
CORE_ODOM_URL="${EDGE_DEPLOY_CORE_URL:-http://127.0.0.1:8129/v1/odometry}"
SURVEY_STATUS_URL="${EDGE_DEPLOY_SURVEY_URL:-http://127.0.0.1:8139/status}"
HEALTH_ATTEMPTS="${EDGE_DEPLOY_HEALTH_ATTEMPTS:-10}"
HEALTH_INTERVAL_S="${EDGE_DEPLOY_HEALTH_INTERVAL_S:-1}"
EXPECTED_CONTAINERS="${EDGE_DEPLOY_CONTAINERS:-edge-orin-realtime-1 edge-orin-control-plane-1 edge-orin-console-1}"

usage() {
  cat <<'EOF'
Usage:
  orin_site_deploy.sh load-bundle <bundle.tar.gz> [bundle.tar.gz.sha256]
  orin_site_deploy.sh activate <release_dir> [--force]
  orin_site_deploy.sh rollback <release_dir> [--force]
  orin_site_deploy.sh status
EOF
}

check_arch() {
  local arch
  arch="$(uname -m)"
  if [[ "$arch" != "aarch64" && "${EDGE_ALLOW_NON_ARM64:-0}" != "1" ]]; then
    echo "ERROR: expected aarch64 Orin NX host, got $arch" >&2
    exit 2
  fi
}

verify_release_image() {
  local rel_dir="$1"
  local manifest="$rel_dir/release-manifest.json"
  [[ -f "$manifest" ]] || { echo "ERROR: missing $manifest" >&2; exit 2; }
  [[ -f "$rel_dir/compose.orin.yaml" ]] || { echo "ERROR: missing $rel_dir/compose.orin.yaml" >&2; exit 2; }
  [[ -f "$rel_dir/realtime-params.yaml" ]] || { echo "ERROR: missing $rel_dir/realtime-params.yaml" >&2; exit 2; }
  if [[ -d "$rel_dir/repo" || -d "$rel_dir/install" || -d "$rel_dir/.git" ]]; then
    echo "ERROR: immutable release directory must not contain host repo/install/.git" >&2
    exit 2
  fi

  python3 - "$rel_dir" <<'PY' || exit 2
import hashlib, json, pathlib, sys
rel = pathlib.Path(sys.argv[1])
manifest = json.loads((rel / "release-manifest.json").read_text(encoding="utf-8"))
arts = manifest.get("artifacts_sha256")
if isinstance(arts, dict):
    for name in ("compose.orin.yaml", "realtime-params.yaml"):
        exp = arts.get(name)
        if not exp:
            print(f"ERROR: release-manifest.json missing sha256 for {name}", file=sys.stderr)
            sys.exit(2)
        act = hashlib.sha256((rel / name).read_bytes()).hexdigest()
        if act != exp:
            print(f"ERROR: {name} sha256 mismatch ({act} != {exp})", file=sys.stderr)
            sys.exit(2)
params = (rel / "realtime-params.yaml").read_text(encoding="utf-8")
for sec in ("/edge_core:", "/edge_gateway:", "/edge_perception:"):
    if sec not in params:
        print(f"ERROR: realtime-params.yaml missing {sec}", file=sys.stderr)
        sys.exit(2)
PY

  local img_tag img_id src_rev actual_id actual_arch actual_rev
  img_tag="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["image"]["tag"])' "$manifest")"
  img_id="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["image"]["id"])' "$manifest")"
  src_rev="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["source_revision"])' "$manifest")"

  actual_id="$(docker image inspect -f '{{.Id}}' "$img_tag" 2>/dev/null || true)"
  [[ -n "$actual_id" ]] || { echo "ERROR: image $img_tag not loaded locally" >&2; exit 3; }
  if [[ "$actual_id" != "$img_id" ]]; then
    echo "ERROR: image digest mismatch for $img_tag: expected $img_id, got $actual_id" >&2
    exit 3
  fi
  actual_arch="$(docker image inspect -f '{{.Architecture}}' "$img_tag")"
  if [[ "$actual_arch" != "arm64" && "${EDGE_ALLOW_NON_ARM64:-0}" != "1" ]]; then
    echo "ERROR: image $img_tag has architecture $actual_arch (expected arm64)" >&2
    exit 3
  fi
  actual_rev="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$img_tag")"
  if [[ -n "$actual_rev" && "$actual_rev" != "unknown" && "$actual_rev" != "$src_rev" ]]; then
    echo "ERROR: image revision label $actual_rev != manifest $src_rev" >&2
    exit 3
  fi
}

check_inflight_motion() {
  local force_flag="$1"
  if [[ "$force_flag" == "1" || "${EDGE_FORCE_DEPLOY:-0}" == "1" ]]; then
    return 0
  fi
  python3 - "$CONSOLE_STATE_URL" <<'PY'
import json, math, sys, urllib.error, urllib.request
url = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(url, timeout=1.5) as r:
        if r.status != 200:
            sys.exit(0)
        state = json.loads(r.read().decode("utf-8"))
except Exception:
    # Existing stack offline or unreachable -> safe to proceed with fresh activation
    sys.exit(0)

active_op = state.get("active_operation")
op_src = ((state.get("sources") or {}).get("operation") or {})
chan_id = ((op_src.get("data") or {}).get("id") or "") if op_src.get("fresh") else ""
holder = next((x for x in (active_op, chan_id) if isinstance(x, str) and x and x != "idle"), "")
if holder:
    print(f"ERROR: active motion lease in flight ({holder}); pause/drain first or pass --force", file=sys.stderr)
    sys.exit(7)

odom = ((state.get("sources") or {}).get("odom") or {})
if odom.get("fresh") is True and isinstance(odom.get("data"), dict):
    v = odom["data"].get("v")
    w = odom["data"].get("w")
    if isinstance(v, (int, float)) and isinstance(w, (int, float)) and math.isfinite(v) and math.isfinite(w):
        if abs(v) > 0.02 or abs(w) > 0.05:
            print(f"ERROR: robot chassis moving (v={v:.3f}, w={w:.3f}); stop before deploying", file=sys.stderr)
            sys.exit(7)
PY
}

verify_running_containers_and_endpoints() {
  local rel_dir="$1"
  local force_flag="$2"
  local manifest="$rel_dir/release-manifest.json"
  local expected_img_id
  expected_img_id="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["image"]["id"])' "$manifest")"

  local cname cstate cimg
  for cname in $EXPECTED_CONTAINERS; do
    cstate="$(docker inspect -f '{{.State.Status}}' "$cname" 2>/dev/null || true)"
    if [[ "$cstate" != "running" ]]; then
      return 1
    fi
    cimg="$(docker inspect -f '{{.Image}}' "$cname" 2>/dev/null || true)"
    if [[ "$cimg" != "$expected_img_id" ]]; then
      return 1
    fi
  done

  python3 - "$CONSOLE_STATE_URL" "$AGENT_SKILLS_URL" "$CORE_ODOM_URL" "$SURVEY_STATUS_URL" "$force_flag" <<'PY' >/dev/null 2>&1
import json, sys, urllib.error, urllib.request
state_url, agent_url, core_url, survey_url, force_flag = sys.argv[1:6]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 1. Console /api/state + motion authority channel sanity
with opener.open(state_url, timeout=2.0) as r1:
    assert r1.status == 200
    st = json.loads(r1.read().decode("utf-8"))
    assert isinstance(st, dict) and "sources" in st
    if force_flag != "1":
        act = st.get("active_operation")
        assert act in (None, "", "idle"), f"unexpected active_operation={act!r}"

# 2. Agent /agent/skills
with opener.open(agent_url, timeout=2.0) as r2:
    assert r2.status == 200
    sk = json.loads(r2.read().decode("utf-8"))
    assert isinstance(sk, dict)

# 3. CoreHttpBridge (:8129/v1/odometry) — HTTP 200 (fresh odom) or HTTP 503 JSON (odom_stale) proves Core bridge alive
try:
    with opener.open(core_url, timeout=2.0) as r3:
        assert r3.status == 200
        cd = json.loads(r3.read().decode("utf-8"))
        assert isinstance(cd, dict)
except urllib.error.HTTPError as e:
    assert e.code == 503, f"unexpected core status {e.code}"
    cd = json.loads(e.read().decode("utf-8"))
    assert isinstance(cd, dict) and "code" in cd

# 4. Survey service (:8139/status)
with opener.open(survey_url, timeout=2.0) as r4:
    assert r4.status == 200
    sv = json.loads(r4.read().decode("utf-8"))
    assert isinstance(sv, dict)
PY
}

health_check() {
  local rel_dir="$1"
  local force_flag="${2:-0}"
  local attempt=1
  while [[ "$attempt" -le "$HEALTH_ATTEMPTS" ]]; do
    if verify_running_containers_and_endpoints "$rel_dir" "$force_flag"; then
      return 0
    fi
    if [[ "$attempt" -lt "$HEALTH_ATTEMPTS" ]]; then
      sleep "$HEALTH_INTERVAL_S"
    fi
    attempt=$((attempt + 1))
  done
  return 1
}

restore_or_cleanup_after_failure() {
  local target_dir="$1"
  local prev_target="$2"
  local fail_code="$3"
  local force_flag="$4"

  if [[ -z "$prev_target" ]]; then
    echo "ERROR: initial deployment failed; tearing down failed candidate and keeping current unset" >&2
    docker compose -f "$target_dir/compose.orin.yaml" --env-file "$SITE_DIR/site.env" down --remove-orphans >/dev/null 2>&1 || true
    rm -f "$SITE_DIR/current" "$SITE_DIR/compose.yaml"
    exit "$fail_code"
  fi

  echo "WARN: candidate failed (code=$fail_code); rolling back to previous release $(basename "$prev_target")" >&2
  ln -sfn "$prev_target" "$SITE_DIR/current"
  ln -sfn "$SITE_DIR/current/compose.orin.yaml" "$SITE_DIR/compose.yaml"
  if ! docker compose -f "$prev_target/compose.orin.yaml" --env-file "$SITE_DIR/site.env" up -d --force-recreate --remove-orphans; then
    echo "CRITICAL: ROLLBACK_FAILED — docker compose up failed for $(basename "$prev_target")" >&2
    exit 6
  fi
  if ! health_check "$prev_target" "$force_flag"; then
    echo "CRITICAL: ROLLBACK_FAILED — previous release $(basename "$prev_target") failed post-rollback health check" >&2
    exit 6
  fi
  echo "WARN: rolled back and verified previous release $(basename "$prev_target")" >&2
  exit "$fail_code"
}

activate_release() {
  local target_dir="$1"
  local force_flag="${2:-0}"
  check_arch
  verify_release_image "$target_dir"
  check_inflight_motion "$force_flag"

  local prev_target=""
  if [[ -L "$SITE_DIR/current" ]]; then
    local resolved
    resolved="$(readlink -f "$SITE_DIR/current" 2>/dev/null || true)"
    if [[ -n "$resolved" && -d "$resolved" ]]; then
      prev_target="$resolved"
    fi
  fi

  # Stage & verify candidate BEFORE committing $SITE_DIR/current symlink (SDD-095 P1-4).
  if ! docker compose -f "$target_dir/compose.orin.yaml" --env-file "$SITE_DIR/site.env" up -d --force-recreate --remove-orphans; then
    restore_or_cleanup_after_failure "$target_dir" "$prev_target" 4 "$force_flag"
  fi

  if ! health_check "$target_dir" "$force_flag"; then
    restore_or_cleanup_after_failure "$target_dir" "$prev_target" 5 "$force_flag"
  fi

  ln -sfn "$target_dir" "$SITE_DIR/current"
  ln -sfn "$SITE_DIR/current/compose.orin.yaml" "$SITE_DIR/compose.yaml"
  echo "OK: activated and verified immutable release $(basename "$target_dir")"
}

cmd="${1:-}"
case "$cmd" in
  load-bundle)
    bundle="${2:?missing bundle.tar.gz}"
    sha_file="${3:-${bundle}.sha256}"
    if [[ -f "$sha_file" ]]; then
      (cd "$(dirname "$bundle")" && sha256sum -c "$(basename "$sha_file")")
    fi
    gzip -dc "$bundle" | docker load
    ;;
  activate|rollback)
    rel="${2:?missing release_dir}"
    force_opt=0
    if [[ "${3:-}" == "--force" ]]; then
      force_opt=1
    fi
    activate_release "$(readlink -f "$rel")" "$force_opt"
    ;;
  status)
    echo "current -> $(readlink -f "$SITE_DIR/current" 2>/dev/null || echo none)"
    [[ -f "$SITE_DIR/current/release-manifest.json" ]] && cat "$SITE_DIR/current/release-manifest.json"
    docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
    ;;
  *)
    usage
    exit 1
    ;;
esac
