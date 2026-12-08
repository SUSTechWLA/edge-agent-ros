"""SDD-041. Exercise the release procedure on an isolated Git repository."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import package_robot, release_robot


class Release(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        mocked = patch.object(release_robot, "ROOT", self.repo)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.git("init", "-q", "-b", "source")
        self.git("config","user.email","test@localhost")
        self.git("config","user.name","release-test")
        for name in ("deploy/robot/README.md","compose.hardware.yaml","scripts/robot.sh","calibration/factory.py",
                     "exploration/frontier.py", "docs/research.md", "agent/test_old.py", "exploration/ros_sim.py"):
            self.write(name,"test")
        self.commit()

    def git(self,*args):
        return subprocess.check_output(["git",*args],cwd=self.repo).decode().strip()

    def write(self,name,data):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf8")

    def commit(self):
        self.git("add",".")
        self.git("commit","-qm","fixture")

    def test_exact_source_and_lineage(self):
        source = self.git("rev-parse","HEAD")
        self.write("agent/local-token", "untracked")
        a = release_robot.publish(source)
        (self.repo/"agent/local-token").unlink()
        self.assertEqual(self.git("show",a+":ROBOT_SOURCE"),source)
        self.assertEqual(self.git("rev-list","--count",a),"1")
        self.assertEqual(set(release_robot.entries(a)),{"ROBOT_SOURCE","README.md","compose.hardware.yaml",
                         "scripts/robot.sh","calibration/factory.py","exploration/frontier.py"})
        self.assertEqual(release_robot.publish(source),a)
        self.write("docs/research.md","new experiments")
        self.commit()
        doc_release = release_robot.publish("HEAD")
        self.assertEqual(self.git("rev-parse", doc_release+"^"),a)
        self.assertEqual(self.git("show",doc_release+":ROBOT_SOURCE"),self.git("rev-parse","HEAD"))
        self.assertEqual(self.git("diff","--name-only",a,doc_release),"ROBOT_SOURCE")
        self.assertEqual(release_robot.publish("HEAD"),doc_release)
        self.write("exploration/frontier.py","new implementation")
        self.commit()
        b = release_robot.publish("HEAD")
        self.assertEqual(self.git("rev-parse",b+"^"),doc_release)
        with self.assertRaisesRegex(ValueError,"diverged"):
            release_robot.publish(source)
        self.assertEqual(self.git("branch","--show-current"),"source")

    def test_legacy_migration_and_kit_guide(self):
        source = self.git("rev-parse","HEAD")
        legacy_entries = release_robot.projection(source, legacy=True)
        self.assertIn("README.md", legacy_entries)
        # Construct a v1 commit with its original message and the source's guide.
        self.git("switch", "--orphan", "deploy/robot")
        for name, (_, oid) in legacy_entries.items():
            self.write(name, self.git("cat-file", "blob", oid))
        self.write("ROBOT_SOURCE", source+"\n")
        self.git("add", ".")
        tree = self.git("write-tree")
        self.git("commit", "-qm", "build(robot): deploy runtime from "+source, "-m", "Robot-Tree: "+tree)
        old = self.git("rev-parse","HEAD")
        self.git("switch", "source")
        self.assertTrue(release_robot.legacy_format(old, source))
        v2_entries = release_robot.projection(source, fmt="v2")
        self.assertNotIn("README.md", v2_entries)
        new = release_robot.publish(source)
        self.assertEqual(self.git("rev-parse",new+"^"),old)
        self.assertFalse(release_robot.legacy_format(new, source))
        self.assertEqual(release_robot.projection_format(new, source), "v3")
        self.assertIn("README.md", release_robot.entries(new))
        self.assertEqual(self.git("show",new+":README.md"),"test")
        self.write("deploy/robot/README.md", "later guide")
        with tempfile.TemporaryDirectory() as folder, patch.object(package_robot,"ROOT",self.repo):
            extracted = Path(folder)
            self.assertEqual(package_robot.field_guide(extracted,source), b"test")
            (extracted/"README.md").write_bytes(b"archived guide")
            self.assertEqual(package_robot.field_guide(extracted,source), b"archived guide")

    def test_modified_branch_and_secrets_rejected(self):
        a = release_robot.publish("HEAD")
        self.git("checkout","-q","deploy/robot")
        self.write("README.md","local edit")
        self.commit()
        self.git("checkout","-q","source")
        with self.assertRaisesRegex(ValueError,"independent"):
            release_robot.publish("HEAD")
        self.write("agent/.env.local","fake")
        self.commit()
        with self.assertRaisesRegex(ValueError,"unexpected runtime"):
            release_robot.projection("HEAD")

    def test_site_profiles_and_physical_bench_are_projected_without_station_fixtures(self):
        shipped={"agent/kernel/ledger.py","edge_contracts/__init__.py","edge_contracts/descriptor.py","compose/soft-runtime.yaml","compose/soft-runtime-hardware.yaml","compose/physical-camera.yaml",
                 "scripts/prepare_physical_camera.py","scripts/prepare_soft_pilots.py","scripts/robot-plugins.sh","scripts/check_board_plugins.py",
                 "capabilities/soft-pilots/pack.json","capabilities/camera/pack.json","profiles/bench.json",
                 "profiles/bench-camera.json","profiles/observe.json","agent/site_pack.py"}
        shipped.update({"deploy/robot/map-inputs/.gitkeep","src/edge_core/CMakeLists.txt","console/web/index.html"})
        shipped.update({"agent/kernel/task_facts.py","agent/facts_server.py","edge_contracts/conformance.py",
                        "scripts/calibration_station.py","compose/calibration-hardware.yaml",
                        "compose/calibration-board.yaml","compose/calibration-console.yaml"})
        local={"compose/physical-camera-test.yaml","tests/system/physical_camera_source.py","profiles/.env",
               "compose/calibration-gazebo.yaml","compose/calibration-fixed-rover.yaml","compose.yaml",
               "deploy/robot/manual.pdf","deploy/robot/docs/start.html","deploy/robot/TIPS.txt",
               "agent/docs/guide.html","console/readme.html",
               "profiles/site-local.json","capabilities/soft-pilots/keys.json"}
        local.update({
            "analysis/__main__.py", "analysis/examples/expected.json", "analysis/README.md",
            "src/edge_gateway/test/local_planner_test.cpp", "src/edge_perception_cpp/test/strict_gnss_dds.py",
            "perception/camera/simulator.py", "perception/rgbd/simulator.py", "perception/sim_station.py",
            "perception/rgbd/config/simulation.json", "perception/rgbd/profiles/gazebo-rgbd-points.json",
            "calibration/station/gazebo-board.json", "calibration/station/profile.example.json",
            "scripts/record-task.ps1", "docker/Dockerfile.board-calibration",
            "docker/Dockerfile.calibration-observer", "docker/Dockerfile.calibration-station-overlay",
        })
        for name in shipped|local:
            self.write(name,"fixture")
        self.commit()
        actual=set(release_robot.projection("HEAD"))
        self.assertTrue({name.removeprefix("deploy/robot/") for name in shipped}<=actual)
        self.assertFalse({name.removeprefix("deploy/robot/") for name in local}&actual)

    def test_sensor_site_release_ships_driver_and_installer(self):
        driver = "capabilities/hardware-autonomy/releases/livox-1.2.6-transport1/"
        site = "capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/"
        expected = {"compose/livox-driver.yaml"}
        expected.update(driver + name for name in ("quality.py", "transport.xml", "rollback.sh"))
        expected.update(site + name for name in (
            "start.sh", "install.sh", "rollback.sh", "edge-sensors.service", "edge-sensors.desktop"))
        workstation = site + "start-monitor.ps1"
        for name in expected | {workstation}:
            self.write(name, "fixture")
        self.commit()
        projected = release_robot.projection("HEAD")
        self.assertFalse(expected - projected.keys())
        self.assertNotIn(workstation, projected)

    def test_sensors_delegates_arguments_and_status_to_installed_launcher(self):
        source = Path(__file__).resolve().parents[1] / "scripts/robot.sh"
        (self.repo / "scripts/robot.sh").write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))
        user_dir = self.repo / "site user"
        default = user_dir / ".local/bin/edge-sensors"
        override = self.repo / "custom launcher"
        env = dict(os.environ, HOME=user_dir.as_posix())
        env.pop("EDGE_SENSOR_LAUNCHER", None)
        # Git supplies POSIX sh on Windows too; run the real script against an isolated site.
        cmd = ["git", "-c", "alias.sensor-test=!sh scripts/robot.sh sensors", "sensor-test", "two words", "--check"]
        for launcher in (default, override):
            if launcher == override:
                env["EDGE_SENSOR_LAUNCHER"] = launcher.as_posix()
            with self.subTest(launcher=launcher.name):
                missing = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True)
                self.assertEqual(missing.returncode, 2, missing.stderr)
                self.assertIn("install.sh", missing.stderr)
                launcher.parent.mkdir(parents=True, exist_ok=True)
                launcher.write_bytes(b'#!/bin/sh\nprintf "<%s>\\n" "$@"\nexit 19\n')
                launcher.chmod(0o755)
                result = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 19, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["<two words>", "<--check>"])


if __name__=="__main__":
    unittest.main()
