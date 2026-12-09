"""Pre-launch safety parity, atomic OCI deployment, Console concurrency & benchmark hardening tests (SDD-095)."""
from __future__ import annotations

import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import unittest

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT / "console" / "server")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import cockpit_state_cache  # noqa: E402
import exploration_mission  # noqa: E402
from exploration.survey_route import route as survey_route_handler  # noqa: E402
from ros_adapter.contract import TelemetrySample  # noqa: E402
from ros_adapter.frontier_direct_control import SafetyShield  # noqa: E402
from ros_adapter import safety_shield_native  # noqa: E402
from scripts import orin_nx_board_benchmark, orin_oci_release  # noqa: E402

LINGAO_MANIFEST_PATH = ROOT / "ros_adapter/manifests/lingao_orin_nx_wheeled.json"


def _load_manifest() -> dict:
    return json.loads(LINGAO_MANIFEST_PATH.read_text(encoding="utf-8-sig"))


def _sample(
    mono_s: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    yaw: float = 0.0,
    min_perim: float = 4.0,
    sectors: dict | None = None,
) -> TelemetrySample:
    return TelemetrySample(
        stamp_ns=int(mono_s * 1e9),
        monotonic_s=mono_s,
        x_m=x,
        y_m=y,
        z_m=0.0,
        yaw_rad=yaw,
        linear_speed_mps=0.0,
        angular_speed_radps=0.0,
        min_perimeter_range_m=min_perim,
        sector_clearances_m=dict(sectors) if sectors is not None else {"front": min_perim, "rear": min_perim, "left": min_perim, "right": min_perim},
    )


