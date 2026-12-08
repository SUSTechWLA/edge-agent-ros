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
      *) echo "$TEST_REVISION" ;;
    esac ;;
  compose) echo "$*" ;;
  *) exit 99 ;;
esac
""", encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        self.env.update(PATH=self.tmp.name + os.pathsep + self.env["PATH"],
                        TEST_PLATFORM="linux/arm64", TEST_REVISION=self.env["EDGE_REVISION"])
        cases = [({}, "EDGE_HARDWARE_AUTONOMY_ACK"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "TEST_REVISION": "old"}, "revision mismatch"),
                 ({"EDGE_HARDWARE_AUTONOMY_ACK": "1", "TEST_PLATFORM": "linux/amd64"}, "linux/arm64")]
        for overrides, reason in cases:
            refused = self.robot("start", **overrides)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn(reason, refused.stderr)
            self.assertNotIn("up -d", refused.stdout)
        started = self.robot("start", EDGE_HARDWARE_AUTONOMY_ACK="1")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(started.stdout.strip(), "compose --project-directory . -f compose/orin-nx-embedded.yaml up -d")
        stopped = self.robot("stop")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertEqual(stopped.stdout.strip(), "compose --project-directory . -f compose/orin-nx-embedded.yaml stop")


if __name__ == "__main__":
    unittest.main()
