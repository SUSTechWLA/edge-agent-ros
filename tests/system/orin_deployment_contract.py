"""Render the shipped Orin entry point on a fixture site; use a stub Docker CLI for lifecycle commands."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


def shell():
    if os.name == "nt":
        git = Path(shutil.which("git") or "git").resolve()
        bundled = git.parents[1] / "bin/sh.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which("sh") or "sh"


class OrinDeploymentContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        volume_env = {"state": "EDGE_CORE_STATE_VOLUME", "task-state": "EDGE_TASK_STATE_VOLUME",
                      "survey-maps": "EDGE_SURVEY_MAP_VOLUME", "survey-state": "EDGE_SURVEY_STATE_VOLUME",
                      "model-journal": "EDGE_MODEL_JOURNAL_VOLUME", "calibration-state": "EDGE_CALIBRATION_STATE_VOLUME"}
        self.volumes = {role: "original-" + role for role in volume_env}
        self.env = dict(os.environ, EDGE_HARDWARE_IMAGE="site-fixture:arm64", EDGE_REVISION="fixture-source",
                        EDGE_SURVEY_CALIBRATION_ID="calibration-r1", EDGE_HARDWARE_AUTONOMY_ACK="0",
                        EDGE_SURVEY_SITE_DIR=".", EDGE_HARDWARE_AUTONOMY_DIR="./capabilities/hardware-autonomy",
                        EDGE_MODEL_ROUTES_DIR=".", EDGE_PLUGINS_DIR="./plugins", EDGE_DISABLE_INPROCESS_PROVIDERS="1",
                        EDGE_DISABLE_BINARY_GRID="1", MSYS2_ARG_CONV_EXCL="*")
        self.env.update({name: self.volumes[role] for role, name in volume_env.items()})

    def robot(self, *args, **overrides):
        return subprocess.run([shell(), "scripts/robot.sh", "orin", *args], cwd=ROOT,
                              env={**self.env, **overrides}, capture_output=True, text=True, encoding="utf-8")

    def test_real_compose_standalone_and_handover(self):
        result = self.robot("config", "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("does not verify a fresh visual facility observation", result.stderr)
        config = json.loads(result.stdout)
        self.assertEqual(set(config["services"]), {"realtime", "control-plane"})
        self.assertEqual(set(config["volumes"]), set(self.volumes))
        for role, actual in self.volumes.items():
            self.assertEqual(config["volumes"][role]["name"], actual)
            self.assertTrue(config["volumes"][role]["external"])
        rt = config["services"]["realtime"]
        cp = config["services"]["control-plane"]
        self.assertIn("--no-perception", rt["command"])
        self.assertIn("--no-bridge", rt["command"])
        self.assertEqual(cp["environment"]["EDGE_HARDWARE_AUTONOMY_ACK"], "0")
        for flag in ("EDGE_DISABLE_INPROCESS_PROVIDERS", "EDGE_DISABLE_BINARY_GRID"):
            self.assertEqual(cp["environment"][flag], "1")
        for service in (rt, cp):
            self.assertEqual(service["image"], self.env["EDGE_HARDWARE_IMAGE"])
            self.assertEqual(service["network_mode"], "host")
        missing = self.robot("config", "--quiet", EDGE_TASK_STATE_VOLUME="")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("EDGE_TASK_STATE_VOLUME", missing.stderr)

    def test_start_requires_ack_matching_source_and_arm64_and_stop_retains_volumes(self):
        # Lifecycle paths only see this isolated stub. No up/stop reaches the Docker engine.
        stub = Path(self.tmp.name) / "docker"
        stub.write_text("""#!/bin/sh
case "$1" in
  image)
    case "$*" in
      *Architecture*) echo "$TEST_PLATFORM" ;;
      *RepoDigests*) echo "$TEST_DIGESTS" ;;
      *) echo "$TEST_REVISION" ;;
    esac ;;
  compose) echo "$*" ;;
  *) exit 99 ;;
