"""Capture owner. Each registered tool executes one independently requested operation."""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
from threading import RLock, Thread, local
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

from calibration.board_provider import Handler, LIMIT, observation
from calibration.methods import installed, selected
from calibration.method_release import ReleaseMethod
from calibration.board_clip import Window, avi, cloud_context, stationary, last_jpeg
from calibration import front_placement
from calibration import board_deficit
from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from edge_contracts.semantic_scene import target_scene
from edge_contracts.calibration_registry import (
    DEFAULT_ACTIVE_CALIBRATION_PATH,
    DEFAULT_RECALIBRATION_INTERVAL_DAYS,
    build_active_calibration_record,
    load_active_calibration,
    normalize_camera_intrinsics,
    normalize_extrinsic_transform,
    write_active_calibration,
)
from edge_contracts.spatial_facts import rotation as _rigid_rows
import numpy as np
from calibration.targets import rotation_xyzw
from calibration import view_coverage
from calibration import intrinsic_collection

SERVICES = {"frame":"calibration.synced_frame","live_preview":"calibration.live_rgb_preview","detect":"perception.target_detection",
            "camera_model":"calibration.camera_stream_model","views":"calibration.capture_view_plan",
            "epoch":"calibration.clock_epoch","capture_clock":"calibration.clock_motion",
            "fit_clock":"calibration.clock_offset_fit",
            "measure":"calibration.board_plane_measurement",
            "fit":"calibration.extrinsic_fit","verify":"calibration.extrinsic_validate",
            "camera-sample":"calibration.camera_sample","camera-fit":"calibration.camera_fit",
            "camera-verify":"calibration.camera_verify"}
TOOLS = {"status":"sensor_calibration_status","observe":"observe_target",
         "inspect":"inspect_calibration_view","plan-views":"plan_capture_views",
         "capture_clock":"record_clock_motion","fit_clock":"verify_clock_offsets",
         "record":"record_board_sample","board-adjust":"adjust_calibration_board",
         "fit":"fit_sensor_extrinsics","verify":"verify_sensor_extrinsics",
         "camera-coverage":"inspect_camera_coverage","camera-record":"record_camera_calibration_pose",
         "camera-adjust":"adjust_camera_calibration_board",
         "camera-fit":"fit_camera_calibration","camera-verify":"verify_camera_intrinsics"}
CAMERA_TOOLS = {"camera-coverage","camera-record","camera-adjust","camera-fit","camera-verify"}
PASSIVE_TOOLS = ("inspect", "status", "plan-views")
TOOL_VERSIONS = {"record": ("1", "2"), "board-adjust": ("1", "2"),
                 "plan-views": ("1", "2", "3", "4", "5", "6", "7"), "camera-record":("1","2"),
                 "camera-fit":("1","2")}
VIEW_OPTION_FIELDS = (
    "ref", "path", "board_view", "board_lateral_m", "clearance_margin_m",
    "corridor_risk", "preferred_zone", "semantic_cost", "new_rgb_cells",
    "fills_missing_side", "sweet_spot_approach", "end_xyz_m", "end_heading_deg", "target_range_m",
    "obliquity_deg", "base_xy_yaw", "geometry_score", "intrinsic_information_gain",
    "path_margin_px", "lidar_path_verified", "max_path_lidar_el_deg",
)


def _compact_view_plan(result, op=None, minimum_lateral_m=None):
    if not isinstance(result, dict):
        return None
    nav = result.get("navigation_context")
    clean_nav = ({k: nav[k] for k in ("stamp_ns", "robot", "nearest_observed_m", "target") if k in nav}
                 if isinstance(nav, dict) else None)
    options = [
        {k: item[k] for k in VIEW_OPTION_FIELDS if k in item}
        for item in (result.get("view_options") or [])[:6]
        if isinstance(item, dict)
    ]
    stamp = result.get("stamp_ns") or (clean_nav.get("stamp_ns") if clean_nav else None)
    plan = dict(
        operation_id=op,
        planner_version=result.get("planner_version"),
        outcome=result.get("outcome"),
        stamp_ns=str(stamp) if stamp is not None else None,
        reachability_checked=bool(result.get("reachability_checked")),
        base_goal_available=bool(result.get("base_goal_available")),
        navigation_context=clean_nav,
        view_options=options,
        rejected={k: int(v) for k, v in (result.get("rejected") or {}).items() if type(v) is int},
    )
    for key in ("captured_lateral_left_m", "captured_lateral_right_m", "captured_rgb_cells"):
        if key in result:
            plan[key] = result[key]
    if minimum_lateral_m is not None:
        plan["minimum_lateral_each_m"] = minimum_lateral_m
    if isinstance(result.get("scene_slice"), dict):
        plan["scene_slice"] = result["scene_slice"]
    return plan


