"""HTTP tool adapter for the isolated SDD-058 Gazebo profile and attended hardware autonomy."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
from pathlib import Path
import re
from threading import Thread
from urllib.parse import parse_qs, urlsplit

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
    def send(self, code, value):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/status":
            return self.send(404, {"error":"unknown_endpoint"})
        params = parse_qs(url.query, keep_blank_values=True)
        ids = params.get("task_id", [])
        if params and (set(params)!={"task_id"} or len(ids)!=1 or not ID.fullmatch(ids[0])):
            return self.send(400, {"error":"invalid_task_id"})
        return self.send(200, self.server.survey.show(ids[0] if ids else None))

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
            if self.path == "/intervene":
                if set(body) != {"task_id","anomaly_id","decision"}:
                    raise ValueError("invalid_operator_decision")
                return self.send(200, self.server.survey.intervene(body))
            if self.path not in ("/survey", "/navigate"):
                return self.send(404, {"error":"unknown_endpoint"})
            op = body["operation_id"]
            return self.send(200, self.server.survey.poll(self.path[1:], body))
        except (ValueError, TypeError, KeyError) as error:
            if self.path == "/intervene":
                return self.send(409, {"error":str(error)})
            prefix = "实车任务准入失败：" if getattr(self.server, "environment", "simulation") == "hardware" else "仿真任务准入失败："
            return self.send(200, Survey.reply(op, "BLOCKED", prefix + str(error)))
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