def _has_usable_linux_or_posix_bash() -> bool:
    if os.name == "nt":
        return False
    bash = shutil.which("bash")
    if not bash:
        return False
    try:
        res = subprocess.run(
            [bash, "-c", "python3 --version >/dev/null 2>&1 && echo ok"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5.0,
        )
        return res.returncode == 0 and "ok" in res.stdout
    except Exception:
        return False


class TestAC1SafetyShieldParityAndFailClosed(unittest.TestCase):
    def tearDown(self) -> None:
        safety_shield_native.reset_native_shield_loader()

    def test_fail_closed_when_native_required_and_library_missing(self) -> None:
        manifest = _load_manifest()
        with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_SHIELD": "1"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            shield = SafetyShield(manifest, require_native=True)
            self.assertEqual(shield.engine, "native_missing_fail_closed")
            dec = shield.evaluate_tick(
                desired_vx=0.05,
                desired_vy=0.0,
                desired_vz=0.0,
                desired_wz=0.10,
                telemetry=_sample(10.0),
                now_monotonic_s=10.02,
            )
            self.assertFalse(dec.admitted)
            self.assertEqual(dec.veto_code, "SHIELD_VETO_NATIVE_REQUIRED")
            act = dec.actuation
            self.assertEqual(
                (act.linear_x_mps, act.linear_y_mps, act.linear_z_mps, act.angular_z_radps),
                (0.0, 0.0, 0.0, 0.0),
            )

        with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_SHIELD": "1", "EDGE_REQUIRE_NATIVE_SHIELD": "1"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            env_shield = SafetyShield(manifest)
            self.assertEqual(env_shield.engine, "native_missing_fail_closed")

    def test_python_fallback_geofence_edge_and_nan_front_sector_vetoes(self) -> None:
        manifest = _load_manifest()
        with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_SHIELD": "1"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            shield = SafetyShield(manifest, reaction_time_s=0.35, require_native=False)
            self.assertEqual(shield.engine, "python_fallback")

            # Audit Counterexample 1: x=2.99m, vx=0.05 m/s, geofence radius=3.0m -> 2.99 + 0.05*0.35 = 3.0075 > 3.0 -> MUST veto to 0!
            edge_dec = shield.evaluate_tick(
                desired_vx=0.05,
                desired_vy=0.0,
                desired_vz=0.0,
                desired_wz=0.0,
                telemetry=_sample(20.0, x=2.99, y=0.0, min_perim=4.0),
                now_monotonic_s=20.02,
                dt_s=0.05,
                geofence_anchor_xy=(0.0, 0.0),
                max_spatial_radius_m=3.0,
            )
            self.assertFalse(edge_dec.admitted)
            self.assertEqual(edge_dec.veto_code, "SHIELD_VETO_GEOFENCE")
            self.assertEqual(edge_dec.actuation.linear_x_mps, 0.0)

            # Audit Counterexample 2: missing front sector (NaN) while perimeter has 0.30m near obstacle -> MUST veto!
            nan_dec = shield.evaluate_tick(
                desired_vx=0.15,
                desired_vy=0.0,
                desired_vz=0.0,
                desired_wz=0.0,
                telemetry=_sample(21.0, min_perim=0.30, sectors={"front": float("nan"), "rear": 3.0, "left": 3.0, "right": 3.0}),
                now_monotonic_s=21.02,
                dt_s=0.05,
            )
            self.assertFalse(nan_dec.admitted)
            self.assertEqual(nan_dec.veto_code, "SHIELD_VETO_OBSTACLE")
            self.assertEqual(nan_dec.actuation.linear_x_mps, 0.0)

    def test_differential_parity_against_real_compiled_cpp_library(self) -> None:
        lib_path_env = os.getenv("EDGE_SAFETY_SHIELD_LIB", "").strip()
        if lib_path_env and Path(lib_path_env).is_file():
            so_path = Path(lib_path_env)
        else:
            gxx = shutil.which("g++")
            if not gxx or os.name == "nt":
                self.skipTest("g++ POSIX shared-library build runs inside Linux container / Linux CI")
            tmp_dir = tempfile.TemporaryDirectory(prefix="edge-shield-cpp-")
            self.addCleanup(tmp_dir.cleanup)
            so_path = Path(tmp_dir.name) / "libedge_safety_shield.so"
            subprocess.check_call([
                gxx,
                "-std=c++20",
                "-O2",
                "-shared",
                "-fPIC",
                "-I",
                str(ROOT / "src/edge_gateway/include"),
                str(ROOT / "src/edge_gateway/src/safety_shield_capi.cpp"),
                "-o",
                str(so_path),
            ])

        manifest = _load_manifest()
        with patch.dict(os.environ, {"EDGE_SAFETY_SHIELD_LIB": str(so_path), "EDGE_DISABLE_NATIVE_SHIELD": "0"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            cpp_shield = SafetyShield(manifest, reaction_time_s=0.35, require_native=True)
        with patch.dict(os.environ, {"EDGE_DISABLE_NATIVE_SHIELD": "1"}, clear=False):
            safety_shield_native.reset_native_shield_loader()
            py_shield = SafetyShield(manifest, reaction_time_s=0.35, require_native=False)

        self.assertEqual(cpp_shield.engine, "cpp20_native")
        self.assertEqual(py_shield.engine, "python_fallback")

        vectors = [
            # 1. Geofence edge at 2.99m with 0.05 m/s (Audit Finding P1-1a)
            dict(desired_vx=0.05, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.0, x=2.99, min_perim=4.0), now_monotonic_s=10.02, dt_s=0.05,
                 geofence_anchor_xy=(0.0, 0.0), max_spatial_radius_m=3.0),
            # 2. Geofence admit at 2.95m with 0.05 m/s (2.95 + 0.05*0.35 = 2.9675 <= 3.0)
            dict(desired_vx=0.05, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.1, x=2.95, min_perim=4.0), now_monotonic_s=10.12, dt_s=0.05,
                 geofence_anchor_xy=(0.0, 0.0), max_spatial_radius_m=3.0),
            # 3. Missing front sector NaN + perimeter 0.30m stop (Audit Finding P1-1b)
            dict(desired_vx=0.12, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.2, min_perim=0.30, sectors={"front": float("nan"), "rear": 3.0, "left": 3.0, "right": 3.0}),
                 now_monotonic_s=10.22, dt_s=0.05),
            # 4. Missing front sector None + perimeter 0.30m stop
            dict(desired_vx=0.12, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.3, min_perim=0.30, sectors={"front": None, "rear": 3.0, "left": 3.0, "right": 3.0}),
                 now_monotonic_s=10.32, dt_s=0.05),
            # 5. Estop latched
            dict(desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.4), now_monotonic_s=10.42, dt_s=0.05, estop_latched=True),
            # 6. Stale telemetry
            dict(desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.0), now_monotonic_s=10.70, dt_s=0.05),
            # 7. Non-finite command
            dict(desired_vx=float("nan"), desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.8), now_monotonic_s=10.82, dt_s=0.05),
            # 8. Non-finite pose telemetry
            dict(desired_vx=0.10, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(10.9, x=float("nan")), now_monotonic_s=10.92, dt_s=0.05),
            # 9. Front obstacle stop (0.30m)
            dict(desired_vx=0.20, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(11.0, min_perim=2.0, sectors={"front": 0.30, "rear": 2.0, "left": 2.0, "right": 2.0}),
                 now_monotonic_s=11.02, dt_s=0.05),
            # 10. Rear escape admitted while front is blocked
            dict(desired_vx=-0.10, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(11.1, min_perim=0.30, sectors={"front": 0.30, "rear": 2.0, "left": 2.0, "right": 2.0}),
                 now_monotonic_s=11.12, dt_s=0.05),
            # 11. Reverse obstacle stop via rear sector
            dict(desired_vx=-0.10, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(11.2, min_perim=2.0, sectors={"front": 2.0, "rear": 0.25, "left": 2.0, "right": 2.0}),
                 now_monotonic_s=11.22, dt_s=0.05),
            # 12. Pure rotation veto on tight perimeter (< radius + 0.08)
            dict(desired_vx=0.0, desired_vy=0.0, desired_vz=0.0, desired_wz=0.40,
                 telemetry=_sample(11.3, min_perim=0.30, sectors={"front": 2.0, "rear": 2.0, "left": 2.0, "right": 2.0}),
                 now_monotonic_s=11.32, dt_s=0.05),
            # 13. Slew-limited acceleration step from standstill
            dict(desired_vx=0.30, desired_vy=0.0, desired_vz=0.0, desired_wz=0.50,
                 telemetry=_sample(11.4, min_perim=5.0), now_monotonic_s=11.42, dt_s=0.05),
            # 14. Second consecutive slew step
            dict(desired_vx=0.30, desired_vy=0.0, desired_vz=0.0, desired_wz=0.50,
                 telemetry=_sample(11.45, min_perim=5.0), now_monotonic_s=11.47, dt_s=0.05),
            # 15. Zero command hold
            dict(desired_vx=0.0, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(11.5, min_perim=5.0), now_monotonic_s=11.52, dt_s=0.05),
            # 16. NaN dt_s handled identically
            dict(desired_vx=0.10, desired_vy=0.0, desired_vz=0.0, desired_wz=0.0,
                 telemetry=_sample(11.6, min_perim=5.0), now_monotonic_s=11.62, dt_s=float("nan")),
        ]

        for idx, kwargs in enumerate(vectors):
            c_dec = cpp_shield.evaluate_tick(**kwargs)
            p_dec = py_shield.evaluate_tick(**kwargs)
            with self.subTest(vector=idx, veto_cpp=c_dec.veto_code, veto_py=p_dec.veto_code):
                self.assertEqual(c_dec.admitted, p_dec.admitted)
                self.assertEqual(c_dec.veto_code, p_dec.veto_code)
                self.assertEqual(c_dec.actuation.clamped, p_dec.actuation.clamped)
                self.assertAlmostEqual(c_dec.stop_clearance_m, p_dec.stop_clearance_m, places=5)
                self.assertAlmostEqual(c_dec.actuation.linear_x_mps, p_dec.actuation.linear_x_mps, places=5)
                self.assertAlmostEqual(c_dec.actuation.linear_y_mps, p_dec.actuation.linear_y_mps, places=5)
                self.assertAlmostEqual(c_dec.actuation.linear_z_mps, p_dec.actuation.linear_z_mps, places=5)
                self.assertAlmostEqual(c_dec.actuation.angular_z_radps, p_dec.actuation.angular_z_radps, places=5)