def encoded(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def http(url, body=None, timeout=9):
    request = Request(url,data=encoded(body) if body is not None else None,
                      headers={"Content-Type":"application/json"})
    with urlopen(request,timeout=timeout) as response:
        raw = response.read(LIMIT+1)
    if len(raw)>LIMIT:
        raise ValueError("provider_reply_too_large")
    return json.loads(raw)


def checkpoint(path,data):
    tmp = path.with_suffix(".writing")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class Station:
    def __init__(self,profile,root,registry):
        self.profile, self.root, self.registry = profile, Path(root), Path(registry)
        self.root.mkdir(parents=True,exist_ok=True)
        self.path = self.root/"sessions.json"
        self.data = json.loads(self.path.read_bytes()) if self.path.exists() else {"tasks":{},"ops":{}}
        self._operation_context = local()
        last = self.data["tasks"].get(self.data.get("last_calibration"), {})
        self._station_method = self.method_for(last)
        key = self.method.spec.get("geometry_key")
        commissioning = dict(profile)
        if key and isinstance(commissioning.get(key),dict):
            commissioning[key]={k:v for k,v in commissioning[key].items() if k not in ("suggested_metrics","suggestion_source")}
        self.base_profile_sha256 = digest(encoded(commissioning))
        self.lock = RLock()
        self.active = None
        self.preview = {}
        names = {"front":"前雷达","rear":"后雷达","left":"左雷达","right":"右雷达"}
        roles = self.profile["solver"]["lidar_frames"]
        self.lidar_names = "、".join(f"{names[k]}（{k}）" if k in names else k for k in roles)
        self.start_hint = f"请将标定板置于相机与{self.lidar_names}的共同视野内，并按提示变换角度。"
        if profile.get("front_placement"):
            self.start_hint=front_placement.GUIDANCE
        self.geometry = {}
        if key:
            stored = self.data.get("board_profiles",{}).get(self.base_profile_sha256)
            preset = profile.get(key,profile.get("solver",{}).get(key,{}))
            if stored:
                self.geometry = dict(board_id=stored["board_id"],metrics=self.method.metrics(stored["metrics"]))
            elif preset.get("confirmed") is True and preset.get("board_id"):
                self.geometry = dict(board_id=preset["board_id"],metrics=self.method.metrics(
                    {k:preset[k] for k in self.method.spec["metric_fields"]}))
        running=[op for op,row in self.data["ops"].items() if row["state"]=="RUNNING"]
        for op, row in self.data["ops"].items():
            if row["state"] == "RUNNING":
                owner=op.rpartition("/step/")[0]
                if (row.get("kind")=="inspect" and op==self.data["tasks"].get(owner,{}).get("placement_operation")
                        and self.data["tasks"][owner].get("profile")==self.fingerprint):
                    row["state"]="WAITING_RESUME"
                    continue
                if len(running)==1 and self.recover_geometry_wait(op,row):
                    continue
                row.update(state="RECOVERY_REQUIRED",detail="标定工位重启，原操作未完成。请检查归档后重新发起任务。")
                if row.get("kind") not in PASSIVE_TOOLS:
                    self.data["last_failure"] = row["detail"]
        self.save()

    def recover_geometry_wait(self, op, row):
        # Before any dimensions were available this operation could only decode image markers.
        # A capture that reached another stage needs the normal recovery/reconciliation path.
        task_id,sep,_ = op.rpartition("/step/")
        if (not sep or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}",task_id,re.ASCII) or
                row.get("operation_id")!=op or row.get("kind") not in ("observe","record") or
                task_id!=self.data.get("last_calibration") or self.geometry or not self.method.spec.get("geometry_key")):
            return False
        task=self.data["tasks"].get(task_id,{})
        if (task.get("goal_tool")!="verify_sensor_extrinsics" or task.get("profile")!=self.fingerprint or
                task.get("method_sha256")!=self.method.sha256 or task.get("phase")!="WAITING_FOR_GEOMETRY" or
                task.get("capture_feedback",{}).get("condition")!="board_geometry_required" or
                task.get("poses")!=[] or task.get("candidate") or task.get("revision") or
                self.data.get("published",{}).get("task_id")==task_id):
            return False
        folder=self.root/"captures"/task_id
        if folder.exists() and any(folder.iterdir()):
            return False
        message="工位已恢复。上次等待登记板尺寸时未录入样本。请登记尺寸后续办原任务。"
        task.update(phase="PAUSED_FOR_OPERATOR",message=message)
        task["capture_feedback"].update(guidance=message,waiting_for_operator=True)
        row.update(state="SUCCEEDED",evidence=self.feedback(task,"board_geometry_required",
                   verified=False,detected=False,waiting_for_operator=True,paused_for_operator=True,
                   recovered_wait=True,target=self.method.spec["target"]))
        return True

    def save(self):
        checkpoint(self.path,encoded(self.data))

    def method_for(self, task):
        release = task.get("method_release")
        if release is not None:
            return ReleaseMethod(release, self.registry, http)
        return selected(self.profile)

    @property
    def method(self):
        return getattr(self._operation_context, "method", self._station_method)

    def profile_for(self, method):
        if method.spec.get("geometry_key"):
            return digest(encoded([self.base_profile_sha256,method.sha256,self.geometry]))
        return self.base_profile_sha256

    @property
    def fingerprint(self):
        return self.profile_for(self.method)

    def upgrade_target(self, task_id, service=None, binding=None):
        task = self.data["tasks"].get(task_id)
        if (not task or self.data.get("last_calibration") != task_id
                or task.get("goal_tool") != "verify_sensor_extrinsics"):
            raise ValueError("method_upgrade_task_mismatch")
        if service is None:
            if binding is not None:
                raise ValueError("invalid_method_release_binding")
            target = selected(self.profile)
        else:
            target = ReleaseMethod.discover(self.registry, service, binding, http)
            old_spec = self.method.spec
            policy = ("id","target","plane_feature","geometry_type","geometry_key","metric_fields","min_fit","min_holdout","clip")
            if (any(target.spec.get(k) != old_spec.get(k) for k in policy)
                    or ("score_view_geometry" in old_spec.get("entrypoints",{})
                        and "score_view_geometry" not in target.record["description"]["actions"])):
                raise ValueError("method_release_incompatible_with_station")
            target.metrics(self.geometry["metrics"])
        return target

    def method_upgrade_preview(self, task_id, service=None, binding=None):
        with self.lock:
            target = self.upgrade_target(task_id, service, binding)
            task = self.data["tasks"][task_id]
            release = (dict(method_service=service,expected_binding=target.record["binding"])
                       if isinstance(target, ReleaseMethod) else {})
            return dict(task_id=task_id, old_method_sha256=task.get("method_sha256"),
                        old_profile_sha256=task["profile"], new_method_sha256=target.sha256,
                        new_profile_sha256=self.profile_for(target), accepted_poses=len(task["poses"]),
                        calibration_epoch=task.get("calibration_epoch"), **release)

    def upgrade_method(self, request):
        fields = {"old_method_sha256","old_profile_sha256","new_method_sha256","new_profile_sha256"}
        required = fields | {"task_id","operation_id","confirmed","reason"}
        if (not isinstance(request, dict) or not required <= set(request)
                or set(request) - required - {"method_service","expected_binding","acquire_maintenance_lock"}
                or ("method_service" in request) != ("expected_binding" in request)
                or "method_service" in request and (not isinstance(request["method_service"],str)
                    or not isinstance(request["expected_binding"],str) or not re.fullmatch(r"[0-9a-f]{64}",request["expected_binding"]))
                or "acquire_maintenance_lock" in request and request["acquire_maintenance_lock"] is not True
                or request["confirmed"] is not True or not isinstance(request["reason"], str)
                or not 1 <= len(request["reason"].strip()) <= 320
                or not all(isinstance(request[k],str) and re.fullmatch(r"[0-9a-f]{64}",request[k]) for k in fields)):
            raise ValueError("invalid_method_upgrade_request")
        task_id, op = request["task_id"], request["operation_id"]
        if (not isinstance(task_id,str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}",task_id,re.ASCII)
                or not isinstance(op,str) or not re.fullmatch(re.escape(task_id)+r"/method-upgrade/[a-zA-Z0-9_-]{1,64}",op)):
            raise ValueError("invalid_method_upgrade_operation")
        identity = digest(encoded(request))
        with self.lock:
            archive = self.data.get("method_upgrades", {})
            if op in archive:
                if archive[op]["request_sha256"] != identity:
                    raise ValueError("method_upgrade_operation_conflict")
                return dict(archive[op]["receipt"])
            intents = self.data.get("method_upgrade_lock_intents", {})
            pending = intents.get(op)
            if pending and pending["request_sha256"] != identity:
                raise ValueError("method_upgrade_operation_conflict")
            target = self.upgrade_target(task_id,request.get("method_service"),request.get("expected_binding"))
            task = self.data["tasks"][task_id]
            profile_sha = self.profile_for(target)
            if (request["new_method_sha256"] != target.sha256 or request["new_profile_sha256"] != profile_sha
                    or request["old_method_sha256"] != task.get("method_sha256") or request["old_profile_sha256"] != task["profile"]
                    or request["new_method_sha256"] == request["old_method_sha256"]):
                raise ValueError("method_upgrade_source_identity_changed")
            if (self.profile.get("environment") != "hardware" or self.method.spec.get("geometry_type") != "four_holes"
                    or not self.geometry or request["old_profile_sha256"] != digest(encoded(
                        [self.base_profile_sha256,request["old_method_sha256"],self.geometry]))):
                raise ValueError("method_upgrade_requires_same_station_and_board")
            acquire = request.get("acquire_maintenance_lock") is True
            station_locked = task.get("chassis_locked_for_operator") and task.get("operator_zone_clear_required")
            operations = [k for k in self.data["ops"] if k.startswith(task_id + "/step/")]
            if (self.active or self.data.get("published",{}).get("task_id") == task_id
                    or self.agent_state(task_id) not in ("BLOCKED","PAUSED")
                    or any(self.data["ops"][k]["state"] in ("RUNNING","WAITING_RESUME","RECOVERY_REQUIRED") for k in operations)
                    or task.get("unverified_motion_op") or task.get("motion_seen") and not task.get("verified_motion_stop")
                    or not (station_locked or acquire)):
                raise ValueError("method_upgrade_requires_idle_locked_task")
            lock_url = os.getenv("EDGE_MOTION_LOCK_URL", "").strip()
            guard = http(lock_url.rstrip("/") + "/lock-status", timeout=2) if lock_url else {}
            def settled(snapshot):
                return (isinstance(snapshot,dict) and type(snapshot.get("locked")) is bool
                        and type(snapshot.get("unsettled_operations")) is int and snapshot["unsettled_operations"] == 0)

            original = dict(task)
            if (acquire and settled(guard) and (not guard["locked"] or
                    not station_locked and guard.get("task_id") == task_id and guard.get("operation_id") == op)):
                if not pending:
                    pending = dict(request_sha256=identity,previous_clearance=task.get("motion_reentry_clearance"),
                                   station_locked=bool(station_locked),guard_before=guard)
                    updated = dict(self.data,method_upgrade_lock_intents={**intents,op:pending})
                    checkpoint(self.path,encoded(updated))
                    self.data = updated
                self.engage_operator_lock(task_id,op,"calibration_method_maintenance")
                guard = http(lock_url.rstrip("/") + "/lock-status", timeout=2)
            if not settled(guard) or not guard["locked"] or guard.get("task_id") != task_id:
                raise ValueError("method_upgrade_requires_settled_original_operator_lock")
            if not (task.get("chassis_locked_for_operator") and task.get("operator_zone_clear_required")):
                raise ValueError("method_upgrade_requires_idle_locked_task")
            if isinstance(target,ReleaseMethod):
                target.pin(admit=True)
            # Active records reference content-addressed media. Archiving these exact rows retains their original files.
            keep = ("goal_tool","motion_seen","verified_motion_stop","active_view_requested","locked_operator_continuation",
                    "chassis_locked_for_operator","operator_zone_clear_required","user_paused","user_pause_reason")
            current = {key:task[key] for key in keep if key in task}
            message = "已在原任务启用新标定方法，底盘仍为人员锁止。请重新采集静止双传感器板姿。"
            current.update(profile=profile_sha, method_sha256=target.sha256, calibration_epoch=identity,
                           poses=[], bindings={}, phase="PAUSED_FOR_OPERATOR", message=message,
                           capture_feedback=dict(condition="method_upgraded",guidance=message,chassis_locked=True,
                                                 accepted_poses=0,candidate_ready=False,enough_distinct_poses_for_fit=False))
            receipt = dict(ok=True, operation_id=op, task_id=task_id, calibration_epoch=identity,
                           **{k:request[k] for k in fields}, archived_pose_count=len(task["poses"]),
                           accepted_poses=0,candidate_ready=False,enough_distinct_poses_for_fit=False,
                           operator_zone_clear_required=True,updated_at_ns=str(time.time_ns()))
            if isinstance(target,ReleaseMethod):
                current["method_release"] = target.record
                receipt.update(method_service=target.record["service"], method_binding=target.record["binding"])
            entry = dict(request_sha256=identity,reason=request["reason"],receipt=receipt,guard=guard,
                         operations=operations,archived_task=original)
            updated = dict(self.data, tasks={**self.data["tasks"],task_id:current},method_upgrades={**archive,op:entry})
            if pending:
                entry["maintenance_lock_intent"] = pending
                updated["method_upgrade_lock_intents"] = {k:v for k,v in intents.items() if k!=op}
            updated.pop("last_failure",None)
            checkpoint(self.path,encoded(updated))
            self.data = updated
            self._station_method = target
            self.preview.pop(task_id,None)
            return dict(receipt)

    def geometry_status(self):
        status = dict(profile_sha256=self.fingerprint,confirmed=bool(self.geometry),
                    required_fields=list(self.method.spec.get("metric_fields",{})),
                    board_id=self.geometry.get("board_id"),metrics=self.geometry.get("metrics",{}))
        key = self.method.spec.get("geometry_key")
        if not key or self.geometry:
            return status
        record=self.profile.get(key,{})
        path=os.getenv("EDGE_CALIBRATION_BOARD_SUGGESTIONS")
        try:
            if path:
                with Path(path).open("rb") as stream:
                    raw=stream.read(8193)
                if len(raw)>8192:
                    raise ValueError("invalid_suggestion_file_size")
                record=json.loads(raw)
                if record["robot_id"]!=self.profile["robot_id"] or record["calibration_method"]!=self.method.spec["id"]:
                    raise ValueError("suggestion_station_mismatch")
            if record.get("suggested_metrics"):
                source=record.get("suggestion_source")
                if not isinstance(source,str) or not 1<=len(source.strip())<=400:
                    raise ValueError("suggestion_source_required")
                metrics=self.method.metrics(record["suggested_metrics"],partial=True)
                status.update(suggested_metrics=metrics,suggestion_source=source.strip())
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            status["suggestion_error"]="尺寸建议文件无效或与工位不匹配，请以实物测量值为准。"
        return status

    def register_geometry(self, request):
        with self.lock:
            if not self.method.spec.get("geometry_key"):
                raise ValueError("configured_method_has_no_board_geometry_form")
            if (request.get("confirmed") is not True or not isinstance(request.get("board_id"),str)
                    or not 1 <= len(request["board_id"].strip()) <= 80
                    or any(ord(c)<32 for c in request["board_id"])):
                raise ValueError("confirmed_board_identity_required")
            geometry = dict(board_id=request["board_id"].strip(),metrics=self.method.metrics(request["metrics"]))
            if request.get("expected_profile_sha256") != self.fingerprint:
                raise ValueError("sensor_profile_changed_reload_station")
            if geometry == self.geometry:
                return self.geometry_status()
            task_id = self.data.get("last_calibration")
            task = self.data["tasks"].get(task_id,{})
            if task.get("poses") and task.get("phase") not in ("VERIFIED","FAILED"):
                if (self.active or task.get("phase")=="PAUSED_FOR_OPERATOR" or
                        self.agent_state(task_id) in ("PLANNING","RUNNING","WAITING")):
                    raise ValueError("board_profile_in_use_by_existing_samples")
            if self.geometry and self.active:
                raise ValueError("board_profile_in_use")
            self.geometry = geometry
            self.data.setdefault("board_profiles",{})[self.base_profile_sha256] = geometry
            if task_id and not task.get("poses"):
                task["profile"] = self.fingerprint
            self.save()
            return self.geometry_status()

    @staticmethod
    def _missing_holes_guidance(camera, lidars):
        markers = camera.get("marker_ids") or []
        observed = "相机已识别四个角码，" if len(set(markers)) == 4 else ""
        missing = [key for key, value in lidars.items() if value.get("condition") != "board_observed"]
        sensor = "前雷达" if missing == ["front"] else "雷达"
        count = lidars[missing[0]].get("observed_hole_count") if len(missing) == 1 else None
        measured = f"该采样窗口识别到 {count} 个孔心。" if type(count) is int and 0 <= count < 4 else ""
        return f"{observed}{sensor}尚未识别完整四孔。{measured}请检查四孔后方是否留空、整块板是否位于相机与雷达的共同视野，然后保持板位静止。"

    def status(self, reconcile=False):
        with self.lock:
            last_cal_probe = self.data.get("last_calibration")
        hw_locked = self.hardware_operator_locked(task_id=last_cal_probe)
        with self.lock:
            report = self.data.get("published",{})
            current = report.get("profile_sha256") == self.fingerprint
            last_cal = self.data.get("last_calibration")
            task = self.data["tasks"].get(last_cal,{})
            camera_task = task.get("goal_tool") == "verify_camera_intrinsics"
            if camera_task:
                report = task.get("camera_result",{})
                current = report.get("profile_sha256")==self.fingerprint
            state = "VERIFIED" if current else "NEEDS_CALIBRATION"
            msg = ("相机标定已通过独立验证。" if current and camera_task else
                   f"已验证相机与{self.lidar_names}的空间外参。" if current else
                   "当前传感器组缺少已验证的基础外参。"+self.start_hint)
            if self.data.get("last_failure"):
                ambiguous = any(row["state"]=="RECOVERY_REQUIRED" and op.startswith(str(last_cal)+"/step/")
                                for op,row in self.data["ops"].items())
                if ambiguous:
                    state, msg = "RECOVERY_REQUIRED",self.data["last_failure"]
                else:
                    msg += " 上次尝试已结束，可重新发起任务。"
            ongoing = task.get("phase") and task["phase"] not in ("VERIFIED","FAILED","OBSERVED") and not self.data.get("last_failure")
            active_cal = self.active if last_cal and self.active and self.active.rpartition("/step/")[0]==last_cal else None
            agent_st = None
            if reconcile and last_cal and (ongoing or task.get("phase") == "PAUSED_FOR_OPERATOR" or task.get("user_paused")):
                agent_st = self.agent_state(last_cal)
            if ongoing and reconcile and not active_cal:
                ongoing = agent_st in ("PLANNING","WAITING","RUNNING")
            if active_cal or ongoing:
                state, msg = "CALIBRATING",task.get("message",self.start_hint)
            if task.get("phase")=="PAUSED_FOR_OPERATOR":
                state, msg = "PAUSED_FOR_OPERATOR",task["message"]
            if agent_st == "PAUSED":
                user_paused = True
                if isinstance(task, dict) and last_cal in self.data["tasks"] and not task.get("user_paused"):
                    task["user_paused"] = True
            elif agent_st is not None and agent_st != "PAUSED":
                user_paused = False
                if isinstance(task, dict) and task.get("user_paused"):
                    task["user_paused"] = False
            else:
                user_paused = bool(task.get("user_paused"))
            if user_paused and state != "VERIFIED":
                state = "PAUSED_FOR_OPERATOR"
                reason = task.get("user_pause_reason")
                msg = (f"标定任务已手动暂停（{reason}），已保存样本已保留，可随时点击“恢复任务”继续。"
                       if reason else "标定任务已手动暂停，已保存样本已保留，可随时点击“恢复任务”继续。")
            feedback = task.get("capture_feedback")
            if (not user_paused and state == "PAUSED_FOR_OPERATOR" and isinstance(feedback, dict)
                    and feedback.get("condition") == "board_missing_in_lidar"):
                reason = self._missing_holes_guidance(feedback.get("camera") or {}, feedback.get("lidars") or {})
                msg = f"{reason} 已保存 {len(task.get('poses') or [])} 组。就位后请续办原步骤。"
                feedback = dict(feedback, guidance=msg)
            view_plan = task.get("last_view_plan")
            scene_slice = task.get("last_scene_slice") or (
                view_plan.get("scene_slice") if isinstance(view_plan, dict) else None)
            if feedback is not None or view_plan is not None or scene_slice is not None:
                preview = self.task_preview(last_cal,task) if feedback is not None else {}
                seen = preview.get("received")
                merged = dict(feedback) if isinstance(feedback, dict) else {}
                if feedback is not None:
                    merged.update(
                        preview_age_s=round(time.monotonic()-seen,3) if seen else None,
                        preview_stamp_ns=preview.get("stamp_ns"),
                        preview_source=preview.get("source"),
                    )
                if isinstance(view_plan, dict):
                    merged["view_plan"] = view_plan
                    merged.setdefault("capture_view_options", view_plan.get("view_options", []))
                if isinstance(scene_slice, dict):
                    merged.setdefault("scene_slice", scene_slice)
                try:
                    cov_data, _ = self.capture_coverage(task)
                except (PluginUnavailable,OSError,ValueError):
                    if not isinstance(self.method,ReleaseMethod):
                        raise
                    cov_data = {"coverage_method_available":False}
                for key, val in cov_data.items():
                    merged.setdefault(key, val)
                feedback = merged
            if isinstance(self.method, ReleaseMethod):
                catalog = {self.method.spec["id"]: self.method}
                try:
                    self.method.pin(admit=True)
                    current_method = self.method
                except PluginUnavailable:
                    current_method = None
            else:
                catalog=installed()
                current_method=catalog.get(self.method.spec["id"])
            method = self.method.public()
            if camera_task:
                method = dict(method,id="camera_and_lidar" if task.get("joint_camera") else "camera_intrinsics",
                              label="D435 内参与前 MID360 外参" if task.get("joint_camera") else "D435 相机内参",
                              min_fit=intrinsic_collection.MIN_FIT,min_holdout=intrinsic_collection.MIN_HOLDOUT)
            return dict(robot_id=self.profile["robot_id"],environment=self.profile["environment"],
                        state=state,phase=task.get("phase","STARTUP"),message=msg,active_operation=active_cal,
                        task_id=last_cal,revision=report.get("revision") if current else None,
                        calibration_revision=("cal.rev."+report["revision"][:16]) if current and report.get("revision") else None,
                        scope="camera_from_each_lidar",unobserved=["imu_extrinsics","base_link_extrinsics"],
                        sensor_frames=self.profile["solver"]["lidar_frames"],
                        samples=len(task.get("camera_samples" if camera_task else "poses",[])),capture_feedback=feedback,
                        chassis_locked=bool(task.get("chassis_locked_for_operator")) or hw_locked,
                        operator_zone_clear_required=bool(task.get("operator_zone_clear_required")) or (hw_locked and not user_paused),
                        user_paused=bool(user_paused),
                        fault_kind=task.get("fault_kind"),
                        sample_provenance=report.get("sample_provenance") if current else None,
                        camera_result=report if camera_task and current else None,
                        guidance=msg,
                        method=method,methods=[m.public() for m in catalog.values()],
                        method_available=bool(current_method and current_method.sha256==self.method.sha256),
                        method_release={k:v for k,v in task.get("method_release",{}).items() if k != "description"},
                        method_availability_source=("runtime_catalog" if isinstance(self.method,ReleaseMethod) else "local_source"),
                        method_sha256=task.get("method_sha256",self.method.sha256),
                        board_geometry=self.geometry_status(),profile_sha256=self.fingerprint)

    def service(self,task,name,body):
        cap = SERVICES[name]
        reentry = task.get("motion_reentry_clearance") if name == "views" else None
        if (isinstance(self.method, ReleaseMethod) and name in
                ("detect","measure","fit","verify","views","camera-sample","camera-fit","camera-verify")):
            release = self.method
            if (task.get("method_release") != release.record or task.get("method_sha256") != release.sha256
                    or task["bindings"].get(cap,release.record["binding"]) != release.record["binding"]):
                raise ValueError("task_calibration_method_changed")
            params = dict(body)
            if self.geometry:
                params["board_metrics"] = self.geometry["metrics"]
            result = release.invoke(name, params, timeout=30 if name in ("measure","camera-fit","camera-verify") else 9)
            task["bindings"][cap] = release.record["binding"]
            if reentry:
                result = dict(result, view_service_binding=dict(
                    service=cap, method_service=release.record["service"], binding=release.record["binding"],
                    previous_binding=reentry.get("previous_view_binding"), plugin_id=release.record["plugin_id"],
                    plugin_version=release.record["plugin_version"], confirmed_at_ns=reentry["confirmed_at_ns"],
                    operation_id=body["operation_id"]))
            return result
        directory = ServiceSnapshot(self.registry)
        pin = directory.pin(cap,task["bindings"].get(cap))
        if reentry:
            directory.pin(cap)
        if not reentry:
            task["bindings"][cap] = pin["binding"]
        if name in ("detect","measure","fit","verify","views","camera-sample","camera-fit","camera-verify"):
            if selected(self.profile).sha256 != self.method.sha256:
                raise ValueError("active_calibration_method_changed")
            if task.setdefault("method_sha256",self.method.sha256) != self.method.sha256:
                raise ValueError("task_calibration_method_changed")
            body = dict(body,method_sha256=self.method.sha256)
            if self.geometry:
                body["board_metrics"] = self.geometry["metrics"]
        result = http(pin["endpoint"],body,timeout=135 if name=="capture_clock" else
                      30 if name in ("measure","camera-fit","camera-verify") else 9)
        current = ServiceSnapshot(self.registry)
        current.pin(cap,pin["binding"])
        if "method_sha256" in body and selected(self.profile).sha256!=body["method_sha256"]:
            raise ValueError("active_calibration_method_changed")
        if reentry:
            current.pin(cap)
            task["bindings"][cap] = pin["binding"]
            result = dict(result, view_service_binding=dict(
                service=cap, previous_binding=reentry.get("previous_view_binding"), binding=pin["binding"],
                plugin_id=pin["plugin_id"], plugin_version=pin["plugin_version"],
                confirmed_at_ns=reentry["confirmed_at_ns"], operation_id=body["operation_id"]))
        return result

    def clock_status(self):
        with self.lock:
            result=self.data.get("published_clock",{}).copy()
            active=self.data.get("last_clock_task")
            task=self.data["tasks"].get(active,{})
            spatial=self.data.get("published",{})
            current=(result.get("profile_sha256")==self.fingerprint and
                     spatial.get("profile_sha256")==self.fingerprint and
                     result.get("spatial_revision")==spatial.get("revision") and result.get("task_id")==active)
            info={"robot_id":self.profile["robot_id"],"environment":self.profile["environment"],
                  "profile_sha256":self.fingerprint,"task_id":active,"phase":task.get("phase","STARTUP"),
                  "message":task.get("message","尚无经过验证的时差窗口。")}
        if current:
            reason="clock_observer_unavailable"
            try:
                epoch=self.service({"bindings":dict(result["bindings"])},"epoch",{})
                reason=epoch.get("epoch_reason","clock_epoch_changed") if epoch.get("streams_fresh") else "streams_not_fresh"
                with self.lock:
                    if (epoch.get("streams_fresh") and epoch.get("clock_epoch")==result["clock_epoch"]
                            and active==self.data.get("last_clock_task")
                            and result["revision"]==self.data.get("published_clock",{}).get("revision")
                            and spatial["revision"]==self.data.get("published",{}).get("revision")):
                        return {**result,**info,"state":"VERIFIED"}
            except (OSError,ValueError,KeyError,PluginUnavailable):
                pass
            return {**info,"state":"STALE","stale_reason":reason,"message":"时钟源已中断、重启或绑定发生变化。"}
        return {**info,"state":"NEEDS_CALIBRATION"}

    def note(self,task,phase,message):
        with self.lock:
            task.update(phase=phase,message=message,updated=time.time())
            self.save()

    def agent_state(self,task_id):
        agent_base = os.getenv("EDGE_AGENT_URL", "http://agent:8090").rstrip("/")
        return http(f"{agent_base}/agent/tasks?"+urlencode({"id":task_id,"limit":1})).get("state")

    def _is_task_paused(self, task_id, task, *, poll_agent=False):
        if task.get("user_paused"):
            return True
        if poll_agent:
            try:
                return self.agent_state(task_id) == "PAUSED"
            except OSError:
                return False
        return False

    def hardware_operator_locked(self, task_id=None, *, require_owner=False, require_observation=False):
        lock_url = os.getenv("EDGE_MOTION_LOCK_URL", "").strip()
        if not lock_url:
            if require_observation and self.profile.get("environment") == "hardware":
                raise ValueError("operator_lock_provider_unavailable")
            return False
        try:
            res = http(lock_url.rstrip("/") + "/lock-status", timeout=1.2)
            if not isinstance(res, dict) or type(res.get("locked")) is not bool:
                raise ValueError("operator_lock_status_unavailable")
            return res["locked"] and (not require_owner or bool(task_id) and res.get("task_id") == task_id)
        except (OSError, ValueError):
            if require_observation:
                raise ValueError("operator_lock_status_unavailable")
            return False

    def engage_operator_lock(self, task_id, operation_id, reason):
        lock_url = os.getenv("EDGE_MOTION_LOCK_URL", "").strip()
        if lock_url:
            ack = http(lock_url.rstrip("/") + "/operator-lock",
                       dict(task_id=task_id, operation_id=operation_id, reason=str(reason)[:120]), timeout=4)
            if not isinstance(ack, dict) or ack.get("locked") is not True or ack.get("task_id") != task_id:
                raise ValueError("operator_lock_unverified")
        elif self.profile.get("environment") == "hardware":
            raise ValueError("operator_lock_provider_unavailable")
        with self.lock:
            task = self.data["tasks"].get(task_id)
            if isinstance(task, dict):
                task["chassis_locked_for_operator"] = True
                task["operator_zone_clear_required"] = True
                task.pop("motion_reentry_clearance", None)
                self.save()

    def release_operator_lock(self, task_id, confirmed_at_ns):
        lock_url = os.getenv("EDGE_MOTION_LOCK_URL", "").strip()
        if lock_url:
            ack = http(lock_url.rstrip("/") + "/operator-zone-clear",
                       dict(task_id=task_id, confirmed_at_ns=confirmed_at_ns), timeout=4)
            if (not isinstance(ack, dict) or ack.get("locked") is not False or ack.get("task_id") != task_id
                    or type(ack.get("confirmed_at_ns")) is not int or not 0 < ack["confirmed_at_ns"] <= confirmed_at_ns):
                raise ValueError("operator_zone_clear_receipt_unverified")
            return ack["confirmed_at_ns"]
        if self.profile.get("environment") == "hardware":
            raise ValueError("operator_lock_provider_unavailable")
        return confirmed_at_ns

    def confirm_zone_clear(self, request):
        if not isinstance(request, dict) or request.get("confirmed") is not True:
            raise ValueError("operator_zone_clear_confirmation_required")
        with self.lock:
            task_id = request.get("task_id")
            if not isinstance(task_id, str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}", task_id, re.ASCII):
                raise ValueError("invalid_task_id")
            if task_id != self.data.get("last_calibration"):
                raise ValueError("zone_clear_task_mismatch")
            task = self.data["tasks"].get(task_id)
            if not task:
                raise ValueError("calibration_task_not_found")
            if self.active:
                raise ValueError("zone_clear_operation_in_progress")
            if not (task.get("operator_zone_clear_required") or task.get("chassis_locked_for_operator")):
                previous = task.get("motion_reentry_clearance")
                if not previous:
                    raise ValueError("operator_zone_clear_not_pending")
                return dict(ok=True, **previous, operator_zone_clear_required=False)
            stamp_ns = self.release_operator_lock(task_id, time.time_ns())
            receipt = dict(task_id=task_id, confirmed_at_ns=str(stamp_ns))
            prior_view = task.get("bindings", {}).pop(SERVICES["views"], None)
            if prior_view:
                receipt["previous_view_binding"] = prior_view
            task.update(operator_zone_clear_required=False, chassis_locked_for_operator=False,
                        locked_operator_continuation=False, motion_reentry_clearance=receipt)
            task.setdefault("zone_clear_receipts", []).append(receipt)
            for key in ("board_view_decision", "last_view_plan", "last_scene_slice"):
                task.pop(key, None)
            fb = task.get("capture_feedback")
            if isinstance(fb, dict):
                for key in ("scene_slice", "view_plan", "operator_deficit"):
                    fb.pop(key, None)
                fb.update(condition="operator_zone_clear_confirmed", operator_zone_clear_required=False,
                          chassis_locked=False, waiting_for_operator=False, board_operator_needed=False,
                          capture_view_options=[], guidance="已确认现场人员退出运动区域，等待重新观测视角与运动授权。")
            if task.get("phase") == "PAUSED_FOR_OPERATOR":
                task["message"] = "已确认现场人员退出运动区域，可续办原任务继续换位。"
            self.save()
        return dict(ok=True, **receipt, operator_zone_clear_required=False)

    def pause_task(self, request):
        if not isinstance(request, dict):
            raise ValueError("invalid_pause_request")
        task_id = request.get("task_id") or request.get("id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}", task_id, re.ASCII):
            raise ValueError("invalid_task_id")
        reason = request.get("reason")
        reason_text = reason.strip()[:240] if isinstance(reason, str) and reason.strip() else ""
        with self.lock:
            task = self.data["tasks"].get(task_id)
            if not isinstance(task, dict):
                return dict(ok=True, matched=False, task_id=task_id, user_paused=False)
            task["user_paused"] = True
            if reason_text:
                task["user_pause_reason"] = reason_text
            else:
                task.pop("user_pause_reason", None)
            locked = bool(task.get("chassis_locked_for_operator"))
            self.save()
        return dict(ok=True, matched=True, task_id=task_id, user_paused=True, chassis_locked=locked)

    def resume_task(self, request):
        if not isinstance(request, dict):
            raise ValueError("invalid_resume_request")
        task_id = request.get("task_id") or request.get("id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}", task_id, re.ASCII):
            raise ValueError("invalid_task_id")
        with self.lock:
            task = self.data["tasks"].get(task_id)
            if not isinstance(task, dict):
                return dict(ok=True, matched=False, task_id=task_id, user_paused=False)
            task["user_paused"] = False
            task.pop("user_pause_reason", None)
            if task.get("operator_zone_clear_required"):
                fb = task.get("capture_feedback")
                if not isinstance(fb, dict):
                    fb = {}
                    task["capture_feedback"] = fb
                fb["condition"] = "operator_zone_clear_required"
                fb["operator_zone_clear_required"] = True
                fb["chassis_locked"] = True
                fb["waiting_for_operator"] = True
                fb["guidance"] = "人工补姿已完成且底盘保持安全锁止。请确认现场人员已退出车辆运动区域且急停可用，点击“我已退出运动区域，允许继续换位”即可解锁自主换位。"
            self.save()
        return dict(ok=True, matched=True, task_id=task_id, user_paused=False,
                    operator_zone_clear_required=bool(task.get("operator_zone_clear_required")))

    def intent(self,task_id,operation,kind,args=None, *, metadata=None):
        agent_base = os.getenv("EDGE_AGENT_URL", "http://agent:8090").rstrip("/")
        task = http(f"{agent_base}/agent/tasks?"+urlencode({"id":task_id,"limit":1}))
        step=next((s for s in task.get("steps",[]) if s.get("operation_id")==operation and
                   s["tool"]==TOOLS[kind] and s.get("version") in TOOL_VERSIONS.get(kind, ("1",))),None)
        if (task.get("state") not in ("RUNNING","WAITING") or not step or
                args is not None and step.get("args")!=args):
            raise ValueError("active_agent_intent_required")
        feedback = step.get("feedback",{})
        if metadata is not None:
            metadata["active_view_requested"] = bool(feedback.get("required_motion_tools"))
            metadata["locked_operator_continuation"] = feedback.get("locked_operator_continuation") is True
            metadata["placement_required"] = feedback.get("placement_required") is True
            metadata["joint_camera"] = bool(re.search(r"外参|extrinsic",task.get("text",""),re.I))
            move = next((row for row in reversed(task["steps"]) if row.get("physical_pin")), None)
            metadata["motion_seen"] = move is not None
            metadata["camera_motion_seen"] = move is not None
            if move and move.get("status")=="SUCCEEDED":
                move_evidence = move.get("evidence") or {}
                proof = move_evidence.get("verification") or {}
                if (proof.get("operation_id")==move.get("operation_id")==move["physical_pin"].get("reservation_id")
                        and move_evidence.get("verifier_id")==move["physical_pin"].get("verifier_id")
                        and proof.get("sensor_clock_id")==self.profile["clock_domain"]
                        and type(proof.get("sensor_stamp_ns")) is int and proof["sensor_stamp_ns"]>0):
                    stop_info = {
                        "operation_id": proof["operation_id"],
                        "sensor_stamp_ns": proof["sensor_stamp_ns"],
                        "goal_ref": (move.get("args") or {}).get("goal_ref"),
                    }
                    metadata["verified_motion_stop"] = stop_info
                    metadata["verified_camera_stop"] = {k:proof[k] for k in ("operation_id","sensor_stamp_ns")}
            if move and "verified_motion_stop" not in metadata:
                metadata["unverified_motion_op"] = move.get("operation_id") or "pending_motion"
        return feedback.get("goal",{}).get("tool")

    def poll(self,kind,body):
        op = body["operation_id"]
        m = re.fullmatch(r"([a-zA-Z0-9][\w.-]{0,95})/step/([1-9][0-9]?)",op,re.ASCII)
        args=body["arguments"]
        if (not m or kind not in TOOLS or body["version"] not in TOOL_VERSIONS.get(kind, ("1",))
                or (kind=="observe" and (set(args)!={"target"} or not isinstance(args["target"],str)
                                        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",args["target"])))
                or (kind!="observe" and args!={})
                or body["trace"]["task_id"] != m[1] or not body["trace"].get("parent_event_id")):
            raise ValueError("invalid_agent_operation")
        with self.lock:
            prior = self.data["ops"].get(op)
            if prior:
                if prior["kind"] != kind or prior.get("arguments",{}) != args:
                    raise ValueError("operation_conflict")
                if prior["state"]!="WAITING_RESUME":
                    return prior.copy()
        metadata = {}
        goal=self.intent(m[1],op,kind,args,metadata=metadata)
        with self.lock:
            if op in self.data["ops"] and self.data["ops"][op]["state"]!="WAITING_RESUME":
                return self.data["ops"][op].copy()
            if self.active:
                return dict(operation_id=op,state="BLOCKED",detail="标定采集站正处理其他操作")
            previous_calibration = self.data.get("last_calibration")
            if (previous_calibration and previous_calibration != m[1]
                    and goal in ("verify_sensor_extrinsics", "verify_camera_intrinsics")
                    and (kind not in PASSIVE_TOOLS or metadata.get("placement_required"))):
                previous_task = self.data["tasks"].get(previous_calibration) or {}
                if (previous_task.get("operator_zone_clear_required") or previous_task.get("chassis_locked_for_operator")
                        or self.hardware_operator_locked(require_observation=True)):
                    return dict(operation_id=op,state="BLOCKED",detail="原标定任务仍持有人员锁，请在原任务核对人员与车辆状态。")
            owner = self.data.get("latest")
            if owner and owner!=m[1] and self.agent_state(owner) in ("PLANNING","RUNNING","WAITING"):
                return dict(operation_id=op,state="BLOCKED",detail="已有任务占用当前标定工位")
            existing = self.data["tasks"].get(m[1],{})
            replacement = self.method_for(existing)
            if self.geometry:
                replacement.metrics(self.geometry["metrics"])
            fingerprint = self.profile_for(replacement)
            if not existing and not isinstance(self._station_method,ReleaseMethod):
                self._station_method = replacement
            task = self.data["tasks"].setdefault(m[1],dict(profile=fingerprint,poses=[],bindings={}))
            if task["profile"] != fingerprint:
                raise ValueError("sensor_profile_changed")
            if isinstance(replacement,ReleaseMethod) and kind != "status":
                try:
                    replacement.pin(admit=prior is None)
                except PluginUnavailable as exc:
                    return dict(operation_id=op,state="BLOCKED",detail=str(exc))
            if task.get("goal_tool",goal)!=goal:
                raise ValueError("task_goal_changed")
            task["goal_tool"]=goal
            task["motion_seen"]=metadata.get("motion_seen", False)
            task["verified_motion_stop"]=metadata.get("verified_motion_stop")
            task["unverified_motion_op"]=metadata.get("unverified_motion_op")
            if goal=="verify_camera_intrinsics":
                task["joint_camera"]=metadata["joint_camera"]
                task["verified_camera_stop"]=metadata.get("verified_camera_stop")
                task["camera_motion_seen"]=metadata["camera_motion_seen"]
            placement_wait = kind=="inspect" and metadata.get("placement_required") is True
            if prior and not placement_wait:
                raise ValueError("original_placement_intent_required")
            if placement_wait:
                task["placement_operation"]=op
            if metadata.get("active_view_requested"):
                task["active_view_requested"] = True
            if metadata.get("locked_operator_continuation"):
                if not task.get("motion_reentry_clearance"):
                    task["locked_operator_continuation"] = True
                elif kind not in PASSIVE_TOOLS:
                    return dict(operation_id=op,state="BLOCKED",detail="人员已退场，需重新获取本次现场视角。")
            self.active=op
            # Inspection has an operation receipt, but does not take ownership of a capture.
            if kind not in PASSIVE_TOOLS or placement_wait:
                self.data["latest"]=m[1]
            if goal=="verify_clock_offsets" and kind not in PASSIVE_TOOLS:
                self.data["last_clock_task"]=m[1]
            if goal in ("verify_sensor_extrinsics","verify_camera_intrinsics") and (kind not in PASSIVE_TOOLS or placement_wait):
                self.data["last_calibration"]=m[1]
                self._station_method = replacement
                self.data.pop("last_failure",None)
            row=dict(operation_id=op,kind=kind,arguments=args,state="RUNNING",parent=body["trace"]["parent_event_id"])
            if isinstance(replacement,ReleaseMethod) and kind != "status":
                row["method_binding"] = replacement.record["binding"]
            self.data["ops"][op]=row
            self.save()
            Thread(target=self.run,args=(m[1],task,kind,row,replacement),daemon=True).start()
            return row.copy()

    def run(self,task_id,task,kind,row,method=None):
        try:
            self._operation_context.method = method or self.method_for(task)
            outcome = self.perform(task_id,task,kind,row["operation_id"],row["arguments"])
            if row.get("method_binding"):
                self.method.pin()
            end = dict(state="SUCCEEDED",evidence=outcome)
        except HTTPError as e:
            reason = e.read(1024).decode(errors="replace")
            geometry_rejected = e.code == 422 and kind in ("fit","verify")
            if geometry_rejected and isinstance(self.method,ReleaseMethod):
                try:
                    detail = json.loads(reason)
                    error = detail.get("error") if isinstance(detail,dict) else None
                    geometry_rejected = isinstance(error,str) and error.startswith("geometry_rejected:")
                except ValueError:
                    geometry_rejected = False
            if geometry_rejected:
                with self.lock:
                    task["last_solver_rejected"] = True
                self.note(task,"MORE_VIEWS","当前姿态几何或验证质量不足，请补采新的板姿。")
                end = dict(state="SUCCEEDED",evidence=self.feedback(task,"geometry_rejected",error=reason))
                if task.get("locked_operator_continuation"):
                    end["evidence"].update(board_operator_needed=True, candidate_ready=False,
                                           enough_distinct_poses_for_fit=False)
            else:
                end = dict(state="BLOCKED",detail="标定提供者请求失败: "+reason)
        except Exception as e:
            end=dict(state="BLOCKED",detail=str(e)[:400])
        with self.lock:
            if end["state"] == "SUCCEEDED" and task.get("calibration_epoch"):
                try:
                    current = self.feedback(task,"epoch_status")
                    end["evidence"].update({k:current[k] for k in ("accepted_poses","required_poses","candidate_ready",
                                                                   "enough_distinct_poses_for_fit")})
                    end["evidence"].update(calibration_epoch=task["calibration_epoch"],method_sha256=task["method_sha256"],
                                           profile_sha256=task["profile"])
                    if row.get("method_binding"):
                        end["evidence"]["method_binding"] = row["method_binding"]
                except (ValueError,OSError,PluginUnavailable) as exc:
                    end = dict(state="BLOCKED",detail=str(exc)[:400])
            if end["state"]!="SUCCEEDED" and kind not in PASSIVE_TOOLS:
                if self.data.get("last_calibration")==task_id:
                    self.data["last_failure"]=end["detail"]
                task.update(phase="FAILED",message=end["detail"])
            row.update(end)
            self.active=None
            if hasattr(self._operation_context,"method"):
                del self._operation_context.method
            self.save()

    def feedback(self,task,outcome,**extra):
        required = self.method.spec["min_fit"]+self.method.spec["min_holdout"]
        data, ready = self.capture_coverage(task)
        return dict(outcome=outcome,accepted_poses=len(task["poses"]),required_poses=required,
                    enough_distinct_poses_for_fit=len(task["poses"])>=required and ready,
                    candidate_ready=bool(task.get("candidate")),message=task.get("message",self.start_hint),**data,**extra)

    def capture_coverage(self,task):
        site = self.profile.get("capture_navigation")
        if not site or not task.get("active_view_requested"):
            return {}, True
        report = view_coverage.coverage(p["obs"] for p in task["poses"])
        limit = site["minimum_lateral_m"]
        ready = view_coverage.ready(report,limit)
        data = dict(captured_lateral_left_m=round(report["left_m"],3),captured_lateral_right_m=round(report["right_m"],3),
                    minimum_lateral_each_m=limit,captured_rgb_cells=", ".join(report["cells"]))
        if not ready and task.get("reachability_exhausted_for_lateral"):
            assisted = any((p.get("provenance") or {}).get("source_kind") == "operator_board_assist"
                           for p in task["poses"])
            if assisted and "score_view_geometry" in self.method.spec.get("entrypoints", {}):
                groups = self.method.sample_groups(p["obs"] for p in task["poses"])
                fit_planes = [o["camera"] for o in groups["fit"]]
                if len(fit_planes) >= self.method.spec["min_fit"]:
                    quality = self.method.call("score_view_geometry", fit_planes)
                    if quality.get("value", 0.0) >= quality.get("preferred_minimum", 1.0):
                        ready = True
                        data["lateral_satisfied_by"] = "operator_board_assist"
        return data, ready

    def camera_operation(self,task_id,task,kind,op):
        if (not self.profile.get("estimate_intrinsics") or not self.geometry
                or task.get("goal_tool")!="verify_camera_intrinsics"):
            raise ValueError("camera_estimation_unavailable")
        joint = task["joint_camera"]
        samples = task.get("camera_samples",[])
        progress = intrinsic_collection.report(samples,joint,mobile=task.get("active_view_requested",False))
        if kind=="camera-coverage":
            guidance = ("正在检查已采角点、底部覆盖与姿态差异。" if task.get("active_view_requested") else
                        intrinsic_collection.HINTS[progress["next_pose"]])
            task["capture_feedback"] = dict(progress,guidance=guidance)
            self.note(task,"CAMERA_COVERAGE",task["capture_feedback"]["guidance"])
            return dict(outcome="camera_coverage_checked",camera_candidate_ready=bool(task.get("camera_candidate")),**progress)
        if kind in ("camera-record","camera-adjust"):
            mobile = task.get("active_view_requested",False)
            stopped = task.get("verified_camera_stop") if mobile else None
            if mobile and task.get("camera_motion_seen") and not stopped:
                raise ValueError("missing_stop_witness_in_capture_clock")
            assessed = task.get("camera_view_decision") or {}
            if kind=="camera-adjust" and (not mobile or not stopped or not assessed.get("camera_operator_needed")
                    or assessed["aim"]!=progress["next_pose"] or assessed["samples"]!=len(samples)
                    or assessed["motion_operation"]!=stopped["operation_id"] or time.time()-assessed["observed"]>60):
                return dict(outcome="operator_adjustment_not_supported",camera_operator_needed=False,**progress)
            return intrinsic_collection.collect(self,task_id,task,op,joint,checkpoint,digest,
                                                attended=not mobile or kind=="camera-adjust",stopped=stopped)
        if not progress["camera_fit_ready"]:
            return dict(outcome="camera_samples_incomplete",camera_candidate_ready=False,**progress)
        if kind=="camera-fit":
            self.note(task,"CAMERA_SOLVING","正在用训练姿态求解相机内参和任务要求的外参。")
            training = [row for row in samples if row["role"]=="fit"]
            task["camera_candidate"] = self.service(task,"camera-fit",dict(training=training,joint=joint))
            return dict(outcome="camera_candidate_fitted",camera_candidate_ready=True,**progress)
        candidate = task.get("camera_candidate")
        if not candidate:
            return dict(outcome="camera_candidate_missing",camera_candidate_ready=False,**progress)
        self.note(task,"VERIFYING","正在用未参与拟合的板姿与角点验证。")
        holdout = [row for row in samples if row["role"]=="holdout"]
        result = self.service(task,"camera-verify",dict(candidate=candidate,holdout=holdout))
        if result["intrinsics_verified"] is not True or joint and result.get("extrinsics_verified") is not True:
            task.pop("camera_candidate",None)
            self.note(task,"FAILED","独立样本验证未通过。原始资料已保存。")
            return dict(outcome="camera_validation_rejected",intrinsics_verified=False,
                        camera_candidate_ready=False,**progress)
        self.intent(task_id,op,kind)
        publication = dict(task_id=task_id,environment=self.profile["environment"],profile_sha256=self.fingerprint,
                           method_sha256=self.method.sha256,bindings=task["bindings"],joint=joint,camera=candidate,
                           validation=result,coverage=progress,
                           samples=[{k:s[k] for k in ("id","role","archive_sha256","operation_id","source","motion_operation")
                                     if k in s} for s in samples])
        raw = encoded(publication)
        revision = digest(raw)
        directory = self.root/"camera-revisions"
        directory.mkdir(exist_ok=True)
        checkpoint(directory/(revision+".json"),raw)
        compact = dict(revision=revision,profile_sha256=self.fingerprint,k=candidate["k"],joint=joint,
                       lens_model=candidate["lens_model"],holdout_rms_px=result["holdout_rms_px"],
                       holdout_max_px=result["holdout_max_px"],training=len(candidate["fit_ids"]),
                       holdout=len(holdout),transforms=(result.get("extrinsics") or {}).get("transforms",{}))
        cal_rev = "cal.rev." + revision[:16]
        active_cam = normalize_camera_intrinsics(
            candidate["k"],
            width=candidate.get("image_width") or candidate.get("width"),
            height=candidate.get("image_height") or candidate.get("height"),
            distortion_model=str(candidate.get("lens_model") or "plumb_bob"),
            d=candidate.get("d") or candidate.get("distortion") or [],
            frame=str((self.profile.get("camera") or {}).get("frame") or "camera_color_optical_frame"),
            source="calibrated_joint" if joint else "calibrated_intrinsics",
        )
        ext_validation = result.get("extrinsics") if isinstance(result.get("extrinsics"), dict) else {}
        active_rec = self._publish_active_calibration(
            calibration_revision=cal_rev,
            transforms=compact["transforms"] if joint else None,
            camera_intrinsics=active_cam,
            task_id=task_id,
            method="camera_and_lidar" if joint else "camera_intrinsics",
            validation=dict(
                holdout_rms_px=result.get("holdout_rms_px"),
                holdout_max_px=result.get("holdout_max_px"),
                holdout_rms_mm=ext_validation.get("holdout_rms_mm"),
                holdout_max_mm=ext_validation.get("holdout_max_mm"),
            ),
        )
        compact["calibration_revision"] = cal_rev
        compact["calibration_history_count"] = active_rec["calibration_history_count"]
        compact["published_at_utc"] = active_rec["published_at_utc"]
        task["camera_result"] = compact
        task["capture_feedback"] = dict(
            progress,
            guidance=(
                f"独立样本已通过验证（{cal_rev}，第 {active_rec['calibration_history_count']} 次标定），"
                "新内外参已自动刷新生效，可以收起标定板。"
            ),
        )
        self.note(task,"VERIFIED",task["capture_feedback"]["guidance"])
        return dict(outcome="camera_calibration_verified",intrinsics_verified=True,
                    extrinsics_verified=result.get("extrinsics_verified"), **compact)

    def perform(self,task_id,task,kind,op,args):
        if kind == "plan-views" and task.get("locked_operator_continuation"):
            return self.feedback(task, "operator_zone_clear_required", operator_zone_clear_required=True,
                                 board_operator_needed=True, base_goal_available=False, view_options=[],
                                 candidates=[], candidate_refs="", candidate_count=0)
        if task.get("locked_operator_continuation") and kind not in PASSIVE_TOOLS:
            if (kind not in ("board-adjust", "fit", "verify")
                    or not task.get("operator_zone_clear_required") or not task.get("chassis_locked_for_operator")
                    or (task.get("motion_seen") and not task.get("verified_motion_stop"))
                    or not self.hardware_operator_locked(task_id=task_id, require_owner=True)):
                raise ValueError("original_operator_lock_required: 原任务的独立停车或人员锁尚未证实，保持受阻。")
        if kind in CAMERA_TOOLS:
            return self.camera_operation(task_id,task,kind,op)
        if kind in ("inspect", "plan-views"):
            if kind=="inspect" and task.get("placement_operation")==op:
                return self.wait_front_placement(task_id,task,op)
            if kind == "plan-views" and task.get("motion_seen") and not task.get("verified_motion_stop"):
                with self.lock:
                    task["fault_kind"] = "standstill_unverified"
                raise ValueError("unverified_motion_standstill: 停车状态未获独立证实，已阻塞后续规划且严禁提示人员靠近")
            camera = {} if kind == "plan-views" else None
            result = self.inspect_view(task, camera)
            save_view = task.get("phase") != "PAUSED_FOR_OPERATOR" or task.get("active_view_requested")
            if save_view and isinstance(result.get("scene_slice"), dict):
                with self.lock:
                    task["last_scene_slice"] = result["scene_slice"]
            if camera is not None:
                prior = [p["obs"] for p in task["poses"]]
                collection = None
                if task.get("goal_tool")=="verify_camera_intrinsics" and task.get("active_view_requested"):
                    samples = task.get("camera_samples",[])
                    prior = [{"camera":dict(row["camera_pose"], image_size_px=row["size"]),"role":row["role"]}
                             for row in samples if "camera_pose" in row]
                    progress = intrinsic_collection.report(samples,task["joint_camera"],mobile=True)
                    if progress["camera_fit_ready"]:
                        guidance = "训练与独立留出样本已采齐，可以求解并验证。"
                        task["capture_feedback"] = dict(progress,guidance=guidance)
                        self.note(task,"CAMERA_COVERAGE",guidance)
                        return dict(outcome="camera_samples_ready",camera_view_recordable=False,
                                    camera_operator_needed=False,**progress)
                    stop = task.get("verified_camera_stop")
                    collection = dict(aim=progress["next_pose"],joint=task["joint_camera"],
                                      missing_cells=progress["missing_cells"],verified_move=bool(stop),
                                      needs_pair=progress["next_pose"] in ("common","holdout") and task["joint_camera"],
                                      samples=[{name:row[name] for name in ("points","tilt_deg")} for row in samples])
                result = self.service(task,"views",dict(task_id=task_id,operation_id=op,observation=result,
                                                       camera=camera,prior=prior,collection=collection))
                clearance = task.get("motion_reentry_clearance")
                if clearance and self.profile.get("environment") == "hardware":
                    source = result.get("source") or {}
                    robot = (result.get("navigation_context") or {}).get("robot") or {}
                    stamps = (source.get("stamp_ns"), source.get("perimeter_stamp_ns"), robot.get("stamp_ns"))
                    if (clearance.get("task_id") != task_id or source.get("task_id") != task_id
                            or source.get("operation_id") != op
                            or not all(str(s).isdecimal() and int(s) > int(clearance["confirmed_at_ns"]) for s in stamps)
                            or self.hardware_operator_locked(require_observation=True)):
                        return self.feedback(task, "fresh_view_after_clearance_required", base_goal_available=False,
                                             paused_for_operator=True, waiting_for_operator=True,
                                             view_options=[], candidates=[], candidate_refs="", candidate_count=0)
                min_lat = (self.profile.get("capture_navigation") or {}).get("minimum_lateral_m")
                if collection:
                    self.note_camera_view_plan(task_id, task, result, progress, stop)
                elif task.get("goal_tool") == "verify_sensor_extrinsics" and (
                        task.get("active_view_requested") or not result.get("view_options")):
                    self.note_extrinsic_view_plan(task_id, task, op, result, camera, min_lat)
                if clearance and task.get("motion_reentry_clearance") == clearance and not task.get("chassis_locked_for_operator"):
                    result.update(operator_zone_clear_receipt=dict(clearance), operator_zone_clear_required=False)
                compact_plan = _compact_view_plan(result, op=op, minimum_lateral_m=min_lat)
                with self.lock:
                    if save_view and compact_plan is not None:
                        task["last_view_plan"] = compact_plan
                    if save_view and isinstance(result.get("scene_slice"), dict):
                        task["last_scene_slice"] = result["scene_slice"]
            if task["profile"] != self.fingerprint:
                raise ValueError("sensor_profile_changed_during_inspection")
            return result
        if kind in ("capture_clock","fit_clock"):
            return self.clock_operation(task_id,task,kind,op)
        if kind=="status":
            state=self.status()
            return self.feedback(task,"inventory",sensor_frames=self.profile["solver"]["lidar_frames"],
                                 calibration_target=self.method.spec["target"],method=self.method.public(),
                                 board_geometry_confirmed=self.geometry_status()["confirmed"],
                                 published_revision=state["revision"],unobserved=state["unobserved"])
        if kind == "board-adjust":
            return self.perform_board_adjust(task_id, task, op)
        if kind in ("observe","record"):
            target = args.get("target",self.method.spec["target"])
            if task.get("goal_tool") == "verify_sensor_extrinsics" and target != self.method.spec["target"]:
                return self.feedback(task,"requested_board_does_not_match_station",calibration_target=self.method.spec["target"])
            return self.observe(task_id,task,op,kind,target)
        n,h = self.method.spec["min_fit"],self.method.spec["min_holdout"]
        groups = self.method.sample_groups(p["obs"] for p in task["poses"])
        train, holdout = groups["fit"], groups["holdout"]
        if len(train)<n or len(holdout)<h:
            return self.feedback(task,"insufficient_distinct_poses")
        coverage, ready = self.capture_coverage(task)
        if not ready:
            return self.feedback(task,"insufficient_lateral_baseline")
        if kind=="fit":
            self.note(task,"SOLVING",f"正在使用训练姿态拟合{self.lidar_names}到相机的变换。")
            task["candidate"]=self.service(task,"fit",{"observations":train})["candidate"]
            task.pop("last_solver_rejected", None)
            self.note(task,"CANDIDATE","外参候选已生成，等待独立姿态验收。")
            return self.feedback(task,"candidate_fitted")
        if not task.get("candidate"):
            return self.feedback(task,"no_fitted_candidate")
        self.note(task,"VERIFYING","正在用未参与拟合的独立板姿验证候选。")
        report=self.service(task,"verify",{"candidate":task["candidate"],"observations":holdout})
        if (report.get("status")!="VERIFIED" or not report.get("transforms") or
                set(report["transforms"]) != set(self.profile["solver"]["lidar_frames"])):
            task.pop("candidate",None)
            task["last_solver_rejected"] = True
            return self.feedback(task,"validation_rejected")
        self.intent(task_id,op,kind)
        train_ids = [s["id"] for s in train]
        holdout_ids = [s["id"] for s in holdout]
        sample_provenance = self._build_sample_provenance(task["poses"], set(train_ids))
        sensors_meta = self._sensor_identities()
        transform_dirs = {
            role: {
                "parent_frame": tf["parent_frame"],
                "child_frame": tf["child_frame"],
                "direction": f"{tf['child_frame']} -> {tf['parent_frame']}",
            }
            for role, tf in report["transforms"].items()
        }
        publication=dict(report=report,profile_sha256=self.fingerprint,environment=self.profile["environment"],
                         task_id=task_id,training_ids=train_ids,validation_ids=holdout_ids,
                         samples=[p["sha256"] for p in task["poses"]],sample_provenance=sample_provenance,
                         sensors=sensors_meta,transform_directions=transform_dirs,
                         bindings=dict(task["bindings"]),
                         method=self.method.public(),method_sha256=self.method.sha256,board=self.geometry)
        if task.get("method_release"):
            publication.update(calibration_epoch=task["calibration_epoch"],method_release=task["method_release"])
        if coverage:
            publication["coverage"] = coverage
        revision=digest(encoded(publication))
        cal_rev = "cal.rev." + revision[:16]
        with self.lock:
            versions=self.root/"revisions"
            versions.mkdir(exist_ok=True)
            checkpoint(versions/(revision+".json"),encoded(publication))
            task["revision"]=revision
            task.pop("fault_kind", None)
            pose_cam = self._camera_intrinsics_from_poses(task.get("poses") or [])
            val_metrics = self._extract_validation_summary(report)
            active_rec = self._publish_active_calibration(
                calibration_revision=cal_rev,
                transforms=report["transforms"],
                camera_intrinsics=pose_cam,
                task_id=task_id,
                method=str((self.method.public() or {}).get("id") or "four_hole_board"),
                validation=val_metrics,
            )
            self.data["published"]={
                **publication,
                "revision":revision,
                "calibration_revision":cal_rev,
                "published_at_utc":active_rec["published_at_utc"],
                "calibration_history_count":active_rec["calibration_history_count"],
                "previous_revision":active_rec["previous_revision"],
            }
            self.note(
                task,
                "VERIFIED",
                f"已用独立板姿验收并保存{self.lidar_names}到相机的外参版本（{cal_rev}，第 {active_rec['calibration_history_count']} 次标定），新内外参已自动刷新。",
            )
        return self.feedback(task,"validation_passed",verified=True,revision=revision,calibration_revision=cal_rev,
                             published_at_utc=active_rec["published_at_utc"],
                             calibration_history_count=active_rec["calibration_history_count"],
                             previous_revision=active_rec["previous_revision"],
                             sensors=sensors_meta,transform_directions=transform_dirs,
                             sample_provenance=sample_provenance,
                             transforms=report["transforms"],unobserved=["imu_extrinsics","base_link_extrinsics"])

    def _camera_intrinsics_from_poses(self, poses):
        for pose in reversed(poses or []):
            cam = (pose.get("obs") or {}).get("camera") if isinstance(pose, dict) else None
            if isinstance(cam, dict) and cam.get("k"):
                norm = normalize_camera_intrinsics(
                    cam.get("k"),
                    width=cam.get("width"),
                    height=cam.get("height"),
                    distortion_model=str(cam.get("distortion_model") or "plumb_bob"),
                    d=cam.get("d") or [],
                    frame=str((self.profile.get("camera") or {}).get("frame") or "camera_color_optical_frame"),
                    source="camera_info",
                )
                if norm is not None:
                    return norm
        return None

    @staticmethod
    def _extract_validation_summary(report):
        out = {}
        if not isinstance(report, dict):
            return out
        for k in ("holdout_rms_mm", "holdout_max_mm", "holdout_rms_m", "holdout_max_m", "fit_rms_mm"):
            if report.get(k) is not None:
                out[k] = report[k]
        front = (report.get("transforms") or {}).get("front")
        if isinstance(front, dict):
            if "holdout_rms_m" not in out and front.get("holdout_rms_m") is not None:
                out["holdout_rms_m"] = front["holdout_rms_m"]
            if "holdout_max_m" not in out and front.get("holdout_max_m") is not None:
                out["holdout_max_m"] = front["holdout_max_m"]
        return out

    def _publish_active_calibration(
        self,
        *,
        calibration_revision,
        transforms,
        camera_intrinsics,
        task_id,
        method,
        validation,
    ):
        local_target = self.root / "active_calibration.json"
        env_target = os.environ.get("EDGE_ACTIVE_CALIBRATION_PATH", "").strip()
        prev = load_active_calibration(env_target) if env_target else None
        if prev is None:
            prev = load_active_calibration(local_target)
        try:
            interval_days = float(
                os.environ.get("EDGE_RECALIBRATION_INTERVAL_DAYS", str(DEFAULT_RECALIBRATION_INTERVAL_DAYS))
            )
        except ValueError:
            interval_days = DEFAULT_RECALIBRATION_INTERVAL_DAYS
        # Preserve previously solved joint camera intrinsics when an extrinsic-only recalibration only has camera_info
        merged_cam = camera_intrinsics
        if (
            isinstance(prev, dict)
            and isinstance(prev.get("camera_intrinsics"), dict)
            and str(prev["camera_intrinsics"].get("source", "")).startswith("calibrated_")
            and (merged_cam is None or merged_cam.get("source") == "camera_info")
        ):
            merged_cam = None  # Let build_active_calibration_record preserve prior calibrated intrinsics
        record = build_active_calibration_record(
            calibration_revision=calibration_revision,
            transforms=transforms,
            camera_intrinsics=merged_cam,
            robot_id=self.profile.get("robot_id"),
            environment=self.profile.get("environment", "hardware"),
            task_id=task_id,
            method=method,
            sensors=self._sensor_identities(),
            validation=validation,
            previous_record=prev,
            recalibration_interval_days=interval_days,
            verified=True,
        )
        group_text = os.getenv("EDGE_ACTIVE_CALIBRATION_READER_GID","").strip()
        if group_text and not re.fullmatch(r"[0-9]{1,10}",group_text):
            raise ValueError("invalid_active_calibration_reader_gid")
        reader_gid = int(group_text) if group_text else None
        write_active_calibration(local_target, record, reader_gid=reader_gid)
        if env_target:
            env_path = Path(env_target)
            if env_path.resolve() != local_target.resolve():
                write_active_calibration(env_path, record, reader_gid=reader_gid)
        return record

    def _sensor_identities(self):
        cam = self.profile.get("camera", {})
        lidars = {
            entry["id"]: {k: entry.get(k) for k in ("id", "serial", "frame", "topic")}
            for entry in self.profile.get("lidars", [])
            if isinstance(entry, dict) and "id" in entry
        }
        return {
            "robot_id": self.profile.get("robot_id"),
            "camera": {k: cam.get(k) for k in ("id", "serial", "frame", "topic", "info_topic")},
            "lidars": lidars,
        }

    @staticmethod
    def _build_sample_provenance(poses, train_id_set):
        rows = []
        for idx, pose in enumerate(poses, 1):
            obs_id = pose["obs"]["id"]
            prov = pose.get("provenance") or {}
            entry = {
                "sample_index": idx,
                "manifest_sha256": pose["sha256"],
                "observation_id": obs_id,
                "role": "fit" if obs_id in train_id_set else "holdout",
                "record_operation_id": pose["operation_id"],
                "source_kind": prov.get("source_kind", "initial_stationary"),
            }
            for key in ("motion_operation_id", "motion_goal_ref", "standstill_sensor_stamp_ns",
                        "operator_deficit_code", "operator_instruction"):
                if prov.get(key) is not None:
                    entry[key] = prov[key]
            rows.append(entry)
        return rows

    def note_extrinsic_view_plan(self, task_id, task, op, result, camera, min_lat):
        obs = result.get("observation") or {}
        if obs.get("outcome") == "no_synchronized_observation":
            stale = obs.get("stale_streams") or "未知传感器"
            guidance = f"传感器数据断流或过期（{stale}），底盘保持静止，不触发人工动板。请先恢复传感器数据流。"
            result["board_operator_needed"] = False
            result["fault_kind"] = "sensor_stream_dropout"
            with self.lock:
                task["fault_kind"] = "sensor_stream_dropout"
                task["capture_feedback"] = dict(
                    condition="sensor_stream_dropout", fault_kind="sensor_stream_dropout",
                    stale_streams=stale, guidance=guidance, capture_view_options=[],
                )
            self.note(task, "CAMERA_VIEW_PLAN", guidance)
            return

        if (result.get("outcome") in ("missing_time_matched_boot_pose", "missing_time_matched_perimeter",
                                      "unknown_or_incomplete_perimeter")
                or result.get("front_direction_observed") is False and not result.get("view_options")):
            reason = result.get("outcome") if result.get("front_direction_observed") is not False else "front_direction_unobserved"
            guidance = f"运动方向缺少新鲜有效的观测（{reason}），底盘禁止移动，也不提示人员靠近。"
            result["board_operator_needed"] = False
            result["base_goal_available"] = False
            result["view_options"] = []
            result["candidates"] = []
            result["fault_kind"] = "navigation_sensor_unavailable"
            with self.lock:
                task["fault_kind"] = "navigation_sensor_unavailable"
                task["capture_feedback"] = dict(
                    condition=reason, fault_kind="navigation_sensor_unavailable",
                    guidance=guidance, capture_view_options=[],
                )
            self.note(task, "CAMERA_VIEW_PLAN", guidance)
            return

        with self.lock:
            task.pop("fault_kind", None)

        if result.get("base_goal_available") and (task.get("operator_zone_clear_required") or self.hardware_operator_locked(require_observation=True)):
            with self.lock:
                task["operator_zone_clear_required"] = True
                task["chassis_locked_for_operator"] = True
            guidance = "人工补姿或暂停锁止已完成，后续仍需车辆换位。请现场人员退出车辆运动区域，确认急停可用后点击“我已退出运动区域，允许继续换位”。"
            result["base_goal_available"] = False
            result["view_options"] = []
            result["candidates"] = []
            result["candidate_count"] = 0
            result["board_operator_needed"] = False
            result["operator_zone_clear_required"] = True
            result["paused_for_operator"] = True
            result["waiting_for_operator"] = True
            result["outcome"] = "operator_zone_clear_required"
            with self.lock:
                task["capture_feedback"] = dict(
                    condition="operator_zone_clear_required",
                    operator_zone_clear_required=True,
                    chassis_locked=True,
                    waiting_for_operator=True,
                    guidance=guidance,
                )
            self.note(task, "PAUSED_FOR_OPERATOR", guidance)
            return

        required = self.method.spec["min_fit"] + self.method.spec["min_holdout"]
        _, cov_ready = self.capture_coverage(task)
        needs_more = (len(task["poses"]) < required or not cov_ready or bool(task.get("last_solver_rejected")))
        has_safe_views = bool(result.get("view_options")) and bool(result.get("base_goal_available"))
        result["operator_zone_clear_required"] = bool(task.get("operator_zone_clear_required"))
        if has_safe_views:
            result["board_operator_needed"] = False
            return

        stop = task.get("verified_motion_stop")
        source_stamp = int((result.get("source") or {}).get("stamp_ns") or 0)
        standstill_ok = (not task.get("motion_seen")) or (stop is not None and source_stamp > stop["sensor_stamp_ns"])
        if needs_more and standstill_ok and (result.get("reachability_checked") or not self.profile.get("capture_navigation")):
            deficit = board_deficit.analyze_extrinsic_deficit(
                [p["obs"] for p in task["poses"]],
                camera.get("plane"),
                min_fit=self.method.spec["min_fit"],
                min_holdout=self.method.spec["min_holdout"],
                minimum_lateral_m=min_lat,
                solver_rejected=bool(task.get("last_solver_rejected")),
            )
            self.engage_operator_lock(task_id, op, deficit["code"])
            result["board_operator_needed"] = True
            result["operator_zone_clear_required"] = True
            result["outcome"] = "operator_angle_needed"
            result["operator_deficit"] = deficit
            with self.lock:
                task["reachability_exhausted_for_lateral"] = True
                task["board_view_decision"] = dict(
                    board_operator_needed=True,
                    observed=time.time(),
                    samples=len(task["poses"]),
                    motion_operation=stop["operation_id"] if stop else None,
                    deficit=deficit,
                )
                task["capture_feedback"] = dict(
                    condition="operator_angle_needed",
                    board_operator_needed=True,
                    chassis_locked=True,
                    operator_deficit=deficit,
                    guidance=deficit["instruction"],
                    capture_view_options=[],
                )
            self.note(task, "CAMERA_VIEW_PLAN", deficit["instruction"])
        else:
            result["board_operator_needed"] = False

    def perform_board_adjust(self, task_id, task, op):
        if task.get("motion_seen") and not task.get("verified_motion_stop"):
            with self.lock:
                task["fault_kind"] = "standstill_unverified"
            raise ValueError("unverified_motion_standstill: 换位停车未获独立证实，禁止进入人工动板")
        decision = task.get("board_view_decision") or {}
        stop = task.get("verified_motion_stop")
        if task.get("locked_operator_continuation"):
            deficit = board_deficit.analyze_extrinsic_deficit([p["obs"] for p in task["poses"]],
                         min_fit=self.method.spec["min_fit"], min_holdout=self.method.spec["min_holdout"],
                         solver_rejected=bool(task.get("last_solver_rejected")))
            if not task["poses"]:
                deficit.update(code="common", instruction="请让四个角码与四孔进入共同视野，保持板位静止。")
                deficit.pop("target_tilt_deg", None)
                deficit["reference_direction"] = "四孔与四码保持在共同视野"
            return self.capture_board(task_id, task, op, "board-adjust", operator_assist=deficit)
        if time.time() - decision.get("observed", 0) > 120:
            feedback = task.get("capture_feedback") or {}
            previous_op = feedback.get("capture_operation") or ""
            previous = self.data["ops"].get(previous_op) or {}
            continuing = (previous_op.startswith(task_id + "/step/") and previous_op != op
                          and previous.get("kind") == "board-adjust" and previous.get("state") == "SUCCEEDED"
                          and (previous.get("evidence") or {}).get("paused_for_operator") is True
                          and task.get("phase") == "PAUSED_FOR_OPERATOR"
                          and task.get("operator_zone_clear_required") and task.get("chassis_locked_for_operator"))
            if continuing and self.profile.get("environment") == "hardware":
                continuing = self.hardware_operator_locked(task_id=task_id, require_owner=True)
            if not continuing:
                return self.feedback(task, "operator_adjustment_not_supported", board_operator_needed=False)
        if ((not task.get("active_view_requested") and not decision.get("board_operator_needed"))
                or not decision.get("board_operator_needed")
                or decision.get("samples") != len(task["poses"])
                or decision.get("motion_operation") != (stop["operation_id"] if stop else None)):
            return self.feedback(task, "operator_adjustment_not_supported", board_operator_needed=False)
        deficit = decision["deficit"]
        self.engage_operator_lock(task_id, op, deficit["code"])
        with self.lock:
            task["operator_zone_clear_required"] = True
            task["chassis_locked_for_operator"] = True
            self.save()
        return self.capture_board(task_id, task, op, "board-adjust", operator_assist=deficit)

    def note_camera_view_plan(self, task_id, task, result, progress, stop):
        if result.get("base_goal_available") and (task.get("operator_zone_clear_required") or self.hardware_operator_locked(require_observation=True)):
            with self.lock:
                task["operator_zone_clear_required"] = True
                task["chassis_locked_for_operator"] = True
            guidance = "人工补姿或暂停锁止已完成，后续仍需车辆换位。请现场人员退出车辆运动区域，确认急停可用后点击“我已退出运动区域，允许继续换位”。"
            result["base_goal_available"] = False
            result["view_options"] = []
            result["candidates"] = []
            result["candidate_count"] = 0
            result["camera_operator_needed"] = False
            result["operator_zone_clear_required"] = True
            result["paused_for_operator"] = True
            result["waiting_for_operator"] = True
            result["outcome"] = "operator_zone_clear_required"
            task["capture_feedback"] = dict(progress, condition="operator_zone_clear_required",
                                            operator_zone_clear_required=True, chassis_locked=True,
                                            waiting_for_operator=True, guidance=guidance, capture_view_options=[])
            self.note(task, "PAUSED_FOR_OPERATOR", guidance)
            return
        result["operator_zone_clear_required"] = bool(task.get("operator_zone_clear_required"))
        assessment = result.get("capture_reachability") or {}
        request_tilt = bool(result.get("camera_operator_needed") and stop and assessment.get("useful_safe_views")==0
                            and int(assessment["stamp_ns"])>stop["sensor_stamp_ns"])
        result["camera_operator_needed"] = request_tilt
        task["camera_view_decision"] = dict(camera_operator_needed=request_tilt,observed=time.time(),
                                           aim=progress["next_pose"],samples=len(task.get("camera_samples",[])),
                                           motion_operation=stop["operation_id"] if stop else None,
                                           reachability=assessment)
        if request_tilt:
            self.engage_operator_lock(task_id, result.get("source", {}).get("operation_id", ""), progress["next_pose"])
            deficit_info = board_deficit.camera_tilt_instruction(progress["next_pose"], measurable=bool(task.get("camera_samples")))
            guidance = deficit_info["instruction"]
        elif result.get("camera_view_recordable"):
            guidance = "当前停稳视点可增加独立观测，等待 Agent 采集。"
        elif result.get("base_goal_available"):
            guidance = "已按净空和目标可见性筛选换位点，Agent 将根据覆盖缺项选择。请保持标定板固定。"
        else:
            guidance = "当前没有已验证可达的新视点。检查取景与周界观测后再继续。"
        task["capture_feedback"] = dict(progress, guidance=guidance, capture_reachability=assessment,
                                        capture_view_options=result.get("view_options",[]))
        self.note(task,"CAMERA_VIEW_PLAN",guidance)

    def wait_front_placement(self,task_id,task,op):
        gate=self.profile.get("front_placement")
        if not gate:
            raise ValueError("front_placement_station_not_commissioned")
        self.note(task,"OBSERVING","正在核对 D435 相机与前雷达的初始共同视野。")
        prompted_operator=bool(task.get("chassis_locked_for_operator"))
        miss_streak=0
        previous=None
        deadline=time.monotonic()+gate["operator_wait_s"]
        while time.monotonic()<deadline:
            if task["profile"]!=self.fingerprint:
                raise ValueError("sensor_profile_changed_during_inspection")
            if self._is_task_paused(task_id, task, poll_agent=True):
                self.note(task, "PAUSED_FOR_OPERATOR", "操作员已手动暂停标定任务，已保存状态已保留，可随时恢复。")
                return self.feedback(task, "user_paused", front_placement_confirmed=False,
                                     paused_for_operator=True, waiting_for_operator=True, user_paused=True)
            self.intent(task_id,op,"inspect",{})
            observed={}
            result=self.inspect_view(task,placement_observation=observed)
            condition,sample=front_placement.placement_sample(self.profile,result,observed)
            placement_limits = self.method.spec["clip"]
            if self.profile.get("environment") == "hardware":
                placement_limits = dict(placement_limits, max_gap_s=max(float(placement_limits["max_gap_s"]), 15.0))
            confirmed=front_placement.same_placement(previous,sample,placement_limits)
            result.update(front_placement_confirmed=confirmed,placement_condition=condition)
            if confirmed:
                cam_guided_only = bool(sample.get("camera_guided_only") or previous.get("camera_guided_only"))
                result.update(placement_condition="confirmed",placement_frame=sample["base_frame"],
                              measured_board_center_base_m=sample["center_base_m"],
                              estimated_board_bottom_z_base_m=sample["estimated_bottom_z_base_m"],
                              normal_error_deg=sample["facing_error_deg"],
                              camera_guided_approach=cam_guided_only,
                              operator_prompted_for_initial_placement=prompted_operator,
                              placement_observations=[{k:str(obs[k]) for k in ("archive_sha256","camera_stamp_ns","lidar_stamp_ns")}
                                                      for obs in (previous,sample)])
                if cam_guided_only:
                    result["board_view_recordable"] = False
                confirm_msg = (
                    "相机已锁定四孔靶板空间初位，正在自主规划平滑逼近至约 2.4 m 最佳共同视场甜点区。"
                    if cam_guided_only else
                    "已在两次独立观测中确认标定板正对车头，前雷达和相机均看全板。请保持板位固定。"
                )
                if prompted_operator:
                    result.update(operator_zone_clear_required=True, chassis_locked=True)
                    confirm_msg = "已确认标定板初位。底盘保持锁止，人员退出运动区域后请在原任务确认清场。"
                with self.lock:
                    task["placement_receipt"]={"operation_id":op,"observations":result["placement_observations"],
                                               "operator_prompted":prompted_operator,"camera_guided":cam_guided_only}
                    if isinstance(result.get("scene_slice"), dict):
                        task["last_scene_slice"] = result["scene_slice"]
                    task["capture_feedback"]=dict(condition="front_placement_confirmed",front_placement_confirmed=True,
                                                  camera_guided_approach=cam_guided_only,
                                                  camera={"marker_ids":result["camera_marker_ids"]},lidars=result["lidar_measurements"])
                    self.note(task,"FRONT_BOARD_CONFIRMED",confirm_msg)
                return result
            previous=sample
            if sample is None:
                miss_streak += 1
            else:
                miss_streak = 0
            if sample is None and not prompted_operator and miss_streak >= 2:
                self.engage_operator_lock(task_id, op, "initial_board_placement")
                prompted_operator = True
            with self.lock:
                if prompted_operator:
                    task["phase"] = "WAITING_FOR_FRONT_BOARD"
                    guide_msg = front_placement.GUIDANCE
                    center_cam = result.get("target_center_m")
                    cam_z = (float(center_cam[2]) if isinstance(center_cam, (list, tuple)) and len(center_cam) >= 3
                             and isinstance(center_cam[2], (int, float)) else None)
                    if condition == "front_four_holes_required" and cam_z is not None and cam_z < 2.55:
                        guide_msg = (
                            f"相机已识别全部 4 个方码（当前距板约 {cam_z:.2f} m），但前 Mid-360 下倾约 40° "
                            "在近距上视场可能切到上排两孔顶边。请将标定板沿车头正前方移远至约 2.7–3.0 m（板底落地、四孔后方留空），然后退到车侧。"
                        )
                    elif condition == "front_four_holes_required":
                        guide_msg = (
                            "相机已识别全部 4 个方码，但前雷达尚未看全四个圆孔。请确认板面正对车头、四个圆孔后方留空无紧贴遮挡，并适当拉远至约 2.7–3.2 m 后保持静止。"
                        )
                    task["message"] = guide_msg
                    task["capture_feedback"]=dict(condition=condition,guidance=guide_msg,
                          camera={"marker_ids":result.get("camera_marker_ids",[]),"distance_m":round(cam_z,2) if cam_z is not None else None},
                          lidars=result.get("lidar_measurements",{}),
                          front_placement_confirmed=False,chassis_locked=True)
                else:
                    task["capture_feedback"]=dict(condition=condition,guidance="四孔板已在共同视野内，正在核对第二帧静止同步观测。",
                          camera={"marker_ids":result.get("camera_marker_ids",[])},lidars=result.get("lidar_measurements",{}),
                          front_placement_confirmed=False)
                self.save()
            if sample is None:
                time.sleep(.18)
        self.note(task,"PAUSED_FOR_OPERATOR",front_placement.GUIDANCE+" 摆好后可继续原任务。")
        return self.feedback(task,"front_placement_pending",front_placement_confirmed=False,
                             paused_for_operator=True,waiting_for_operator=True)

    def inspect_view(self, task, camera=None, placement_observation=None):
        """Inspect one paired observation using the installed method, without accepting a pose."""
        target = self.method.spec["target"]
        roles = self.profile["solver"]["lidar_frames"]
        mode = "navigation" if camera is not None and self.profile.get("capture_navigation") else "synchronized"
        snapshot = self.service(task, "frame", {"mode":mode})
        streams = snapshot.get("streams", {})
        frame = snapshot.get("archive")
        facts = dict(target=target, scope="single_paired_frame", paired_frame=bool(frame),
                     expected_lidars=", ".join(sorted(roles)), lidar_frames=roles, streams=streams,
                     method=self.method.spec["id"], method_sha256=self.method.sha256,
                     profile_sha256=task["profile"])
        if self.profile.get("front_placement"):
            facts["front_placement_confirmed"]=False
        if not frame:
            stale = sorted(role for role, row in streams.items() if not row["fresh"])
            return dict(outcome="no_synchronized_observation", stale_streams=", ".join(stale),
                        board_view_recordable=False, **facts)
        detection = self.service(task, "detect", {"archive":frame, "target":target})
        rows = detection["detections"]
        facts.update(archive_sha256=detection["archive_sha256"], camera_stamp_ns=str(detection["stamp_ns"]),
                     camera_frame=detection["frame"], detector=detection["detector"], camera_detections=len(rows))
        if len(rows)!=1:
            return dict(outcome="board_not_visible" if not rows else "ambiguous_board_detection",
                        board_view_recordable=False, **facts)
        features = rows[0]["features"]
        if "marker_ids" in features:
            facts["camera_marker_count"] = len(features["marker_ids"])
            facts["camera_marker_ids"] = features["marker_ids"]
        measured_plane = features.get(self.method.spec["plane_feature"])
        view_plane = measured_plane or features.get("planning_plane")
        if camera is not None and view_plane and "corners_px" in view_plane:
            with observation({"archive":frame}) as (bundle, meta, identity):
                if any(detection.get(k) != v for k,v in identity.items()):
                    raise ValueError("view_camera_source_mismatch")
                height, width = bundle["rgb"].shape[:2]
                camera.update(plane=view_plane, height=height, width=width, k=bundle["k"].tolist(),
                              navigation=meta.get("navigation"))
        if not measured_plane:
            return dict(outcome=features.get("condition", "camera_board_pose_unavailable"),
                        planning_pose_available=bool(view_plane), calibration_pose_eligible=False,
                        board_view_recordable=False, **facts)
        plane = measured_plane
        measure_body = {"archive": frame, "detections": detection,
                        "prior": [p["obs"] for p in task["poses"]]}
        if self.profile.get("environment") == "hardware" and self.method.spec.get("geometry_type") == "four_holes":
            burst = []
            for _ in range(8):
                snap = self.service(task, "frame", {"mode": "synchronized"})
                extra = snap.get("archive")
                if extra and extra != frame:
                    burst.append({"archive": extra})
            if burst:
                measure_body["prior_clouds"] = cloud_context(burst)
        measurement = self.service(task, "measure", measure_body)
        lidars = measurement.get("lidars", {})
        if placement_observation is not None:
            placement_observation["camera"] = plane
            placement_observation.update(measurement.get("observation") or {})
        seen = sorted(role for role, row in lidars.items() if row["condition"]=="board_observed")
        facts.update(target_center_m=plane["center_m"], target_normal=plane["normal"],
                     camera_reprojection_rms_px=plane["reprojection_rms_px"])
        facts["scene_slice"] = target_scene(target=target, frame=detection["frame"], stamp_ns=detection["stamp_ns"],
                                          archive=detection["archive_sha256"], plane=plane, detector=detection["detector"],
                                          lidar_roles=roles, seen=seen)
        return dict(outcome=measurement["condition"], camera_pose_observed=True,
                    board_view_recordable=measurement["condition"]=="distinct_pose",
                    lidar_targets_seen=", ".join(seen),
                    missing_lidar_targets=", ".join(sorted(measurement.get("missing", []))),
                    lidar_measurements=lidars, **facts)

    def clock_operation(self,task_id,task,kind,op):
        if not self.method.spec.get("clock_supported"):
            raise ValueError("当前四孔板插件支持静态空间外参。尚无适配此板的时间偏移测量插件。")
        spatial=self.data.get("published",{})
        if spatial.get("profile_sha256")!=self.fingerprint or not spatial.get("revision"):
            raise ValueError("请先完成当前装配的相机与已登记雷达的空间外参标定。")
        folder=self.root/"clock-captures"/task_id
        if kind=="capture_clock":
            self.note(task,"RECORD_CLOCK","请保持车体固定，将板在共同视野内前后不规则往返，覆盖整个录制窗口。")
            capture=self.service(task,"capture_clock",{})
            capture["spatial_revision"]=spatial["revision"]
            capture["profile_sha256"]=self.fingerprint
            self.intent(task_id,op,kind)
            raw=encoded(capture)
            sha=digest(raw)
            folder.mkdir(parents=True,exist_ok=True)
            checkpoint(folder/(sha+".json"),raw)
            with self.lock:
                task["clock_trace"]=sha
                self.note(task,"CLOCK_RECORDED","已记录各传感器独立采集时间和板面，可检验时间偏移。")
            return dict(outcome="motion_window_recorded",motion_window_ready=True,archive_sha256=sha,
                        sample_counts={k:len(v) for k,v in capture["traces"].items()})
        if not task.get("clock_trace"):
            return dict(outcome="missing_motion_window",motion_window_ready=False,
                        message="需要先录制一次具有共同观测的非周期运动窗口。")
        sha=task["clock_trace"]
        raw=(folder/(sha+".json")).read_bytes()
        capture=json.loads(raw)
        if (digest(raw)!=sha or capture["profile_sha256"]!=self.fingerprint or
                capture["spatial_revision"]!=spatial["revision"]):
            raise ValueError("clock capture or spatial revision changed")
        self.note(task,"VALIDATE_CLOCK","正在由训练段估计常量偏移，并在留出运动上独立检验。")
        report=self.service(task,"fit_clock",{"traces":capture["traces"],"transforms":spatial["report"]["transforms"]})
        if report.get("status")!="VERIFIED" or set(report["sources"])!=set(self.profile["solver"]["lidar_frames"]):
            raise ValueError("one or more clock sources failed held-out verification")
        for key,row in report["sources"].items():
            support=capture["exposure_bound_ns"]+capture["lidar_slice_bound_ns"][key]
            row["uncertainty_ns"]+=support
            row["valid_raw_ns"][0]+=support
            row["valid_raw_ns"][1]-=support
            if row["valid_raw_ns"][0]>=row["valid_raw_ns"][1]:
                raise ValueError("empty validity window after exposure and LiDAR scan margins")
        epoch=self.service(task,"epoch",{})
        if not epoch.get("streams_fresh") or epoch.get("clock_epoch")!=capture["clock_epoch"]:
            raise ValueError("clock source changed or stopped after capture")
        self.intent(task_id,op,kind)
        publication=dict(**report,robot_id=self.profile["robot_id"],environment=self.profile["environment"],
                         profile_sha256=self.fingerprint,spatial_revision=spatial["revision"],
                         clock_epoch=capture["clock_epoch"],topics=capture["topics"],task_id=task_id,
                         bindings=dict(task["bindings"]),capture_sha256=sha)
        revision=digest(encoded(publication))
        with self.lock:
            versions=self.root/"clock-revisions"
            versions.mkdir(exist_ok=True)
            checkpoint(versions/(revision+".json"),encoded(publication))
            self.data["published_clock"]={**publication,"revision":revision}
            self.note(task,"CLOCK_VERIFIED","时差已通过独立运动段检验，仅覆盖本次时钟代次和测量窗口。")
        return dict(outcome="clock_offsets_verified",verified=True,revision=revision,
                    spatial_revision=spatial["revision"],clock_epoch=capture["clock_epoch"],sources=report["sources"])

    def observe(self,task_id,task,op,kind,target):
        if (self.method.spec.get("clip") and target==self.method.spec["target"]
                and (kind=="record" or task.get("goal_tool")=="verify_sensor_extrinsics")):
            return self.capture_board(task_id,task,op,kind)
        def receipt(outcome, **facts):
            if kind=="record" or task.get("goal_tool")=="verify_sensor_extrinsics":
                return self.feedback(task,outcome,**facts)
            return dict(outcome=outcome,**facts)
        if target=="checkerboard":
            self.note(task,"WAITING_FOR_BOARD",self.start_hint if not task["poses"] else "请将板移到新的位置并改变倾角，保持静止。")
        else:
            self.note(task,"OBSERVING","正在现场相机图像中查找所请求的目标。")
        until=time.monotonic()+(180 if task.get("awaited_target")==target else 12)
        condition="no_synchronized_observation"
        check_owner=time.monotonic()+5
        while time.monotonic()<until:
            if time.monotonic()>=check_owner:
                self.intent(task_id,op,kind)
                check_owner=time.monotonic()+5
            frame=self.service(task,"frame",{"mode":"rgb" if kind=="observe" else "synchronized"}).get("archive")
            if frame is None:
                continue
            detection=self.service(task,"detect",{"archive":frame,"target":target})
            if not detection["detections"]:
                condition=("board_not_visible" if target=="checkerboard" and task.get("goal_tool")=="verify_sensor_extrinsics"
                           else "target_absent")
                time.sleep(.15)
                continue
            if kind=="observe":
                self.note(task,"BOARD_VISIBLE" if target=="checkerboard" else "OBSERVED","已从当前相机观测识别指定目标。")
                return receipt("target_visible",target=target,detected=True,frame=detection["frame"],
                               stamp_ns=detection["stamp_ns"],detections=detection["detections"],
                               detector=detection["detector"],archive_sha256=detection["archive_sha256"])
            detector=detection["detector"]
            if task.get("detector",detector)!=detector:
                raise ValueError("board_recognizer_binding_changed")
            measurement=self.service(task,"measure",{"archive":frame,"detections":detection,
                                          "prior":[p["obs"] for p in task["poses"]]})
            condition=measurement["condition"]
            if condition not in ("distinct_pose","repeated_pose"):
                feedback=dict(outcome=condition,missing_sensors=measurement.get("missing",[]),camera_visible=True)
                if task.get("capture_feedback")!=feedback:
                    with self.lock:
                        task["capture_feedback"]=feedback
                        missing="、".join(feedback["missing_sensors"]) or "激光雷达"
                        self.note(task,"ADJUST_BOARD","相机已看见标定板，"+missing+
                                  " 未测得唯一有效板面。请改变板的倾角，拉开与邻近物体的距离。")
                time.sleep(.2)
                continue
            if condition=="repeated_pose":
                if task.get("phase")!="MORE_VIEWS":
                    self.note(task,"MORE_VIEWS","这个姿态已经录制，请变换标定板的倾角和位置。")
                if task.get("awaiting_distinct") and len(task["poses"])<8:
                    time.sleep(.2)
                    continue
                task["awaiting_distinct"]=True
                break
            self.intent(task_id,op,kind)
            raw=base64.b64decode(frame,validate=True)
            folder=self.root/"captures"/task_id
            folder.mkdir(parents=True,exist_ok=True)
            sha=digest(raw)
            checkpoint(folder/(sha+".npz"),raw)
            with self.lock:
                task["detector"]=detector
                task.pop("awaiting_distinct",None)
                task.pop("capture_feedback",None)
                task["poses"].append(dict(sha256=sha,obs=measurement["observation"],operation_id=op,detector=detector))
                task.pop("candidate",None)
                self.note(task,"RECORDED",f"已自动录制 {len(task['poses'])} 个不同板姿。")
            return self.feedback(task,"new_sample_recorded",archive_sha256=sha)
        task["awaited_target"]=target
        return receipt(condition,target=target,detected=False,waiting_for_operator=True)

    @staticmethod
    def _camera_plane_distinct(plane, prior_poses):
        """Pure-stdlib camera-side distinctness pre-check matching board_solver.distinct_pose (6 deg / 0.10 m)."""
        if not isinstance(plane, dict) or not prior_poses:
            return True
        n = plane.get("normal")
        offset = plane.get("offset_m")
        if (not isinstance(n, (list, tuple)) or len(n) != 3
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in n)
                or not isinstance(offset, (int, float)) or not math.isfinite(offset)):
            return True
        n_norm = math.sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2])
        if n_norm < 1e-6:
            return True
        nx, ny, nz = n[0] / n_norm, n[1] / n_norm, n[2] / n_norm
        cos_thresh = math.cos(math.radians(6.0))
        for row in prior_poses:
            other = (row.get("obs") or {}).get("camera") if isinstance(row, dict) else None
            if not isinstance(other, dict):
                continue
            on = other.get("normal")
            oo = other.get("offset_m")
            if (not isinstance(on, (list, tuple)) or len(on) != 3
                    or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in on)
                    or not isinstance(oo, (int, float)) or not math.isfinite(oo)):
                continue
            o_norm = math.sqrt(on[0] * on[0] + on[1] * on[1] + on[2] * on[2])
            if o_norm < 1e-6:
                continue
            dot = (nx * on[0] + ny * on[1] + nz * on[2]) / o_norm
            if dot > cos_thresh and abs(float(offset) - float(oo)) < 0.10:
                return False
        return True

    def capture_board(self,task_id,task,op,kind, *, operator_assist=None):
        if kind in ("record", "board-adjust") and task.get("motion_seen") and not task.get("verified_motion_stop"):
            with self.lock:
                task["fault_kind"] = "standstill_unverified"
            raise ValueError("unverified_motion_standstill: 换位停车状态未获独立证实，已阻塞采样且禁止人员靠近")
        stopped = task.get("verified_motion_stop")
        target = self.method.spec["target"]
        limits = dict(self.method.spec["clip"])
        hardware_four_holes = (self.profile.get("environment") == "hardware"
                               and self.method.spec.get("geometry_type") == "four_holes")
        if hardware_four_holes:
            limits["frames"] = max(int(limits.get("frames", 4)), 20)
            limits["max_frames"] = max(32, limits["frames"])
            limits["max_gap_s"] = max(float(limits.get("max_gap_s", 1.5)), 12.0)
        window = Window(limits)
        folder = self.root/"captures"/task_id
        condition = "no_synchronized_observation"
        lidars, camera, streams = {}, {}, {}
        last_adjustment = None
        lidar_miss_streak = 0
        last_note_sig = None
        last_note_mono = 0.0
        attended_assist = operator_assist is not None
        hint = (operator_assist["instruction"] if attended_assist else
                f"请将板的正面朝向相机，四个码和四个圆孔都放进相机与{self.lidar_names}的共同视野，托稳板边。")
        def show(code, guidance, phase="WAITING_FOR_BOARD", **extra):
            nonlocal last_note_sig, last_note_mono
            with self.lock:
                latest = self.preview.get(task_id,{})
                clip = window.progress()
                if code=="new_sample_recorded":
                    clip["active"]=False
                fb = dict(condition=code,outcome=code,guidance=guidance,
                    camera=camera,lidars=lidars,streams=streams,preview_stamp_ns=latest.get("stamp_ns"),
                    clip=clip,video_available=any(p.get("video") for p in task["poses"]),
                    capture_operation=op,**extra)
                if attended_assist:
                    fb["operator_deficit"] = operator_assist
                    fb["chassis_locked"] = True
                task["capture_feedback"] = fb
                sig = (phase, code, guidance)
                now_m = time.monotonic()
                if sig != last_note_sig or (now_m - last_note_mono) >= 2.0 or code == "new_sample_recorded":
                    last_note_sig = sig
                    last_note_mono = now_m
                    self.note(task,phase,guidance)
        active_view = task.get("active_view_requested") is True and not attended_assist
        initial_phase = "WAITING_FOR_TILT" if attended_assist else "WAITING_FOR_BOARD"
        show(condition, "正在测量当前视角。" if active_view else hint, initial_phase)
        end = time.monotonic()+(25 if active_view else 90 if attended_assist else 180)
        check_owner = time.monotonic()+5
        while time.monotonic()<end:
            if self._is_task_paused(task_id, task, poll_agent=time.monotonic() >= check_owner):
                window.clear()
                show("user_paused", "操作员已手动暂停标定任务，已采样本已保留，随时可点击“恢复任务”继续。",
                     "PAUSED_FOR_OPERATOR", waiting_for_operator=True)
                extra_user_pause = dict(detected=False, waiting_for_operator=True, paused_for_operator=True,
                                        user_paused=True, target=target)
                if task.get("operator_zone_clear_required"):
                    extra_user_pause["operator_zone_clear_required"] = True
                return self.feedback(task, "user_paused", **extra_user_pause)
            if time.monotonic()>=check_owner:
                self.intent(task_id,op,kind)
                check_owner=time.monotonic()+5
            synchronized = kind in ("record", "board-adjust") and bool(self.geometry)
            snapshot = self.service(task,"frame",{"mode":"synchronized" if synchronized else "rgb"})
            archive = snapshot.get("archive")
            streams = snapshot.get("streams",{})
            if not archive:
                window.clear()
                camera,lidars = {},{}
                last_adjustment = None
                condition = "no_synchronized_observation"
                show(condition,"等待时间戳匹配的传感器消息，请检查页面中的在线状态。", initial_phase)
                continue
            detection = self.service(task,"detect",{"archive":archive,"target":target,"preview":True})
            preview = detection.pop("preview")
            jpg = base64.b64decode(preview["jpeg"],validate=True)
            stamps = detection.pop("stamps_ns")
            if stopped and any(int(stamps[k]) <= stopped["sensor_stamp_ns"]
                               for k in ("camera", *self.profile["solver"]["lidar_frames"]) if k in stamps):
                window.clear()
                time.sleep(.05)
                continue
            with self.lock:
                self.preview = {task_id:dict(jpeg=jpg,stamp_ns=detection["stamp_ns"],received=time.monotonic(),source="live")}
            rows = detection["detections"]
            features = rows[0]["features"] if len(rows)==1 else {}
            camera = dict(marker_ids=features.get("marker_ids",[]),marker_count=len(features.get("marker_ids",[])),
                          condition=features.get("condition","board_not_visible"))
            if task.get("detector",detection["detector"])!=detection["detector"]:
                raise ValueError("board_recognizer_binding_changed")
            plane = features.get(self.method.spec["plane_feature"])
            if not self.geometry or not plane:
                window.clear()
                lidars = {}
                last_adjustment = None
                condition = "board_geometry_required" if not self.geometry else camera["condition"]
                guidance = {"board_geometry_required":"请测量并登记这块板的码边长、码中心横纵距、孔中心横纵距和孔径。登记后将自动继续。",
                            "partial_markers":"已读到部分码，请后退或调整板角度，使四个角码完整入镜，避免反光遮挡。",
                            "marker_geometry_mismatch":"已识别角码，但投影与登记尺寸不符。请核对板尺寸、相机内参与图像裁切。"}
                show(condition,guidance.get(condition,hint),
                     "WAITING_FOR_GEOMETRY" if not self.geometry else ("WAITING_FOR_TILT" if attended_assist else "ADJUST_BOARD"))
                time.sleep(.12)
                continue
            if kind=="observe":
                show("target_visible","四个角码已识别。请保持板面静止，等待雷达采样。","BOARD_VISIBLE")
                return self.feedback(task,"target_visible",detected=True,target=target,frame=detection["frame"],
                                     detector=detection["detector"],stamp_ns=detection["stamp_ns"],
                                     archive_sha256=detection["archive_sha256"])
            if not synchronized:
                continue
            camera["reprojection_rms_px"] = plane.get("reprojection_rms_px")
            # During attended board assist, use the rock-steady RGB PnP pose (~0.02 deg)
            # to wait calmly while the board is untouched instead of cycling noisy LiDAR
            # windows and flickering between "missing holes" and "repeated pose".
            if attended_assist and task["poses"] and not self._camera_plane_distinct(plane, task["poses"]):
                window.clear()
                last_adjustment = None
                lidar_miss_streak = 0
                condition = "waiting_for_board_tilt"
                show(condition, f"相对于已保存的相似板姿，角度变化不足且距离相近。{hint}", "WAITING_FOR_TILT")
                time.sleep(.18)
                continue
            window.add(archive,detection,jpg,preview["size"],plane,stamps)
            if not window.ready():
                if last_adjustment:
                    condition,guidance,missing = last_adjustment
                    show(condition,guidance,"WAITING_FOR_TILT" if attended_assist else "ADJUST_BOARD",missing_sensors=missing)
                else:
                    condition = "hold_still"
                    show(condition,
                         "相机已识别板姿，请保持当前板位静止，正在采集图像与点云。" if attended_assist else "保持相机、雷达和板静止，正在录制同一姿态的 RGB 和点云。",
                         "WAITING_FOR_TILT" if attended_assist else "RECORDING")
                continue
            # Verify geometry in two disjoint scan intervals. This permits a non-repetitive LiDAR
            # to fill the rims while keeping movement and missing sensors observable.
            middle = len(window.frames)//2
            observations = []
            for interval in (window.frames[:middle],window.frames[middle:]):
                last = interval[-1]
                body = {"archive":last["archive"],"detections":last["detection"],
                        "prior":[p["obs"] for p in task["poses"]]}
                if len(interval)>1:
                    body["prior_clouds"] = cloud_context(interval[:-1], max_points=320_000 if hardware_four_holes else 300_000)
                measured = self.service(task,"measure",body)
                condition = measured["condition"]
                lidars = measured.get("lidars",{})
                if condition!="distinct_pose":
                    break
                observations.append(measured["observation"])
            if condition=="distinct_pose" and len(observations)==2:
                first,last = observations
                if all(stationary(first["lidars"][role],last["lidars"][role],limits)
                       for role in self.profile["solver"]["lidar_frames"]):
                    self.intent(task_id,op,kind)
                    provenance = self._sample_provenance_entry(stopped, operator_assist)
                    row = self.archive_clip(folder,window,observations,op,task,provenance=provenance)
                    with self.lock:
                        task["detector"]=detection["detector"]
                        task["poses"].append(row)
                        task.pop("candidate",None)
                        task.pop("last_solver_rejected",None)
                        task.pop("board_view_decision",None)
                        count = len(task["poses"])
                        required = self.method.spec["min_fit"] + self.method.spec["min_holdout"]
                        msg = (f"已保存第 {count} 个板姿与视频。请换位置和倾角，放稳后会自动录制。"
                               if count<required else f"已保存 {count} 个板姿与视频，已具备拟合和独立验收所需的数据。")
                        if active_view or attended_assist:
                            msg = (f"已完成人工补姿采样并归入当前任务（{count} / {required} 组独立姿态），可以松手。"
                                   if attended_assist else f"本任务已归档 {count} / {required} 个独立姿态。")
                        show("new_sample_recorded",msg,"RECORDED")
                    extra_receipt = dict(archive_sha256=row["sha256"],board_view_recordable=False,
                                         board_operator_needed=False,sample_source=provenance["source_kind"])
                    if task.get("operator_zone_clear_required"):
                        extra_receipt["operator_zone_clear_required"] = True
                    receipt = self.feedback(task,"new_sample_recorded",**extra_receipt)
                    if task.get("locked_operator_continuation"):
                        receipt["board_operator_needed"] = not receipt["enough_distinct_poses_for_fit"]
                    return receipt
                condition = "board_moved"
            if hardware_four_holes and condition == "board_missing_in_lidar" and limits["frames"] < 32:
                limits["frames"] = 32
                show("hold_still", "首轮点云未识别完整四孔。请保持当前板位静止，正在扩展两个独立采样窗口至各 16 帧。",
                     "WAITING_FOR_TILT" if attended_assist else "RECORDING")
                continue
            window.clear()
            if condition == "board_missing_in_lidar":
                lidar_miss_streak += 1
            else:
                lidar_miss_streak = 0
            if active_view:
                if (self.profile.get("environment") == "hardware"
                        and condition == "board_missing_in_lidar"
                        and lidar_miss_streak < 4):
                    show("hold_still", "正在重新采集四孔稳态点云窗口，请保持车和板静止。", "RECORDING")
                    continue
                break
            # Two-window hysteresis during attended assist prevents a single sparse scan frame
            # from overriding the stable instruction with transient LiDAR hole-dropout noise.
            if attended_assist and condition == "board_missing_in_lidar" and lidar_miss_streak < 2:
                show("hold_still", "正在确认雷达四孔稳态观测，请保持当前板姿静止。", "WAITING_FOR_TILT")
                continue
            hints = {"repeated_pose": (
                        "当前板姿与已保存样本相近（角度变化不足），尚未录入选集。" + operator_assist["instruction"]
                        if attended_assist else "此姿态已经录制。请改变板的倾角或前后位置，再保持静止。"
                     ),
                     "board_moved":"两段雷达观测间板面有移动。请扶稳板边保持静止，听到或看到采样完成提示后再松手。",
                     "board_missing_in_lidar": self._missing_holes_guidance(camera, lidars)}
            last_adjustment = (condition,hints.get(condition,hint),measured.get("missing",[]))
            show(condition,last_adjustment[1],
                 "WAITING_FOR_TILT" if attended_assist else ("MORE_VIEWS" if condition=="repeated_pose" else "ADJUST_BOARD"),
                 missing_sensors=last_adjustment[2])
        window.clear()
        if condition == "waiting_for_board_tilt":
            condition = "repeated_pose"
        if active_view:
            message = f"当前采集窗口已结束。测量结果为 {condition}。"
            show(condition, message, "MORE_VIEWS")
            return self.feedback(task, condition, waiting_for_operator=False, target=target,
                                 board_view_recordable=False,
                                 missing_lidar_targets=", ".join(sorted(k for k,v in lidars.items()
                                                             if v.get("condition")!="board_observed")))
        observed_feedback = task.get("capture_feedback") or {}
        reason = (self._missing_holes_guidance(camera, lidars) if condition == "board_missing_in_lidar"
                  else observed_feedback.get("guidance") or hint)
        guidance = f"{reason} 本轮等待已暂停，已保存 {len(task['poses'])} 组。就位后请续办原步骤。"
        show(condition,guidance,"PAUSED_FOR_OPERATOR",waiting_for_operator=True,
             missing_sensors=observed_feedback.get("missing_sensors", []))
        extra_pause = dict(detected=False,waiting_for_operator=True,paused_for_operator=True,target=target)
        if attended_assist:
            extra_pause.update(board_operator_needed=True, board_view_recordable=False)
        if task.get("operator_zone_clear_required"):
            extra_pause["operator_zone_clear_required"] = True
        return self.feedback(task,condition,**extra_pause)

    @staticmethod
    def _sample_provenance_entry(stopped, operator_assist):
        if operator_assist is not None:
            entry = {
                "source_kind": "operator_board_assist",
                "operator_deficit_code": operator_assist["code"],
                "operator_instruction": operator_assist["instruction"],
            }
            if stopped:
                entry["motion_operation_id"] = stopped["operation_id"]
                entry["standstill_sensor_stamp_ns"] = stopped["sensor_stamp_ns"]
            return entry
        if stopped:
            entry = {
                "source_kind": "robot_relocation",
                "motion_operation_id": stopped["operation_id"],
                "standstill_sensor_stamp_ns": stopped["sensor_stamp_ns"],
            }
            if stopped.get("goal_ref"):
                entry["motion_goal_ref"] = stopped["goal_ref"]
            return entry
        return {"source_kind": "initial_stationary"}

    def archive_clip(self, folder, window, observations, op, task, *, provenance=None):
        folder.mkdir(parents=True,exist_ok=True)
        def store(data,suffix):
            sha = digest(data)
            checkpoint(folder/(sha+suffix),data)
            return sha
        frames = []
        for frame in window.frames:
            raw = base64.b64decode(frame["archive"],validate=True)
            if digest(raw) != frame["detection"]["archive_sha256"]:
                raise ValueError("capture_frame_digest_mismatch")
            frames.append(dict(sha256=store(raw,".npz"),stamps_ns=frame["stamps"]))
        movie = store(avi(window.frames),".avi")
        midpoint = len(frames)//2
        windows = [dict(frame_sha256=[f["sha256"] for f in group],measurement=obs)
                   for group,obs in zip((frames[:midpoint],frames[midpoint:]),observations)]
        prov = provenance or {"source_kind": "initial_stationary"}
        manifest = dict(frames=frames,measurement_windows=windows,video_sha256=movie,operation_id=op,profile_sha256=self.fingerprint,
                        board=self.geometry,method_sha256=self.method.sha256,detector=task.get("detector",
                        window.frames[0]["detection"]["detector"]),sample_metrics=window.progress(),
                        provenance=prov)
        if task.get("method_release"):
            release = task["method_release"]
            manifest.update(calibration_epoch=task["calibration_epoch"], method_service=release["service"],
                            method_binding=release["binding"], method_sources=release["description"]["source_modules"])
        sha = store(encoded(manifest),".json")
        return dict(sha256=sha,video=movie,obs=observations[-1],operation_id=op,detector=manifest["detector"],
                    provenance=prov)

    def task_preview(self,task_id,task):
        if task_id in self.preview:
            return self.preview[task_id]
        poses = task.get("poses",[])
        if not poses or not poses[-1].get("video"):
            return {}
        pose = poses[-1]
        try:
            raw = (self.root/"captures"/task_id/(pose["sha256"]+".json")).read_bytes()
            if digest(raw)!=pose["sha256"]:
                return {}
            manifest = json.loads(raw)
            if manifest["video_sha256"]!=pose["video"]:
                return {}
            jpg = last_jpeg(self.media("/capture.avi",task_id))
            restored=dict(jpeg=jpg,stamp_ns=manifest["frames"][-1]["stamps_ns"]["camera"],source="archive")
            if not self.active or self.active.rpartition("/step/")[0]==task_id:
                self.preview={task_id:restored}
            return restored
        except (OSError,ValueError,KeyError,TypeError):
            return {}

    def _nominal_front_extrinsic(self):
        ext = self.profile.get("extrinsics") or {}
        rgbd = ext.get("rgbd")
        env = self.profile.get("capture_view_envelope") or {}
        lidars = self.profile.get("lidars") or []
        front_cfg = next((r for r in lidars if r.get("id") == "front"), lidars[0] if lidars else None)
        lidar_frame = (front_cfg or {}).get("frame") or env.get("frame") or "front_mid360"
        cam_frame = (self.profile.get("camera") or {}).get("frame") or "camera_color_optical_frame"
        if not (isinstance(rgbd, dict) and "translation_m" in rgbd and "rotation_xyzw" in rgbd
                and "translation_m" in env and "rotation_xyzw" in env):
            return None
        try:
            bc = _rigid_rows(rgbd["translation_m"], rgbd["rotation_xyzw"])
            bl = _rigid_rows(env["translation_m"], env["rotation_xyzw"])
        except ValueError:
            return None
        r_bc = [[bc[r][c] for c in range(3)] for r in range(3)]
        t_bc = [bc[r][3] for r in range(3)]
        r_bl = [[bl[r][c] for c in range(3)] for r in range(3)]
        t_bl = [bl[r][3] for r in range(3)]
        # inv(T_base_cam) @ T_base_lidar => T_cam_from_lidar
        dt = [t_bl[i] - t_bc[i] for i in range(3)]
        t_cl = [sum(r_bc[r][c] * dt[r] for r in range(3)) for c in range(3)]
        r_cl = [[sum(r_bc[k][r] * r_bl[k][c] for k in range(3)) for c in range(3)] for r in range(3)]
        q_cl = rotation_xyzw(np.asarray(r_cl, dtype=float))
        tf = normalize_extrinsic_transform({
            "parent_frame": cam_frame,
            "child_frame": lidar_frame,
            "translation_m": t_cl,
            "rotation_xyzw": q_cl,
        })
        return {
            **tf,
            "source": "nominal_surveyed_mount",
            "reference": f"{rgbd.get('reference', 'rgbd')} + {env.get('reference', 'lidar')}",
            "camera_mount_base": {"translation_m": t_bc, "rotation_xyzw": list(rgbd["rotation_xyzw"])},
            "lidar_mount_base": {
                "translation_m": t_bl,
                "rotation_xyzw": list(env["rotation_xyzw"]),
                "elevation_deg": list(env.get("elevation_deg") or [-7, 52]),
            },
        }

    def live_workbench(self):
        st = self.status(reconcile=True)
        obs_body = {"board_metrics": self.geometry["metrics"]} if self.geometry else {}
        try:
            pin = ServiceSnapshot(self.registry).pin(SERVICES["live_preview"])
            ep = pin["endpoint"]
            wb_ep = re.sub(r"/[^/]+$", "/live-workbench", ep)
            live = http(wb_ep, obs_body, timeout=6)
        except Exception:
            live = {
                "available": False,
                "robot_id": self.profile["robot_id"],
                "environment": self.profile["environment"],
                "raw_audit": {
                    "filtering_applied": False,
                    "lidar_id": "front",
                    "lidar_topic": (next((r for r in (self.profile.get("lidars") or []) if r.get("id") == "front"), {}) or {}).get("topic", ""),
                    "lidar_frame": (next((r for r in (self.profile.get("lidars") or []) if r.get("id") == "front"), {}) or {}).get("frame", "front_mid360"),
                    "wire_frame": (next((r for r in (self.profile.get("lidars") or []) if r.get("id") == "front"), {}) or {}).get("wire_frame"),
                    "camera_topic": (self.profile.get("camera") or {}).get("topic", ""),
                    "camera_frame": (self.profile.get("camera") or {}).get("frame", "camera_color_optical_frame"),
                    "image_geometry": (self.profile.get("camera") or {}).get("image_geometry", "raw"),
                },
                "camera": {"available": False, "condition": "observer_unavailable"},
                "lidar": {"available": False, "condition": "observer_unavailable"},
            }

        if st.get("method_release"):
            live["method_provenance"] = dict(scope="observer_preview_only", station_method_sha256=st["method_sha256"],
                                              formal_measurement=False, shared_method_identity_verified=False,
                                              guidance="实时预览使用观察器自身算法。正式孔数和验收结果请看当前测量阶段的采样回执。")
        with self.lock:
            last_cal = self.data.get("last_calibration")
            task = self.data["tasks"].get(last_cal, {}) if last_cal else {}
            pub = self.data.get("published", {})
            pub_current = pub.get("profile_sha256") == self.fingerprint
            candidate = task.get("candidate") or {}
            poses = list(task.get("poses") or [])

        verified = None
        verified_rev = None
        verified_validation = None
        active_path = os.getenv("EDGE_ACTIVE_CALIBRATION_PATH", DEFAULT_ACTIVE_CALIBRATION_PATH)
        active = load_active_calibration(active_path)
        if active and isinstance(active.get("extrinsics"), dict) and "front" in active["extrinsics"]:
            verified = active["extrinsics"]["front"]
            verified_rev = active.get("calibration_revision")
            verified_validation = active.get("validation")
        elif pub_current and isinstance(pub.get("transforms"), dict) and "front" in pub["transforms"]:
            try:
                verified = normalize_extrinsic_transform(pub["transforms"]["front"])
                verified_rev = "cal.rev." + pub["revision"][:16] if pub.get("revision") else None
                verified_validation = pub["transforms"]["front"].get("validation")
            except ValueError:
                verified = None

        cand_tf = None
        cand_fit = None
        if isinstance(candidate.get("transforms"), dict) and "front" in candidate["transforms"]:
            try:
                cand_tf = normalize_extrinsic_transform(candidate["transforms"]["front"])
                cand_fit = candidate["transforms"]["front"].get("fit")
            except ValueError:
                cand_tf = None

        poses_summary = []
        for idx, row in enumerate(poses, 1):
            obs = row.get("obs") or {}
            cam_p = obs.get("camera") or {}
            lid_p = (obs.get("lidars") or {}).get("front") or {}
            prov = row.get("provenance") or {}
            poses_summary.append({
                "index": idx,
                "operation_id": row.get("operation_id"),
                "source_kind": prov.get("source_kind") or "initial_stationary",
                "camera_center_m": cam_p.get("center_m"),
                "camera_reprojection_rms_px": cam_p.get("reprojection_rms_px"),
                "lidar_center_m": lid_p.get("center_m"),
                "lidar_plane_rms_m": lid_p.get("plane_rms_m"),
                "lidar_point_count": lid_p.get("point_count"),
            })

        return {
            "schema": "edge.calibration.live-workbench.v1",
            "robot_id": self.profile["robot_id"],
            "environment": self.profile["environment"],
            "status": st,
            "live": live,
            "extrinsic_context": {
                "verified": verified,
                "verified_revision": verified_rev,
                "verified_validation": verified_validation,
                "candidate": cand_tf,
                "candidate_fit": cand_fit,
                "nominal_prior": self._nominal_front_extrinsic(),
            },
            "poses_summary": poses_summary,
        }

    def media(self, path, task_id, sample=None):
        with self.lock:
            if not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}",task_id,re.ASCII):
                raise ValueError("invalid_task_id")
            task = self.data["tasks"].get(task_id)
            if not task:
                return None
            if path=="/preview.jpg":
                return self.task_preview(task_id,task).get("jpeg")
            poses=task["poses"]
            index=len(poses)-1 if sample is None else int(sample)-1
            if not 0<=index<len(poses) or not poses[index].get("video"):
                return None
            expected=poses[index]["video"]
            raw=(self.root/"captures"/task_id/(expected+".avi")).read_bytes()
            if digest(raw)!=expected:
                raise ValueError("recorded_video_digest_mismatch")
            return raw


