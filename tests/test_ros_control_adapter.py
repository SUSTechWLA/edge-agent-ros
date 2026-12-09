"""Unit and contract tests for heterogeneous ROS Control Adapter & LingAoWheeledAdapter (SDD-067 AC-1)."""
import math
from pathlib import Path
import unittest

from ros_adapter import (
    MORPHOLOGIES,
    ActuationCommand,
    BaseRosControlAdapter,
    BodyAuthorityWire,
    SafeActuation,
    SafeHoldReceipt,
    SafeHoldState,
    StationaryProof,
    TelemetrySample,
    load_embodiment_manifest,
    validate_embodiment_manifest,
)
from ros_adapter.edge_adapter_wheeled import DEFAULT_MANIFEST_PATH, LingAoWheeledAdapter


MANIFEST_DIR = Path(__file__).resolve().parents[1] / "ros_adapter" / "manifests"


class QuadrupedDummyAdapter(BaseRosControlAdapter):
    """Minimal heterogeneous subclass verifying template onboarding (~25 lines)."""

    def compute_safe_command(self, cmd: ActuationCommand, telemetry: TelemetrySample | None) -> SafeActuation:
        lim = self.manifest["active_kinematic_limits"]
        vx = max(-lim["max_reverse_x_mps"], min(lim["max_linear_x_mps"], cmd.linear_x_mps))
        vy = max(-lim["max_linear_y_mps"], min(lim["max_linear_y_mps"], cmd.linear_y_mps))
        wz = max(-lim["max_angular_z_radps"], min(lim["max_angular_z_radps"], cmd.angular_z_radps))
        clamped = (vx != cmd.linear_x_mps) or (vy != cmd.linear_y_mps) or (wz != cmd.angular_z_radps)
        return SafeActuation(True, clamped, vx, vy, 0.0, wz, reason="clamped" if clamped else "ok")

    def execute_safe_hold(self, reason: str, *, latched: bool = False) -> SafeHoldReceipt:
        return SafeHoldReceipt("STAND_LOCK", reason, self.fsm.epoch, self.fsm.boot_id, latched, 100.0)

    def verify_stationary_or_hold(self, samples: list[TelemetrySample]) -> StationaryProof:
        return StationaryProof(len(samples) >= 3, len(samples), 0.8, 0.0, 0.0, (0.0, 0.0, 0.18, 0.0))


