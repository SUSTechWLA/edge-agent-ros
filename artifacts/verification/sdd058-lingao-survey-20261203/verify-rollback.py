"""Run synthetic rollback fault cases and a local, network-isolated Compose probe."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from uuid import uuid4


DIRECTORY = Path(__file__).resolve().parent
SOURCE = DIRECTORY / "rollback-backend.py"
LOCK = {"locked": True, "task_id": "public-scan-20261203-01",
        "operation_id": "public-scan-20261203-01/upgrade", "unsettled_operations": 0}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def load_rollback():
    spec = importlib.util.spec_from_file_location("field_rollback", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def transaction_case(module, root, scenario):
    release = root / "release"
    archive = release / "rollback"
    repo = root / "repo"
    layer = root / "site.yaml"
    layer.write_bytes(b"candidate")
    progress = archive / "progress.json"
    backup = archive / "original.yaml"
    entry = "catalog/tools/fixture.json"
    live = repo / "plugins/fixture.json"
    old = {"version": "1"}
    new = {"version": "2"}
    save(release / "img" / entry, new)
    save(archive / entry, old)
    save(live, {"version": "third-party"} if scenario == "catalog_changed" else new)
    save(root / "exploration-bootstrap/commissioned-direct-tools.json", {})
    save(archive / "prior-commissioned.json", {})
    save(release / "commissioned-v2.json", {entry: module.digest((release / "img" / entry).read_bytes())})
    save(archive / "catalog-before.json", {str(live): module.digest((archive / entry).read_bytes())})

    names = [*module.SERVICES, module.BRIDGE]
    original = {key: "original-" + key for key in names}
    ids = original.copy()
    expected_images = {key: "prior-image-" + key for key in module.SERVICES}
    running = dict.fromkeys(names, True)
    hashes = {key: "candidate-" + key for key in names}
    ledger = {"digest": "synthetic-task-digest", "states": ["PAUSED", "SUCCEEDED"]}
    calls = []
    failures = []
    inspected_for_restart = set()
    lock_checks = []

    def config_hashes(path):
        if Path(path).read_bytes() == b"candidate":
            return {key: "candidate-" + key for key in names}
        return {key: "prior-" + key for key in module.SERVICES}

    def initial_state():
        return {"phase": "prepared", "ids": original.copy(), "agent": ledger.copy(),
                "active_hashes": hashes.copy()}

    def inspect(key):
        image = expected_images[key] if ids[key].startswith("restored-") else "synthetic-candidate"
        return {"Id": ids[key], "State": {"Running": running[key]}, "Image": image,
                "Config": {"Labels": {"com.docker.compose.config-hash": hashes[key]}}}

    def stopped_check(state, _image):
        check(not any(running.values()) and state["agent"] == ledger, "owners or ledger differ")
        if scenario == "interrupted_after_stop" and not failures:
            failures.append("read-only reconciliation interrupted")
            raise OSError(failures[-1])

    def read_http(port, path):
        if (port, path) == (8096, "/lock-status"):
            lock_checks.append("software")
            if scenario == "software_unlocked":
                return {**LOCK, "locked": False}
            if scenario == "unsettled_after_stop" and "stop" in calls:
                return {**LOCK, "unsettled_operations": 1}
            return LOCK.copy()
        if (port, path) == (7070, "/api/status"):
            lock_checks.append("native")
            dropped = scenario == "native_estop_off_before_up" and inspected_for_restart == set(names)
            return {"takeover": {"estop": not dropped}}
        if (port, path) in {(8138, "/health"), (8139, "/status"), (8090, "/agent/skills"), (8765, "/api/calibration-workbench")}:
            return {"status": "ok", "tasks": []}
        raise AssertionError(f"unexpected URL {port} {path}")

    def run(*command):
        if command[:2] == ("docker", "stop"):
            check(set(command[2:]) == set(original.values()), "stop targeted unexpected containers")
            running.update(dict.fromkeys(names, False))
            calls.append("stop")
            return ""
        if command[:2] == ("docker", "ps"):
            key = next(name for name in names if f"-{name}-1$" in command[4])
            inspected_for_restart.add(key)
            return "present" if key in ids else ""
        if "up" in command:
            check(command[command.index("up"):] == ("up", "-d", "--no-deps", *module.SERVICES),
                  "compose services or dependency policy changed")
            calls.append("up")
            for key in module.SERVICES:
                ids[key] = "restored-" + key
                hashes[key] = "prior-" + key
                running[key] = True
            if scenario == "partial_recreate" and not failures:
                ids.pop("survey-providers")
                running["survey-providers"] = False
                failures.append("compose lost a stopped owner")
                raise OSError(failures[-1])
            return ""
        if command[:2] == ("docker", "exec"):
            return json.dumps(ledger)
        raise AssertionError(f"unexpected command {command[:3]}")

    with patch.multiple(module, RELEASE=release, ARCHIVE=archive, REPO=repo, CURRENT_LAYER=layer,
                        IMAGE_SLOT=archive / "restored.json", ORIGINAL_LAYER=backup, PROGRESS=progress,
                        initial_state=initial_state, config_hashes=config_hashes, previous_images=lambda: expected_images,
                        inspect_service=inspect, stopped_check=stopped_check, run=run, verify_release_scope=lambda _: None,
                        read_http=read_http):
        if scenario in {"software_unlocked", "unsettled_after_stop", "native_estop_off_before_up"}:
            for attempt in range(2):
                before_attempt = list(calls)
                try:
                    module.restore(True)
                except ValueError as exc:
                    expected = "Native emergency stop" if scenario == "native_estop_off_before_up" else "original upgrade lock"
                    check(expected in str(exc), "refused for unexpected reason")
                else:
                    raise AssertionError("proceeded despite missing maintenance interlock")
                if attempt:
                    check(calls == before_attempt, "resume issued an operation after losing the lock")
            phase = json.loads(progress.read_bytes())["phase"] if progress.exists() else None
            expected_phase = {"software_unlocked": None, "unsettled_after_stop": "prepared",
                              "native_estop_off_before_up": "restored_catalog"}[scenario]
            check(phase == expected_phase and calls.count("up") == 0, "wrong refusal boundary")
            expected_stops = 0 if scenario == "software_unlocked" else 1
            check(calls.count("stop") == expected_stops, "unexpected stop operation")
            if phase != "restored_catalog":
                check(json.loads(live.read_bytes()) == new and layer.read_bytes() == b"candidate",
                      "catalog or overlay changed despite early refusal")
            return {"scenario": scenario, "result": "passed", "outcome": "refused",
                    "phase": phase, "stop_calls": expected_stops, "up_calls": 0,
                    "retry_additional_operations": 0, "software_lock_reads": lock_checks.count("software"),
                    "native_estop_reads": lock_checks.count("native")}
        if scenario == "catalog_changed":
            try:
                module.restore(True)
            except ValueError as exc:
                check("Catalog entry changed after this release" in str(exc), "different cause of refusal")
            else:
                raise AssertionError("accepted modified catalog")
            check(not calls and not progress.exists() and layer.read_bytes() == b"candidate"
                  and json.loads(live.read_bytes()) == {"version": "third-party"}, "refusal changed state")
            return {"scenario": scenario, "result": "passed", "outcome": "refused before stopping owners",
                    "stop_calls": 0, "up_calls": 0, "foreign_manifest_preserved": True}
        if scenario != "normal":
            try:
                module.restore(True)
            except OSError as exc:
                check(failures and str(exc) == failures[-1], "unexpected interruption")
            else:
                raise AssertionError("injected failure was not reached")
        module.restore(True)
        before_repeat = list(calls)
        module.restore(True)
        check(before_repeat == calls, "completed replay issued another service operation")

    check(json.loads(progress.read_bytes())["phase"] == "completed", "incomplete transaction")
    check(json.loads(live.read_bytes()) == old and backup.read_bytes() == b"candidate", "wrong catalog or backup")
    check(json.loads(layer.read_bytes())["services"][module.BRIDGE] == {"profiles": ["retired-strict-gnss"]},
          "persistent site layer did not retire GNSS")
    check(not running[module.BRIDGE] and all(running[key] for key in module.SERVICES), "incorrect services")
    return {"scenario": scenario, "result": "passed", "injected_failure": failures or None,
            "final_phase": "completed", "stop_calls": calls.count("stop"), "up_calls": calls.count("up"),
            "completed_replay_additional_operations": 0, "prior_manifest_restored": True,
            "site_overlay_persisted": True, "gnss_running": False,
            "software_lock_reads": lock_checks.count("software"), "native_estop_reads": lock_checks.count("native")}


def malformed_lock_cases(module):
    good_native = {"takeover": {"estop": True}}
    cases = {"wrong_task": ({**LOCK, "task_id": "another-task"}, good_native),
             "suffix_only_operation": ({**LOCK, "operation_id": "/upgrade"}, good_native),
             "boolean_unsettled_count": ({**LOCK, "unsettled_operations": False}, good_native),
             "missing_unsettled_count": ({k: v for k, v in LOCK.items() if k != "unsettled_operations"}, good_native),
             "missing_native_estop": (LOCK, {"takeover": {}}),
             "software_unreachable": (OSError("offline"), good_native),
             "native_unreachable": (LOCK, OSError("offline"))}
    for name, (software, native) in cases.items():
        def read(port, path):
            payload = {(8096, "/lock-status"): software, (7070, "/api/status"): native}[(port, path)]
            if isinstance(payload, Exception):
                raise payload
            return payload
        with patch.object(module, "read_http", read):
            try:
                module.require_upgrade_lock()
            except (ValueError, OSError):
                continue
            raise AssertionError(f"unsafe lock response admitted: {name}")
    return list(cases)


def compose_probe(root, image):
    env = os.environ.copy()
    env.pop("COMPOSE_PROFILES", None)

    def docker(*args):
        return subprocess.check_output(["docker", *map(str, args)], text=True, env=env).strip()

    # Refuse remote Docker contexts as well as DOCKER_HOST overrides.
    context = docker("context", "show")
    endpoint = docker("context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}")
    for address in (endpoint, env.get("DOCKER_HOST") or endpoint):
        check(address.startswith(("unix://", "npipe://")), "local Docker socket required")
    image_id = docker("image", "inspect", "--format", "{{.Id}}", image)
    check(image_id.startswith("sha256:"), "local probe image required")
    project = "sdd058-rollback-proof-" + uuid4().hex[:10]
    source = root / "compose.json"
    service = {"image": image, "pull_policy": "never", "network_mode": "none", "read_only": True,
               "cap_drop": ["ALL"], "entrypoint": ["/bin/sleep"], "command": ["60"]}
    save(source, {"services": {"probe": service, "retired": {**service, "profiles": ["retired-strict-gnss"]}}})
    base = ("compose", "-p", project, "-f", str(source))
    hashes = dict(row.split() for row in docker(*base, "config", "--hash", "*").splitlines())
    effective = docker(*base, "config", "--services").splitlines()
    check(effective == ["probe"] and set(hashes) == {"probe"}, "retired profile enabled")
    try:
        docker(*base, "up", "-d", "--no-deps", "probe")
        container = docker(*base, "ps", "-q", "probe")
        label = docker("inspect", "--format", '{{index .Config.Labels "com.docker.compose.config-hash"}}', container)
        network = docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", container)
        check(label == hashes["probe"] and network == "none", "running container differs")
        launched = docker("ps", "-a", "--filter", "label=com.docker.compose.project=" + project,
                          "--format", '{{.Label "com.docker.compose.service"}}').splitlines()
        check(launched == ["probe"], "retired container present")
    finally:
        docker(*base, "down", "--timeout", "2")
    check(not docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + project), "cleanup incomplete")
    return {"result": "passed", "compose_version": docker("compose", "version", "--short"), "image_id": image_id,
            "config_sha256": hashes["probe"], "running_container_label": label,
            "network_mode": network, "default_profile_services": effective, "created_services": launched,
            "retired_profile": "retired-strict-gnss", "remaining_test_containers": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="edge-agent-ros:readonly-cal-station", help="Existing local image with /bin/sleep")
    parser.add_argument("--output", type=Path, default=DIRECTORY / "rollback-local-verification.json")
    args = parser.parse_args()
    module = load_rollback()
    scenarios = []
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for scenario in ("normal", "interrupted_after_stop", "partial_recreate", "catalog_changed",
                         "software_unlocked", "unsettled_after_stop", "native_estop_off_before_up"):
            work = root / scenario
            work.mkdir()
            scenarios.append(transaction_case(module, work, scenario))
        compose = compose_probe(root, args.image)
    save(args.output, {"schema_version": 1, "verified_at": datetime.now(timezone.utc).isoformat(),
                       "scope": "Local synthetic rollback transactions and an isolated local Docker Compose probe.",
                       "robot_contacted": False, "field_rollback_executed": False,
                       "rollback_script_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
                       "verifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                       "rerun_windows": "scripts/project-python.ps1 artifacts/verification/sdd058-lingao-survey-20261203/verify-rollback.py",
                       "transaction_evidence": "Real restore, catalog digest comparisons, file replacements and checkpoints run in temporary directories. Docker ownership, HTTP, image lookup and task ledger readings are synthetic.",
                       "transactions": scenarios, "malformed_or_offline_owner_responses_refused": malformed_lock_cases(module),
                       "physical_standstill_witness": "Requires independent on-site observation.",
                       "lock_identity_source": "Expected full ID from the field handover. The original board receipt has not been re-read.",
                       "local_docker": compose})
    print(f"{len(scenarios)} rollback cases and local Docker checks passed")


if __name__ == "__main__":
    main()
