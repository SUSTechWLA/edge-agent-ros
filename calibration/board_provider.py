"""DSH read providers for synchronized sensor frames and board geometry."""
import base64
from collections import deque
from contextlib import contextmanager
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sys
import time
from threading import Lock, Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

LIMIT = 32 * 1024 * 1024


class LiveView:
    """A separate camera subscription; an operator opening the console never advances a recorder."""
    def __init__(self, profile, source_factory):
        self.profile = profile
        self.source_factory = source_factory
        self.source = None
        self.lock = Lock()

    def read(self, *, model_only=False):
        if not self.lock.acquire(timeout=.35):
            return {"available":False}
        try:
            if self.source is None:
                self.source = self.source_factory(self.profile, preview_only=True)
            frame = self.source.next_live_rgb_frame()
            if frame is None:
                return {"available":False}
            age = (time.time_ns()-frame["received_unix_ns"])//1_000_000
            if not 0 <= age <= 1500:
                return {"available":False}
            if model_only:
                return stream_camera_model(self.profile, frame)
            import cv2
            rgb = frame["rgb"]
            h,w = rgb.shape[:2]
            scale = min(1.,640/w,480/h)
            if scale < 1.:
                rgb = cv2.resize(rgb,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
            ok,jpg = cv2.imencode(".jpg", cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY,72])
            if not ok or jpg.nbytes > 256*1024:
                raise ValueError("live_camera_encoding_failed")
            age = (time.time_ns()-frame["received_unix_ns"])//1_000_000
            if not 0 <= age <= 1500:
                return {"available":False}
            return dict(available=True,source="live_camera",robot_id=self.profile["robot_id"],
                        environment=self.profile["environment"],camera_id=self.profile["camera"]["id"],
                        frame_id=frame["frames"]["camera"],stamp_ns=str(frame["stamp_ns"]),
                        received_unix_ns=str(frame["received_unix_ns"]),width=rgb.shape[1],height=rgb.shape[0],
                        age_ms=age,max_age_ms=1500,jpeg=base64.b64encode(jpg).decode("ascii"))
        finally:
            self.lock.release()

    def close(self):
        with self.lock:
            if self.source is not None:
                self.source.close()