esac
""", encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        digest = "sha256:" + "a" * 64
        self.env.update(PATH=self.tmp.name + os.pathsep + self.env["PATH"],
                        TEST_PLATFORM="linux/arm64", TEST_REVISION=self.env["EDGE_REVISION"],
                        TEST_DIGESTS=f"{digest} site-fixture@{digest}")
        cases = [({}, "EDGE_HARDWARE_AUTONOMY_ACK"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "TEST_REVISION": "old"}, "revision mismatch"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "TEST_PLATFORM": "linux/amd64"}, "linux/arm64"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "EDGE_HARDWARE_IMAGE_DIGEST": "sha256:" + "b" * 64}, "digest mismatch"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "EDGE_USE_CPP_SUPERVISOR": "1"}, "C++ Supervisor"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "EDGE_AGENT_MODE": "cpp_supervisor"}, "entity_binding")]
        for overrides, reason in cases:
            refused = self.robot("start", **overrides)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn(reason, refused.stderr)
            self.assertNotIn("up -d", refused.stdout)
        started = self.robot("start", EDGE_HARDWARE_AUTONOMY_ACK="1", EDGE_HARDWARE_IMAGE_DIGEST=digest)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(started.stdout.strip(), "compose --project-directory . -f compose/orin-nx-embedded.yaml up -d")
        stopped = self.robot("stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertEqual(stopped.stdout.strip(), "compose --project-directory . -f compose/orin-nx-embedded.yaml stop")

        # Preflight reports machine-readable audit JSON and enforces the exact same guards.
        pre_fail = self.robot("preflight", EDGE_USE_CPP_SUPERVISOR="1", EDGE_HARDWARE_AUTONOMY_ACK="1")
        self.assertNotEqual(pre_fail.returncode, 0)
        self.assertIn("C++ Supervisor", pre_fail.stderr)
        pre_ok = self.robot("preflight", EDGE_HARDWARE_AUTONOMY_ACK="1", EDGE_HARDWARE_IMAGE_DIGEST=digest)
        self.assertEqual(pre_ok.returncode, 0, pre_ok.stderr)
        # Note: stub docker compose echoes its args on line 1; preflight JSON is the last line.
        audit = json.loads(pre_ok.stdout.strip().splitlines()[-1])
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["platform"], "linux/arm64")
        self.assertTrue(audit["digest_checked"])
        self.assertTrue(audit["entity_binding_supported"])
        self.assertEqual(audit["agent_entrypoint"], "scripts/embedded_control_plane.py")

    def test_restart_volume_reconciliation_reads_original_task_map_and_prevents_duplicate_dispatch(self):
        """P1-1b: Reopening persisted task-state + survey-maps + survey-state reconciles by operation_id with zero duplicate dispatch."""
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from agent.kernel.ledger import Journal
        from exploration.survey_providers import MapStore
        from exploration.survey_semantic import assess_scene_graph
        from exploration.survey_session import Survey
        import hashlib

        vol_root = Path(self.tmp.name) / "volumes"
        task_vol = vol_root / "task-state"
        map_vol = vol_root / "survey-maps"
        survey_vol = vol_root / "survey-state"
        for d in (task_vol, map_vol, survey_vol):
            d.mkdir(parents=True, exist_ok=True)

        # 1. Publish a real confirmed known map into survey-maps volume.
        store = MapStore(map_vol)
        grid = {"frame": "odom", "resolution": 0.5, "origin": [-5.0, -5.0, 0.0], "width": 20, "height": 20, "cells": [0] * 400}
        ev1 = hashlib.sha256(b"orin-restart-fh02-view-1").hexdigest()
        ev2 = hashlib.sha256(b"orin-restart-fh02-view-2").hexdigest()
        img1 = hashlib.sha256(b"orin-restart-img-1").hexdigest()
        img2 = hashlib.sha256(b"orin-restart-img-2").hexdigest()
        assessed = assess_scene_graph({
            "map_id": "site-campus",
            "frame": "odom",
            "grid": grid,
            "footprint_radius": 0.22,
            "pose": [0.0, 0.0],
            "observations": [
                {"label": "消防栓", "category": "fire_hydrant", "ocr_text": "FH-02", "frame": "odom",
                 "point": [2.0, 1.0], "pose": [0.5, 1.0, 0.0], "confidence": 0.92, "stamp_s": 10.0,
                 "source_id": "camera", "source_kind": "offline_facility_ocr",
                 "evidence_ref": ev1, "image_sha256": img1},
                {"label": "消防栓", "category": "fire_hydrant", "ocr_text": "FH-02", "frame": "odom",
                 "point": [2.02, 1.01], "pose": [0.8, 0.4, 0.35], "confidence": 0.94, "stamp_s": 11.0,
                 "source_id": "camera", "source_kind": "offline_facility_ocr",
                 "evidence_ref": ev2, "image_sha256": img2},
            ],
        })
        confirmed = [row for row in assessed["candidates"] if row.get("state") == "confirmed"]
        self.assertEqual(len(confirmed), 1)
        entity_id = confirmed[0]["entity_id"]
        published = store.publish({
            "map_id": "site-campus",
            "operation_id": "publish-site-campus-r1",
            "robot_id": "lingao-orin-nx",
            "calibration_id": "calibration-r1",
            "stamp_ns": 10000000000,
            "state": "published",
            "reason": "field_release",
            "grid": grid,
            "semantic": confirmed,
        })
        map_ref = published["map_ref"]
        binding = {
            "entity_id": entity_id,
            "label": "消防栓",
            "map_id": map_ref["id"],
            "map_revision": map_ref["revision"],
        }

        # 2. Create task with structured entity_binding and persist an active operation in Survey ledger.
        j1 = Journal(task_vol)
        try:
            created = j1.create("nav-restart-01", "前往消防栓", entity_binding=binding)
            self.assertEqual(created["entity_binding"], binding)
        finally:
            j1.db.close()
            j1.owner.close()

        s1 = Survey(None, {}, survey_vol / "sessions.json", None, None)
        s1.rows["nav-restart-01"] = {
            "id": "nav-restart-01",
            "task_id": "nav-restart-01",
            "text": "前往消防栓",
            "operation_id": "nav-restart-01/step/1",
            "motion_operation_id": "nav-restart-01/step/1/leg/1",
            "kind": "navigate",
            "status": "RUNNING",
            "phase": "MOVING",
            "entity_binding": binding,
            "map_ref": map_ref,
            "dispatch_count": 1,
        }
        s1.save()
        if s1._wal_store:
            s1._wal_store.close()

        # 3. Simulate container restart / rollback reopening the exact same external volumes.
        store2 = MapStore(map_vol)
        loaded_map = store2.load({"map_id": "site-campus", "revision": map_ref["revision"]})
        self.assertEqual(loaded_map["map_ref"]["revision"], map_ref["revision"])
        self.assertEqual(loaded_map["semantic"][0]["entity_id"], entity_id)

        # Re-publishing the exact same operation_id + map payload is idempotent (no duplicate revision).
        republished = store2.publish({
            "map_id": "site-campus",
            "operation_id": "publish-site-campus-r1",
            "robot_id": "lingao-orin-nx",
            "calibration_id": "calibration-r1",
            "stamp_ns": 10000000000,
            "state": "published",
            "reason": "field_release",
            "grid": grid,
            "semantic": confirmed,
        })
        self.assertEqual(republished["map_ref"]["revision"], map_ref["revision"])

        j2 = Journal(task_vol)
        try:
            replayed = j2.create("nav-restart-01", "前往消防栓", entity_binding=binding)
            self.assertEqual(replayed["id"], "nav-restart-01")
            self.assertEqual(replayed["entity_binding"], binding)
            self.assertEqual(j2.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
        finally:
            j2.db.close()
            j2.owner.close()

        s2 = Survey(None, {}, survey_vol / "sessions.json", None, None)
        try:
            code, status_payload = s2.read_status("nav-restart-01")
            self.assertEqual(code, 200)
            mission = status_payload["mission"]
            self.assertEqual(mission["operation_id"], "nav-restart-01/step/1")
            self.assertEqual(mission["motion_operation_id"], "nav-restart-01/step/1/leg/1")
            self.assertEqual(mission["entity_binding"], binding)
            self.assertEqual(mission["dispatch_count"], 1)
        finally:
            if s2._wal_store:
                s2._wal_store.close()


if __name__ == "__main__":
    unittest.main()
