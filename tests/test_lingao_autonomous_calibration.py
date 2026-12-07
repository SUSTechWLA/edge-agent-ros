"""Unit & contract tests for SDD-059 AC-34..AC-38 LingAo autonomous calibration & operator assist."""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from agent import planning
from calibration import board_deficit, circle_target, view_planner
from calibration.board_ros import BoardSource
from calibration.board_session import Station, digest, encoded
from calibration.hardware_profile import validate_hardware_mobile_profile
from edge_contracts import capture_navigation as cap_nav
from navigation.lingao_perimeter_bridge import build_directional_perimeter_ranges
from navigation.view_motion_actors import poll_hmi_takeover, scan_clear
from navigation.view_motion_site import ViewLedger, guard_site
from physical_ledger import PhysicalError
from perception.slam_gnss_bridge import fuse_asymmetric_lidars_to_scan
from scripts import calibration_station as station_cli


def _make_archive_b64(rgb: np.ndarray, k: np.ndarray, cloud: np.ndarray, stamp_ns: int, frame: str = "camera_color_optical_frame") -> tuple[str, str]:
    meta = {
        "frames": {"camera": frame, "front": "front_mid360"},
        "stamp_ns": stamp_ns,
        "stamps_ns": {"camera": stamp_ns, "info": stamp_ns, "front": stamp_ns},
    }
    buf = io.BytesIO()
    np.savez_compressed(buf, rgb=rgb, k=k, cloud_front=cloud, metadata=np.array(json.dumps(meta)))
    raw = buf.getvalue()
    return base64.b64encode(raw).decode("ascii"), hashlib.sha256(raw).hexdigest()


def _synthetic_pose_obs(obs_id: int, *, x_m: float, z_m: float = 2.6, pitch_rad: float = 0.0, yaw_rad: float = 0.0) -> dict:
    """Construct a geometrically consistent paired camera + front-LiDAR four-hole board observation."""
    k = np.array([[520.0, 0.0, 320.0], [0.0, 520.0, 240.0], [0.0, 0.0, 1.0]])
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    cy, sy = math.cos(yaw_rad), math.sin(yaw_rad)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]])
    ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    rot = ry @ rx
    center = np.array([x_m, 0.0, z_m], dtype=float)
    signs = circle_target.SIGNS
    marker_local = np.concatenate([p * [0.55, 0.35] + 0.10 * signs for p in signs])
    marker_3d = np.column_stack([marker_local, np.zeros(len(marker_local))]) @ rot.T + center
    uv_h = marker_3d @ k.T
    uv = (uv_h[:, :2] / uv_h[:, 2:]).tolist()

    holes_cam = (np.column_stack([signs * [0.25, 0.20], np.zeros(4)]) @ rot.T) + center
    normal_cam = rot[:, 2]
    if float(normal_cam @ center) < 0:
        normal_cam = -normal_cam
    cam_plane = {
        "center_m": center.tolist(),
        "normal": normal_cam.tolist(),
        "offset_m": float(normal_cam @ center),
        "reprojection_rms_px": 0.35,
        "corners_px": uv,
        "corner_count": 16,
        "marker_ids": [1, 2, 4, 3],
        "all_marker_corners_m": marker_3d.tolist(),
        "marker_modules_per_side": 8,
        "holes_m": holes_cam.tolist(),
        "image_size_px": [640, 480],
    }
    # True rigid transform from front_mid360 -> camera_color_optical_frame: translation [0.02, 0.20, -0.045]
    t_true = np.array([0.02, 0.20, -0.045])
    holes_lidar = holes_cam - t_true
    lidar_center = holes_lidar.mean(axis=0)
    lidar_plane = {
        "center_m": lidar_center.tolist(),
        "normal": normal_cam.tolist(),
        "offset_m": float(normal_cam @ lidar_center),
        "holes_m": holes_lidar.tolist(),
        "point_count": 640,
        "plane_rms_m": 0.002,
    }
    return {
        "id": str(obs_id),
        "camera": cam_plane,
        "lidars": {"front": lidar_plane},
        "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
    }


