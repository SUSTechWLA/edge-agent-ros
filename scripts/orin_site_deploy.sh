#!/usr/bin/env bash
# Atomic immutable OCI release deployment & rollback script for NVIDIA Jetson Orin NX (SDD-094 AC-8).
# Operates strictly on /home/cas/edge-site with zero git/source-clone dependencies.
set -euo pipefail

SITE_DIR="${EDGE_SITE_DIR:-/home/cas/edge-site}"

usage() {
  cat <<'EOF'
Usage:
  orin_site_deploy.sh load-bundle <bundle.tar.gz> [bundle.tar.gz.sha256]
  orin_site_deploy.sh activate <release_dir>
  orin_site_deploy.sh rollback <release_dir>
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
  if [[ -d "$rel_dir/repo" || -d "$rel_dir/install" || -d "$rel_dir/.git" ]]; then
    echo "ERROR: immutable release directory must not contain host repo/install/.git" >&2
    exit 2
  fi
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

health_check() {
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if python3 - <<'PY' >/dev/null 2>&1
import urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open("http://127.0.0.1:8765/api/state", timeout=2.0) as r1:
    assert r1.status == 200
with opener.open("http://127.0.0.1:8090/agent/skills", timeout=2.0) as r2:
    assert r2.status == 200
PY
    then
      return 0
    fi
    sleep 1
  done
  return 1
}

activate_release() {
  local target_dir="$1"
  check_arch
  verify_release_image "$target_dir"

  local prev_target=""
  if [[ -L "$SITE_DIR/current" ]]; then
    prev_target="$(readlink -f "$SITE_DIR/current" || true)"
  fi

  ln -sfn "$target_dir" "$SITE_DIR/current"
  ln -sfn "$SITE_DIR/current/compose.orin.yaml" "$SITE_DIR/compose.yaml"

  if ! docker compose -f "$SITE_DIR/compose.yaml" --env-file "$SITE_DIR/site.env" up -d --force-recreate --remove-orphans; then
    echo "ERROR: docker compose up failed; rolling back to ${prev_target:-none}" >&2
    if [[ -n "$prev_target" && -d "$prev_target" ]]; then
      ln -sfn "$prev_target" "$SITE_DIR/current"
      ln -sfn "$SITE_DIR/current/compose.orin.yaml" "$SITE_DIR/compose.yaml"
      docker compose -f "$SITE_DIR/compose.yaml" --env-file "$SITE_DIR/site.env" up -d --force-recreate --remove-orphans || true
    fi
    exit 4
  fi

  if ! health_check; then
    echo "ERROR: health check failed on :8765/:8090; rolling back to ${prev_target:-none}" >&2
    if [[ -n "$prev_target" && -d "$prev_target" ]]; then
      ln -sfn "$prev_target" "$SITE_DIR/current"
      ln -sfn "$SITE_DIR/current/compose.orin.yaml" "$SITE_DIR/compose.yaml"
      docker compose -f "$SITE_DIR/compose.yaml" --env-file "$SITE_DIR/site.env" up -d --force-recreate --remove-orphans || true
    fi
    exit 5
  fi

  echo "OK: activated immutable release $(basename "$target_dir")"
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
    activate_release "$(readlink -f "$rel")"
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
