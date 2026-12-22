"""Unit tests for the unified calibration station launcher and hardware profile validator."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from calibration.hardware_profile import validate_board_metrics, validate_hardware_profile
from scripts import calibration_station as station


def valid_hw_profile():
    return {
        "environment": "hardware",
        "robot_id": "jetson-lingao-01",
        "clock_domain": "jetson_monotonic",
        "calibration_method": "four_hole_board",
        "four_hole_board": {
            "confirmed": True,
            "board_id": "four-hole-1400x1000",
            "marker_size_m": 0.20,
            "marker_spacing_m": [1.10, 0.70],
            "hole_spacing_m": [0.50, 0.40],
            "hole_diameter_m": 0.24,
        },
        "camera": {
            "id": "d435_color", "serial": "123456789", "frame": "camera_color_optical_frame",
            "topic": "/camera/color/image_raw", "info_topic": "/camera/color/camera_info",
            "image_geometry": "raw",
        },
        "lidars": [
            {"id": "front", "serial": "3JEDL0001", "frame": "front_mid360",
             "topic": "/livox/lidar", "message_type": "sensor_msgs/msg/PointCloud2"}
        ],
        "max_skew_ns": 25_000_000,
        "solver": {"camera_frame": "camera_color_optical_frame", "lidar_frames": {"front": "front_mid360"}},
    }


class CalibrationStationCliTest(unittest.TestCase):
    def test_live_mobile_preflight_requires_commissioned_native_owners_and_manual_takeover(self):
        from io import BytesIO
        from unittest.mock import patch

        links = {
            "/cmd_vel": (None, "vehicle_mode_mux"),
            "/mode_mux/selected_cmd_vel": ("vehicle_mode_mux", "vehicle_web_remote"),
            "/cmd_vel_safe": ("vehicle_web_remote", "lingao_base_driver"),
            "/stop_cmd_vel": (None, "vehicle_web_remote"),
        }
        def ros_topic(argv, **kwargs):
            topic = argv[-1]
            if "-v" not in argv:
                output = "Publisher count: 1"
            else:
                msg_type = "std_msgs/msg/String" if topic == "/stop_cmd_vel" else "geometry_msgs/msg/Twist"
                output = "\n".join(
                    f"Node name: {name}\nNode namespace: /\nTopic type: {msg_type}\nEndpoint type: {kind}"
                    for name, kind in zip(links[topic], ("PUBLISHER", "SUBSCRIPTION")) if name
                )
            return station.subprocess.CompletedProcess(argv, 0, stdout=output, stderr="")

        env = {"EDGE_CAL_HOST_GATEWAY":"172.17.0.1", "EDGE_CAL_ROS_DOMAIN":"61", "EDGE_CAL_PLANNER_URL":"http://planner"}
        plan = station.build_plan("hardware-mobile", attended_motion=True, env=env,
                                  profile_path=ROOT / "calibration/station/lingao-orin-nx-mobile.example.json")
        def live():
            return station.preflight(plan, env=env, check_live=True)
        with patch.object(station.subprocess, "run", side_effect=ros_topic):
            self.assertIn("EDGE_CAL_HMI_STATUS_URL", " ".join(live()["issues"]))
            env["EDGE_CAL_HMI_STATUS_URL"] = "http://native/status"
            with patch.object(station, "urlopen", return_value=BytesIO(b'{"ok":true}')):
                self.assertIn("incomplete manual takeover", " ".join(live()["issues"]))
            idle = b'{"ok":true,"takeover":{"estop":false,"active":false},"control":{"active":false}}'
            with patch.object(station, "urlopen", side_effect=lambda *a, **kw: BytesIO(idle)):
                report = live()
                self.assertTrue(report["ok"], report)
                links["/mode_mux/selected_cmd_vel"] = ("vehicle_mode_mux", None)
                links["/cmd_vel_safe"] = ("edge_adapter_wheeled", "lingao_base_driver")
                issues = " ".join(live()["issues"])
                self.assertIn("/mode_mux/selected_cmd_vel", issues)
                self.assertIn("/cmd_vel_safe", issues)

    def test_simulation_plans_and_preflight_pass_out_of_the_box(self):
        for mode, port, expected_count in (("sim-stationary", "8911", 4), ("sim-mobile", "8916", 5)):
            plan = station.build_plan(mode, env={})
            self.assertEqual(plan["ollama_model"], "qwen3.5:2b")
            self.assertEqual(len(plan["compose_files"]), expected_count)
            self.assertIn(port, plan["console_url"])
            report = station.preflight(plan, env={})
            self.assertTrue(report["ok"], report)

    def test_hardware_preflight_derives_robot_id_and_catches_missing_env_or_mm_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "installed-sensors.json"
            prof = valid_hw_profile()
            prof_path.write_text(json.dumps(prof), encoding="utf-8")

            plan = station.build_plan("hardware", profile_path=prof_path, passive_livox=True, env={})
            self.assertIn("compose/calibration-passive-livox.yaml", plan["compose_files"])
            self.assertEqual(plan["compose_profiles"], [])

            missing = station.preflight(plan, env={})
            self.assertFalse(missing["ok"])
            self.assertTrue(any("EDGE_CAL_HOST_GATEWAY" in msg for msg in missing["issues"]))

            hw_env = {
                "EDGE_CAL_HOST_GATEWAY": "172.17.0.1",
                "EDGE_CAL_ROS_DOMAIN": "61",
                "EDGE_CAL_OLLAMA_URL": "http://172.17.0.1:11434",
                "EDGE_CAL_HW_OBSERVER_IMAGE": "edge-agent-ros:hardware-calibration-observer",
                "EDGE_CAL_LIVOX_IFACE": "eth0",
                "EDGE_CAL_LIVOX_DEST": "192.168.1.5",
                "EDGE_CAL_LIVOX_IP": "192.168.1.105",
                "EDGE_CAL_LIVOX_ID": "front",
                "EDGE_CAL_LIVOX_FRAME": "front_mid360",
            }
            ready = station.preflight(plan, env=hw_env)
            self.assertTrue(ready["ok"], ready)
            self.assertEqual(ready["derived_env"]["EDGE_CAL_ROBOT_ID"], "jetson-lingao-01")

            # Enabling --with-clock requires exposure and per-point timing fields.
            clock_plan = station.build_plan("hardware", profile_path=prof_path, with_clock=True, env=hw_env)
            self.assertEqual(clock_plan["compose_profiles"], ["time-calibration"])
            clock_report = station.preflight(clock_plan, env=hw_env)
            self.assertFalse(clock_report["ok"])
            self.assertTrue(any("exposure" in msg for msg in clock_report["issues"]))

            # Accidentally entering millimetres (200 instead of 0.20 m) is rejected before startup.
            bad = valid_hw_profile()
            bad["four_hole_board"]["marker_size_m"] = 200
            with self.assertRaisesRegex(ValueError, "metres"):
                validate_hardware_profile(bad, require_clock=False)

            bad_method = valid_hw_profile()
            bad_method["calibration_method"] = "nonexistent_board"
            with self.assertRaisesRegex(ValueError, "unknown calibration_method"):
                validate_board_metrics(bad_method)

    def test_hardware_compose_gates_clock_observer_behind_profile(self):
        raw = (ROOT / "compose/calibration-hardware.yaml").read_text(encoding="utf-8")
        self.assertIn('profiles: ["time-calibration"]', raw)
        self.assertIn("EDGE_CALIBRATION_PROFILE: /etc/edge/installed-sensors.json", raw)

    def test_ollama_model_override_warning_and_live_tag_verification(self):
        from io import BytesIO
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            prof_path = Path(tmp) / "installed-sensors.json"
            prof_path.write_text(json.dumps(valid_hw_profile()), encoding="utf-8")
            hw_env = {
                "EDGE_CAL_HOST_GATEWAY": "172.17.0.1",
                "EDGE_CAL_ROS_DOMAIN": "61",
                "EDGE_CAL_OLLAMA_URL": "http://172.17.0.1:11434",
                "EDGE_CAL_ROBOT_ID": "jetson-lingao-01",
            }
            plan_think = station.build_plan("hardware", profile_path=prof_path,
                                            ollama_model="qwen3:8b-thinking", env=hw_env)
            rep_think = station.preflight(plan_think, env=hw_env)
            self.assertTrue(rep_think["ok"])
            self.assertEqual(rep_think["derived_env"]["EDGE_CAL_OLLAMA_MODEL"], "qwen3:8b-thinking")
            self.assertTrue(any("thinking checkpoint" in w for w in rep_think["warnings"]))

            plan_8b = station.build_plan("hardware", profile_path=prof_path,
                                         ollama_model="qwen3:8b", env=hw_env)
            tags_missing = json.dumps({"models": [{"name": "qwen2.5:1.5b"}]}).encode()
            ok_proc = station.subprocess.CompletedProcess([], 0, stdout="Publisher count: 1\n", stderr="")
            with patch.object(station, "urlopen", return_value=BytesIO(tags_missing)), \
                 patch.object(station.subprocess, "run", return_value=ok_proc):
                rep_missing = station.preflight(plan_8b, env=hw_env, check_live=True)
            self.assertFalse(rep_missing["ok"])
            self.assertTrue(any("qwen3:8b" in msg and "not found" in msg for msg in rep_missing["issues"]))

            tags_ready = json.dumps({"models": [{"name": "qwen3:8b"}]}).encode()
            with patch.object(station, "urlopen", return_value=BytesIO(tags_ready)), \
                 patch.object(station.subprocess, "run", return_value=ok_proc):
                rep_ready = station.preflight(plan_8b, env=hw_env, check_live=True)
            self.assertTrue(rep_ready["ok"], rep_ready)

            filtered_prof = valid_hw_profile()
            filtered_prof["lidars"][0]["topic"] = "/livox/lidar_front/filtered"
            filt_path = Path(tmp) / "installed-sensors-filtered.json"
            filt_path.write_text(json.dumps(filtered_prof), encoding="utf-8")
            filt_plan = station.build_plan("hardware", profile_path=filt_path, ollama_model="qwen3:8b", env=hw_env)
            rep_filt = station.preflight(filt_plan, env=hw_env, check_live=False)
            self.assertFalse(rep_filt["ok"], rep_filt)
            self.assertTrue(any("filtered" in msg and "split-beam" in msg for msg in rep_filt["issues"]), rep_filt["issues"])

            raw_wire_prof = valid_hw_profile()
            raw_wire_prof["lidars"][0]["topic"] = "/livox/lidar_192_168_123_210"
            raw_wire_prof["lidars"][0]["wire_frame"] = "livox_frame"
            raw_wire_prof["lidars"][0]["frame"] = "front_mid360"
            wire_path = Path(tmp) / "installed-sensors-wire.json"
            wire_path.write_text(json.dumps(raw_wire_prof), encoding="utf-8")
            wire_plan = station.build_plan("hardware", profile_path=wire_path, ollama_model="qwen3:8b", env=hw_env)
            rep_wire = station.preflight(wire_plan, env=hw_env, check_live=False)
            self.assertTrue(rep_wire["ok"], rep_wire)


if __name__ == "__main__":
    unittest.main()