class TestAC2CppSupervisorGateAndAdmissionWiring(unittest.TestCase):
    def test_cpp_supervisor_is_experimental_gated_and_python_agent_is_default(self) -> None:
        main_cpp = (ROOT / "src/edge_core/src/agent_supervisor_main.cpp").read_text(encoding="utf-8")
        self.assertIn("EDGE_EXPERIMENTAL_CPP_SUPERVISOR", main_cpp)
        self.assertIn("--experimental", main_cpp)
        sup_hpp = (ROOT / "src/edge_core/src/agent_supervisor.hpp").read_text(encoding="utf-8")
        self.assertIn("if ((has_nav || has_exp || has_cal || has_reloc) && non_authorizing)", sup_hpp)
        self.assertIn('if (effect != "read" && non_authorizing)', sup_hpp)
        cmake = (ROOT / "src/edge_core/CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("supervisor_side_effect_admission", cmake)
        cp = (ROOT / "scripts/embedded_control_plane.py").read_text(encoding="utf-8")
        self.assertIn("import agent.service as agent_svc", cp)


class TestAC3AndAC5OciCompletenessDockerfileAndSitePosture(unittest.TestCase):
    def test_dockerfile_colcon_failure_is_not_masked_by_strip_or_true(self) -> None:
        dockerfile = (ROOT / "docker/Dockerfile.orin-runtime").read_text(encoding="utf-8")
        self.assertNotIn("colcon build \\\n", dockerfile.split("{ find")[1] if "{ find" in dockerfile else "")
        self.assertIn("test -x /opt/edge/install/lib/edge_gateway/edge_realtime_node", dockerfile)
        self.assertIn("test -x /opt/edge/install/lib/edge_core/edge_core_node", dockerfile)
        self.assertIn("test -f /opt/edge/install/lib/libedge_safety_shield.so", dockerfile)
        self.assertIn("{ find /opt/edge/install -type f", dockerfile)
        if _has_usable_linux_or_posix_bash():
            # Prove `false && test -x ... && { true || true; }` exits non-zero in bash
            res = subprocess.run(
                ["bash", "-c", "set -e; false && { echo strip || true; }"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)

    def test_render_site_generates_and_verifies_realtime_params_and_posture_parity(self) -> None:
        fake_sha = "sha256:" + "b" * 64
        rev = "cb01927" + "0" * 33

        with tempfile.TemporaryDirectory() as tmp:
            # 1. attended_lan without --operator-network-ack MUST fail
            lan_unacked = Path(tmp) / "lan-unacked"
            rc_bad = orin_oci_release.main([
                "render-site",
                "--out-dir", str(lan_unacked),
                "--image-ref", "edge-agent-ros/orin-runtime:v1.2.3",
                "--image-id", fake_sha,
                "--revision", rev,
                "--release-id", "v1.2.3-bad-lan",
                "--access-mode", "attended_lan",
            ])
            self.assertNotEqual(rc_bad, 0)

            # 2. Default attended_local renders compose.orin.yaml + realtime-params.yaml + release-manifest.json
            local_dir = Path(tmp) / "attended-local"
            rc_ok = orin_oci_release.main([
                "render-site",
                "--out-dir", str(local_dir),
                "--image-ref", "edge-agent-ros/orin-runtime:v1.2.3",
                "--image-id", fake_sha,
                "--revision", rev,
                "--release-id", "v1.2.3-local",
                "--access-mode", "attended_local",
            ])
            self.assertEqual(rc_ok, 0)
            self.assertTrue((local_dir / "realtime-params.yaml").is_file())
            self.assertEqual(orin_oci_release.verify_immutable_release_dir(local_dir), [])

            compose_txt = (local_dir / "compose.orin.yaml").read_text(encoding="utf-8")
            self.assertIn("./realtime-params.yaml:/etc/edge/realtime-params.yaml:ro", compose_txt)
            self.assertIn('EDGE_ALLOW_HARDWARE_SURVEY: "1"', compose_txt)
            self.assertIn('EDGE_HARDWARE_AUTONOMY_ACK: "1"', compose_txt)
            self.assertIn("EDGE_HTTP_BIND: 127.0.0.1", compose_txt)

            # Deleting or tampering realtime-params.yaml MUST fail verify
            params_path = local_dir / "realtime-params.yaml"
            orig_params = params_path.read_text(encoding="utf-8")
            params_path.write_text(orig_params + "\n# tampered\n", encoding="utf-8")
            tamper_errs = orin_oci_release.verify_immutable_release_dir(local_dir)
            self.assertTrue(any("sha256" in e.lower() or "mismatch" in e.lower() for e in tamper_errs), tamper_errs)
            params_path.unlink()
            missing_errs = orin_oci_release.verify_immutable_release_dir(local_dir)
            self.assertTrue(any("realtime-params.yaml" in e for e in missing_errs), missing_errs)

    def test_console_hardware_survey_gate_matches_rendered_oci_posture(self) -> None:
        class MockSurveyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                raw = json.dumps({"environment": "hardware", "tasks": [], "mission": None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        import io
        from types import SimpleNamespace

        class FakeConsoleHandler:
            def __init__(self) -> None:
                self.observer = SimpleNamespace(environment="hardware")
                self.headers: dict[str, str] = {}
                self.status_code: int | None = None
                self.payload: dict | None = None
                self.wfile = io.BytesIO()

            def respond(self, status: int, body: dict) -> None:
                self.status_code = status
                self.payload = body

            def send_response(self, status: int) -> None:
                self.status_code = status

            def send_header(self, _k: str, _v: str) -> None:
                pass

            def end_headers(self) -> None:
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockSurveyHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        th.start()
        try:
            survey_url = f"http://127.0.0.1:{port}"
            local_posture = orin_oci_release.resolve_site_posture(access_mode="attended_local")
            with patch.dict(os.environ, {
                "EDGE_ENVIRONMENT": "hardware",
                "EDGE_SURVEY_URL": survey_url,
                "EDGE_ALLOW_HARDWARE_SURVEY": "1" if local_posture["allow_hardware_survey"] else "0",
                "EDGE_CONSOLE_OBSERVE_ONLY": "1" if local_posture["console_observe_only"] else "0",
            }):
                h_ok = FakeConsoleHandler()
                exploration_mission.read_mission(h_ok, {})
                self.assertEqual(h_ok.status_code, 200)
                body_ok = h_ok.payload if h_ok.payload is not None else json.loads(h_ok.wfile.getvalue().decode("utf-8"))
                self.assertEqual(body_ok.get("environment"), "hardware")

            observe_posture = orin_oci_release.resolve_site_posture(access_mode="observe_only")
            with patch.dict(os.environ, {
                "EDGE_ENVIRONMENT": "hardware",
                "EDGE_SURVEY_URL": survey_url,
                "EDGE_ALLOW_HARDWARE_SURVEY": "1" if observe_posture["allow_hardware_survey"] else "0",
                "EDGE_CONSOLE_OBSERVE_ONLY": "1" if observe_posture["console_observe_only"] else "0",
            }):
                h_obs = FakeConsoleHandler()
                exploration_mission.read_mission(h_obs, {})
                self.assertEqual(h_obs.status_code, 404)
                self.assertEqual((h_obs.payload or {}).get("code"), "exploration.disabled")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)


class TestAC4OrinSiteDeployRealExecution(unittest.TestCase):
    def test_execute_orin_site_deploy_first_install_inflight_rollback_and_critical_failure(self) -> None:
        if not _has_usable_linux_or_posix_bash():
            self.skipTest("POSIX bash + python3 execution runs inside Linux container / Linux CI")

        state = {
            "active_image_id": "",
            "active_operation": "",
            "console_code": 200,
            "agent_code": 200,
            "core_code": 200,
            "survey_code": 200,
            "fail_compose_for_dir": "",
        }
        state_lock = threading.Lock()

        class DeployFixtureHTTP(BaseHTTPRequestHandler):
            def do_GET(self):
                with state_lock:
                    if self.path == "/api/state":
                        code = state["console_code"]
                        body = {
                            "active_operation": state["active_operation"],
                            "sources": {
                                "operation": {
                                    "fresh": True,
                                    "data": {"id": state["active_operation"]},
                                },
                                "odom": {
                                    "fresh": True,
                                    "data": {"v": 0.0, "w": 0.0},
                                },
                            },
                        }
                    elif self.path == "/agent/skills":
                        code = state["agent_code"]
                        body = {"skills": ["known_map_navigate"]}
                    elif self.path == "/v1/odometry":
                        code = state["core_code"]
                        body = {"fresh": True, "x": 0.0, "y": 0.0}
                    elif self.path == "/status":
                        code = state["survey_code"]
                        body = {"status": "ok"}
                    else:
                        code = 404
                        body = {"error": "not_found"}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), DeployFixtureHTTP)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        th.start()

        try:
            with tempfile.TemporaryDirectory(prefix="edge-deploy-e2e-") as tmp:
                tmp_path = Path(tmp)
                site_dir = tmp_path / "site"
                site_dir.mkdir()
                (site_dir / "site.env").write_text("", encoding="utf-8")
                bin_dir = tmp_path / "bin"
                bin_dir.mkdir()
                docker_state_file = tmp_path / "docker_state.json"

                rev1 = "1" * 40
                rev2 = "2" * 40
                img1_tag = "edge-agent-ros/orin-runtime:v1"
                img2_tag = "edge-agent-ros/orin-runtime:v2"
                img1_id = "sha256:" + "1" * 64
                img2_id = "sha256:" + "2" * 64

                rel1 = site_dir / "releases" / "v1"
                rel2 = site_dir / "releases" / "v2"
                for rdir, tag, iid, rev, rid in (
                    (rel1, img1_tag, img1_id, rev1, "v1"),
                    (rel2, img2_tag, img2_id, rev2, "v2"),
                ):
                    rc = orin_oci_release.main([
                        "render-site",
                        "--out-dir", str(rdir),
                        "--image-ref", tag,
                        "--image-id", iid,
                        "--revision", rev,
                        "--release-id", rid,
                        "--site-dir", str(site_dir),
                    ])
                    self.assertEqual(rc, 0)

                docker_state_file.write_text(json.dumps({
                    "images": {
                        img1_tag: {"id": img1_id, "arch": "arm64", "rev": rev1},
                        img2_tag: {"id": img2_id, "arch": "arm64", "rev": rev2},
                    },
                    "running": False,
                    "running_image_id": "",
                    "fail_up_for_compose": "",
                    "unhealthy_survey_for_image": "",
                }), encoding="utf-8")

                mock_docker = bin_dir / "docker"
                mock_docker.write_text(
                    "#!/usr/bin/env python3\n"
                    "import json, os, pathlib, sys, urllib.request\n"
                    f"STATE_PATH = pathlib.Path({str(docker_state_file)!r})\n"
                    "st = json.loads(STATE_PATH.read_text(encoding='utf-8'))\n"
                    "args = sys.argv[1:]\n"
                    "if args[:2] == ['image', 'inspect']:\n"
                    "    fmt = args[3]\n"
                    "    tag = args[4]\n"
                    "    info = st['images'].get(tag)\n"
                    "    if not info:\n"
                    "        sys.exit(1)\n"
                    "    if '{{.Id}}' in fmt: print(info['id'])\n"
                    "    elif '{{.Architecture}}' in fmt: print(info['arch'])\n"
                    "    else: print(info['rev'])\n"
                    "    sys.exit(0)\n"
                    "if args and args[0] == 'compose':\n"
                    "    f_idx = args.index('-f') + 1\n"
                    "    cf = pathlib.Path(args[f_idx]).resolve()\n"
                    "    manifest = json.loads((cf.parent / 'release-manifest.json').read_text(encoding='utf-8'))\n"
                    "    if 'up' in args:\n"
                    "        if st.get('fail_up_for_compose') and str(cf) == st['fail_up_for_compose']:\n"
                    "            sys.exit(1)\n"
                    "        st['running'] = True\n"
                    "        st['running_image_id'] = manifest['image']['id']\n"
                    "        STATE_PATH.write_text(json.dumps(st), encoding='utf-8')\n"
                    "        sys.exit(0)\n"
                    "    if 'down' in args:\n"
                    "        st['running'] = False\n"
                    "        st['running_image_id'] = ''\n"
                    "        STATE_PATH.write_text(json.dumps(st), encoding='utf-8')\n"
                    "        sys.exit(0)\n"
                    "if args and args[0] == 'inspect':\n"
                    "    if not st.get('running'):\n"
                    "        sys.exit(1)\n"
                    "    fmt = args[2]\n"
                    "    if 'Status' in fmt: print('running')\n"
                    "    elif 'Image' in fmt: print(st['running_image_id'])\n"
                    "    sys.exit(0)\n"
                    "sys.exit(0)\n",
                    encoding="utf-8",
                )
                mock_docker.chmod(mock_docker.stat().st_mode | stat.S_IEXEC)

                base_url = f"http://127.0.0.1:{port}"
                env = dict(
                    os.environ,
                    PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    EDGE_SITE_DIR=str(site_dir),
                    EDGE_ALLOW_NON_ARM64="1",
                    EDGE_DEPLOY_STATE_URL=f"{base_url}/api/state",
                    EDGE_DEPLOY_AGENT_URL=f"{base_url}/agent/skills",
                    EDGE_DEPLOY_CORE_URL=f"{base_url}/v1/odometry",
                    EDGE_DEPLOY_SURVEY_URL=f"{base_url}/status",
                    EDGE_DEPLOY_HEALTH_ATTEMPTS="2",
                    EDGE_DEPLOY_HEALTH_INTERVAL_S="0.05",
                )
                script_path = str(ROOT / "scripts/orin_site_deploy.sh")

                # Scenario 1: First-install failure (Survey returns 503) -> exit 5 & current symlink NEVER created!
                with state_lock:
                    state["survey_code"] = 503
                r1 = subprocess.run(["bash", script_path, "activate", str(rel1)], env=env, capture_output=True, text=True)
                self.assertEqual(r1.returncode, 5, r1.stderr + r1.stdout)
                self.assertFalse((site_dir / "current").exists() or (site_dir / "current").is_symlink())

                # Scenario 2: Healthy install of v1 -> exit 0 & current -> rel1
                with state_lock:
                    state["survey_code"] = 200
                r2 = subprocess.run(["bash", script_path, "activate", str(rel1)], env=env, capture_output=True, text=True)
                self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)
                self.assertEqual((site_dir / "current").resolve(), rel1.resolve())

                # Scenario 3: Active motion operation in flight -> exit 7 & current stays rel1
                with state_lock:
                    state["active_operation"] = "task-nav-01/step/1"
                r3 = subprocess.run(["bash", script_path, "activate", str(rel2)], env=env, capture_output=True, text=True)
                self.assertEqual(r3.returncode, 7, r3.stderr + r3.stdout)
                self.assertEqual((site_dir / "current").resolve(), rel1.resolve())

                # Scenario 4: Upgrade v2 fails compose up -> rolls back to v1, verifies v1 health, exits 4
                with state_lock:
                    state["active_operation"] = ""
                st_doc = json.loads(docker_state_file.read_text(encoding="utf-8"))
                st_doc["fail_up_for_compose"] = str((rel2 / "compose.orin.yaml").resolve())
                docker_state_file.write_text(json.dumps(st_doc), encoding="utf-8")
                r4 = subprocess.run(["bash", script_path, "activate", str(rel2)], env=env, capture_output=True, text=True)
                self.assertEqual(r4.returncode, 4, r4.stderr + r4.stdout)
                self.assertEqual((site_dir / "current").resolve(), rel1.resolve())
                st_after_rb = json.loads(docker_state_file.read_text(encoding="utf-8"))
                self.assertEqual(st_after_rb["running_image_id"], img1_id)

                # Scenario 5: Upgrade v2 fails AND rollback v1 compose up ALSO fails -> exits critical code 6!
                st_doc["fail_up_for_compose"] = ""
                docker_state_file.write_text(json.dumps(st_doc), encoding="utf-8")
                # Make v2 fail health check AND break v1 compose up during rollback by failing both compose files:
                st_doc["fail_up_for_compose"] = str((rel1 / "compose.orin.yaml").resolve())
                docker_state_file.write_text(json.dumps(st_doc), encoding="utf-8")
                with state_lock:
                    state["survey_code"] = 503
                r5 = subprocess.run(["bash", script_path, "activate", str(rel2)], env=env, capture_output=True, text=True)
                self.assertEqual(r5.returncode, 6, r5.stderr + r5.stdout)
                self.assertIn("ROLLBACK_FAILED", r5.stderr + r5.stdout)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)