class SessionHandler(Handler):
    def do_POST(self):
        if self.path == "/method-upgrade":
            if self.client_address[0] not in ("127.0.0.1","::1"):
                return self.send(403,{"error":"station_loopback_required"})
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 4096:
                    return self.send(413,{"error":"invalid_method_upgrade_size"})
                return self.send(200,self.server.station.upgrade_method(json.loads(self.rfile.read(size))))
            except (TypeError, ValueError, KeyError) as exc:
                return self.send(422,{"error":str(exc)[:200]})
            except (OSError, PluginUnavailable):
                return self.send(503,{"error":"method_upgrade_owner_unavailable"})
        if self.path == "/camera-stream-model":
            try:
                n = int(self.headers.get("Content-Length",0))
                if not 0 < n <= 16384:
                    return self.send(413,{"error":"invalid_payload_size"})
                body = json.loads(self.rfile.read(n))
                station = self.server.station
                return self.send(200,camera_model_receipt(body,station))
            except (ValueError, TypeError, KeyError) as exc:
                return self.send(422,{"error":str(exc)[:200]})
            except (OSError, PluginUnavailable):
                return self.send(503,{"error":"camera_model_provider_unavailable"})
        if self.path in ("/pause", "/resume"):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 2048:
                    return self.send(413, {"error": "invalid_pause_request_size"})
                body = json.loads(self.rfile.read(size))
                fn = self.server.station.pause_task if self.path == "/pause" else self.server.station.resume_task
                return self.send(200, fn(body))
            except (ValueError, TypeError, KeyError) as exc:
                return self.send(422, {"error": str(exc)[:200]})
            except OSError:
                return self.send(503, {"error": "calibration_station_unavailable"})
        if self.path == "/zone-clear":
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 1024:
                    return self.send(413, {"error": "invalid_zone_clear_request_size"})
                return self.send(200, self.server.station.confirm_zone_clear(json.loads(self.rfile.read(size))))
            except (ValueError, TypeError, KeyError) as exc:
                return self.send(422, {"error": str(exc)[:200]})
            except OSError:
                return self.send(503, {"error": "motion_lock_controller_unavailable"})
        if self.path == "/board-geometry":
            try:
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=4096:
                    return self.send(413,{"error":"invalid_geometry_request_size"})
                return self.send(200,self.server.station.register_geometry(json.loads(self.rfile.read(size))))
            except (ValueError,TypeError,KeyError) as exc:
                return self.send(422,{"error":str(exc)[:200]})
            except OSError:
                return self.send(503,{"error":"calibration_station_unavailable"})
        if self.path != "/assess-clock-pair":
            return super().do_POST()
        from calibration.time_pairing import assess_pair
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 4096:
                return self.send(413, {"error": "invalid_pair_request_size"})
            request = json.loads(self.rfile.read(size))
            station = self.server.station
            decision = assess_pair(station.clock_status(), request, station.profile["max_skew_ns"])
            self.send(200, decision)
        except (TypeError, ValueError, KeyError) as exc:
            self.send(422, {"error": str(exc)[:200]})
        except OSError:
            self.send(503, {"error": "clock_provider_unavailable"})

    def do_GET(self):
        url=urlsplit(self.path)
        if url.path == "/method-upgrade":
            if self.client_address[0] not in ("127.0.0.1","::1"):
                return self.send(403,{"error":"station_loopback_required"})
            try:
                params = parse_qs(url.query)
                task = params.get("task_id", [""])[0]
                return self.send(200,self.server.station.method_upgrade_preview(
                    task, params.get("method_service",[None])[0], params.get("expected_binding",[None])[0]))
            except (TypeError, ValueError, KeyError) as exc:
                return self.send(422,{"error":str(exc)[:200]})
            except (OSError,PluginUnavailable):
                return self.send(503,{"error":"method_release_unavailable"})
        if self.path == "/live-frame":
            station = self.server.station
            try:
                frame = station.service({"bindings":{}}, "live_preview", {})
                if (frame.get("available") is not True or frame.get("source") != "live_camera" or
                        frame.get("robot_id") != station.profile["robot_id"] or
                        frame.get("environment") != station.profile["environment"] or
                        frame.get("frame_id") != station.profile["camera"]["frame"] or
                        frame.get("camera_id") != station.profile["camera"]["id"]):
                    raise ValueError("no live frame from the commissioned camera")
                return self.send(200,frame)
            except (OSError, ValueError, TypeError, KeyError, PluginUnavailable):
                return self.send(503,{"code":"camera_unavailable","error":"当前没有新鲜相机帧"})
        if self.path == "/live-workbench":
            try:
                return self.send(200, self.server.station.live_workbench())
            except OSError:
                return self.send(503, {"error": "calibration_workbench_unavailable"})
        if url.path in ("/preview.jpg","/capture.avi"):
            try:
                params=parse_qs(url.query)
                raw=self.server.station.media(url.path,params.get("task_id",[""])[0],params.get("sample",[None])[0])
                if raw is None:
                    return self.send(404,{"error":"capture_not_available"})
                self.send_response(200)
                self.send_header("Content-Type","image/jpeg" if url.path=="/preview.jpg" else "video/x-msvideo")
                self.send_header("Content-Length",str(len(raw)))
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                self.wfile.write(raw)
                return
            except (ValueError,TypeError,KeyError) as exc:
                return self.send(422,{"error":str(exc)[:200]})
        if self.path == "/clock-status":
            return self.send(200,self.server.station.clock_status())
        if self.path != "/status":
            return self.send(404,{"error":"unknown_endpoint"})
        try:
            self.send(200,self.server.station.status(reconcile=True))
        except OSError:
            self.send(503,{"error":"agent_status_unavailable"})


