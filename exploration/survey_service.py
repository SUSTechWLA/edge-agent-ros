"""HTTP tool adapter for the isolated SDD-058 Gazebo profile and attended hardware autonomy."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
import hashlib
from pathlib import Path
import re
import sqlite3
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from edge_contracts.service_directory import PluginUnavailable
from exploration.survey_session import ID, Survey


def validate_survey_runtime_env(environ=None) -> dict:
    """Validate and resolve either isolated Gazebo or attended hardware runtime flags."""
    env = os.environ if environ is None else environ
    mode = env.get("EDGE_SURVEY_MODE", "")
    domain = env.get("ROS_DOMAIN_ID", "")
    if not re.fullmatch(r"[0-9]{1,3}", domain):
        raise SystemExit("ROS_DOMAIN_ID must be a valid integer domain in [0, 999]")
    if mode == "isolated_gazebo":
        if not re.fullmatch(r"sdd058_[A-Za-z0-9_-]{1,30}", env.get("GZ_PARTITION", "")):
            raise SystemExit("SDD-058 isolated_gazebo requires an isolated sdd058_* GZ_PARTITION")
        return {
            "mode": "isolated_gazebo",
            "environment": "simulation",
            "use_sim_clock": True,
            "reset_service": "/sdd058/reset_mapping",
            "semantic_topic": "/sdd058/semantic/observation",
            "scan_frames": ("laser_link",),
            "base_frames": ("base_link", "base_foot"),
            "odom_frame": "odom",
            "allow_soft_epoch_reset": False,
            "bind_host": "0.0.0.0",
        }
    if mode == "attended_hardware":
        if env.get("EDGE_HARDWARE_AUTONOMY_ACK") != "1":
            raise SystemExit(
                "EDGE_SURVEY_MODE=attended_hardware requires explicit operator opt-in EDGE_HARDWARE_AUTONOMY_ACK=1"
            )
        raw_scans = env.get("EDGE_SURVEY_SCAN_FRAMES", "laser_link,base_foot,base_link,base_scan,front_mid360")
        raw_bases = env.get("EDGE_SURVEY_BASE_FRAMES", "base_link,base_foot,body,aft_mapped")
        scan_frames = tuple(x.strip() for x in raw_scans.split(",") if x.strip()) or ("laser_link",)
        base_frames = tuple(x.strip() for x in raw_bases.split(",") if x.strip()) or ("base_link", "base_foot")
        return {
            "mode": "attended_hardware",
            "environment": "hardware",
            "use_sim_clock": env.get("EDGE_USE_SIM_CLOCK") == "1",
            "reset_service": env.get("EDGE_SURVEY_RESET_SERVICE", "/edge/survey/reset_mapping"),
            "semantic_topic": env.get("EDGE_SURVEY_SEMANTIC_TOPIC", "/edge/semantic/observation"),
            "scan_frames": scan_frames,
            "base_frames": base_frames,
            "odom_frame": env.get("EDGE_ODOM_FRAME", "odom"),
            "allow_soft_epoch_reset": True,
            "bind_host": env.get("EDGE_SURVEY_BIND", "127.0.0.1"),
        }
    raise SystemExit("EDGE_SURVEY_MODE must be 'isolated_gazebo' or 'attended_hardware'")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if args and len(args) > 1 and str(args[1]) not in ("200", "304"):
            super().log_message(format, *args)

    def send(self, code, value, *, cache=False):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        tag = '"' + hashlib.sha256(raw).hexdigest() + '"' if cache else None
        if tag and self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.send_header("ETag",tag)
            self.end_headers()
            return
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "private, no-cache" if cache else "no-store")
        if tag:
            self.send_header("ETag",tag)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/scan-session":
            q = parse_qs(url.query,keep_blank_values=True)
            try:
                if any(len(v)!=1 for v in q.values()) or set(q) not in (set(),{"id"},{"id","view"},{"id","tile_x","tile_y"}):
                    raise ValueError("invalid_scan_query")
                scan_id = q["id"][0] if "id" in q else None
                if scan_id is not None and not ID.fullmatch(scan_id):
                    raise ValueError("invalid_scan_id")
                view = q.get("view",[None])[0]
                if view not in (None,"local","overview"):
                    raise ValueError("invalid_scan_view")
                tile = tuple(int(q[k][0]) for k in ("tile_x","tile_y")) if "tile_x" in q else None
                if tile and any(abs(v) >= 2**31 for v in tile):
                    raise ValueError("invalid_tile")
                return self.send(200,self.server.survey.scan_view(scan_id,tile=tile,view=view), cache=True)
            except LookupError as error:
                return self.send(404,{"error":str(error)})
            except (ValueError,TypeError) as error:
                return self.send(400,{"error":str(error)})
            except sqlite3.Error:
                return self.send(503,{"error":"scan_storage_unavailable"})
        if url.path != "/status":
            return self.send(404, {"error":"unknown_endpoint"})
        params = parse_qs(url.query, keep_blank_values=True)
        if params == {"view":["published"]}:
            return self.send(*self.server.survey.read_status(published_view=True))
        ids = params.get("task_id", [])
        if (set(params) - {"task_id", "view"} or ("task_id" in params and (len(ids)!=1 or not ID.fullmatch(ids[0])))
                or ("view" in params and params["view"] not in (["floor"],["scan"]))):
            return self.send(400, {"error":"invalid_status_query"})
        if params.get("view") in (["floor"],["scan"]):
            return self.send(*self.server.survey.read_status(ids[0] if ids else None, floor_view=True))
        return self.send(*self.server.survey.read_status(ids[0] if ids else None))

    def do_POST(self):
        op = ""
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 16384:
                return self.send(400, {"error":"invalid_request_size"})
            self.connection.settimeout(2)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body,dict):
                raise ValueError("expected_object")
            if self.path == "/scan-session":
                return self.send(200,self.server.survey.scan_command(body))
            if self.path == "/scan-session-tool":
                op = body.get("operation_id","")
                return self.send(200,self.server.survey.scan_tool(body))
            if self.path == "/intervene":
                if set(body) != {"task_id","anomaly_id","decision"}:
                    raise ValueError("invalid_operator_decision")
                return self.send(200, self.server.survey.intervene(body))
            if self.path == "/register-hd-map":
                return self.send(200, self.server.survey.register_hd_map(body))
            if self.path == "/scene-availability":
                return self.send(200, self.server.survey.set_scene_availability(body))
            if self.path == "/preview":
                op = body.get("operation_id", "")
                return self.send(200, self.server.survey.preview(body))
            if self.path not in ("/survey", "/navigate", "/relocalize"):
                return self.send(404, {"error":"unknown_endpoint"})
            op = body["operation_id"]
            return self.send(200, self.server.survey.poll(self.path[1:], body))
        except (ValueError, TypeError, KeyError, LookupError, PluginUnavailable) as error:
            if self.path in ("/intervene", "/register-hd-map", "/scan-session", "/scene-availability"):
                return self.send(409, {"error":str(error)})
            prefix = "实车任务准入失败：" if getattr(self.server, "environment", "simulation") == "hardware" else "仿真任务准入失败："
            return self.send(200, Survey.reply(op, "BLOCKED", prefix + str(error)))
        except sqlite3.Error:
            return self.send(503,{"error":"scan_storage_unavailable"})
        except (TimeoutError, OSError):
            return self.send(503, {"error":"survey_dependency_unavailable"})


def main():
    import rclpy
    from rclpy.executors import ExternalShutdownException
    from exploration.survey_ros import Rover

    runtime_spec = validate_survey_runtime_env()
    from exploration.site_config import site_config
    config = site_config(os.environ["EDGE_SURVEY_CONFIG"])
    config["environment"] = runtime_spec["environment"]
    if os.environ.get("EDGE_SURVEY_DYNAMIC_RECOVERY") == "1":
        timeout = int(os.environ.get("EDGE_SURVEY_CLEARANCE_TIMEOUT_S", "38"))
        if not 8 <= timeout <= 55:
            raise ValueError("clearance_review_timeout_outside_budget")
        config["clearance_timeout_s"] = timeout
    rclpy.init()
    rover = Rover(
        runtime_spec["reset_service"],
        runtime_spec["semantic_topic"],
        use_sim_clock=runtime_spec["use_sim_clock"],
        scan_frames=runtime_spec["scan_frames"],
        base_frames=runtime_spec["base_frames"],
        odom_frame=runtime_spec["odom_frame"],
        pose_topic=os.environ.get("EDGE_SURVEY_POSE_TOPIC", "/edge/perception/pose"),
        map_topic=os.environ.get("EDGE_SURVEY_MAP_TOPIC", "/edge/perception/map"),
        allow_soft_epoch_reset=runtime_spec["allow_soft_epoch_reset"],
    )
    survey = Survey(rover, config, os.environ["EDGE_SURVEY_STATE"], Path(os.environ["EDGE_SURVEY_REGISTRY"]),
                    os.environ["EDGE_SURVEY_AGENT"])
    server = ThreadingHTTPServer((runtime_spec["bind_host"], 8139), Handler)
    server.survey = survey
    server.environment = runtime_spec["environment"]
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        while rclpy.ok():
            rover.spin()
            survey.tick()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    except Exception:
        logging.exception("survey loop unavailable")
        raise
    finally:
        server.shutdown()
        rover.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