class TestAC6ConsoleBackendSingleflight(unittest.TestCase):
    def test_eight_concurrent_cold_reads_coalesce_into_one_snapshot_build(self) -> None:
        cache = cockpit_state_cache.StateResponseCache(ttl_ms=500)
        barrier = threading.Barrier(8)
        build_count = 0
        count_lock = threading.Lock()
        results: list[dict] = []

        def builder() -> dict:
            nonlocal build_count
            with count_lock:
                build_count += 1
            time.sleep(0.06)
            return {"ok": True, "seq": build_count}

        def worker() -> None:
            barrier.wait(timeout=3.0)
            raw = cache.get_or_build(version=7, variant=("full", False), builder=builder)
            with count_lock:
                results.append(raw)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(build_count, 1)
        self.assertEqual(len(results), 8)
        self.assertEqual(len({json.dumps(r, sort_keys=True) for r in results}), 1)
        stats = cache.stats()
        self.assertEqual(stats["misses"], 1)
        self.assertEqual(stats["coalesced"], 7)

    def test_invalidation_during_build_prevents_stale_cache_commit(self) -> None:
        cache = cockpit_state_cache.StateResponseCache(ttl_ms=5000)
        entered = threading.Event()
        proceed = threading.Event()
        calls = 0

        def builder() -> dict:
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                proceed.wait(timeout=3.0)
            return {"call": calls}

        out_first: list[dict] = []
        t1 = threading.Thread(target=lambda: out_first.append(cache.get_or_build(version=1, variant="v", builder=builder)))
        t1.start()
        self.assertTrue(entered.wait(timeout=3.0))
        cache.invalidate()
        proceed.set()
        t1.join(timeout=3.0)

        second = cache.get_or_build(version=1, variant="v", builder=builder)
        self.assertEqual(calls, 2)
        self.assertEqual(second["call"], 2)