def camera_model_receipt(body, station):
    op = body["operation_id"]
    if (body.get("version") != "1" or body.get("arguments") != {}
            or not isinstance(op,str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,95}/step/[1-9][0-9]?",op,re.ASCII)
            or body.get("trace",{}).get("task_id")!=op.rpartition("/step/")[0]
            or not body["trace"].get("parent_event_id")):
        raise ValueError("invalid_camera_model_operation")
    read = {"bindings":{}}
    result = station.service(read, "camera_model", {})
    camera = station.profile["camera"]
    if result.get("available") is not True:
        evidence = dict(outcome="camera_model_unavailable", available=False, independently_calibrated=False)
    else:
        if (result.get("robot_id")!=station.profile["robot_id"] or result.get("environment")!=station.profile["environment"]
                or result.get("frame_id")!=camera["frame"] or result.get("camera_id")!=camera["id"]
                or result.get("source")!="sensor_msgs/msg/CameraInfo" or result.get("info_topic")!=camera["info_topic"]
                or result.get("image_topic")!=camera["topic"] or result.get("source_geometry")!=camera.get("image_geometry","pinhole")
                or result.get("independently_calibrated") is not False):
            raise ValueError("camera_model_source_mismatch")
        age_ms = (time.time_ns()-int(result["received_unix_ns"]))//1_000_000
        if not 0<=age_ms<=1500:
            evidence = dict(outcome="camera_model_stale", available=False, independently_calibrated=False)
        else:
            evidence = dict(result,age_ms=age_ms)
    return dict(operation_id=op,state="SUCCEEDED",evidence=dict(evidence,bindings=read["bindings"]))


def main():
    profile=json.loads(Path(os.environ["EDGE_CALIBRATION_PROFILE"]).read_bytes())
    from calibration.clock_observer import validate_environment
    validate_environment(profile)
    station=Station(profile,"/var/lib/edge-calibration",Path(__file__).parent/"station/plugins/runtime")
    bind_host = os.getenv("EDGE_CALIBRATION_HTTP_BIND", "0.0.0.0")
    with ThreadingHTTPServer((bind_host,8141), SessionHandler) as server:
        server.station=station
        server.dispatch=lambda path,req:station.poll(path.lstrip("/"),req)
        server.serve_forever()


if __name__=="__main__":
    main()
