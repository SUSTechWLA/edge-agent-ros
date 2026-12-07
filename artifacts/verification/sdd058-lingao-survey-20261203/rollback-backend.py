"""Restore the pre-Survey backend after an on-site observer verifies physical standstill.

The two independent GET checks verify the field maintenance lock and native
emergency-stop state. Physical standstill still requires an on-site witness.
The operation ID is the handover record's expected value. Recheck the board's
original receipt after reconnection. This script only reads both owners.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen


SITE = Path("/home/cas/edge-site")
REPO = Path("/home/cas/edge-agent-ros")
RELEASE = SITE / "releases/cal-20261203-028ZLR/survey-hd-v2"
ARCHIVE = RELEASE / "rollback"
APP = "edge-agent-hardware"
SERVICES = ["agent", "console", "survey-session", "survey-providers"]
BRIDGE = "slam-gnss-bridge"
UPGRADE_TASK = "public-scan-20261203-01"
UPGRADE_OPERATION = "public-scan-20261203-01/upgrade"
CURRENT_LAYER = SITE / "compose.exploration-survey.yaml"
IMAGE_SLOT = ARCHIVE / "compose.backend-restored.json"
ORIGINAL_LAYER = ARCHIVE / "compose.exploration-survey.before-rollback.yaml"
PROGRESS = ARCHIVE / "backend-rollback.progress.json"
SAFE_STATES = {"BLOCKED", "PAUSED", "RECOVERY_REQUIRED", "SUCCEEDED", "CANCELED", "FAILED"}
AGENT_QUERY = """
import hashlib, json, sqlite3
from pathlib import Path
p=Path('/var/lib/edge-tasks/tasks.db')
immutable='&immutable=1' if not Path(str(p)+'-wal').exists() else ''
c=sqlite3.connect(f'file:{p}?mode=ro'+immutable,uri=True)
rows=c.execute('select id,state from tasks order by id').fetchall()
print(json.dumps({'digest':hashlib.sha256(json.dumps(rows).encode()).hexdigest(),'states':sorted(set(s for _,s in rows))}))
"""
PREVIOUS = {
    "survey-session": "edge-agent-ros/hardware:field-survey-before-hd-20261203",
    "survey-providers": "edge-agent-ros/hardware:field-survey-before-hd-20261203",
    "console": "edge-agent-ros/hardware:field-console-before-survey-20261203",
    "agent": "edge-agent-ros/hardware:field-agent-before-survey-20261203",
}


def run(*args):
    return subprocess.check_output(list(map(str, args)), text=True).strip()


def read_json(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def restore_file(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rollback-", delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(f.name, 0o644)
    os.replace(f.name, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def base_command(top):
    layers = [REPO / "compose.hardware.yaml", REPO / "compose/hardware-autonomy.yaml",
              SITE / "compose.site.yaml", SITE / "compose.calibration.yaml",
              SITE / "compose.exploration-bootstrap.yaml", SITE / "compose.exploration-motion.yaml",
              SITE / "compose.exploration-perception.yaml", top]
    base = ["docker", "compose", "--env-file", SITE / "site.env", "-p", APP]
    for layer in layers:
        base.extend(["-f", layer])
    return base


def previous_images():
    logs = (RELEASE / "stage.log").read_text()
    commits = re.findall(r"(?m)^sha256:[0-9a-f]{64}$", logs)
    if len(commits) != 1:
        raise ValueError("Cannot identify original live Survey container snapshot from the build receipt")
    expected = {"agent": read_json(ARCHIVE / "before.json")["agent"]["image"],
                "console": "sha256:37fe828eca0a73f39da3f5888b95067b961297bb561fdb0e7c1cef9cad30ea0b",
                "survey-session": commits[0], "survey-providers": commits[0]}
    for k, name in PREVIOUS.items():
        if run("docker", "image", "inspect", "--format", "{{.Id}}", name) != expected[k]:
            raise ValueError(f"Recovery image differs from the field snapshot: {k}")
    return expected


def catalog_changes():
    roots = {"runtime": REPO / "capabilities/hardware-autonomy/runtime",
             "skills": REPO / "plugins/skills", "tools": REPO / "plugins"}
    grants = RELEASE.parent / "exploration-bootstrap/commissioned-direct-tools.json"
    if read_json(grants) != {} or read_json(ARCHIVE / "prior-commissioned.json") != {}:
        raise ValueError("Commissioning has advanced beyond this stopped release")
    before = read_json(ARCHIVE / "catalog-before.json")
    manifest = read_json(RELEASE / "commissioned-v2.json")
    expected = {str(roots[k.split("/")[1]] / k.split("/")[2]) for k in manifest if k.startswith("catalog/")}
    if set(before) != expected:
        raise ValueError("Incomplete pre-install catalog snapshot")
    changes = []
    for key, original in before.items():
        path = Path(key)
        typ = next((typ for typ, root in roots.items() if path.parent == root), None)
        if not typ or path.suffix != ".json":
            raise ValueError(f"Unrecognized catalog path {key}")
        installed = RELEASE / "img/catalog" / typ / path.name
        if path.is_symlink() or digest(installed.read_bytes()) != manifest[f"catalog/{typ}/{path.name}"]:
            raise ValueError(f"Staged manifest or target differs from release: {key}")
        snapshot = ARCHIVE / "catalog" / typ / path.name
        old = snapshot.read_bytes() if original is not None else None
        if old is not None and digest(old) != original:
            raise ValueError(f"Invalid prior manifest {key}")
        current = path.read_bytes() if path.exists() else None
        if current == old:
            continue
        if current != installed.read_bytes():
            raise ValueError(f"Catalog entry changed after this release {key}")
        changes.append((path, old))
    return changes


def config_hashes(layer):
    return dict(line.split() for line in run(*base_command(layer), "config", "--hash", "*").splitlines())


def inspect_service(service):
    return json.loads(run("docker", "inspect", f"{APP}-{service}-1"))[0]


def verify_release_scope(source):
    # Limit rollback to this exact field release. A later owner may have added new
    # mounts or changed an Agent policy without changing its image tag.
    import yaml
    layer = yaml.safe_load(source.read_bytes())
    if set(layer) != {"services"} or set(layer["services"]) != {*SERVICES, BRIDGE}:
        raise ValueError("Current site overlay has other owners or top-level settings")
    members = layer["services"]
    candidate = "edge-agent-ros/hardware:field-survey-hd2-20261203"
    expected = {"image": candidate, "user": "1000:1000"}
    ros = {"ROS_HOME": "/tmp/ros-cas", "ROS_LOG_DIR": "/tmp/ros-cas/log"}
    site = "/run/edge-survey-site"
    if members["agent"] != {"environment": {"EDGE_SKILL_DIR": "/etc/edge/plugins/skills"}}:
        raise ValueError("Agent overlay changed after commissioning")
    if members["survey-providers"] != expected or members["survey-session"] != {
        **expected, "volumes": [f"{RELEASE / 'site'}:{site}:ro"], "environment": {
            **ros, "EDGE_SURVEY_CONFIG": site + "/site.json", "EDGE_CAMPUS_SITE_EXTENSION": "",
            "EDGE_SURVEY_CALIBRATION_ID": "", "EDGE_SURVEY_CALIBRATION_RECEIPT": site + "/verified-calibration.json",
            "EDGE_ODOM_FRAME": "explore_odom", "EDGE_SURVEY_BASE_FRAMES": "base_foot", "EDGE_AUTO_RELOCALIZE": "0",
            "EDGE_SURVEY_AUTONOMOUS_SKIP": "0", "EDGE_SURVEY_SCAN_FRAMES": "laser_link", "EDGE_HARDWARE_AUTONOMY_ACK": "1"}}:
        raise ValueError("Survey release settings changed")
    if members[BRIDGE] != {**expected, "environment": ros, "command": [
        "python3", "-B", "-m", "perception.slam_gnss_bridge", "--tracking-manifest",
        "/opt/edge/capabilities/hardware-autonomy/fast-livo2-vehicle.slam.json", "--external-scan-fusion",
        "--rtk-topic", "/rtk/gngga", "--navsatfix-topic", "/gps/fix", "--passthrough-scan-topic", "/scan", "--scan-out-topic", "/scan"]}:
        raise ValueError("GNSS bridge has advanced beyond 1.0.0")
    web = ("server/main.py", "server/exploration_mission.py", "web/index.html", "web/app.js",
           "web/map.js", "web/cockpit.js", "web/cockpit.css", "web/scan-map.js")
    hashes = read_json(RELEASE / "console-sha.json")
    if set(hashes) != set(web) or any(digest((RELEASE / "console" / k).read_bytes()) != hashes[k] for k in web):
        raise ValueError("Console sources differ from their activation receipt")
    mounts = [f"{RELEASE / 'console' / k}:/opt/edge/console/{k}:ro" for k in web]
    if members["console"] != {"image": PREVIOUS["console"], "volumes": mounts}:
        raise ValueError("Console overlay contains additional mounts or settings")
    if (RELEASE / "site/site.json").read_bytes() != (RELEASE / "public-scan-site.template.json").read_bytes():
        raise ValueError("Site geometry changed after the stopped commissioning snapshot")


def read_http(port, path):
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as response:
        return json.load(response)


def require_upgrade_lock():
    guard = read_http(8096, "/lock-status")
    if (not isinstance(guard, dict) or guard.get("locked") is not True
            or type(guard.get("unsettled_operations")) is not int or guard["unsettled_operations"] != 0
            or guard.get("task_id") != UPGRADE_TASK or guard.get("operation_id") != UPGRADE_OPERATION):
        raise ValueError("The original upgrade lock and zero unsettled operations must be verified")
    native = read_http(7070, "/api/status")
    takeover = native.get("takeover") if isinstance(native, dict) else None
    if not isinstance(takeover, dict) or takeover.get("estop") is not True:
        raise ValueError("Native emergency stop is not confirmed")


def initial_state():
    if read_http(8139, "/status")["tasks"] or read_http(8139, "/scan-session")["sessions"]:
        raise ValueError("A Survey task or scan session exists; reconcile this work separately")
    agent = json.loads(run("docker", "exec", APP + "-agent-1", "python3", "-c", AGENT_QUERY))
    if set(agent["states"]) - SAFE_STATES:
        raise ValueError("Agent owns unfinished execution")
    hashes = config_hashes(CURRENT_LAYER)
    ids = {}
    for k in [*SERVICES, BRIDGE]:
        v = inspect_service(k)
        labels = v["Config"]["Labels"]
        if (not v["State"]["Running"] or labels.get("com.docker.compose.project") != APP
                or labels.get("com.docker.compose.service") != k
                or labels.get("com.docker.compose.config-hash") != hashes[k]):
            raise ValueError(f"Running service and current release configuration differ: {k}")
        volumes = {"agent": ("task-state", "/var/lib/edge-tasks"), "survey-session": ("survey-state", "/var/lib/survey"),
                   "survey-providers": ("survey-maps", "/var/lib/edge-survey-maps")}
        if k in volumes:
            suffix, target = volumes[k]
            if not any(m["Type"] == "volume" and m["Name"] == APP + "_" + suffix and m["Destination"] == target for m in v["Mounts"]):
                raise ValueError(f"Cannot identify ledger or data mount for {k}")
        ids[k] = v["Id"]
    return {"phase": "prepared", "ids": ids, "agent": agent, "active_hashes": {k: hashes[k] for k in ids}}


def stopped_check(state, image):
    # Run a reader with both private volumes mounted read-only. Include committed WAL pages.
    survey_check = """