class RosControlAdapterTests(unittest.TestCase):
    def test_all_heterogeneous_manifests_validate_cleanly(self):
        files = sorted(MANIFEST_DIR.glob("*.json"))
        self.assertEqual(len(files), len(MORPHOLOGIES))
        seen_morphologies = set()
        for path in files:
            manifest = load_embodiment_manifest(path)
            seen_morphologies.add(manifest["morphology"])
            self.assertEqual(len(manifest["manifest_sha256"]), 64)
        self.assertEqual(seen_morphologies, set(MORPHOLOGIES))

        with self.assertRaisesRegex(ValueError, "unsupported_morphology"):
            validate_embodiment_manifest({
                **load_embodiment_manifest(DEFAULT_MANIFEST_PATH),
                "morphology": "submarine_thruster",
            })

    def test_lingao_wheeled_adapter_verifies_commissioned_sha_and_clamps_kinematics(self):
        adapter = LingAoWheeledAdapter.from_manifest_file(DEFAULT_MANIFEST_PATH, operating_mode="attended_micro_motion")
        self.assertEqual(
            adapter.commissioned_control_sha256,
            "aea5049dc75e34a6acc03634016a89a01821bf3d4b683085afd1efd790386836",
        )
        self.assertEqual(adapter.fsm.state, SafeHoldState.READY)

        # Overspeed forward + lateral velocity must clamp to (0.10, 0.0, 0.12) in attended_micro_motion mode
        res = adapter.step_command(
            ActuationCommand(linear_x_mps=0.45, linear_y_mps=0.20, angular_z_radps=-0.80, stamp_monotonic_s=10.0)
        )
        self.assertTrue(res.admitted)
        self.assertTrue(res.clamped)
        self.assertAlmostEqual(res.linear_x_mps, 0.10)
        self.assertAlmostEqual(res.linear_y_mps, 0.0)
        self.assertAlmostEqual(res.angular_z_radps, -0.12)
        self.assertEqual(adapter.fsm.state, SafeHoldState.LEASE_HELD)
        self.assertEqual(adapter.clamped_commands, 1)

        # Non-finite command triggers immediate SAFE_HOLD
        nan_res = adapter.step_command(ActuationCommand(linear_x_mps=math.nan, stamp_monotonic_s=10.05))
        self.assertFalse(nan_res.admitted)
        self.assertEqual(adapter.fsm.state, SafeHoldState.SAFE_HOLD)

    def test_watchdog_timeout_perimeter_guard_and_estop_latch(self):
        adapter = LingAoWheeledAdapter.from_manifest_file(DEFAULT_MANIFEST_PATH, operating_mode="campus_autonomy")
        epoch_initial = adapter.fsm.epoch
        ok = adapter.step_command(ActuationCommand(linear_x_mps=0.40, angular_z_radps=0.20, stamp_monotonic_s=20.0))
        self.assertTrue(ok.admitted)
        self.assertEqual(adapter.fsm.state, SafeHoldState.LEASE_HELD)

        # Within 250ms timeout -> no trip
        self.assertIsNone(adapter.step_watchdog(20.18))
        # Beyond 250ms timeout -> trips SAFE_HOLD and increments epoch
        hold = adapter.step_watchdog(20.30)
        self.assertIsNotNone(hold)
        self.assertEqual(hold.policy, "ZERO_TWIST_LATCH")
        self.assertEqual(adapter.fsm.state, SafeHoldState.SAFE_HOLD)
        self.assertEqual(adapter.fsm.watchdog_trips, 1)
        self.assertGreater(adapter.fsm.epoch, epoch_initial)

        # Perimeter obstacle closer than 0.16m blocks forward motion
        adapter.record_telemetry(
            TelemetrySample(
                stamp_ns=1_000_000_000,
                monotonic_s=21.0,
                x_m=0.0,
                y_m=0.0,
                z_m=0.0,
                yaw_rad=0.0,
                linear_speed_mps=0.0,
                angular_speed_radps=0.0,
                min_perimeter_range_m=0.11,
            )
        )
        blocked = adapter.step_command(ActuationCommand(linear_x_mps=0.30, stamp_monotonic_s=21.02))
        self.assertFalse(blocked.admitted)
        self.assertIn("perimeter_clearance_violation", blocked.reason)
        self.assertEqual(adapter.perimeter_blocks, 1)

        # Emergency stop latch blocks all subsequent motion until explicit clear
        adapter.latch_emergency_stop("operator_estop")
        self.assertEqual(adapter.fsm.state, SafeHoldState.ESTOP_LATCHED)
        denied = adapter.step_command(ActuationCommand(linear_x_mps=0.10, stamp_monotonic_s=22.0))
        self.assertFalse(denied.admitted)
        self.assertEqual(denied.reason, "estop_latched")
        adapter.fsm.clear_estop_latch()
        self.assertEqual(adapter.fsm.state, SafeHoldState.READY)

    def test_body_authority_v1_wire_protocol_and_stationary_verification(self):
        adapter = LingAoWheeledAdapter.from_manifest_file(DEFAULT_MANIFEST_PATH)
        boot = adapter.fsm.boot_id
        ep = adapter.fsm.epoch
        self.assertEqual(adapter.fsm.body_wire_state(), f"v1 {boot} {ep} ready -")

        opened = adapter.handle_body_wire_command(f"v1 {boot} {ep} gw-1 open", now_s=50.0)
        self.assertTrue(opened.admitted)
        self.assertEqual(adapter.fsm.body_wire_state(), f"v1 {boot} {ep} held gw-1")

        drove = adapter.handle_body_wire_command(f"v1 {boot} {ep} gw-1 drive 1 0.35 0.15", now_s=50.05)
        self.assertTrue(drove.admitted)
        self.assertAlmostEqual(drove.linear_x_mps, 0.35)

        # Duplicate sequence rejected
        dup = adapter.handle_body_wire_command(f"v1 {boot} {ep} gw-1 drive 1 0.35 0.15", now_s=50.06)
        self.assertFalse(dup.admitted)
        self.assertEqual(dup.reason, "non_monotonic_sequence")

        held_zero = adapter.handle_body_wire_command(f"v1 {boot} {ep} gw-1 drive 2 0 0", now_s=50.08)
        self.assertTrue(held_zero.admitted)
        self.assertEqual(adapter.fsm.body_wire_state(), f"v1 {boot} {ep} held gw-1")

        # Stop releases lease and advances epoch
        stopped = adapter.handle_body_wire_command(f"v1 {boot} {ep} gw-1 stop", now_s=50.10)
        self.assertTrue(stopped.admitted)
        self.assertEqual(adapter.fsm.epoch, ep + 1)
        self.assertEqual(adapter.fsm.body_wire_state(), f"v1 {boot} {ep + 1} ready -")

        # Verify stationary proof over >= 0.6s quiet window
        for idx in range(8):
            adapter.record_telemetry(
                TelemetrySample(
                    stamp_ns=2_000_000_000 + idx * 100_000_000,
                    monotonic_s=60.0 + idx * 0.10,
                    x_m=1.25,
                    y_m=-0.40,
                    z_m=0.0,
                    yaw_rad=0.5,
                    linear_speed_mps=0.002,
                    angular_speed_radps=0.004,
                )
            )
        snap = adapter.telemetry_snapshot()
        self.assertTrue(snap["stationary_verified"])
        self.assertGreaterEqual(snap["stationary_samples"], 6)

    def test_heterogeneous_quadruped_subclass_onboards_with_holonomic_vy_and_stand_lock(self):
        quad_manifest = load_embodiment_manifest(MANIFEST_DIR / "unitree_go1_quadruped.json")
        quad = QuadrupedDummyAdapter(quad_manifest)
        res = quad.step_command(ActuationCommand(linear_x_mps=0.8, linear_y_mps=0.35, angular_z_radps=0.5, stamp_monotonic_s=1.0))
        self.assertTrue(res.admitted)
        self.assertAlmostEqual(res.linear_y_mps, 0.35)
        hold = quad.step_watchdog(1.5)
        self.assertIsNotNone(hold)
        self.assertEqual(hold.policy, "STAND_LOCK")


if __name__ == "__main__":
    unittest.main()