class TestAC7BoardBenchmarkEndToEndAndReleaseBinding(unittest.TestCase):
    def test_benchmark_waits_for_terminal_task_state_runs_400x400_route_and_binds_manifest(self) -> None:
        tasks_db: dict[str, dict] = {}
        tasks_lock = threading.Lock()

        class BenchMockHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path == "/api/state":
                    self._reply(200, {"odom": {"fresh": True}})
                elif parsed.path == "/health":
                    self._reply(200, {"status": "ok"})
                elif parsed.path == "/agent/tasks":
                    tid = parse_qs(parsed.query).get("id", [""])[0]
                    with tasks_lock:
                        rec = tasks_db.get(tid)
                        if not rec:
                            self._reply(404, {"detail": "not found"})
                            return
                        rec["polls"] += 1
                        if rec["polls"] >= 2:
                            time.sleep(0.015)
                            state_val = "BLOCKED" if rec["refuse"] else "SUCCEEDED"
                        else:
                            state_val = "RUNNING"
                    body = {"id": tid, "state": state_val}
                    if state_val == "BLOCKED":
                        body["error"] = {"code": "planner.arrival_status_unknown"}
                    self._reply(200, body)
                else:
                    self._reply(404, {"error": "unknown"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/agent/tasks":
                    tid = payload["id"]
                    with tasks_lock:
                        tasks_db[tid] = {
                            "polls": 0,
                            "refuse": "了吗" in str(payload.get("text", "")),
                        }
                    self._reply(202, {"id": tid, "state": "PENDING"})
                elif self.path == "/route":
                    result = survey_route_handler(payload)
                    self._reply(200, result)
                else:
                    self._reply(404, {"error": "unknown"})

            def _reply(self, code: int, doc: dict) -> None:
                raw = json.dumps(doc).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), BenchMockHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_p = Path(tmp)
                rel_dir = tmp_p / "rel"
                fake_sha = "sha256:" + "c" * 64
                rev = "d" * 40
                self.assertEqual(
                    orin_oci_release.main([
                        "render-site",
                        "--out-dir", str(rel_dir),
                        "--image-ref", "edge-agent-ros/orin-runtime:v1.2.3",
                        "--image-id", fake_sha,
                        "--revision", rev,
                        "--release-id", "v1.2.3-bench",
                    ]),
                    0,
                )
                out_json = tmp_p / "bench.json"
                base = f"http://127.0.0.1:{port}"
                rc = orin_nx_board_benchmark.main([
                    "--agent-url", base,
                    "--providers-url", base,
                    "--console-url", base,
                    "--iterations", "3",
                    "--concurrency", "2",
                    "--release-manifest", str(rel_dir / "release-manifest.json"),
                    "--output", str(out_json),
                ])
                self.assertEqual(rc, 0)
                doc = json.loads(out_json.read_text(encoding="utf-8"))

                # 1. Bound to release manifest & posture
                rb = doc["release_binding"]
                self.assertTrue(rb["bound"])
                self.assertEqual(rb["image_id"], fake_sha)
                self.assertEqual(rb["source_revision"], rev)
                self.assertEqual(rb["site_posture"]["access_mode"], "attended_local")

                # 2. Scan publisher count is None when unmeasured (never fabricated as 1 or 0)
                self.assertIsNone(doc["topic_audit"]["scan_publisher_count"])
                self.assertEqual(
                    orin_nx_board_benchmark.parse_ros_topic_publisher_count("Type: sensor_msgs/msg/LaserScan\nPublisher count: 2\nSubscription count: 3\n"),
                    2,
                )

                # 3. End-to-end terminal task completion + 400x400 route latency recorded
                wl = doc["active_workload"]
                self.assertEqual(wl["counters"]["agent_nl_status_ms"], 3)
                self.assertEqual(wl["counters"]["agent_terminal_succeeded"], 3)
                self.assertEqual(wl["counters"]["route_400x400_ms"], 3)
                self.assertEqual(wl["error_breakdown"], {"expected_refusal": 1})
                self.assertGreater(
                    wl["latencies_ms"]["agent_nl_status_ms"]["mean"],
                    wl["latencies_ms"]["agent_submit_ms"]["mean"],
                )
                self.assertGreater(wl["latencies_ms"]["route_400x400_ms"]["p95"], 0.0)
                # Every polled task reached >= 2 polls before terminal completion
                self.assertTrue(all(v["polls"] >= 2 for v in tasks_db.values()), tasks_db)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