class LiveWorkbenchView:
    """Dedicated read-only raw stream inspector for the front LiDAR + RGB camera calibration workbench."""

    IDLE_TIMEOUT_S = 15.0
    CACHE_TTL_S = 0.16
    LIDAR_BOARD_TTL_S = 1.0

    def __init__(self, profile, directory):
        self.profile = profile
        self.directory = Path(directory)
        self.lock = Lock()
        self.data_lock = Lock()
        self.ctx = None
        self.node = None
        self.executor = None
        self.spin_thread = None
        self.running = False
        self.last_query_mono = 0.0
        self.cached_mono = 0.0
        self.cached_payload = None
        self.cached_lidar_stamp_ns = None
        self.cached_lidar_board = None
        self.cached_lidar_hole_evidence = {}
        self.cached_lidar_board_mono = 0.0
        self.rgb_state = None
        self.info_state = None
        self.lidar_ring = deque(maxlen=12)
        self.frame_errors = {}
        self.receptions = {}
        self.cam_cfg = profile["camera"]
        lidars = list(profile.get("lidars") or [])
        self.lidar_cfg = next((row for row in lidars if row.get("id") == "front"), lidars[0] if lidars else None)
        self.lidar_wire_frame = (
            (self.lidar_cfg.get("wire_frame") or self.lidar_cfg["frame"])
            if self.lidar_cfg is not None
            else None
        )

    def _start_locked(self):
        if self.running:
            return
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import CameraInfo, Image
        from calibration.board_ros import decode_cloud_raw_attributes, lidar_message_type, published_camera_info
        from calibration.camera_geometry import decode_rgb

        ctx = Context()
        rclpy.init(args=[], context=ctx)
        node = rclpy.create_node("edge_board_workbench", context=ctx)
        executor = SingleThreadedExecutor(context=ctx)
        executor.add_node(node)

        def _stamp_ns(msg):
            return int(msg.header.stamp.sec) * 1_000_000_000 + int(msg.header.stamp.nanosec)

        def _on_info(msg):
            now = time.monotonic()
            with self.data_lock:
                self.receptions["info"] = (now, msg.header.frame_id)
                if msg.header.frame_id != self.cam_cfg["frame"]:
                    self.frame_errors["info"] = f"info: received {msg.header.frame_id} instead of {self.cam_cfg['frame']}"
                    return
                self.frame_errors.pop("info", None)
                self.info_state = (msg, _stamp_ns(msg), now, published_camera_info(msg))

        def _on_rgb(msg):
            now = time.monotonic()
            with self.data_lock:
                self.receptions["camera"] = (now, msg.header.frame_id)
                if msg.header.frame_id != self.cam_cfg["frame"]:
                    self.frame_errors["camera"] = f"camera: received {msg.header.frame_id} instead of {self.cam_cfg['frame']}"
                    return
                self.frame_errors.pop("camera", None)
                info_row = self.info_state
            if info_row is None:
                return
            try:
                rgb, k_mat = decode_rgb(msg, info_row[0], self.cam_cfg)
            except Exception as exc:
                with self.data_lock:
                    self.frame_errors["camera"] = str(exc)[:120]
                return
            with self.data_lock:
                self.rgb_state = (rgb, k_mat, _stamp_ns(msg), time.time_ns(), now, info_row[3])

        node.create_subscription(CameraInfo, self.cam_cfg["info_topic"], _on_info, qos_profile_sensor_data)
        node.create_subscription(Image, self.cam_cfg["topic"], _on_rgb, qos_profile_sensor_data)

        if self.lidar_cfg is not None:
            lidar_cls = lidar_message_type(self.lidar_cfg)
            expected_wire = self.lidar_wire_frame

            def _on_lidar(msg):
                now = time.monotonic()
                with self.data_lock:
                    self.receptions["front"] = (now, msg.header.frame_id)
                    if msg.header.frame_id != expected_wire:
                        self.frame_errors["front"] = f"front: received {msg.header.frame_id} instead of {expected_wire}"
                        return
                    self.frame_errors.pop("front", None)
                try:
                    xyz, intensity, tag = decode_cloud_raw_attributes(msg, self.lidar_cfg)
                except Exception as exc:
                    with self.data_lock:
                        self.frame_errors["front"] = str(exc)[:120]
                    return
                if len(xyz) == 0:
                    return
                with self.data_lock:
                    self.lidar_ring.append((_stamp_ns(msg), time.time_ns(), now, xyz, intensity, tag))

            node.create_subscription(lidar_cls, self.lidar_cfg["topic"], _on_lidar, qos_profile_sensor_data)

        self.ctx = ctx
        self.node = node
        self.executor = executor
        self.running = True
        self.last_query_mono = time.monotonic()

        def _spin_loop():
            while self.running:
                try:
                    executor.spin_once(timeout_sec=0.05)
                except Exception:
                    break
                if time.monotonic() - self.last_query_mono > self.IDLE_TIMEOUT_S:
                    if self.lock.acquire(blocking=False):
                        try:
                            if time.monotonic() - self.last_query_mono > self.IDLE_TIMEOUT_S:
                                self._stop_locked()
                        finally:
                            self.lock.release()
                    break

        self.spin_thread = Thread(target=_spin_loop, name="workbench-ros-spin", daemon=True)
        self.spin_thread.start()

    def _stop_locked(self):
        self.running = False
        ex, node, ctx = self.executor, self.node, self.ctx
        self.executor = None
        self.node = None
        self.ctx = None
        try:
            if ex is not None:
                ex.shutdown()
        except Exception:
            pass
        try:
            if node is not None:
                node.destroy_node()
        except Exception:
            pass
        try:
            if ctx is not None:
                ctx.try_shutdown()
        except Exception:
            pass
        with self.data_lock:
            self.rgb_state = None
            self.info_state = None
            self.lidar_ring.clear()
            self.cached_payload = None
            self.cached_lidar_stamp_ns = None
            self.cached_lidar_board = None
            self.cached_lidar_hole_evidence = {}
            self.cached_lidar_board_mono = 0.0

    def close(self):
        with self.lock:
            self._stop_locked()

    @staticmethod
    def _encode_cloud_points(xyz, intensity, tag, board_center=None, max_points=10_000):
        """Pack raw sensor-frame points for live 3D inspection while preserving full density around the target board."""
        if len(xyz) == 0:
            return {"count": 0, "xyz_mm_b64": "", "intensity_u8_b64": "", "tag_u8_b64": ""}
        r = np.linalg.norm(xyz, axis=1)
        keep = (r >= 0.20) & (r <= 5.50)
        xyz_v = xyz[keep]
        int_v = intensity[keep]
        tag_v = tag[keep]
        if len(xyz_v) == 0:
            return {"count": 0, "xyz_mm_b64": "", "intensity_u8_b64": "", "tag_u8_b64": ""}

        if board_center is not None:
            bc = np.asarray(board_center, dtype=np.float32)
            near_mask = np.linalg.norm(xyz_v - bc[None, :], axis=1) <= 0.90
        else:
            near_mask = (xyz_v[:, 0] >= 0.35) & (xyz_v[:, 0] <= 4.20) & (np.abs(xyz_v[:, 1]) <= 1.85)
        near_idx = np.flatnonzero(near_mask)
        far_idx = np.flatnonzero(~near_mask)

        focus_cap = 5500
        if len(near_idx) > focus_cap:
            step = max(1, len(near_idx) // focus_cap)
            near_idx = near_idx[np.linspace(0, len(near_idx) - 1, focus_cap, dtype=np.int64)]
        rem_cap = max(0, max_points - len(near_idx))
        if len(far_idx) > rem_cap and rem_cap > 0:
            far_idx = far_idx[np.linspace(0, len(far_idx) - 1, rem_cap, dtype=np.int64)]
        elif rem_cap == 0:
            far_idx = far_idx[:0]

        sel = np.concatenate((near_idx, far_idx)) if len(far_idx) else near_idx
        xyz_s = np.clip(np.rint(xyz_v[sel] * 1000.0), -32760, 32760).astype("<i2")
        max_i = float(np.max(int_v[sel])) if len(sel) else 0.0
        int_s = (np.clip(np.rint(int_v[sel] * (255.0 / max(255.0, max_i))), 0, 255).astype(np.uint8)
                 if max_i > 255.0 else np.clip(np.rint(int_v[sel]), 0, 255).astype(np.uint8))
        tag_s = tag_v[sel].astype(np.uint8, copy=False)
        return {
            "count": int(len(sel)),
            "xyz_mm_b64": base64.b64encode(np.ascontiguousarray(xyz_s).tobytes()).decode("ascii"),
            "intensity_u8_b64": base64.b64encode(np.ascontiguousarray(int_s).tobytes()).decode("ascii"),
            "tag_u8_b64": base64.b64encode(np.ascontiguousarray(tag_s).tobytes()).decode("ascii"),
        }

    def _compute_snapshot(self, *, board_metrics=None):
        import cv2
        from calibration import circle_target

        now = time.monotonic()
        with self.data_lock:
            rgb_row = self.rgb_state
            lidar_frames = list(self.lidar_ring)
            receptions = dict(self.receptions)
            errors = dict(self.frame_errors)

        board_spec = board_metrics or self.profile.get("four_hole_board")
        solver_cfg = {k: v for k, v in self.profile.get("solver", {}).items() if k != "four_hole_board"}
        if isinstance(board_spec, dict) and all(
            k in board_spec for k in ("marker_size_m", "marker_spacing_m", "hole_spacing_m", "hole_diameter_m")
        ):
            solver_cfg["four_hole_board"] = board_spec

        cam_out = {
            "available": False,
            "topic": self.cam_cfg["topic"],
            "info_topic": self.cam_cfg["info_topic"],
            "frame_id": self.cam_cfg["frame"],
            "image_geometry": self.cam_cfg.get("image_geometry", "raw"),
            "marker_ids": [],
            "marker_corners_px": {},
            "board_plane": None,
            "planning_plane": None,
            "condition": errors.get("camera") or errors.get("info") or "waiting_rgb",
            "age_ms": None,
        }
        rgb_stamp_ns = None
        if rgb_row is not None:
            rgb, k_mat, rgb_stamp_ns, rgb_unix_ns, rgb_mono, pub_info = rgb_row
            k_arr = np.asarray(k_mat, dtype=float).reshape(3, 3)
            age_ms = max(0, int(round((now - rgb_mono) * 1000.0)))
            h, w = rgb.shape[:2]
            scale = min(1.0, 640.0 / w, 480.0 / h)
            vis = cv2.resize(rgb, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb
            ok, jpg = cv2.imencode(".jpg", cv2.cvtColor(vis, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
            dets = circle_target.recognize("four_hole_board", rgb, k_arr, {"solver": solver_cfg}, {})
            feats = dets[0]["features"] if dets else {}
            cam_out.update(
                available=bool(ok and age_ms <= 2500),
                age_ms=age_ms,
                stamp_ns=str(rgb_stamp_ns),
                received_unix_ns=str(rgb_unix_ns),
                source_width=int(w),
                source_height=int(h),
                preview_width=int(vis.shape[1]),
                preview_height=int(vis.shape[0]),
                jpeg=base64.b64encode(jpg).decode("ascii") if ok else None,
                intrinsics={
                    "fx": float(k_arr[0, 0]),
                    "fy": float(k_arr[1, 1]),
                    "cx": float(k_arr[0, 2]),
                    "cy": float(k_arr[1, 2]),
                    "width": int(w),
                    "height": int(h),
                    # decode_rgb already undistorts image_geometry=="raw" frames into pinhole K
                    "distortion_model": "pinhole",
                    "d": [],
                    "published_distortion_model": (pub_info or {}).get("distortion_model") or "plumb_bob",
                    "published_d": list((pub_info or {}).get("d") or []),
                },
                marker_ids=list(feats.get("marker_ids") or []),
                marker_corners_px=dict(feats.get("marker_corners_px") or {}),
                board_plane=feats.get("board_plane"),
                planning_plane=feats.get("planning_plane"),
                condition=feats.get("condition") or ("board_not_visible" if not feats else "markers_detected"),
            )

        lidar_out = {
            "available": False,
            "id": self.lidar_cfg["id"] if self.lidar_cfg else "front",
            "topic": self.lidar_cfg["topic"] if self.lidar_cfg else "",
            "frame_id": self.lidar_cfg["frame"] if self.lidar_cfg else "front_mid360",
            "wire_frame": self.lidar_wire_frame,
            "filtering_applied": False,
            "raw_frame_points": 0,
            "pooled_frames": 0,
            "pooled_raw_points": 0,
            "tag_nonzero_count": 0,
            "tag_nonzero_ratio": 0.0,
            "lidar_board": None,
            "condition": errors.get("front") or "waiting_lidar",
            "age_ms": None,
            "cloud": {"count": 0, "xyz_mm_b64": "", "intensity_u8_b64": "", "tag_u8_b64": ""},
        }
        lidar_stamp_ns = None
        if lidar_frames and self.lidar_cfg is not None:
            latest = lidar_frames[-1]
            lidar_stamp_ns, _, lidar_mono, latest_xyz, _, _ = latest
            age_ms = max(0, int(round((now - lidar_mono) * 1000.0)))
            fresh_frames = [row for row in lidar_frames if (now - row[2]) <= 2.5] or [latest]
            xyz_pool = np.concatenate([row[3] for row in fresh_frames], axis=0)
            int_pool = np.concatenate([row[4] for row in fresh_frames], axis=0)
            tag_pool = np.concatenate([row[5] for row in fresh_frames], axis=0)
            nz_tag = int(np.count_nonzero(tag_pool))
            board = self.cached_lidar_board
            board_stale = (
                self.cached_lidar_board_mono <= 0.0
                or (now - self.cached_lidar_board_mono) >= self.LIDAR_BOARD_TTL_S
            )
            if self.cached_lidar_stamp_ns != lidar_stamp_ns and board_stale:
                self.cached_lidar_hole_evidence = {}
                if "four_hole_board" in solver_cfg and len(xyz_pool) >= 120:
                    try:
                        cam_plane_hint = cam_out.get("board_plane") or cam_out.get("planning_plane")
                        hint_xyz = _camera_to_lidar_hint(
                            self.profile, cam_plane_hint, self.lidar_cfg["frame"]
                        )
                        solver_hint_cfg = dict(solver_cfg, _hint_center_m=hint_xyz) if hint_xyz is not None else solver_cfg
                        inspected = circle_target.inspect_lidar(xyz_pool, solver_hint_cfg)
                        board = inspected.pop("plane")
                        self.cached_lidar_hole_evidence = inspected
                    except Exception:
                        board = None
                else:
                    board = None
                self.cached_lidar_stamp_ns = lidar_stamp_ns
                self.cached_lidar_board = board
                self.cached_lidar_board_mono = now
            board_center = board.get("center_m") if isinstance(board, dict) else None
            lidar_board = (
                {
                    "detected": True,
                    "center_m": board["center_m"],
                    "normal": board["normal"],
                    "holes_m": board["holes_m"],
                    "plane_rms_m": round(float(board.get("plane_rms_m", 0.0)), 6),
                    "point_count": int(board.get("point_count", 0)),
                }
                if isinstance(board, dict)
                else {"detected": False}
            )
            lidar_out.update(
                available=age_ms <= 2500,
                age_ms=age_ms,
                stamp_ns=str(lidar_stamp_ns),
                raw_frame_points=int(len(latest_xyz)),
                pooled_frames=int(len(fresh_frames)),
                pooled_raw_points=int(len(xyz_pool)),
                tag_nonzero_count=nz_tag,
                tag_nonzero_ratio=round(nz_tag / max(1, len(tag_pool)), 4),
                lidar_board={**lidar_board, **self.cached_lidar_hole_evidence},
                condition="board_observed" if lidar_board["detected"] else "board_missing_in_lidar",
                cloud=self._encode_cloud_points(xyz_pool, int_pool, tag_pool, board_center=board_center),
            )

        skew_ms = (
            round((rgb_stamp_ns - lidar_stamp_ns) / 1_000_000.0, 2)
            if (rgb_stamp_ns is not None and lidar_stamp_ns is not None)
            else None
        )
        return {
            "available": bool(cam_out["available"] or lidar_out["available"]),
            "robot_id": self.profile["robot_id"],
            "environment": self.profile["environment"],
            "skew_ms": skew_ms,
            "max_skew_ms": round(self.profile.get("max_skew_ns", 25_000_000) / 1_000_000.0, 2),
            "raw_audit": {
                "filtering_applied": False,
                "lidar_id": lidar_out["id"],
                "lidar_topic": lidar_out["topic"],
                "lidar_frame": lidar_out["frame_id"],
                "wire_frame": self.lidar_wire_frame,
                "camera_topic": self.cam_cfg["topic"],
                "camera_frame": self.cam_cfg["frame"],
                "image_geometry": cam_out["image_geometry"],
            },
            "camera": cam_out,
            "lidar": lidar_out,
            "streams": {k: {"received": True, "wire_frame": v[1], "age_s": round(max(0.0, now - v[0]), 3)} for k, v in receptions.items()},
        }

    def read(self, *, board_metrics=None):
        now = time.monotonic()
        with self.lock:
            self.last_query_mono = now
            self._start_locked()
            if self.cached_payload is not None and (now - self.cached_mono) <= self.CACHE_TTL_S:
                return self.cached_payload
        # Wait briefly on very first request so ROS 2 discovery delivers initial CameraInfo/Image/PointCloud2.
        wait_end = now + (1.6 if self.cached_payload is None else 0.0)
        while time.monotonic() < wait_end:
            with self.data_lock:
                if self.rgb_state is not None and len(self.lidar_ring) > 0:
                    break
            time.sleep(0.05)
        payload = self._compute_snapshot(board_metrics=board_metrics)
        with self.lock:
            self.cached_mono = time.monotonic()
            self.cached_payload = payload
        return payload


def encode_frame(frame):
    meta = {k:frame[k] for k in ("frames","stamp_ns","stamps_ns","camera_info","navigation") if k in frame}
    archive = io.BytesIO()
    values = {"rgb":frame["rgb"], "k":frame["k"], "metadata":np.array(json.dumps(meta))}
    if frame.get("depth") is not None:
        values["depth"] = frame["depth"]
    values.update({"cloud_" + key:cloud for key,cloud in frame["clouds"].items()})
    np.savez_compressed(archive, **values)
    return base64.b64encode(archive.getvalue()).decode("ascii")


def stream_camera_model(profile, frame):
    camera = profile["camera"]
    if frame["frames"]["camera"] != camera["frame"]:
        raise ValueError("camera_frame_mismatch")
    info = frame["camera_info"]
    width, height = info["resolution"]
    if [height, width] != list(frame["rgb"].shape[:2]):
        raise ValueError("camera_model_resolution_mismatch")
    mode = camera.get("image_geometry","pinhole")
    k = np.asarray(frame["k"],dtype=float).reshape(3,3)
    field = "p" if mode=="rectified" else "k"
    matrix = np.asarray(info[field],dtype=float).reshape(3,-1)
    if (matrix.shape[1] != (4 if field=="p" else 3) or not np.isfinite(k).all()
            or not np.array_equal(k, matrix[:,:3]) or min(k[0,0], k[1,1])<=0
            or not np.allclose(k[2],[0.,0.,1.])):
        raise ValueError("decoded_model_differs_from_camera_info")
    roi = info["roi"]
    full_image = (max(info["binning"]) <= 1 and roi["x_offset"] == roi["y_offset"] == 0
                  and (roi["width"],roi["height"]) in ((0,0),(width,height)))
    raw_d = info["d"]
    if raw_d is not None and len(raw_d)>32:
        raise ValueError("unexpected_camera_distortion_array")
    return dict(outcome="camera_stream_model_read", available=True,
                source="sensor_msgs/msg/CameraInfo", independently_calibrated=False,
                source_geometry=mode, effective_k_source="CameraInfo.P[:3,:3]" if mode=="rectified" else "CameraInfo.K",
                width=width, height=height, fx_px=float(k[0,0]), fy_px=float(k[1,1]),
                cx_px=float(k[0,2]), cy_px=float(k[1,2]), full_frame_geometry=full_image,
                published_d_values=", ".join(format(v,".9g") for v in raw_d) if raw_d else "not supplied",
                factory_provenance="unknown", validation_scope="metadata_consistency_only",
                published_d_scope="raw_image_camera_info", decoded_image_geometry="pinhole",
                distortion_model=info["distortion_model"], reported_d=info["d"],
                camera_id=camera["id"], robot_id=profile["robot_id"], environment=profile["environment"],
                frame_id=camera["frame"], image_topic=camera["topic"], info_topic=camera["info_topic"],
                image_stamp_ns=str(frame["stamps_ns"]["camera"]), info_stamp_ns=str(frame["stamps_ns"]["info"]),
                received_unix_ns=str(frame["received_unix_ns"]), decoded_k=k.ravel().tolist(),
                published_camera_info=info)


@contextmanager
def observation(request):
    raw = base64.b64decode(request["archive"],validate=True)
    with np.load(io.BytesIO(raw),allow_pickle=False) as frame:
        meta = json.loads(str(frame["metadata"]))
        identity = dict(archive_sha256=hashlib.sha256(raw).hexdigest(),
                        stamp_ns=meta["stamps_ns"]["camera"],frame=meta["frames"]["camera"])
        yield frame, meta, identity


def detect(request, profile, directory):
    from perception.target_detection import recognize
    with observation(request) as (frame, meta, identity):
        if identity["frame"] != profile["camera_frame"]:
            raise ValueError("camera_frame_mismatch")
        rgb = frame["rgb"]
        result = recognize(request["target"],rgb,frame["k"],{"solver": profile},directory)
        if request.get("preview") is True:
            import cv2
            height,width = rgb.shape[:2]
            width_out = min(width, 800)
            height_out = max(1,round(height * width_out / width))
            image = cv2.resize(rgb, (width_out,height_out), interpolation=cv2.INTER_AREA)
            scale = np.array([width_out/width,height_out/height])
            for row in result["detections"]:
                for marker,corners in row.get("features",{}).get("marker_corners_px",{}).items():
                    outline=np.rint(np.asarray(corners)*scale).astype(np.int32).reshape(4,2)
                    cv2.polylines(image,[outline],True,(72,235,132),2,cv2.LINE_AA)
                    x,y=outline[0]
                    pos=(max(0,int(x)),max(16,int(y)-4))
                    cv2.putText(image,"ID "+str(marker),pos,cv2.FONT_HERSHEY_SIMPLEX,.5,(0,0,0),3,cv2.LINE_AA)
                    cv2.putText(image,"ID "+str(marker),pos,cv2.FONT_HERSHEY_SIMPLEX,.5,(164,255,191),1,cv2.LINE_AA)
            ok,data = cv2.imencode(".jpg",cv2.cvtColor(image,cv2.COLOR_RGB2BGR),[cv2.IMWRITE_JPEG_QUALITY,82])
            if not ok:
                raise ValueError("camera_preview_encoding_failed")
            result["preview"] = {"jpeg":base64.b64encode(data).decode("ascii"),"size":[width_out,height_out]}
            result["stamps_ns"] = meta["stamps_ns"]
        return dict(result, **identity)


def _camera_to_lidar_hint(station_profile, camera_plane, lidar_frame):
    """Map camera-observed target center into nominal LiDAR sensor frame for fast ROI screening only."""
    if not isinstance(station_profile, dict) or not isinstance(camera_plane, dict):
        return None
    center = camera_plane.get("center_m")
    if not isinstance(center, (list, tuple)) or len(center) != 3:
        return None
    rgbd = (station_profile.get("extrinsics") or {}).get("rgbd")
    env = station_profile.get("capture_view_envelope")
    cam_cfg = station_profile.get("camera") or {}
    if not (isinstance(rgbd, dict) and isinstance(env, dict)
            and env.get("frame") == lidar_frame
            and rgbd.get("child_frame") in (None, cam_cfg.get("frame"))):
        return None
    try:
        from edge_contracts.spatial_facts import rotation as _rigid_rows
        bc = np.asarray(_rigid_rows(rgbd["translation_m"], rgbd["rotation_xyzw"]), dtype=float)
        bl = np.asarray(_rigid_rows(env["translation_m"], env["rotation_xyzw"]), dtype=float)
        c_vec = np.asarray(center, dtype=float)
        if c_vec.shape != (3,) or not np.isfinite(c_vec).all():
            return None
        in_base = bc[:, :3] @ c_vec + bc[:, 3]
        in_lidar = (in_base - bl[:, 3]) @ bl[:, :3]
        return in_lidar.tolist() if np.isfinite(in_lidar).all() else None
    except (KeyError, TypeError, ValueError):
        return None


def measure(request, profile, method=None, *, station_profile=None):
    from calibration.board_solver import distinct_pose
    from calibration.methods import selected
    method = method or selected({})
    target = method.spec["target"]
    with observation(request) as (frame, meta, identity):
        if meta["frames"] != {"camera":profile["camera_frame"], **profile["lidar_frames"]}:
            raise ValueError("sensor_frame_mismatch")
        receipt = request["detections"]
        if any(receipt.get(k) != v for k,v in identity.items()) or receipt.get("target") != target:
            raise ValueError("board_observation_binding_mismatch")
        detections = receipt["detections"]
        if not detections:
            return {"condition":"board_not_visible"}
        if len(detections) != 1 or detections[0].get("label") != target:
            raise ValueError("ambiguous_board_detection")
        features = detections[0]["features"]
        camera = features.get(method.spec["plane_feature"])
        if camera is None:
            return {"condition":features.get("condition","camera_board_pose_unavailable")}
        lidars, metrics = {}, {}
        from contextlib import nullcontext
        context = nullcontext({})
        if request.get("prior_clouds"):
            context = np.load(io.BytesIO(base64.b64decode(request["prior_clouds"],validate=True)),allow_pickle=False)
        with context as prior_clouds:
            for key, lidar_frame in profile["lidar_frames"].items():
                name = "cloud_" + key
                xyz = frame[name]
                if name in prior_clouds:
                    points = prior_clouds[name]
                    if points.ndim!=2 or points.shape[1]!=3 or len(points)>320000:
                        raise ValueError("invalid_stationary_cloud_window")
                    xyz = np.concatenate((points,xyz))
                hint_xyz = _camera_to_lidar_hint(station_profile, camera, lidar_frame)
                lidar_cfg = dict(profile, _hint_center_m=hint_xyz) if hint_xyz is not None else profile
                hole_evidence = {}
                if "inspect_lidar" in method.spec.get("entrypoints", {}):
                    hole_evidence = method.call("inspect_lidar", xyz, lidar_cfg)
                    plane = hole_evidence.pop("plane")
                else:
                    plane = method.call("observe_lidar",xyz,lidar_cfg)
                lidars[key] = plane
                metrics[key] = dict(condition="board_observed" if plane else "board_missing_in_lidar",
                                    point_count=len(xyz), stamp_ns=meta["stamps_ns"][key],
                                    roi_hint_used=bool(hint_xyz is not None), **hole_evidence)
                if plane:
                    metrics[key].update({name:plane[name] for name in ("plane_rms_m","hole_fit_rms_m")
                                         if name in plane})
                    if "holes_m" in plane:
                        metrics[key]["hole_count"] = len(plane["holes_m"])
        if any(plane is None for plane in lidars.values()):
            return {"condition":"board_missing_in_lidar", "missing":[key for key,p in lidars.items() if p is None],
                    "lidars":metrics}
        prior = request.get("prior",[])
        if any(item.get("detector") != receipt["detector"] for item in prior):
            raise ValueError("board_detector_changed_between_samples")
        camera = {**camera, "image_size_px":list(frame["rgb"].shape[:2][::-1])}
        obs = {"id":str(meta["stamp_ns"]), "camera":camera, "lidars":lidars,"detector":receipt["detector"]}
        return {"condition":"distinct_pose" if distinct_pose(obs,prior) else "repeated_pose",
                "observation":obs,"lidars":metrics,"stamps_ns":meta["stamps_ns"]}


def dispatch_compute(profile, directory, path, req):
    """Pure computation routes, shared by legacy endpoints and registered method releases."""
    if path == "/method":
        from calibration.method_provider import dispatch
        return dispatch(req, profile, directory, dispatch_compute)
    from calibration.methods import selected
    method = selected(profile)
    config = profile["solver"]
    if req.get("method_sha256",method.sha256) != method.sha256:
        raise ValueError("calibration_algorithm_binding_changed")
    geometry_key = method.spec.get("geometry_key")
    if geometry_key:
        # Geometry is supplied by the session's operator-confirmed board profile.
        config = {k:v for k,v in config.items() if k!=geometry_key}
        if "board_metrics" in req:
            config[geometry_key] = method.metrics(req["board_metrics"])
        elif path in ("/fit","/verify","/measure-board"):
            raise ValueError("board_geometry_unconfirmed")
    if path == "/detect":
        return detect(req,config,directory)
    if path in ("/camera-sample","/camera-fit","/camera-verify"):
        from calibration import intrinsic_geometry
        if (not profile.get("estimate_intrinsics") or method.spec["id"]!="four_hole_board"
                or profile["camera"].get("image_geometry")!="pinhole"):
            raise ValueError("camera_estimation_unavailable")
        if path == "/camera-sample":
            with observation(req) as (frame, meta, identity):
                if identity["frame"]!=config["camera_frame"]:
                    raise ValueError("camera_sample_frame_changed")
                row=intrinsic_geometry.sample(frame["rgb"],frame["k"],
                      frame["cloud_front"] if "cloud_front" in frame.files else None,config,req.get("paired_priors",()))
                return {"sample":dict(row,id=str(identity["stamp_ns"]),archive_sha256=identity["archive_sha256"]) if row else None}
        if path == "/camera-fit":
            return intrinsic_geometry.fit(req["training"],config,req["joint"])
        return intrinsic_geometry.verify(req["candidate"],req["holdout"],config)
    if path == "/measure-board":
        return measure(req, config, method, station_profile=profile)
    if path == "/fit":
        return {"candidate":method.call("fit",req["observations"],config)}
    if path == "/plan-views":
        from calibration.view_planner import plan_views
        return plan_views(req["task_id"],req["operation_id"],req["observation"],req["camera"],
                          req["prior"],dict(profile,solver=config),method=method,
                          collection=req.get("collection"))
    if path == "/verify":
        return method.call("verify",req["candidate"],req["observations"],config)
    if path == "/fit-clock":
        if not method.spec.get("clock_supported"):
            raise ValueError("clock_calibration_method_unavailable")
        from calibration.time_offset import estimate_offsets
        return estimate_offsets(req["traces"],req["transforms"])
    raise ValueError("unsupported capability")


class Handler(BaseHTTPRequestHandler):
    def send(self, code, value):
        data = json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length",0))
            if not 0 < n <= LIMIT:
                return self.send(413,{"error":"invalid_payload_size"})
            req = json.loads(self.rfile.read(n))
            return self.send(200,self.server.dispatch(self.path,req))
        except (ValueError,KeyError,TypeError) as e:
            return self.send(422,{"error":str(e)[:300]})
        except (ConnectionError,TimeoutError):
            return


def main():
    role, = sys.argv[1:]
    profile_path = Path(os.environ["EDGE_CALIBRATION_PROFILE"])
    profile = json.loads(profile_path.read_bytes())
    directory = Path(os.getenv("EDGE_TARGET_DETECTORS",profile_path.parent/"recognizers"))
    source = None
    workbench = None
    if role == "observe":
        from calibration.board_ros import BoardSource
        source = BoardSource(profile)
        live = LiveView(profile,BoardSource)
        workbench = LiveWorkbenchView(profile, directory)
    elif role != "compute":
        raise ValueError("unknown provider role")
    lock = Lock()
    def dispatch(path, req):
        if source is not None and path in ("/live-frame","/camera-stream-model"):
            if req != {}:
                raise ValueError("live preview uses installed camera bindings")
            return live.read(model_only=path=="/camera-stream-model")
        if workbench is not None and path == "/live-workbench":
            return workbench.read(board_metrics=req.get("board_metrics") if isinstance(req, dict) else None)
        if source is not None and path == "/snapshot":
            with lock:
                mode = req.get("mode")
                frame = (source.next_rgb_frame(1.2) if mode=="rgb" else
                         source.next_frame(1.5, require_navigation=True) if mode=="navigation" else source.next_frame(1.2))
            return {"archive":encode_frame(frame) if frame is not None else None,
                    "streams":source.stream_status() if hasattr(source,"stream_status") else {}}
        if source is None:
            return dispatch_compute(profile, directory, path, req)
        raise ValueError("unsupported capability")
    try:
        with ThreadingHTTPServer((os.environ.get("EDGE_CALIBRATION_HTTP_BIND", "0.0.0.0"), int(os.environ.get("EDGE_CALIBRATION_HTTP_PORT", "8142"))), Handler) as http:
            http.dispatch = dispatch
            http.serve_forever()
    finally:
        if workbench is not None:
            workbench.close()
        if source is not None:
            live.close()
            source.close()


if __name__ == "__main__":
    main()