root=Path('/var/lib/survey')
ledger=root/'sessions.json'
if ledger.exists() and json.loads(ledger.read_bytes()):raise ValueError('Survey rows changed')
db=root/'scan_sessions.sqlite3'
immutable='&immutable=1' if not Path(str(db)+'-wal').exists() else ''
scans=sqlite3.connect(f'file:{db}?mode=ro'+immutable,uri=True)
if scans.execute('select count(*) from scans').fetchone()[0]:raise ValueError('Scan sessions changed')
"""
    cmd = ["docker", "run", "--rm", "--network", "none", "--read-only", "--entrypoint", "python3"]
    for volume, target in [("task-state", "/var/lib/edge-tasks"), ("survey-state", "/var/lib/survey")]:
        cmd += ["--mount", f"type=volume,src={APP}_{volume},dst={target},readonly,volume-nocopy"]
    if json.loads(run(*cmd, image, "-B", "-c", AGENT_QUERY + survey_check)) != state["agent"]:
        raise ValueError("Agent identity or states changed during handoff; owners remain stopped")


def persist(state, phase):
    state["phase"] = phase
    restore_file(PROGRESS, json.dumps(state, sort_keys=True).encode())


def restore(apply):
    require_upgrade_lock()
    previous = {s: {"image": i} for s, i in PREVIOUS.items()}
    previous[BRIDGE] = {"profiles": ["retired-strict-gnss"]}
    slot = json.dumps({"services": previous}).encode()
    previous_run = PROGRESS.exists()
    state = read_json(PROGRESS) if previous_run else {}
    current_bytes = CURRENT_LAYER.read_bytes()
    if previous_run:
        if digest(ORIGINAL_LAYER.read_bytes()) != state["original_layer_sha256"]:
            raise ValueError("Original site layer differs from the transaction receipt")
        allowed_layers = [ORIGINAL_LAYER.read_bytes()]
        if state["phase"] in {"restored_catalog", "completed"}:
            allowed_layers.append(slot)
        if current_bytes not in allowed_layers:
            raise ValueError("Site layer changed outside this rollback")
    if not previous_run:
        state = initial_state()
        state["original_layer_sha256"] = digest(current_bytes)
    if state["phase"] == "completed":
        if current_bytes != slot:
            raise ValueError("Previously rolled-back site layer has changed")
        print("Recorded backend rollback already completed; persistent site layer matches")
        return
    verify_release_scope(ORIGINAL_LAYER if previous_run else CURRENT_LAYER)
    expected_images = previous_images()
    changes = catalog_changes()
    if state["phase"] not in {"prepared", "quiesced", "restored_catalog"}:
        raise ValueError("Unknown rollback checkpoint")
    with tempfile.TemporaryDirectory() as staging:
        probe = Path(staging) / "restore.json"
        probe.write_bytes(slot)
        hashes = config_hashes(probe)
    target_hashes = {k: hashes[k] for k in SERVICES}
    if BRIDGE in hashes:
        raise ValueError("The retired GNSS bridge would start under active Compose profiles")
    if state.setdefault("target_hashes", target_hashes) != target_hashes:
        raise ValueError("Prior configuration changed during rollback")
    print("Image and catalog evidence verified. Changes:", len(changes), "Phase:", state["phase"])
    if not apply:
        return
    if not previous_run:
        require_upgrade_lock()
        restore_file(ORIGINAL_LAYER, current_bytes)
        persist(state, "prepared")
    if state["phase"] == "prepared":
        current = config_hashes(CURRENT_LAYER)
        if any(current[k] != v for k, v in state["active_hashes"].items()):
            raise ValueError("Release configuration changed since rollback was admitted")
        for k, owner in state["ids"].items():
            if inspect_service(k)["Id"] != owner:
                raise ValueError(f"Owner replaced during maintenance: {k}")
        require_upgrade_lock()
        run("docker", "stop", *state["ids"].values())
        require_upgrade_lock()
        stopped_check(state, expected_images["agent"])
        persist(state, "quiesced")
    if state["phase"] == "quiesced":
        require_upgrade_lock()
        for k, owner in state["ids"].items():
            v = inspect_service(k)
            if v["Id"] != owner or v["State"]["Running"]:
                raise ValueError(f"Stopped owner changed during maintenance: {k}")
        for path, old in catalog_changes():
            if old is None:
                path.unlink()
            else:
                restore_file(path, old)
        restore_file(IMAGE_SLOT, slot)
        persist(state, "restored_catalog")
    if catalog_changes() or IMAGE_SLOT.read_bytes() != slot:
        raise ValueError("Restored catalog or recovery layer changed")
    require_upgrade_lock()
    if CURRENT_LAYER.read_bytes() == ORIGINAL_LAYER.read_bytes():
        restore_file(CURRENT_LAYER, slot)
    restored_hashes = config_hashes(CURRENT_LAYER)
    if (CURRENT_LAYER.read_bytes() != slot or BRIDGE in restored_hashes
            or any(restored_hashes[k] != target_hashes[k] for k in SERVICES)):
        raise ValueError("Persistent site overlay differs from the reconfirmed recovery layer")
    for k, owner in state["ids"].items():
        if not run("docker", "ps", "-a", "--filter", f"name=^/{APP}-{k}-1$", "--format", "{{.ID}}"):
            if k == BRIDGE:
                raise ValueError("Stopped GNSS owner disappeared")
            continue  # Previous compose up can be interrupted after removing a stopped owner.
        v = inspect_service(k)
        expected = k in SERVICES and v["Image"] == expected_images[k] and v["Config"]["Labels"].get("com.docker.compose.config-hash") == target_hashes[k]
        if not expected and (v["Id"] != owner or v["State"]["Running"]):
            raise ValueError(f"Unexpected service incarnation during recovery: {k}")
    require_upgrade_lock()
    run(*base_command(CURRENT_LAYER), "up", "-d", "--no-deps", *SERVICES)
    deadline = time.monotonic() + 30
    while True:
        try:
            if read_http(8138, "/health").get("status") != "ok" or read_http(8139, "/status")["tasks"]:
                raise ValueError("Prior Survey service health differs")
            read_http(8090, "/agent/skills")
            read_http(8765, "/api/calibration-workbench")
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.5)
    for k in SERVICES:
        v = inspect_service(k)
        if v["Image"] != expected_images[k] or not v["State"]["Running"]:
            raise ValueError(f"Prior image did not start: {k}")
    if inspect_service(BRIDGE)["State"]["Running"]:
        raise ValueError("GNSS bridge restarted unexpectedly")
    if json.loads(run("docker", "exec", APP + "-agent-1", "python3", "-c", AGENT_QUERY)) != state["agent"]:
        raise ValueError("Agent ledger differs after restart; retain rollback evidence for reconciliation")
    persist(state, "completed")
    print("Prior backend is running. Original map and ledger data volumes retained.")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--apply"]):
        raise SystemExit("Usage: python3 rollback-backend.py [--apply]")
    if "--apply" in sys.argv:
        import fcntl
        require_upgrade_lock()
        with (ARCHIVE / "backend-rollback.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            restore(True)
    else:
        restore(False)
