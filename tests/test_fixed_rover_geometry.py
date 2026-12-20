"""Witness geometry uses the submitted SDF and its rendered vertices."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
from xml.etree import ElementTree as ET

from system import fixed_rover_calibration_witness as witness
from system.fixed_rover_calibration_witness import inspect_geometry
from system.fixed_rover_world import generate
from system.model_readiness import DEFAULT_MODEL

ROOT = Path(__file__).resolve().parents[1]
MOUNTS = ROOT / "tests/fixtures/fixed-rover-geometry.xacro"
STATION = ROOT / "calibration/station/gazebo-fixed-rover.json"


class FixedWorldGeometryTest(unittest.TestCase):
    def test_wrong_ollama_tag_prevents_task_submission(self):
        state = {"environment": "simulation", "robot_id": "gazebo-lingao", "calibration_status_available": True}
        config = {"Env": ["GZ_PARTITION=edge_fixed_rover_197", "ROS_DOMAIN_ID=197"]}
        args = SimpleNamespace(project="test", model=DEFAULT_MODEL)
        with (patch.object(witness, "container", side_effect=lambda project, service: service),
              patch.object(witness, "docker", side_effect=[json.dumps([{"Config": config}]), "127.0.0.1:8899"]),
              patch.object(witness, "read_json", side_effect=[{}, state]) as http,
              patch.object(witness, "ollama_inventory", return_value={"models": [{"name": DEFAULT_MODEL + "-other"}]})):
            with self.assertRaisesRegex(ValueError, "local station lacks qwen3:1[.]7b"):
                witness.run(args)
        self.assertEqual(http.call_args_list, [call("http://127.0.0.1:8899", path)
                                               for path in ("/api/calibration-status", "/api/state")])

    def test_reject_inconsistent_imu_installation(self):
        profile = json.loads(STATION.read_bytes())
        profile["extrinsics"]["imu"]["translation_m"][2] += 0.002
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "IMU installation"):
                generate(Path(tmp) / "test.sdf", MOUNTS, profile)

    def test_panel_world_vertices_and_four_driven_wheels(self):
        original = ROOT / "artifacts/visualizations/lingao-sensor-layout/model/lingao_mid360.urdf.xacro"
        models = [MOUNTS, original] if original.is_file() else [MOUNTS]
        for model in models:
            with self.subTest(geometry=model.name):
                self.verify_world(model)

    def verify_world(self, model):
        profile=json.loads(STATION.read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            sdf=Path(tmp)/"world.sdf"
            generate(sdf,model,profile)
            assets=lambda uri:(sdf.parent/uri.rsplit("/",1)[1]).read_bytes()
            facts=inspect_geometry(sdf,assets)
            self.assertTrue(facts["board_static"] and facts["rover_dynamic"])
            self.assertEqual(facts["board_world_z_min_m"],0)
            self.assertEqual(set(facts["wheel_radius_m"].values()),{.075})
            xml=ET.parse(sdf)
            pose=xml.findtext(".//model[@name='calibration_board']/pose")
            self.assertEqual(list(map(float,pose.split()[:3])),[0.,4.,.5])
            xml.find(".//model[@name='calibration_board']/link").append(ET.fromstring("<pose>0 0 .03 0 0 0</pose>"))
            xml.write(sdf)
            with self.assertRaisesRegex(ValueError,"ground target"):
                inspect_geometry(sdf,assets)


if __name__ == "__main__":
    unittest.main()