class LingAoAutonomousCalibrationTests(unittest.TestCase):
    def test_stationary_projection_includes_current_pose_for_signed_zero(self):
        for x in (0.0, -0.0):
            for y in (0.0, -0.0):
                phases = view_planner.motion_phases(dict(x_m=x, y_m=y, yaw_rad=0.0))
                self.assertTrue(phases)
                self.assertTrue(all(pose == (0.0, 0.0, 0.0) for pose in phases))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.station_dir = ROOT / "calibration/station"
        self.profile = json.loads((self.station_dir / "gazebo-fixed-rover.json").read_bytes())
        # Shorten clip window in unit tests to 2 frames / 0.1s while keeping full 2-interval stationary check
        self.caps = {
            tool["id"]: tool
            for path in (self.station_dir / "tools").glob("*.json")
            if (tool := json.loads(path.read_bytes()))
        }
        pin = {
            "class": "physical",
            "plugin_id": "navigation.pose_motion",
            "name": "move_to_pose",
            "version": "1.5.0",
            "binding": "sha256:" + "a" * 64,
            "content_digest": "sha256:" + "b" * 64,
            "provider_id": "navigation.pose_executor",
            "verifier_id": "navigation.pose_witness",
            "resource_id": "rover.base",
        }
        self.caps["move_to_pose"] = {
            "id": "move_to_pose",
            "version": "1.5.0",
            "effect": "actuation",
            "description": "Drive rover to stamped pose",
            "parameters": {"goal_ref": "string"},
            "_physical": pin,
        }
        self.policy_path = self.station_dir / "feedback.json"
        self.grants_env = {"EDGE_FEEDBACK_GOAL_MOTION_GRANTS": str(self.station_dir / "autonomous-board-motion.json")}
        self.planner_profile = {"version": "test", "protocol": "http-planner", "url": "http://test.invalid"}

    def _open_station(self) -> Station:
        st = Station(self.profile, Path(self.tmp.name) / "cal-state", self.station_dir / "plugins/runtime")
        st.method.spec["clip"] = {"frames": 2, "duration_s": 0.05, "max_gap_s": 1.5, "max_drift_m": 0.018, "max_rotation_deg": 1.5}
        return st

    def test_ac45_original_locked_manual_capture_finishes_without_motion_capability(self):
        from agent.kernel import authorization
        task = {"id": "old-task", "text": "自主标定", "steps": []}
        caps = {key: value for key, value in self.caps.items() if key != "move_to_pose"}
        goal = {"tool": "verify_sensor_extrinsics", "field": "verified", "equals": True, "operator_pause_field": "paused_for_operator"}
        def completed(tool, evidence, feedback):
            task["steps"].append(dict(tool=tool, status="SUCCEEDED", evidence=evidence, feedback=feedback,
                                      operation_id=f"old-task/step/{len(task['steps']) + 1}"))
        with patch.dict("os.environ", self.grants_env, clear=False):
            digest = authorization.station_motion_grant(task["text"],goal["tool"])["digest"]
            original = dict(goal=goal, station_grant=digest, required_motion_tools=["move_to_pose"])
            completed("sensor_calibration_status", {}, original)
            completed("inspect_calibration_view", {"front_placement_confirmed": True}, original)
            completed("record_board_sample", {"enough_distinct_poses_for_fit": False, "candidate_ready": False}, original)
            completed("plan_capture_views", {"board_operator_needed": True}, original)
            completed("adjust_calibration_board", {"paused_for_operator": True, "waiting_for_operator": True, "operator_zone_clear_required": True,
                                                   "outcome": "board_missing_in_lidar"}, original)
            for changed in ("explicit_motion", "no_placement", "foreign_capture"):
                guarded = json.loads(json.dumps(task))
                if changed == "explicit_motion":
                    guarded["text"] = "请让机器人换位标定，不要动板"
                elif changed == "no_placement":
                    guarded["steps"][1]["evidence"]["front_placement_confirmed"] = False
                else:
                    guarded["steps"][-1]["operation_id"] = "other-task/step/5"
                with self.subTest(changed=changed), self.assertRaises(planning.Refused):
                    planning.feedback_plan(guarded, caps, self.policy_path, None, use_skills=True,
                        model_profile=self.planner_profile,
                        model_request=lambda *args: {"goal": "sensor_calibration", "tool": "decline", "args": {}, "reason": "缺少运动权限"})
            for expected, facts in [
                ("adjust_calibration_board", {"board_operator_needed": True, "enough_distinct_poses_for_fit": False}),
                ("adjust_calibration_board", {"board_operator_needed": False, "enough_distinct_poses_for_fit": True}),
                ("fit_sensor_extrinsics", {"candidate_ready": True}),
                ("verify_sensor_extrinsics", {"verified": True}),
            ]:
                _, steps = planning.feedback_plan(task, caps, self.policy_path, None, use_skills=True,
                                  model_request=lambda *args: self.fail("locked capture did not use the station Skill"))
                chosen = steps[-1]
                self.assertEqual(chosen["tool"], expected)
                self.assertTrue(chosen["feedback"]["locked_operator_continuation"])
                self.assertNotIn("physical_pin", chosen)
                self.assertNotIn("required_motion_tools", chosen["feedback"])
                completed(expected, facts, chosen["feedback"])
                caps = self.caps  # Even if the executor comes back, a locked continuation stays stationary.

    def test_ac45_cross_task_start_preserves_existing_station_lock(self):
        st = self._open_station()
        old_id = "operator-in-zone"
        st.data.update(last_calibration=old_id, latest=old_id)
        st.data["tasks"][old_id] = {"operator_zone_clear_required": True, "chassis_locked_for_operator": True}
        body = dict(operation_id="other-task/step/1", arguments={}, version="1",
                    trace={"task_id": "other-task", "parent_event_id": "parent"})
        with patch.object(st, "intent", return_value="verify_sensor_extrinsics"), patch.object(st, "release_operator_lock") as release:
            result = st.poll("record", body)
        self.assertEqual(result["state"], "BLOCKED")
        self.assertEqual(st.data["last_calibration"], old_id)
        self.assertNotIn("other-task", st.data["tasks"])
        release.assert_not_called()

    def test_ac49_original_clearance_and_fresh_view_are_required_to_resume_motion(self):
        from agent.kernel import authorization
        task_id = "cal-reentry"
        task = {"id": task_id, "text": "自主标定", "steps": []}
        goal = dict(tool="verify_sensor_extrinsics", field="verified", equals=True, operator_pause_field="paused_for_operator")
        old_ref, new_ref = "view." + "a" * 20, "view." + "b" * 20
        def complete(tool, evidence, feedback):
            operation = f"{task_id}/step/{len(task['steps'])+1}"
            task["steps"].append(dict(tool=tool, evidence=evidence, feedback=feedback, status="SUCCEEDED", operation_id=operation))
            return operation
        with patch.dict("os.environ", self.grants_env):
            grant = authorization.station_motion_grant(task["text"], goal["tool"])
            original = dict(goal=goal, station_grant=grant["digest"], required_motion_tools=["move_to_pose"])
            complete("sensor_calibration_status", {}, original)
            complete("inspect_calibration_view", {"front_placement_confirmed": True}, original)
            complete("plan_capture_views", {"board_operator_needed": True,
                     "view_options": [dict(ref=old_ref,base_xy_yaw=[0.2,0.,0.])]}, original)
            complete("adjust_calibration_board", dict(paused_for_operator=True, operator_zone_clear_required=True),
                     dict(original, locked_operator_continuation=True))
            def choose_motion(_url, ctx, _timeout):
                self.assertIn("move_to_pose", ctx["tools"])
                return dict(goal="sensor_calibration", tool="move_to_pose", args={"goal_ref":new_ref}, reason="新的现场观测")
            _, steps = planning.feedback_plan(task, self.caps, self.policy_path, None, use_skills=True)
            self.assertEqual(steps[-1]["tool"], "plan_capture_views")
            self.assertTrue(steps[-1]["feedback"]["operator_clearance_probe"])
            self.assertNotIn("physical_pin", steps[-1])
            op = complete(steps[-1]["tool"], {}, steps[-1]["feedback"])
            receipt = dict(task_id=task_id, confirmed_at_ns="300")
            source = dict(task_id=task_id, operation_id=op, stamp_ns="301")
            facts = dict(source=source, operator_zone_clear_receipt=receipt, operator_zone_clear_required=False,
                         view_options=[dict(ref=new_ref, base_xy_yaw=[.18,.1,0.])], board_operator_needed=False)
            for change in ("missing", "other_task", "wrong_source", "pre_clear"):
                invalid = deepcopy(facts)
                if change == "missing": invalid.pop("operator_zone_clear_receipt")
                if change == "other_task": invalid["operator_zone_clear_receipt"]["task_id"] = "other"
                if change == "wrong_source": invalid["source"]["operation_id"] = f"{task_id}/step/3"
                if change == "pre_clear": invalid["source"]["stamp_ns"] = "300"
                task["steps"][-1]["evidence"] = invalid
                with self.subTest(change=change):
                    self.assertEqual(planning.operator_continuation_state(task,"plan_capture_views",grant),(True,0))
            task["steps"][-1]["evidence"] = facts
            _, steps = planning.feedback_plan(task, self.caps, self.policy_path, None, use_skills=False,
                                              model_profile=self.planner_profile, model_request=choose_motion)
            self.assertEqual(steps[-1]["args"]["goal_ref"], new_ref)
            self.assertIn("physical_pin", steps[-1])
            with self.assertRaisesRegex(planning.Refused, "模型参数超出站点登记范围"):
                planning.feedback_plan(task, self.caps, self.policy_path, None, use_skills=False,
                    model_profile=self.planner_profile, model_request=lambda *_: dict(goal="sensor_calibration",
                    tool="move_to_pose", args={"goal_ref":old_ref}, reason="尝试复用旧位置"))
            complete("plan_capture_views", {"operator_zone_clear_required":True}, original)
            self.assertEqual(planning.operator_continuation_state(task,"plan_capture_views",grant),(True,5))
            stale = deepcopy(facts)
            stale["source"].update(operation_id=f"{task_id}/step/7", stamp_ns="401")
            complete("plan_capture_views", stale, task["steps"][4]["feedback"])
            self.assertEqual(planning.operator_continuation_state(task,"plan_capture_views",grant),(True,5))

    def test_ac49_station_clearance_requires_matching_owner_and_fresh_sensor_stamps(self):
        st = self._open_station()
        st.profile["environment"] = "hardware"
        task_id = "cal-locked"
        task = dict(poses=[], profile=st.fingerprint, bindings={}, goal_tool="verify_sensor_extrinsics",
                    operator_zone_clear_required=True, chassis_locked_for_operator=True, locked_operator_continuation=True,
                    board_view_decision={"sample":0}, last_view_plan={"old":True}, capture_feedback={"view_plan":{"old":True}})
        st.data["last_calibration"] = task_id
        st.data["tasks"][task_id] = task
        request = dict(task_id=task_id, confirmed=True)
        with patch.dict("os.environ", {"EDGE_MOTION_LOCK_URL":"http://guard.invalid"}), patch("calibration.board_session.http") as guard:
            st.active = "cal-locked/step/3"
            with self.assertRaisesRegex(ValueError, "operation_in_progress"):
                st.confirm_zone_clear(request)
            guard.assert_not_called()
            st.active = None
            guard.return_value = dict(locked=False, task_id="other-task", confirmed_at_ns=300)
            with self.assertRaisesRegex(ValueError, "receipt_unverified"):
                st.confirm_zone_clear(request)
            self.assertTrue(task["locked_operator_continuation"])
            guard.return_value = dict(locked=False, task_id=task_id, confirmed_at_ns=300)
            cleared = st.confirm_zone_clear(request)
            self.assertEqual(cleared["confirmed_at_ns"], "300")
            self.assertEqual(st.confirm_zone_clear(request), cleared)
            self.assertEqual(len(task["zone_clear_receipts"]), 1)
            self.assertFalse(task["locked_operator_continuation"])
            self.assertNotIn("last_view_plan", task)
            self.assertNotIn("board_view_decision", task)
            op = f"{task_id}/step/4"
            result = dict(source=dict(task_id=task_id,operation_id=op,stamp_ns="310",perimeter_stamp_ns=307),
                          navigation_context={"robot":{"stamp_ns":299}}, view_options=[{"ref":"new"}], base_goal_available=True)
            with patch.object(st,"inspect_view",return_value={}), patch.object(st,"service",side_effect=lambda *_: deepcopy(result)):
                stale = st.perform(task_id,task,"plan-views",op,{})
                self.assertEqual(stale["view_options"], [])
                self.assertNotIn("operator_zone_clear_receipt", stale)
                result["navigation_context"]["robot"]["stamp_ns"] = 308
                guard.return_value = dict(locked=True, task_id="someone-else")
                self.assertFalse(st.perform(task_id,task,"plan-views",op,{})["base_goal_available"])
                guard.return_value = dict(locked=False, task_id=task_id)
                fresh = st.perform(task_id,task,"plan-views",op,{})
                self.assertEqual(fresh["operator_zone_clear_receipt"], dict(task_id=task_id,confirmed_at_ns="300"))
                self.assertEqual(fresh["view_options"], [{"ref":"new"}])

    def test_ac49_explicit_clearance_rebinds_only_view_planner_after_stable_read(self):
        from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
        st = self._open_station()
        st.registry = Path(self.tmp.name) / "test-registry"
        st.registry.mkdir()
        path = st.registry / "board.view-plan.json"
        descriptor = json.loads((self.station_dir / "plugins/runtime" / path.name).read_bytes())
        path.write_text(json.dumps(dict(descriptor,version="1.5.0")))
        service = "calibration.capture_view_plan"
        original = ServiceSnapshot(st.registry).pin(service)["binding"]
        pins = {key:"frozen-"+key for key in ("calibration.board_plane_measurement","calibration.extrinsic_fit",
                                              "calibration.extrinsic_validate")}
        task = dict(bindings={service:original,**pins}, poses=[], method_sha256=st.method.sha256,
                    chassis_locked_for_operator=True, operator_zone_clear_required=True)
        st.data["tasks"]["cal"] = task
        st.data["last_calibration"] = "cal"
        path.write_text(json.dumps(descriptor))
        body = dict(task_id="cal",operation_id="cal/step/9")
        with self.assertRaises(PluginUnavailable):
            st.service(task,"views",body)
        st.active = "cal/step/8"
        with self.assertRaisesRegex(ValueError, "operation_in_progress"):
            st.confirm_zone_clear(dict(task_id="cal",confirmed=True))
        self.assertEqual(task["bindings"][service], original)
        st.active = None
        receipt = st.confirm_zone_clear(dict(task_id="cal",confirmed=True))
        self.assertEqual(receipt["previous_view_binding"], original)
        self.assertEqual(task["bindings"], pins)
        for change in ({"draining":True}, {"version":"1.5.2"}):
            path.write_text(json.dumps(descriptor))
            def mutate(*_args, **_kwargs):
                path.write_text(json.dumps(dict(descriptor,**change)))
                return {}
            with patch("calibration.board_session.http",side_effect=mutate), self.assertRaises(PluginUnavailable):
                st.service(task,"views",body)
            self.assertEqual(task["bindings"], pins)
        path.write_text(json.dumps(descriptor))
        with patch("calibration.board_session.http",return_value={}):
            result = st.service(task,"views",body)["view_service_binding"]
        self.assertEqual(result["previous_binding"], original)
        self.assertEqual(result["binding"], ServiceSnapshot(st.registry).pin(service)["binding"])
        self.assertEqual(result["plugin_version"], descriptor["version"])
        self.assertEqual(result["operation_id"], body["operation_id"])
        self.assertEqual(result["confirmed_at_ns"], receipt["confirmed_at_ns"])
        self.assertEqual(task["bindings"], {service:result["binding"],**pins})
        self.assertEqual(task["method_sha256"], st.method.sha256)

    def test_ac50_method_upgrade_archives_source_and_restarts_only_original_task(self):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.request import Request, urlopen
        from calibration.board_session import SessionHandler

        self.profile["environment"] = "hardware"
        st = self._open_station()
        task_id = "cal-epoch"
        old = "b"*64
        original = dict(profile=digest(encoded([st.base_profile_sha256,old,st.geometry])),method_sha256=old,
                        goal_tool="verify_sensor_extrinsics",poses=[{"sha256":"a"*64}],bindings={"metric":"old"},
                        candidate={"old":True},board_view_decision={"old":True},last_view_plan={"old":True},
                        phase="PAUSED_FOR_OPERATOR",locked_operator_continuation=True,operator_zone_clear_required=True,
                        chassis_locked_for_operator=True,active_view_requested=True)
        before = deepcopy(original)
        st.data.update(last_calibration=task_id, tasks={task_id:original, "unrelated":{"preserved":True}})
        st.data["ops"][task_id + "/step/8"] = dict(state="SUCCEEDED",evidence={"old":True})
        st.save()
        folder=st.root/"captures"/task_id
        folder.mkdir(parents=True)
        raw=folder/("a"*64+".json")
        raw.write_bytes(b"original sample")
        args = {k:v for k,v in st.method_upgrade_preview(task_id).items() if k.endswith("sha256") or k=="task_id"}
        args.update(confirmed=True, reason="installed corrected hole extraction", operation_id=task_id+"/method-upgrade/r1")
        lock = dict(locked=True,task_id=task_id,unsettled_operations=0)
        with patch.dict("os.environ",{"EDGE_MOTION_LOCK_URL":"http://guard.invalid"}), \
                patch.object(st,"agent_state",return_value="BLOCKED") as agent_state, \
                patch("calibration.board_session.http") as guard:
            for change in ({"task_id":"other"}, {"locked":False}, {"unsettled_operations":1}, {"unsettled_operations":None}):
                guard.return_value=dict(lock,**change)
                with self.assertRaisesRegex(ValueError,"settled_original"):
                    st.upgrade_method(args)
            guard.return_value=lock
            st.active=task_id+"/step/9"
            with self.assertRaisesRegex(ValueError,"idle_locked"):
                st.upgrade_method(args)
            st.active=None
            agent_state.return_value="RUNNING"
            with self.assertRaisesRegex(ValueError,"idle_locked"):
                st.upgrade_method(args)
            agent_state.return_value="PAUSED"
            with self.assertRaisesRegex(ValueError,"source_identity_changed"):
                st.upgrade_method(dict(args,old_method_sha256="e"*64))
            self.assertEqual(st.data["tasks"][task_id],before)
            with patch("calibration.board_session.checkpoint",side_effect=OSError("disk full")),self.assertRaises(OSError):
                st.upgrade_method(args)
            self.assertEqual(st.data["tasks"][task_id],before)
            with ThreadingHTTPServer(("127.0.0.1",0),SessionHandler) as server:
                server.station = st
                worker = Thread(target=server.serve_forever,daemon=True)
                worker.start()
                try:
                    route = f"http://127.0.0.1:{server.server_port}/method-upgrade"
                    with urlopen(route+"?task_id="+task_id,timeout=2) as response:
                        advertised = json.load(response)
                    self.assertEqual(advertised["new_method_sha256"],args["new_method_sha256"])
                    with urlopen(Request(route,data=encoded(args),headers={"Content-Type":"application/json"}),timeout=2) as response:
                        receipt = json.load(response)
                finally:
                    server.shutdown()
                    worker.join()
            self.assertEqual(st.upgrade_method(args),receipt)
        self.assertEqual(receipt["archived_pose_count"],1)
        self.assertEqual(receipt["accepted_poses"],0)
        restored=Station(self.profile,st.root,st.registry)
        self.assertEqual(restored.upgrade_method(args),receipt)
        with self.assertRaisesRegex(ValueError,"operation_conflict"):
            restored.upgrade_method(dict(args,reason="replaced request"))
        epoch=restored.data["tasks"][task_id]
        self.assertEqual(epoch["poses"],[])
        self.assertEqual(epoch["bindings"],{})
        self.assertNotIn("candidate",epoch)
        self.assertNotIn("board_view_decision",epoch)
        self.assertTrue(epoch["chassis_locked_for_operator"])
        self.assertEqual(epoch["profile"],st.fingerprint)
        self.assertEqual(epoch["method_sha256"],st.method.sha256)
        self.assertEqual(restored.data["method_upgrades"][args["operation_id"]]["archived_task"],before)
        self.assertEqual(restored.data["tasks"]["unrelated"],{"preserved":True})
        self.assertEqual(restored.data["ops"][task_id+"/step/8"]["evidence"],{"old":True})
        self.assertEqual(raw.read_bytes(),b"original sample")
        op = task_id + "/step/9"
        row = dict(operation_id=op,arguments={},kind="plan-views",state="RUNNING")
        restored.data["ops"][op] = row
        restored.run(task_id,epoch,"plan-views",row)
        result = row["evidence"]
        self.assertEqual(result["calibration_epoch"],receipt["calibration_epoch"])
        self.assertEqual(result["accepted_poses"],0)
        self.assertFalse(result["candidate_ready"] or result["enough_distinct_poses_for_fit"])
        self.assertTrue(result["operator_zone_clear_required"])

    def test_ac76_registered_method_switches_same_task_with_maintenance_reconciliation(self):
        from edge_contracts.calibration_method import SPEC_FIELDS, description_digest
        from edge_contracts.service_directory import PluginUnavailable
        self.profile["environment"] = "hardware"
        tmp = Path(self.tmp.name)
        registry = tmp / "registry"
        registry.mkdir()
        st = Station(self.profile,tmp/"es",registry)
        old_sha = st.method.sha256
        old_task = dict(profile=st.fingerprint,method_sha256=old_sha,poses=[{"sha256":"old"}],bindings={},
                        goal_tool="verify_sensor_extrinsics",phase="MORE_VIEWS",user_paused=True,
                        chassis_locked_for_operator=False,operator_zone_clear_required=False,
                        motion_reentry_clearance={"task_id":"original","confirmed_at_ns":"1"})
        st.data.update(last_calibration="original",tasks={"original":deepcopy(old_task),"independent":{"untouched":True}})
        st.save()
        service = "calibration.method.four_hole_121"
        descriptor = dict(schema_version=1,id="test.calibration-v2",version="1.2.1",provides=[service],requires=[],
                          endpoint="http://candidate.invalid/method")
        path = registry / "test.calibration-v2.json"
        path.write_text(json.dumps(descriptor))
        sha = "b"*64
        spec = {k:v for k,v in st.method.spec.items() if k in SPEC_FIELDS}
        description = dict(method=spec,method_sha256=sha,actions=["describe","detect","measure","views","fit","verify",
                          "score_view_geometry"],source_modules={"calibration.module":sha})
        physical = {"locked":False,"task_id":None,"unsettled_operations":0}
        lock_calls = []
        faults = {}

        def request(url,body=None,timeout=None):
            if url.endswith("/lock-status"):
                return dict(physical)
            if url.endswith("/operator-lock"):
                lock_calls.append(dict(body))
                physical.update(locked=True,task_id=body["task_id"],operation_id=body["operation_id"])
                if faults.pop("lost_response",False):
                    raise OSError("lost acknowledgment")
                return dict(physical)
            self.assertEqual(url,descriptor["endpoint"])
            action = body["action"]
            result = description if action=="describe" else {"action":action}
            if faults.get("remove") and action!="describe":
                path.unlink()
            if faults.get("drain") and action!="describe":
                path.write_text(json.dumps(dict(descriptor,draining=True)))
            if action!="describe":
                self.assertEqual(body["method_sha256"],sha)
                self.assertEqual(body["expected_description_sha256"],description_digest(description))
            return dict(schema_version=1,method_sha256=faults.get("bad_sha",sha),result=result)

        with patch("calibration.board_session.http",side_effect=request), \
             patch.dict("os.environ",{"EDGE_MOTION_LOCK_URL":"http://guard.invalid"}), \
             patch.object(st,"agent_state",return_value="PAUSED"):
            p = st.method_upgrade_preview("original",service)
            req = {k:v for k,v in p.items() if k.endswith("sha256") or k in ("task_id","method_service","expected_binding")}
            req.update(operation_id="original/method-upgrade/v2",reason="field detector repair",confirmed=True,
                       acquire_maintenance_lock=True)
            for bad_guard in ({"locked":True,"task_id":"another"},{"unsettled_operations":1}):
                old = dict(physical)
                physical.update(bad_guard)
                with self.assertRaisesRegex(ValueError,"settled_original"):
                    st.upgrade_method(req)
                physical.update(old)
            for bad_req in (dict(req,new_method_sha256=old_sha),dict(req,expected_binding="0"*64)):
                with self.assertRaises((ValueError,PluginUnavailable)):
                    st.upgrade_method(bad_req)
            st.active = "original/step/1"
            with self.assertRaisesRegex(ValueError,"idle_locked"):
                st.upgrade_method(req)
            st.active = None
            spec["min_holdout"] += 1
            with self.assertRaisesRegex(ValueError,"incompatible"):
                st.upgrade_method(req)
            spec["min_holdout"] -= 1
            self.assertEqual(lock_calls,[])
            self.assertEqual(st.data["tasks"]["original"],old_task)
            faults["lost_response"] = True
            with self.assertRaisesRegex(OSError,"lost acknowledgment"):
                st.upgrade_method(req)
            self.assertEqual(st.data["tasks"]["original"]["poses"],old_task["poses"])
            with self.assertRaisesRegex(ValueError,"operation_conflict"):
                st.upgrade_method(dict(req,reason="different after lost ack"))
            receipt = st.upgrade_method(req)
            self.assertEqual(st.upgrade_method(req),receipt)
            self.assertEqual(set(call["operation_id"] for call in lock_calls),{req["operation_id"]})
            self.assertTrue(physical["locked"])
            self.assertEqual(receipt["archived_pose_count"],1)
            data = st.data["tasks"]["original"]
            self.assertEqual(data["poses"],[])
            self.assertEqual(st.data["tasks"]["independent"],{"untouched":True})
            self.assertIn(req["operation_id"],st.data["method_upgrades"])
            self.assertEqual(st.data["method_upgrade_lock_intents"],{})
            with patch("calibration.board_session.selected",side_effect=AssertionError("new source imported locally")):
                restarted = Station(self.profile,st.root,registry)
                self.assertEqual(restarted.method.sha256,sha)
                self.assertEqual(restarted.upgrade_method(req),receipt)
                self.assertEqual(restarted.service(data,"measure",{}),{"action":"measure"})
                self.assertEqual(restarted.method.call("score_view_geometry",[]),{"action":"score_view_geometry"})
                from urllib.error import HTTPError
                for detail, expected_state in (("calibration_method_source_changed","BLOCKED"),
                                              ("geometry_rejected:insufficient spread of target poses","SUCCEEDED")):
                    state_task = deepcopy(data)
                    row = dict(kind="fit",operation_id="original/step/3",arguments={},state="RUNNING")
                    error = HTTPError("http://candidate.invalid/method",422,"rejected",None,io.BytesIO(encoded({"error":detail})))
                    with patch.object(restarted,"perform",side_effect=error):
                        restarted.run("original",state_task,"fit",row)
                    self.assertEqual(row["state"],expected_state)
                    if expected_state=="SUCCEEDED":
                        self.assertEqual(row["evidence"]["outcome"],"geometry_rejected")
                faults["bad_sha"] = old_sha
                with self.assertRaisesRegex(ValueError,"response_identity"):
                    restarted.service(data,"measure",{})
                faults.pop("bad_sha")
                faults["drain"] = True
                self.assertEqual(restarted.service(data,"measure",{}),{"action":"measure"})
                with self.assertRaises(PluginUnavailable):
                    restarted.method.pin(admit=True)
                fresh = dict(operation_id="original/step/2",version="2",arguments={},
                             trace={"task_id":"original","parent_event_id":"parent"})
                with patch.object(restarted,"intent",return_value="verify_sensor_extrinsics"):
                    self.assertEqual(restarted.poll("record",fresh)["state"],"BLOCKED")
                    self.assertNotIn(fresh["operation_id"],restarted.data["ops"])
                faults.pop("drain")
                faults["remove"] = True
                with self.assertRaises(PluginUnavailable):
                    restarted.service(data,"measure",{})
            path.write_text(json.dumps(descriptor))
            rollback = {k:v for k,v in st.method_upgrade_preview("original").items() if k.endswith("sha256") or k=="task_id"}
            rollback.update(operation_id="original/method-upgrade/rollback",reason="revert",confirmed=True)
            st.upgrade_method(rollback)
            self.assertEqual(st.method.sha256,old_sha)
            self.assertEqual(st.data["method_upgrades"][rollback["operation_id"]]["archived_task"]["method_release"],data["method_release"])
            self.assertTrue(physical["locked"])

    def test_ac50_feedback_preserves_original_grant_and_ignores_old_fit_and_route(self):
        from agent.kernel import authorization
        task = dict(id="cal-epoch",text="自主标定",steps=[])
        goal = dict(tool="verify_sensor_extrinsics",field="verified",equals=True)
        with patch.dict("os.environ", self.grants_env):
            grant = authorization.station_motion_grant(task["text"],goal["tool"])
            fb=dict(goal=goal,station_grant=grant["digest"],required_motion_tools=["move_to_pose"])
            for tool,facts in [
                ("inspect_calibration_view",dict(front_placement_confirmed=True)),
                ("plan_capture_views",dict(view_options=[dict(ref="view."+"a"*20,base_xy_yaw=[1,0,0])])),
                ("fit_sensor_extrinsics",dict(candidate_ready=True,enough_distinct_poses_for_fit=True)),
                ("plan_capture_views",dict(calibration_epoch="1"*64,candidate_ready=False,
                                           enough_distinct_poses_for_fit=False,board_operator_needed=True)),
            ]:
                task["steps"].append(dict(status="SUCCEEDED",operation_id=f"cal-epoch/step/{len(task['steps'])+1}",
                                          tool=tool,evidence=facts,feedback=fb))
            def choose(_url, context, _timeout):
                self.assertNotIn("placement",context.get("unmet_inputs",{}))
                self.assertFalse({"move_to_pose","fit_sensor_extrinsics","verify_sensor_extrinsics"} & context["tools"].keys())
                self.assertEqual([s["tool"] for s in context["observations"]],["plan_capture_views"])
                return dict(tool="adjust_calibration_board",goal="sensor_calibration",args={},reason="新阶段尚未采样")
            _, steps = planning.feedback_plan(task,self.caps,self.policy_path,None,use_skills=False,
                                               model_profile=self.planner_profile,model_request=choose)
            self.assertEqual(steps[-1]["feedback"]["station_grant"],grant["digest"])
            self.assertEqual(steps[:-1],task["steps"])

    def test_goal_budget_reload_keeps_complete_history_and_hard_ceiling(self):
        from agent.kernel import authorization, feedback_admission
        path = Path(self.tmp.name)/"site-feedback.json"
        path.write_bytes(self.policy_path.read_bytes())
        policy = json.loads(path.read_bytes())
        task = dict(id="budget-cal",text="自主标定",steps=[])
        goal = dict(tool="verify_sensor_extrinsics",field="verified",equals=True)
        with patch.dict("os.environ",self.grants_env):
            grant = authorization.station_motion_grant(task["text"],goal["tool"])
            fb = dict(goal=goal,station_grant=grant["digest"],required_motion_tools=["move_to_pose"])
            def add(tool, facts):
                task["steps"].append(dict(tool=tool,feedback=fb,status="SUCCEEDED",evidence=facts,
                                          operation_id=f"budget-cal/step/{len(task['steps'])+1}"))
            add("inspect_calibration_view",{"front_placement_confirmed":True})
            def fill_to(count):
                while len(task["steps"]) < count:
                    epoch = "1" if len(task["steps"]) < 23 else "2"
                    add("record_board_sample",dict(calibration_epoch=epoch*64,enough_distinct_poses_for_fit=False))
            def plan():
                def choose(*args):
                    return dict(tool="plan_capture_views",goal="sensor_calibration",args={},reason="核对所缺侧向视角")
                return planning.feedback_plan(task,self.caps,path,None,use_skills=False,
                                              model_profile=self.planner_profile,model_request=choose)
            fill_to(42)
            with self.assertRaisesRegex(planning.Refused,"决策预算"):
                plan()
            prior_digest = feedback_admission.policy_snapshot(path)[1]
            policy["goals"]["sensor_calibration"]["max_steps"] = 62
            path.write_text(json.dumps(policy))
            self.assertEqual(policy["max_steps"],42)
            self.assertEqual(policy["goals"]["camera_intrinsic_estimation"]["max_steps"],60)
            self.assertEqual(authorization.station_motion_grant(task["text"],goal["tool"])["digest"],grant["digest"])
            self.assertNotEqual(feedback_admission.policy_snapshot(path)[1],prior_digest)
            previous = deepcopy(task["steps"])
            _,steps = plan()
            self.assertEqual(steps[:-1],previous)
            self.assertEqual(steps[-1]["tool"],"plan_capture_views")
            self.assertEqual(steps[-1]["feedback"]["station_grant"],grant["digest"])
            fill_to(61)
            self.assertEqual(len(plan()[1]),62)
            fill_to(62)
            with self.assertRaisesRegex(planning.Refused,"决策预算"):
                plan()
            policy["goals"]["sensor_calibration"]["max_steps"] = 99
            path.write_text(json.dumps(policy))
            fill_to(63)
            self.assertEqual(len(plan()[1]),64)
            fill_to(64)
            with self.assertRaisesRegex(planning.Refused,"决策预算"):
                plan()

    def test_fault_1_rear_only_lidar_never_outputs_16m_ahead_and_blocks_forward_motion(self):
        """AC-35: When front Mid-360 & D435 depth drop out while rear Mid-360 streams, forward is NaN/unobserved (never 16 m)."""
        rear_obstacle = [(1.03, 0.11, 0.0)]  # ~1.20 m behind base_foot
        scan_ranges = build_directional_perimeter_ranges(
            front_pts=[],
            rear_pts=rear_obstacle,
            depth_scan=[],
            front_fresh=False,
            rear_fresh=True,
            depth_fresh=False,
            num_bins=360,
            range_max=16.0,
        )
        self.assertEqual(len(scan_ranges), 360)
        # Forward sector (-60 deg .. +60 deg -> bins 120..240) MUST be NaN, NEVER 16.0!
        forward_bins = scan_ranges[120:241]
        self.assertTrue(all(math.isnan(v) for v in forward_bins), forward_bins[:10])
        self.assertFalse(any(v == 16.0 for v in forward_bins if not math.isnan(v)))
        # Rear obstacle near -pi (bins 0..5, 355..360) IS detected < 1.30 m
        rear_vals = [v for v in (scan_ranges[:6] + scan_ranges[-6:]) if not math.isnan(v)]
        self.assertTrue(rear_vals and min(rear_vals) < 1.30)

        # Guard blocks forward motion (v > 0) and turning (w != 0), while allowing clear reverse only when rear is clear
        ros_scan = SimpleNamespace(angle_min=-math.pi, angle_increment=math.tau / 360, range_min=0.12,
                                   range_max=16.0, ranges=scan_ranges,
                                   header=SimpleNamespace(frame_id="fixture_clearance",
                                                          stamp=SimpleNamespace(sec=1, nanosec=0)))
        self.assertFalse(scan_clear(ros_scan, 0.08, 0.0))
        self.assertFalse(scan_clear(ros_scan, 0.0, 0.10))

        # BoardSource._scan + capture_navigation + view_planner mark forward unobserved (front=None, clearance=0.0)
        decoded = BoardSource._scan(ros_scan)
        self.assertIn("unobserved_bins", decoded)
        sec = cap_nav.sectors(decoded)
        self.assertIsNone(sec["front"])
        self.assertIsNotNone(sec["rear"])
        self.assertEqual(cap_nav.clearance(decoded, (0.45, 0.0)), 0.0)

        obs0 = _synthetic_pose_obs(1_000_000_000, x_m=0.0, z_m=2.8)
        prof = deepcopy(self.profile)
        prof["solver"]["four_hole_board"] = prof["four_hole_board"]
        camera = {
            "width": 640,
            "height": 480,
            "k": np.array([[520.0, 0.0, 320.0], [0.0, 520.0, 240.0], [0.0, 0.0, 1.0]]),
            "plane": obs0["camera"],
            "navigation": {
                "robot": {
                    "frame": "boot_odom",
                    "epoch": "a" * 32 + ":1",
                    "stamp_ns": 1_000_000_000,
                    "position_m": [0.0, 0.0, 0.0],
                    "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "yaw_rad": 0.0,
                },
                "scan": decoded,
            },
        }
        obs_meta = {
            "archive_sha256": "a" * 64,
            "camera_stamp_ns": "1000000000",
            "camera_frame": prof["camera"]["frame"],
            "profile_sha256": "b" * 64,
            "method_sha256": "c" * 64,
            "camera_pose_observed": True,
        }
        plan_res = view_planner.plan_views("task-1", "task-1/step/3", obs_meta, camera, [], prof)
        self.assertFalse(plan_res["front_direction_observed"])
        self.assertGreater(plan_res["rejected"]["unobserved_motion_direction"], 0)
        # Forward base goals must all be rejected when front hemisphere is blind
        self.assertFalse(any(opt["base_xy_yaw"][0] > 0 for opt in plan_res["view_options"]))

    def test_positive_case_1_autonomous_all_views_zero_operator_prompts(self):
        """AC-34 & AC-37 Case ①: Board already visible -> starts directly, completes 5 views autonomously with 0 human prompts."""
        st = self._open_station()
        task_id = "cal-auto-1"
        rgb = np.zeros((480, 640, 3), dtype=np.uint8)
        k = np.array([[520.0, 0.0, 320.0], [0.0, 520.0, 240.0], [0.0, 0.0, 1.0]])
        cloud = np.zeros((32, 3), dtype=np.float32)

        # Verify natural-language utterance "帮我标定当前传感器" activates autonomous motion grant
        agent_task = {"id": task_id, "text": "帮我标定当前传感器", "state": "RUNNING", "steps": []}
        with patch.dict("os.environ", self.grants_env, clear=False):
            _, planned = planning.feedback_plan(
                agent_task,
                self.caps,
                self.policy_path,
                None,
                model_profile=self.planner_profile,
                model_request=lambda u, b, t: {
                    "goal": "sensor_calibration",
                    "tool": "inspect_calibration_view",
                    "args": {},
                    "reason": "核对初始共同视野",
                },
            )
        self.assertTrue(planned[0]["feedback"]["placement_required"])
        self.assertEqual(planned[0]["feedback"]["required_motion_tools"], ["move_to_pose"])

        # Step 1: Board is ALREADY visible in joint view -> confirms in 2 frames with zero WAITING_FOR_FRONT_BOARD prompt!
        obs_initial = _synthetic_pose_obs(1_000_000_000, x_m=0.0, z_m=2.70)
        obs_initial["camera"]["center_m"] = [0.0, 0.10, 2.70]  # grounded bottom z ~ 0.0m in base_link
        a1, sha1 = _make_archive_b64(rgb, k, cloud, 1_000_000_000)
        a2, sha2 = _make_archive_b64(rgb, k, cloud, 1_200_000_000)
        frames = iter([
            {"archive": a1, "streams": {"camera": {"fresh": True}, "front": {"fresh": True}}},
            {"archive": a2, "streams": {"camera": {"fresh": True}, "front": {"fresh": True}}},
        ])
        seen_phases: list[str] = []
        orig_note = st.note

        def spy_note(t, phase, msg):
            seen_phases.append(phase)
            return orig_note(t, phase, msg)

        def fake_service_placement(t, name, body):
            if name == "frame":
                return next(frames)
            if name == "detect":
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                stamp = 1_000_000_000 if h == sha1 else 1_200_000_000
                return {
                    "archive_sha256": h,
                    "stamp_ns": stamp,
                    "frame": "camera_color_optical_frame",
                    "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                    "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": obs_initial["camera"]}}],
                }
            if name == "measure":
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                stamp = 1_000_000_000 if h == sha1 else 1_200_000_000
                return {
                    "condition": "distinct_pose",
                    "observation": _synthetic_pose_obs(stamp, x_m=0.0, z_m=2.70),
                    "lidars": {"front": {"condition": "board_observed", "hole_count": 4, "stamp_ns": stamp}},
                }
            raise AssertionError(name)

        task_state = st.data["tasks"].setdefault(
            task_id,
            {"profile": st.fingerprint, "poses": [], "bindings": {}, "goal_tool": "verify_sensor_extrinsics",
             "active_view_requested": True, "placement_operation": f"{task_id}/step/1"},
        )
        st.data["last_calibration"] = task_id
        with patch.object(st, "service", side_effect=fake_service_placement), \
             patch.object(st, "intent", return_value="verify_sensor_extrinsics"), \
             patch.object(st, "note", side_effect=spy_note), \
             patch("calibration.board_session.time.sleep"):
            res_place = st.perform(task_id, task_state, "inspect", f"{task_id}/step/1", {})

        self.assertTrue(res_place["front_placement_confirmed"])
        self.assertFalse(res_place["operator_prompted_for_initial_placement"])
        self.assertNotIn("WAITING_FOR_FRONT_BOARD", seen_phases)
        self.assertNotIn("WAITING_FOR_TILT", seen_phases)

        # Record 5 poses (1 initial_stationary + 4 robot_relocation), verifying adjust_calibration_board is NEVER offered
        pose_specs = [
            (2_000_000_000, 0.00, 2.70, 0.00, 0.00, None),
            (4_000_000_000, 0.28, 2.55, 0.03, -0.10, (f"{task_id}/step/4", 3_500_000_000, "view." + "1" * 20)),
            (6_000_000_000, -0.28, 2.50, -0.03, 0.11, (f"{task_id}/step/7", 5_500_000_000, "view." + "2" * 20)),
            (8_000_000_000, 0.18, 2.25, 0.05, -0.07, (f"{task_id}/step/10", 7_500_000_000, "view." + "3" * 20)),
            (10_000_000_000, -0.20, 2.95, -0.04, 0.08, (f"{task_id}/step/13", 9_500_000_000, "view." + "4" * 20)),
        ]
        ok_jpg = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
        with patch("calibration.board_session.avi", return_value=b"RIFFmockavi"):
            for idx, (stamp_ns, x_m, z_m, pitch_r, yaw_r, move_meta) in enumerate(pose_specs, 1):
                obs_i = _synthetic_pose_obs(stamp_ns, x_m=x_m, z_m=z_m, pitch_rad=pitch_r, yaw_rad=yaw_r)
                task_state["motion_seen"] = move_meta is not None
                task_state["verified_motion_stop"] = (
                    {"operation_id": move_meta[0], "sensor_stamp_ns": move_meta[1], "goal_ref": move_meta[2]}
                    if move_meta else None
                )
                f1, s1 = _make_archive_b64(rgb, k, cloud, stamp_ns)
                f2, s2 = _make_archive_b64(rgb, k, cloud, stamp_ns + 220_000_000)
                clip_frames = iter([{"archive": f1, "streams": {}}, {"archive": f2, "streams": {}}])

                def fake_rec_service(t, name, body, _obs=obs_i, _cf=clip_frames, _s1=s1, _s2=s2, _st=stamp_ns):
                    if name == "frame":
                        return next(_cf)
                    if name == "detect":
                        raw = base64.b64decode(body["archive"])
                        h = hashlib.sha256(raw).hexdigest()
                        ts = _st if h == _s1 else _st + 220_000_000
                        return {
                            "archive_sha256": h,
                            "stamp_ns": ts,
                            "stamps_ns": {"camera": ts, "front": ts},
                            "frame": "camera_color_optical_frame",
                            "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                            "preview": {"jpeg": ok_jpg, "size": [640, 480]},
                            "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": _obs["camera"]}}],
                        }
                    if name == "measure":
                        return {"condition": "distinct_pose", "observation": _obs, "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
                    raise AssertionError(name)

                with patch.object(st, "service", side_effect=fake_rec_service), \
                     patch.object(st, "intent", return_value="verify_sensor_extrinsics"):
                    rec = st.perform(task_id, task_state, "record", f"{task_id}/step/{idx * 3 - 1}", {})
                self.assertEqual(rec["outcome"], "new_sample_recorded")

        self.assertTrue(rec["enough_distinct_poses_for_fit"])
        self.assertNotIn("WAITING_FOR_TILT", seen_phases)

        # Fit & independent holdout verify using real circle_target solver
        cfg = dict(self.profile["solver"], four_hole_board=self.profile["four_hole_board"])
        with patch.object(
            st,
            "service",
            side_effect=lambda t, name, body: (
                {"candidate": circle_target.fit_extrinsics(body["observations"], cfg)}
                if name == "fit"
                else circle_target.verify_extrinsics(body["candidate"], body["observations"], cfg)
            ),
        ), patch.object(st, "intent", return_value="verify_sensor_extrinsics"):
            fit_res = st.perform(task_id, task_state, "fit", f"{task_id}/step/16", {})
            self.assertTrue(fit_res["candidate_ready"])
            ver_res = st.perform(task_id, task_state, "verify", f"{task_id}/step/17", {})

        self.assertTrue(ver_res["verified"])
        self.assertTrue(ver_res["calibration_revision"].startswith("cal.rev."))
        self.assertEqual(ver_res["sensors"]["camera"]["id"], "d435_color")
        self.assertEqual(ver_res["transform_directions"]["front"]["direction"], "front_mid360 -> camera_color_optical_frame")
        prov = ver_res["sample_provenance"]
        self.assertEqual(len(prov), 5)
        self.assertEqual(prov[0]["source_kind"], "initial_stationary")
        self.assertTrue(all(r["source_kind"] == "robot_relocation" and r["motion_operation_id"] for r in prov[1:]))

    def test_positive_case_2_reachable_views_then_single_deficit_operator_assist_and_zone_clear_gate(self):
        """AC-36 & AC-37 Case ②: Robot exhausts reachable views -> locks chassis -> prompts 1 missing tilt -> auto-records into same task."""
        st = self._open_station()
        task_id = "cal-hybrid-1"
        rgb = np.zeros((480, 640, 3), dtype=np.uint8)
        k = np.array([[520.0, 0.0, 320.0], [0.0, 520.0, 240.0], [0.0, 0.0, 1.0]])
        cloud = np.zeros((32, 3), dtype=np.float32)
        ok_jpg = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")

        # Verify deficit instruction shows numeric degrees ONLY when plane normal is measurable
        unmeasured = board_deficit.analyze_extrinsic_deficit([], None, min_fit=3, min_holdout=2)
        self.assertFalse(unmeasured["measurable"])
        self.assertNotIn("°", unmeasured["instruction"])
        measured = board_deficit.analyze_extrinsic_deficit(
            [_synthetic_pose_obs(1, x_m=0.0, z_m=2.6)],
            _synthetic_pose_obs(1, x_m=0.0, z_m=2.6)["camera"],
            min_fit=3,
            min_holdout=2,
        )
        self.assertTrue(measured["measurable"])
        self.assertIn("15°", measured["instruction"])

        # Seed 4 poses collected via initial + 3 reachable robot relocations (left side reached, right corridor blocked)
        task_state = st.data["tasks"].setdefault(
            task_id,
            {
                "profile": st.fingerprint,
                "poses": [],
                "bindings": {},
                "goal_tool": "verify_sensor_extrinsics",
                "active_view_requested": True,
                "motion_seen": True,
                "verified_motion_stop": {
                    "operation_id": f"{task_id}/step/9",
                    "sensor_stamp_ns": 9_000_000_000,
                    "goal_ref": "view." + "9" * 20,
                },
            },
        )
        st.data["last_calibration"] = task_id
        for idx, (ts, xm, zm, yr) in enumerate(
            [(2_000_000_000, 0.0, 2.7, 0.0), (4_000_000_000, 0.24, 2.5, -0.09),
             (6_000_000_000, 0.32, 2.3, -0.14), (8_000_000_000, 0.16, 2.8, -0.06)],
            1,
        ):
            task_state["poses"].append({
                "sha256": f"{idx:064x}",
                "video": f"{(idx + 100):064x}",
                "obs": _synthetic_pose_obs(ts, x_m=xm, z_m=zm, yaw_rad=yr),
                "operation_id": f"{task_id}/step/{idx * 2}",
                "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                "provenance": {"source_kind": "initial_stationary" if idx == 1 else "robot_relocation",
                               "motion_operation_id": None if idx == 1 else f"{task_id}/step/{idx * 2 - 1}"},
            })

        # Now plan_capture_views sees 0 reachable candidate views because obstacles block right corridor
        cur_obs = _synthetic_pose_obs(9_500_000_000, x_m=0.16, z_m=2.8, yaw_rad=-0.06)
        a_plan, sha_plan = _make_archive_b64(rgb, k, cloud, 9_500_000_000)

        def fake_exhausted_plan(t, name, body):
            if name == "frame":
                return {"archive": a_plan, "streams": {"camera": {"fresh": True}, "front": {"fresh": True}}}
            if name == "detect":
                return {
                    "archive_sha256": sha_plan,
                    "stamp_ns": 9_500_000_000,
                    "frame": "camera_color_optical_frame",
                    "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                    "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": cur_obs["camera"]}}],
                }
            if name == "measure":
                return {"condition": "repeated_pose", "observation": cur_obs, "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
            if name == "views":
                return {
                    "outcome": "no_distinct_visible_candidate",
                    "planner_version": "6",
                    "source": {"task_id": task_id, "operation_id": f"{task_id}/step/10", "stamp_ns": 9_500_000_000},
                    "reachability_checked": True,
                    "base_goal_available": False,
                    "candidate_count": 0,
                    "view_options": [],
                    "candidates": [],
                    "rejected": {"outside_observed_clearance": 18},
                    "observation": body["observation"],
                }
            raise AssertionError(name)

        locked_calls = []
        with patch.object(st, "service", side_effect=fake_exhausted_plan), \
             patch.object(st, "engage_operator_lock", side_effect=lambda *a: locked_calls.append(a)):
            plan_out = st.perform(task_id, task_state, "plan-views", f"{task_id}/step/10", {})

        self.assertTrue(plan_out["board_operator_needed"])
        self.assertEqual(plan_out["outcome"], "operator_angle_needed")
        self.assertTrue(locked_calls)
        self.assertIn("车辆已停稳并锁止", plan_out["operator_deficit"]["instruction"])

        # Planner deterministically exposes adjust_calibration_board
        grant_digest = hashlib.sha256((self.station_dir / "autonomous-board-motion.json").read_bytes()).hexdigest()
        agent_task = {
            "id": task_id,
            "text": "帮我标定当前传感器",
            "state": "PLANNING",
            "steps": [
                {
                    "tool": "inspect_calibration_view",
                    "status": "SUCCEEDED",
                    "operation_id": f"{task_id}/step/1",
                    "feedback": {"goal": {"tool": "verify_sensor_extrinsics"}, "station_grant": grant_digest,
                                 "required_motion_tools": ["move_to_pose"]},
                    "evidence": {"front_placement_confirmed": True, "board_view_recordable": False},
                },
                {
                    "tool": "plan_capture_views",
                    "status": "SUCCEEDED",
                    "operation_id": f"{task_id}/step/10",
                    "feedback": {"goal": {"tool": "verify_sensor_extrinsics"}, "station_grant": grant_digest,
                                 "required_motion_tools": ["move_to_pose"]},
                    "evidence": plan_out,
                },
            ],
        }
        with patch.dict("os.environ", self.grants_env, clear=False):
            _, next_steps = planning.feedback_plan(
                agent_task,
                self.caps,
                self.policy_path,
                None,
                model_profile=self.planner_profile,
                model_request=lambda u, b, t: {
                    "goal": "sensor_calibration",
                    "tool": "adjust_calibration_board",
                    "args": {},
                    "reason": "安全可达视点已耗尽，请求人工补齐缺失倾角",
                },
            )
        self.assertEqual(next_steps[-1]["tool"], "adjust_calibration_board")

        # Execute adjust_calibration_board: first 2 frames are REPEATED pose (explains reason), next 2 frames are TILTED distinct pose!
        tilted_obs = _synthetic_pose_obs(11_000_000_000, x_m=-0.22, z_m=2.55, pitch_rad=-0.28, yaw_rad=0.22)
        r1, sr1 = _make_archive_b64(rgb, k, cloud, 10_100_000_000)
        r2, sr2 = _make_archive_b64(rgb, k, cloud, 10_320_000_000)
        t1, st1 = _make_archive_b64(rgb, k, cloud, 11_000_000_000)
        t2, st2 = _make_archive_b64(rgb, k, cloud, 11_220_000_000)
        seq_frames = iter([
            {"archive": r1, "streams": {}},
            {"archive": r2, "streams": {}},
            {"archive": t1, "streams": {}},
            {"archive": t2, "streams": {}},
        ])
        repeated_notes: list[str] = []
        orig_note = st.note

        def capture_notes(t, ph, msg):
            repeated_notes.append(msg)
            return orig_note(t, ph, msg)

        def fake_adjust_service(t, name, body):
            if name == "frame":
                return next(seq_frames)
            if name == "detect":
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                ts_map = {sr1: 10_100_000_000, sr2: 10_320_000_000, st1: 11_000_000_000, st2: 11_220_000_000}
                ts = ts_map[h]
                plane = cur_obs["camera"] if h in (sr1, sr2) else tilted_obs["camera"]
                return {
                    "archive_sha256": h,
                    "stamp_ns": ts,
                    "stamps_ns": {"camera": ts, "front": ts},
                    "frame": "camera_color_optical_frame",
                    "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                    "preview": {"jpeg": ok_jpg, "size": [640, 480]},
                    "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": plane}}],
                }
            if name == "measure":
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                if h in (sr1, sr2):
                    return {"condition": "repeated_pose", "observation": cur_obs, "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
                return {"condition": "distinct_pose", "observation": tilted_obs, "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
            raise AssertionError(name)

        with patch("calibration.board_session.avi", return_value=b"RIFFmockavi"), \
             patch.object(st, "service", side_effect=fake_adjust_service), \
             patch.object(st, "intent", return_value="verify_sensor_extrinsics"), \
             patch.object(st, "engage_operator_lock"), \
             patch.object(st, "note", side_effect=capture_notes):
            adj_res = st.perform(task_id, task_state, "board-adjust", f"{task_id}/step/11", {})

        self.assertEqual(adj_res["outcome"], "new_sample_recorded")
        self.assertEqual(adj_res["sample_source"], "operator_board_assist")
        self.assertTrue(adj_res["operator_zone_clear_required"])
        self.assertTrue(adj_res["enough_distinct_poses_for_fit"])
        self.assertTrue(any("角度变化不足" in m for m in repeated_notes), repeated_notes)
        self.assertEqual(len(task_state["poses"]), 5)
        self.assertEqual(task_state["poses"][-1]["provenance"]["source_kind"], "operator_board_assist")

        # Verify zone-exit confirmation gate: if move_to_pose were requested before zone clear, planner AND ViewLedger block it!
        agent_task["steps"].append({
            "tool": "adjust_calibration_board",
            "status": "SUCCEEDED",
            "operation_id": f"{task_id}/step/11",
            "feedback": {"goal": {"tool": "verify_sensor_extrinsics"}, "required_motion_tools": ["move_to_pose"]},
            "evidence": adj_res,
        })
        agent_task["steps"].append({
            "tool": "plan_capture_views",
            "status": "SUCCEEDED",
            "operation_id": f"{task_id}/step/12",
            "feedback": {"goal": {"tool": "verify_sensor_extrinsics"}, "required_motion_tools": ["move_to_pose"]},
            "evidence": {
                "outcome": "candidate_views",
                "view_options": [{"ref": "view." + "c" * 20, "base_xy_yaw": [0.2, 0.1, 0.0]}],
            },
        })

        def check_move_withheld(url, body, timeout):
            self.assertNotIn("move_to_pose", body["tools"])
            self.assertIn("motion_zone_clear", body["unmet_inputs"])
            return {"goal": "sensor_calibration", "tool": "fit_sensor_extrinsics", "args": {}, "reason": "样本已齐直接求解"}

        with patch.dict("os.environ", self.grants_env, clear=False):
            planning.feedback_plan(agent_task, self.caps, self.policy_path, None,
                                   model_profile=self.planner_profile, model_request=check_move_withheld)

        # Confirming zone clear releases both Station and ViewLedger locks, and fresh plan_capture_views re-enables move_to_pose
        with patch.object(st, "release_operator_lock", return_value=400):
            cleared = st.confirm_zone_clear({"task_id": task_id, "confirmed": True})
        self.assertTrue(cleared["ok"])
        self.assertFalse(task_state["operator_zone_clear_required"])

        fresh_ref = "view." + "e" * 20
        agent_task["steps"].append({
            "tool": "plan_capture_views",
            "status": "SUCCEEDED",
            "operation_id": f"{task_id}/step/13",
            "feedback": {"goal": {"tool": "verify_sensor_extrinsics"}, "station_grant": grant_digest,
                         "required_motion_tools": ["move_to_pose"]},
            "evidence": {
                "outcome": "candidate_views",
                "base_goal_available": True,
                "operator_zone_clear_required": False,
                "view_options": [{"ref": fresh_ref, "base_xy_yaw": [0.18, 0.12, -0.04]}],
            },
        })

        def check_move_restored(url, body, timeout):
            self.assertIn("move_to_pose", body["tools"])
            self.assertNotIn("motion_zone_clear", body.get("unmet_inputs", {}))
            return {"goal": "sensor_calibration", "tool": "move_to_pose", "args": {"goal_ref": fresh_ref}, "reason": "人员已退场且已取得新视点"}

        with patch.dict("os.environ", self.grants_env, clear=False):
            _, resumed_steps = planning.feedback_plan(agent_task, self.caps, self.policy_path, None,
                                                      model_profile=self.planner_profile, model_request=check_move_restored)
        self.assertEqual(resumed_steps[-1]["tool"], "move_to_pose")

    def test_fault_4_unverified_standstill_and_fault_6_7_restart_and_lost_receipt_reconciliation(self):
        """AC-34, AC-35 & AC-37: Unverified standstill blocks without human prompt; restart/lost receipt never repeats motion."""
        st = self._open_station()
        task_id = "cal-fault-stop"
        task_state = st.data["tasks"].setdefault(
            task_id,
            {
                "profile": st.fingerprint,
                "poses": [],
                "bindings": {},
                "goal_tool": "verify_sensor_extrinsics",
                "active_view_requested": True,
                "motion_seen": True,
                "verified_motion_stop": None,
                "unverified_motion_op": f"{task_id}/step/2",
            },
        )
        st.data["last_calibration"] = task_id
        for kind in ("plan-views", "record", "board-adjust"):
            with self.assertRaisesRegex(ValueError, "unverified_motion_standstill"):
                st.perform(task_id, task_state, kind, f"{task_id}/step/3", {})
        self.assertEqual(task_state["fault_kind"], "standstill_unverified")

        # ViewLedger operator lock + lost receipt + restart idempotence
        ledger_dir = Path(self.tmp.name) / "ledger"
        ledger_dir.mkdir()
        site = {
            "pin": self.caps["move_to_pose"]["_physical"],
            "lease_ms": 60000,
            "health_ttl_ms": 5000,
            "min_quiet_ns": 1_500_000_000,
            "chassis_profile_sha256": "c" * 64,
        }
        ledger = ViewLedger(ledger_dir, "boot-1")
        try:
            ledger.install(site, owner_locked=True)
            ledger.set_operator_lock("cal-lock", "cal-lock/step/5", "pitch_toward_robot")
            self.assertTrue(ledger.is_operator_locked())
            with self.assertRaisesRegex(PhysicalError, "operator has not confirmed"):
                ledger._reserve_step("cal-lock", 6, {"args": {"goal_ref": "view." + "a" * 20}})
            ledger.clear_operator_lock("cal-lock", time.time_ns())
            self.assertFalse(ledger.is_operator_locked())
        finally:
            ledger.close()

        # Station restart preserves previously collected samples & replays settled receipt without re-running
        op_done = "cal-recover/step/2"
        st.data["tasks"]["cal-recover"] = {
            "profile": st.fingerprint,
            "poses": [{"sha256": "1" * 64, "obs": _synthetic_pose_obs(100, x_m=0.0), "operation_id": op_done,
                       "provenance": {"source_kind": "initial_stationary"}}],
            "bindings": {},
            "goal_tool": "verify_sensor_extrinsics",
            "phase": "RECORDED",
            "message": "已保存 1 组",
        }
        st.data["last_calibration"] = "cal-recover"
        st.data["ops"][op_done] = {
            "operation_id": op_done,
            "kind": "record",
            "arguments": {},
            "state": "SUCCEEDED",
            "evidence": {"outcome": "new_sample_recorded", "accepted_poses": 1},
        }
        st.save()
        restarted = self._open_station()
        self.assertEqual(len(restarted.data["tasks"]["cal-recover"]["poses"]), 1)
        replayed = restarted.poll(
            "record",
            {"operation_id": op_done, "version": "1", "arguments": {},
             "trace": {"task_id": "cal-recover", "parent_event_id": "evt-1"}},
        )
        self.assertEqual(replayed["state"], "SUCCEEDED")
        self.assertEqual(replayed["evidence"]["accepted_poses"], 1)

    def test_fault_5_hmi_takeover_estop_and_hardware_mobile_entrypoint(self):
        """AC-35 & AC-38: Manual takeover/E-stop detection and explicit --mode hardware-mobile --attended-motion gates."""
        for payload, expected in (
            ({"ok": True, "takeover": {"active": False, "estop": False}, "control": {"active": False}}, "ok"),
            ({"ok": True, "takeover": {"active": True, "estop": False}, "control": {"active": False}}, "takeover"),
            ({"ok": True, "takeover": {"active": False, "estop": True}, "control": {"active": False}}, "estop"),
            ({"ok": True, "takeover": {"active": False, "estop": False}, "control": {"active": True}}, "takeover"),
        ):
            raw = json.dumps(payload).encode()
            with patch("navigation.view_motion_actors.urlopen", return_value=io.BytesIO(raw)):
                self.assertEqual(poll_hmi_takeover("http://127.0.0.1:7070/api/status"), expected)

        # Stationary hardware mode rejects --attended-motion and stays locked
        with self.assertRaisesRegex(ValueError, "stationary hardware stays locked"):
            station_cli.build_plan("hardware", attended_motion=True, env={})

        example_prof = ROOT / "calibration/station/lingao-orin-nx-mobile.example.json"
        validate_hardware_mobile_profile(json.loads(example_prof.read_bytes()), require_clock=False)

        hw_env = {
            "EDGE_CAL_HOST_GATEWAY": "172.17.0.1",
            "EDGE_CAL_ROS_DOMAIN": "61",
            "EDGE_CAL_OLLAMA_URL": "http://172.17.0.1:11434",
        }
        # Missing --attended-motion fails preflight closed
        unattended = station_cli.build_plan("hardware-mobile", profile_path=example_prof, attended_motion=False, env=hw_env)
        rep_blocked = station_cli.preflight(unattended, env=hw_env)
        self.assertFalse(rep_blocked["ok"])
        self.assertTrue(any("--attended-motion" in m for m in rep_blocked["issues"]))

        # Passing --attended-motion enables attended hardware plan and defaults RMW to rmw_fastrtps_cpp
        attended = station_cli.build_plan("hardware-mobile", profile_path=example_prof, attended_motion=True, env=hw_env)
        rep_ok = station_cli.preflight(attended, env=hw_env)
        self.assertTrue(rep_ok["ok"], rep_ok)
        self.assertEqual(rep_ok["derived_env"]["EDGE_CAL_ATTENDED_MOTION"], "1")
        self.assertEqual(rep_ok["derived_env"]["EDGE_CAL_RMW"], "rmw_fastrtps_cpp")

        # guard_site enforces hardware attended motion context
        with patch.dict("os.environ", {"EDGE_MOTION_SITE": "hardware_calibration/lingao", "ROS_DOMAIN_ID": "61"}, clear=True):
            with self.assertRaises(RuntimeError):
                guard_site()
        with patch.dict(
            "os.environ",
            {
                "EDGE_MOTION_SITE": "hardware_calibration/lingao",
                "EDGE_CAL_ATTENDED_MOTION": "1",
                "ROS_DOMAIN_ID": "61",
                "EDGE_CALIBRATION_PROFILE": str(example_prof),
            },
            clear=True,
        ):
            guard_site()

    def test_ac39_continuous_joint_rgb_and_mid360_fov_enforced_along_entire_motion_path(self):
        """AC-39: Every planned move must keep the board continuously inside BOTH D435 RGB-D and front Mid-360 along every phase."""
        from edge_contracts.spatial_facts import rotation
        from navigation.view_motion_site import resolve_goal

        prof = json.loads((self.station_dir / "lingao-orin-nx-mobile.example.json").read_bytes())
        validate_hardware_mobile_profile(prof, require_clock=False)
        self.assertEqual(prof["extrinsics"]["rgbd"]["translation_m"], [0.17, 0.0, 0.40])
        self.assertAlmostEqual(prof["capture_navigation"]["swept_radius_m"], 0.35, places=3)
        self.assertFalse(prof["view_tracking"].get("allow_lateral_relocation", False))

        # 1) Open calibration corridor with board at 3.10 m -> produces continuous joint-FOV paths
        ros_scan = SimpleNamespace(
            angle_min=-math.pi,
            angle_increment=math.tau / 360,
            range_min=0.12,
            range_max=16.0,
            ranges=[3.5] * 360,
            header=SimpleNamespace(frame_id="fixture_clearance", stamp=SimpleNamespace(sec=1, nanosec=0)),
        )
        decoded = BoardSource._scan(ros_scan)
        obs0 = _synthetic_pose_obs(1_000_000_000, x_m=-0.02, z_m=3.10)
        obs0["camera"]["center_m"] = [-0.02, -0.088, 3.10]
        obs0["camera"]["holes_m"] = [[p[0], p[1] - 0.088, p[2]] for p in obs0["camera"]["holes_m"]]
        obs0["camera"]["all_marker_corners_m"] = [[p[0], p[1] - 0.088, p[2]] for p in obs0["camera"]["all_marker_corners_m"]]
        prof["solver"]["four_hole_board"] = prof["four_hole_board"]
        camera = {
            "width": 640,
            "height": 480,
            "k": np.array([[607.0, 0.0, 323.0], [0.0, 607.0, 236.0], [0.0, 0.0, 1.0]]),
            "plane": obs0["camera"],
            "navigation": {
                "robot": {
                    "frame": "boot_odom",
                    "epoch": "a" * 32 + ":1",
                    "stamp_ns": 1_000_000_000,
                    "position_m": [0.0, 0.0, 0.0],
                    "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "yaw_rad": 0.0,
                },
                "scan": decoded,
            },
        }
        obs_meta = {
            "archive_sha256": "a" * 64,
            "camera_stamp_ns": "1000000000",
            "camera_frame": prof["camera"]["frame"],
            "profile_sha256": "b" * 64,
            "method_sha256": "c" * 64,
            "camera_pose_observed": True,
        }
        plan_res = view_planner.plan_views("task-ac39", "task-ac39/step/3", obs_meta, camera, [obs0], prof)
        self.assertTrue(plan_res["base_goal_available"], plan_res["rejected"])
        self.assertGreater(len(plan_res["view_options"]), 0)
        self.assertIn("outside_path_lidar_envelope", plan_res["rejected"])

        # Independently verify EVERY phase of EVERY emitted candidate stays inside BOTH D435 and front Mid-360!
        mount = view_planner.camera_mount(prof, prof["camera"]["frame"])
        env = prof["capture_view_envelope"]
        lm = np.array(rotation(env["translation_m"], env["rotation_xyzw"]))
        holes_base = np.asarray(obs0["camera"]["holes_m"], dtype=float) @ mount[0].T + mount[1]
        for cand, opt in zip(plan_res["candidates"], plan_res["view_options"]):
            goal = cand["base_goal"]
            self.assertTrue(opt["lidar_path_verified"])
            self.assertLessEqual(opt["max_path_lidar_el_deg"], 52.0)
            self.assertGreaterEqual(opt["path_margin_px"], 0.09 * 480)
            phases = view_planner.motion_phases(goal)
            self.assertTrue(phases)
            for px, py, theta in phases:
                self.assertLessEqual(abs(theta), 0.70, f"must never pivot away from board: {theta}")
                c, s = math.cos(theta), math.sin(theta)
                bt = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
                sc = ((holes_base - [px, py, 0.0]) @ bt - lm[:, 3]) @ lm[:, :3]
                rr = np.linalg.norm(sc, axis=1)
                el = np.degrees(np.arctan2(sc[:, 2], np.hypot(sc[:, 0], sc[:, 1])))
                sp = np.degrees(np.arcsin(np.clip(0.12 / rr, 0.0, 1.0)))
                self.assertLessEqual(float(np.max(el + sp)), 52.01)
                self.assertGreaterEqual(float(np.min(el - sp)), -7.01)

        # 2) Verify resolve_goal admits continuous tracked views and rejects blind zero-x sideways moves
        chosen_cand = plan_res["candidates"][0]
        owner = {
            "id": "task-ac39",
            "state": "PLANNING",
            "steps": [
                {"tool": "inspect_calibration_view", "status": "SUCCEEDED", "operation_id": "task-ac39/step/1"},
                {"tool": "record_board_sample", "status": "SUCCEEDED", "operation_id": "task-ac39/step/2"},
                {
                    "tool": "plan_capture_views",
                    "status": "SUCCEEDED",
                    "operation_id": "task-ac39/step/3",
                    "binding": "sha256:bind",
                    "evidence": plan_res,
                },
            ],
        }
        resolved = resolve_goal(
            "task-ac39", 4, chosen_cand["candidate_ref"], owner, "sha256:bind",
            plan_res["source"]["planner_sha256"], "four_hole_board", True,
            require_spatial=True,
        )
        self.assertEqual(resolved["tracking_target"], "four_hole_board")

        blind_owner = deepcopy(owner)
        blind_owner["steps"][-1]["evidence"]["candidates"][0]["base_goal"]["x_m"] = 0.0
        with self.assertRaisesRegex(PhysicalError, "authorized target-tracking plan"):
            resolve_goal(
                "task-ac39", 4, chosen_cand["candidate_ref"], blind_owner, "sha256:bind",
                plan_res["source"]["planner_sha256"], "four_hole_board", True,
                require_spatial=True,
            )

        # 3) Verify tight rear (0.435 m) + close board (2.92 m) NEVER emits a blind sideways turn
        tight_ranges = [
            2.79 if -45 <= d <= 45 else 2.03 if 45 < d <= 135 else 1.24 if -135 <= d < -45 else 0.435
            for d in range(-180, 180)
        ]
        tight_scan = BoardSource._scan(SimpleNamespace(
            angle_min=-math.pi, angle_increment=math.tau / 360, range_min=0.12, range_max=16.0,
            ranges=tight_ranges,
            header=SimpleNamespace(frame_id="fixture_clearance", stamp=SimpleNamespace(sec=1, nanosec=0)),
        ))
        close_obs = _synthetic_pose_obs(1_000_000_000, x_m=-0.02, z_m=2.92)
        close_obs["camera"]["center_m"] = [-0.02, -0.088, 2.92]
        close_obs["camera"]["holes_m"] = [[p[0], p[1] - 0.088, p[2]] for p in close_obs["camera"]["holes_m"]]
        close_obs["camera"]["all_marker_corners_m"] = [[p[0], p[1] - 0.088, p[2]] for p in close_obs["camera"]["all_marker_corners_m"]]
        tight_cam = deepcopy(camera)
        tight_cam["plane"] = close_obs["camera"]
        tight_cam["navigation"]["scan"] = tight_scan
        tight_res = view_planner.plan_views("task-ac39-tight", "task-ac39-tight/step/3", obs_meta, tight_cam, [close_obs], prof)
        for cand in tight_res["candidates"]:
            for _, _, theta in view_planner.motion_phases(cand["base_goal"]):
                self.assertLessEqual(abs(theta), 0.70)
        self.assertGreater(tight_res["rejected"]["outside_sensor_envelope"] + tight_res["rejected"]["outside_path_lidar_envelope"], 0)

    def test_ac39_attended_assist_holds_steady_without_lidar_flicker_until_tilted(self):
        """AC-39: Untouched board stays on waiting_for_board_tilt with 0 measure calls; hardware uses 10-frame clip + 2-window hysteresis."""
        hw_prof = json.loads((self.station_dir / "lingao-orin-nx-mobile.example.json").read_bytes())
        st = Station(hw_prof, Path(self.tmp.name) / "cal-hw-ac39", self.station_dir / "plugins/runtime")
        st.method.spec["clip"]["duration_s"] = 0.05
        task_id = "cal-ac39-steady"
        obs0 = _synthetic_pose_obs(1_000_000_000, x_m=0.0, z_m=2.90)
        task_state = st.data["tasks"].setdefault(
            task_id,
            {
                "profile": st.fingerprint,
                "poses": [{"sha256": "0" * 64, "obs": obs0, "operation_id": f"{task_id}/step/2",
                           "provenance": {"source_kind": "initial_stationary"}}],
                "bindings": {},
                "goal_tool": "verify_sensor_extrinsics",
                "active_view_requested": True,
                "motion_seen": False,
                "operator_zone_clear_required": True,
            },
        )
        deficit = {
            "code": "yaw_right_toward_robot",
            "target_tilt_deg": 15.0,
            "reference_direction": "将板右侧边缘向车头方向偏转",
            "hold_condition": "保持四个角码和四个孔可见",
            "instruction": "车辆已停稳并锁止。请将板右侧边缘向车头方向偏转约 15°。",
        }
        # 1) Untouched board -> _camera_plane_distinct is False, measure is NEVER called, timeout maps back to repeated_pose
        self.assertFalse(Station._camera_plane_distinct(obs0["camera"], task_state["poses"]))
        tilted = _synthetic_pose_obs(2_000_000_000, x_m=0.0, z_m=2.90, yaw_rad=math.radians(15.0))
        self.assertTrue(Station._camera_plane_distinct(tilted["camera"], task_state["poses"]))

        rgb = np.zeros((480, 640, 3), dtype=np.uint8)
        k = np.array([[520.0, 0.0, 320.0], [0.0, 520.0, 240.0], [0.0, 0.0, 1.0]])
        cloud = np.zeros((16, 3), dtype=np.float32)
        ok_jpg = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
        measure_calls = 0
        seen_conditions: list[str] = []
        clock_val = [0.0]

        def fake_monotonic():
            return clock_val[0]

        def fake_sleep(dt):
            clock_val[0] += 35.0  # advance past 90s timeout in 3 untouched polls

        def fake_service_untouched(t, name, body):
            nonlocal measure_calls
            if name == "frame":
                a, _ = _make_archive_b64(rgb, k, cloud, 2_000_000_000 + int(clock_val[0] * 1e6))
                return {"archive": a, "streams": {"camera": {"fresh": True}, "front": {"fresh": True}}}
            if name == "detect":
                seen_conditions.append(task_state.get("capture_feedback", {}).get("condition"))
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                ts = 2_000_000_000 + int(clock_val[0] * 1e6)
                return {
                    "archive_sha256": h,
                    "stamp_ns": ts,
                    "stamps_ns": {"camera": ts, "front": ts},
                    "frame": "camera_color_optical_frame",
                    "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                    "preview": {"jpeg": ok_jpg, "size": [640, 480]},
                    "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": obs0["camera"]}}],
                }
            if name == "measure":
                measure_calls += 1
                raise AssertionError("measure must not be called while board plane is untouched")
            raise AssertionError(name)

        with patch.object(st, "service", side_effect=fake_service_untouched), \
             patch.object(st, "intent", return_value="verify_sensor_extrinsics"), \
             patch("calibration.board_session.time.monotonic", side_effect=fake_monotonic), \
             patch("calibration.board_session.time.sleep", side_effect=fake_sleep):
            res_untouched = st.capture_board(task_id, task_state, f"{task_id}/step/4", "board-adjust", operator_assist=deficit)

        self.assertEqual(measure_calls, 0)
        self.assertEqual(res_untouched["outcome"], "repeated_pose")
        self.assertIn("waiting_for_board_tilt", seen_conditions)
        self.assertNotIn("board_missing_in_lidar", seen_conditions)

        # A sparse 10-frame half triggers two 16-frame measurements on the same continuous stationary record.
        frame_seq = [0]
        measure_seq = [0]
        measured_windows = []
        prior_stamps = []
        captured_notes: list[tuple[str, str]] = []
        orig_note = st.note

        def spy_note(t, phase, msg):
            captured_notes.append((phase, t.get("capture_feedback", {}).get("condition", "")))
            return orig_note(t, phase, msg)

        def collect_prior(rows, *, max_points):
            self.assertEqual(max_points, 320_000)
            prior_stamps[:] = [row["stamps"]["front"] for row in rows]
            return "prior-xyz"

        def fake_service_tilted(t, name, body):
            if name == "frame":
                frame_seq[0] += 1
                ts = 5_000_000_000 + frame_seq[0] * 200_000_000
                a, _ = _make_archive_b64(rgb, k, cloud, ts)
                return {"archive": a, "streams": {"camera": {"fresh": True}, "front": {"fresh": True}}}
            if name == "detect":
                raw = base64.b64decode(body["archive"])
                h = hashlib.sha256(raw).hexdigest()
                ts = 5_000_000_000 + frame_seq[0] * 200_000_000
                return {
                    "archive_sha256": h,
                    "stamp_ns": ts,
                    "stamps_ns": {"camera": ts, "front": ts},
                    "frame": "camera_color_optical_frame",
                    "detector": {"id": "four_hole_aruco", "version": "1", "manifest_sha256": "d" * 64},
                    "preview": {"jpeg": ok_jpg, "size": [640, 480]},
                    "detections": [{"label": "four_hole_board", "features": {"marker_ids": [1, 2, 3, 4], "board_plane": tilted["camera"]}}],
                }
            if name == "measure":
                measure_seq[0] += 1
                measured_windows.append([*prior_stamps, body["detections"]["stamp_ns"]])
                if measure_seq[0] == 1:
                    # Single transient hole dropout -> must be suppressed by 2-window hysteresis
                    return {"condition": "board_missing_in_lidar", "missing": ["front"],
                            "lidars": {"front": {"condition": "holes_not_found"}}}
                self.assertIn("prior_clouds", body)
                return {"condition": "distinct_pose", "observation": tilted,
                        "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
            raise AssertionError(name)

        with patch.object(st, "service", side_effect=fake_service_tilted), \
             patch.object(st, "intent", return_value="verify_sensor_extrinsics"), \
             patch.object(st, "note", side_effect=spy_note), \
             patch("calibration.board_session.cloud_context", side_effect=collect_prior), \
             patch("calibration.board_session.avi", return_value=b"RIFFmockavi"), \
             patch("calibration.board_session.time.sleep"):
            res_tilted = st.capture_board(task_id, task_state, f"{task_id}/step/5", "board-adjust", operator_assist=deficit)

        self.assertEqual(res_tilted["outcome"], "new_sample_recorded")
        self.assertEqual(res_tilted["accepted_poses"], 2)
        # First transient miss must NOT flash board_missing_in_lidar!
        self.assertNotIn("board_missing_in_lidar", [cond for _, cond in captured_notes])
        self.assertEqual([len(group) for group in measured_windows], [10, 16, 16])
        self.assertLess(measured_windows[1][-1], measured_windows[2][0])
        self.assertEqual(len(set(measured_windows[1] + measured_windows[2])), 32)
        self.assertEqual(frame_seq[0], 32)

    def test_ac41_timeout_and_persisted_pause_report_lidar_condition_with_four_rgb_markers(self):
        st = self._open_station()
        task_id = "cal-missing-front"
        deficit = dict(code="yaw_right_toward_robot", target_tilt_deg=15, current_tilt_deg=[-2.7, -8.4],
                       instruction="将板右侧边缘向车头方向偏转约 15°")
        task = dict(poses=[], bindings={}, profile=st.fingerprint, active_view_requested=True,
                    chassis_locked_for_operator=True, operator_zone_clear_required=True)
        st.data["tasks"][task_id] = task
        st.data["last_calibration"] = task_id
        plane = _synthetic_pose_obs(1, x_m=0.0)["camera"]
        misses = 0
        stamp = 0
        holes_visible = False
        accepted_intervals = []

        def frame_service(current_task, name, body):
            nonlocal misses, stamp
            if name == "frame":
                stamp += 200_000_000
                return {"archive": "test"}
            if name == "detect":
                return dict(stamp_ns=stamp, stamps_ns={"camera": stamp, "front": stamp},
                            preview={"jpeg": "/9j/2Q==", "size": [640, 480]}, detector="test",
                            detections=[{"features": {"marker_ids": [1, 2, 3, 4], "board_plane": plane}}])
            if name == "measure":
                if holes_visible:
                    accepted_intervals.append(body["detections"]["stamp_ns"])
                    return {"condition": "distinct_pose", "observation": _synthetic_pose_obs(stamp, x_m=0.0),
                            "lidars": {"front": {"condition": "board_observed", "hole_count": 4}}}
                misses += 1
                return {"condition": "board_missing_in_lidar", "missing": ["front"],
                        "lidars": {"front": {"condition": "board_missing_in_lidar", "point_count": 1234}}}
            self.fail(f"unexpected service {name}")

        with patch.object(st, "_is_task_paused", return_value=False), patch.object(st, "intent"), \
             patch.object(st, "service", side_effect=frame_service), patch("calibration.board_session.cloud_context", return_value="test"), \
             patch("calibration.board_session.time.monotonic", side_effect=lambda: 100.0 if misses >= 2 else 0.0):
            receipt = st.capture_board(task_id, task, task_id+"/step/4", "board-adjust", operator_assist=deficit)
        self.assertEqual(misses, 2)
        self.assertEqual(receipt["outcome"], "board_missing_in_lidar")
        self.assertEqual(receipt["accepted_poses"], 0)
        self.assertIn("相机已识别四个角码，前雷达尚未识别完整四孔", receipt["message"])
        self.assertNotIn("15°", receipt["message"])
        self.assertNotIn("0 个孔心", receipt["message"])
        self.assertTrue(task["chassis_locked_for_operator"])
        # A pre-upgrade persisted pause carries the old generic instruction but still has structured measurements.
        task["message"] = task["capture_feedback"]["guidance"] = deficit["instruction"]
        with patch.object(st, "hardware_operator_locked", return_value=True):
            status = st.status()
        self.assertEqual(status["phase"], "PAUSED_FOR_OPERATOR")
        self.assertIn("前雷达尚未识别完整四孔", status["message"])
        self.assertEqual(status["capture_feedback"]["guidance"], status["message"])
        self.assertEqual(status["capture_feedback"]["operator_deficit"], deficit)
        self.assertTrue(status["operator_zone_clear_required"])
        task["capture_feedback"]["lidars"]["front"]["observed_hole_count"] = 2
        with patch.object(st, "hardware_operator_locked", return_value=True):
            self.assertIn("识别到 2 个孔心", st.status()["message"])

        # The same task can collect again after a long pause, with a fresh operation and a confirmed physical lock.
        previous_op = task_id + "/step/4"
        st.data["ops"][previous_op] = dict(kind="board-adjust", state="SUCCEEDED", evidence=receipt)
        task["board_view_decision"] = dict(board_operator_needed=True, samples=0, motion_operation=None,
                                          observed=0, deficit=deficit)
        st.profile["environment"] = "hardware"
        next_op = task_id + "/step/5"
        with patch.object(st, "hardware_operator_locked", return_value=False):
            self.assertEqual(st.perform_board_adjust(task_id, task, next_op)["outcome"], "operator_adjustment_not_supported")
        holes_visible = True
        row = dict(sha256="a"*64, obs=_synthetic_pose_obs(stamp, x_m=0.0), operation_id=next_op)
        with patch.object(st, "hardware_operator_locked", return_value=True), patch.object(st, "engage_operator_lock"), \
             patch.object(st, "service", side_effect=frame_service), patch.object(st, "intent"), \
             patch("calibration.board_session.cloud_context", return_value="test"), patch.object(st, "archive_clip", return_value=row):
            retried = st.perform_board_adjust(task_id, task, next_op)
        self.assertEqual(retried["outcome"], "new_sample_recorded")
        self.assertEqual(retried["accepted_poses"], 1)
        self.assertEqual(len(accepted_intervals), 2)
        self.assertLess(*accepted_intervals)
        self.assertTrue(retried["operator_zone_clear_required"])

    def test_ac40_wire_frame_binding_and_full_raw_point_pool_capacity(self):
        """AC-40: wire_frame checks driver header.frame_id while emitting logical frame, and cloud_context keeps 160k raw points."""
        from calibration import board_clip
        from calibration.board_provider import LiveWorkbenchView

        src = BoardSource.__new__(BoardSource)
        src.buffers = {"camera": [], "info": [], "front": []}
        src.last = {"camera": -1, "info": -1, "front": -1}
        src.receptions = {}
        src.logical_frames = {"camera": "camera_color_optical_frame", "info": "camera_color_optical_frame", "front": "front_mid360"}
        src.wire_frames = {"camera": "camera_color_optical_frame", "info": "camera_color_optical_frame", "front": "livox_frame"}
        src.frames = dict(src.logical_frames)
        src.frame_errors = {}
        from collections import deque
        src.buffers = {k: deque(maxlen=6) for k in ("camera", "info", "front")}

        bad_msg = SimpleNamespace(header=SimpleNamespace(frame_id="wrong_frame", stamp=SimpleNamespace(sec=1, nanosec=0)))
        src._receive("front", src.wire_frames["front"], bad_msg)
        self.assertIn("front", src.frame_errors)

        ok_msg = SimpleNamespace(header=SimpleNamespace(frame_id="livox_frame", stamp=SimpleNamespace(sec=2, nanosec=0)))
        src._receive("front", src.wire_frames["front"], ok_msg)
        self.assertNotIn("front", src.frame_errors)
        st_streams = src.stream_status()
        self.assertEqual(st_streams["front"]["frame"], "front_mid360")
        self.assertEqual(st_streams["front"]["wire_frame"], "livox_frame")

        # 8 raw frames x 20,000 points = 160,000 raw points preserved without truncation!
        rgb = np.zeros((32, 32, 3), dtype=np.uint8)
        k = np.eye(3)
        rows = []
        for idx in range(8):
            a_b64, _ = _make_archive_b64(rgb, k, np.ones((20_000, 3), dtype=np.float32) * (idx + 1), 1000 + idx)
            rows.append({"archive": a_b64})
        ctx_b64 = board_clip.cloud_context(rows)
        with np.load(io.BytesIO(base64.b64decode(ctx_b64)), allow_pickle=False) as pooled:
            self.assertEqual(len(pooled["cloud_front"]), 160_000)
        ctx_b64 = board_clip.cloud_context(rows * 3, max_points=320_000)
        with np.load(io.BytesIO(base64.b64decode(ctx_b64)), allow_pickle=False) as pooled:
            self.assertEqual(pooled["cloud_front"].shape, (320_000, 3))

        # LiveWorkbenchView._encode_cloud_points packs raw points cleanly with intensity & tag
        packed = LiveWorkbenchView._encode_cloud_points(
            np.array([[2.2, 0.1, 0.3], [2.4, -0.2, 0.5]], dtype=np.float32),
            np.array([150.0, 42.0], dtype=np.float32),
            np.array([0, 1], dtype=np.uint8),
            board_center=[2.3, 0.0, 0.4],
        )
        self.assertEqual(packed["count"], 2)
        self.assertEqual(base64.b64decode(packed["tag_u8_b64"]), b"\x00\x01")

        # Station.live_workbench computes nominal_prior & live-workbench schema cleanly
        st = self._open_station()
        fake_live = {
            "available": True,
            "robot_id": self.profile["robot_id"],
            "environment": self.profile["environment"],
            "raw_audit": {"filtering_applied": False, "lidar_topic": "/livox/lidar_192_168_123_210"},
            "camera": {"available": False},
            "lidar": {"available": False},
        }
        with patch("calibration.board_session.ServiceSnapshot") as snap_cls, \
             patch("calibration.board_session.http", return_value=fake_live):
            snap_cls.return_value.pin.return_value = {"endpoint": "http://127.0.0.2:8142/live-frame", "binding": "sha256:" + "a" * 64}
            wb = st.live_workbench()
        snap_cls.return_value.pin.assert_called_with("calibration.live_rgb_preview")
        self.assertEqual(wb["schema"], "edge.calibration.live-workbench.v1")
        self.assertIsNotNone(wb["extrinsic_context"]["nominal_prior"])
        self.assertEqual(len(wb["extrinsic_context"]["nominal_prior"]["rotation_xyzw"]), 4)

        # LiveWorkbenchView._compute_snapshot handles flat k_mat from decode_rgb without double-distortion
        from calibration.board_provider import LiveWorkbenchView
        wb_view = LiveWorkbenchView(self.profile, self.station_dir / "recognizers")
        now_mono = time.monotonic()
        wb_view.rgb_state = (
            np.zeros((480, 640, 3), dtype=np.uint8),
            [520.0, 0.0, 320.0, 0.0, 520.0, 240.0, 0.0, 0.0, 1.0],
            1_000_000_000,
            1_000_000_000,
            now_mono,
            {"distortion_model": "plumb_bob", "d": [0.1, -0.2, 0.0, 0.0, 0.0]},
        )
        wb_view.lidar_ring.append((
            1_000_000_000,
            1_000_000_000,
            now_mono,
            np.array([[2.2, 0.1, 0.3], [2.4, -0.2, 0.5]], dtype=np.float32),
            np.array([150.0, 42.0], dtype=np.float32),
            np.array([0, 1], dtype=np.uint8),
        ))
        snap = wb_view._compute_snapshot(board_metrics=self.profile["four_hole_board"])
        self.assertTrue(snap["camera"]["available"])
        self.assertEqual(snap["camera"]["intrinsics"]["fx"], 520.0)
        self.assertEqual(snap["camera"]["intrinsics"]["d"], [])
        self.assertEqual(snap["camera"]["intrinsics"]["distortion_model"], "pinhole")
        self.assertTrue(snap["lidar"]["available"])
        self.assertEqual(snap["lidar"]["raw_frame_points"], 2)

        # AC-40(1): view_planner accepts 2.49m straight-ahead board with 0.25*span upper cone check
        hw_prof = json.loads((self.station_dir / "lingao-orin-nx-mobile.example.json").read_bytes())
        hw_prof["solver"]["four_hole_board"] = hw_prof["four_hole_board"]
        obs_real = _synthetic_pose_obs(2_000_000_000, x_m=-0.122, z_m=2.493)
        angles = np.linspace(-math.pi, math.pi, 360, endpoint=False)
        ranges = [
            0.64 if abs(math.cos(a) + 1.0) < 0.35 else (1.91 if math.sin(a) > 0.4 else (1.23 if math.sin(a) < -0.4 else 1.96))
            for a in angles
        ]
        cam_real = {
            "width": 640,
            "height": 480,
            "k": np.array([[606.7, 0.0, 325.5], [0.0, 605.8, 247.5], [0.0, 0.0, 1.0]]),
            "plane": obs_real["camera"],
            "navigation": {
                "robot": {
                    "frame": "boot_odom",
                    "epoch": "a" * 32 + ":1",
                    "stamp_ns": 2_000_000_000,
                    "position_m": [0.0, 0.0, 0.0],
                    "orientation_xyzw": [0.0, 0.0, 0.0, 1.0],
                    "yaw_rad": 0.0,
                },
                "scan": {
                    "frame": "fixture_clearance",
                    "stamp_ns": 2_000_000_000,
                    "angle_min": -math.pi,
                    "angle_step": math.tau / 360,
                    "range_m": 12.0,
                    "ranges_m": ranges,
                },
            },
        }
        plan_real = view_planner.plan_views(
            "hw-2011",
            "hw-2011/step/3",
            {
                "archive_sha256": "a" * 64,
                "camera_stamp_ns": "2000000000",
                "camera_frame": hw_prof["camera"]["frame"],
                "profile_sha256": "b" * 64,
                "method_sha256": "c" * 64,
                "camera_pose_observed": True,
            },
            cam_real,
            [],
            hw_prof,
        )
        self.assertTrue(plan_real["base_goal_available"], plan_real)
        self.assertTrue(any(opt.get("lidar_path_verified") for opt in plan_real["view_options"]), plan_real["view_options"])


if __name__ == "__main__":
    unittest.main()
