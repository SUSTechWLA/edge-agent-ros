"""SDD-191/192. Exercise a local Agent and real inference in the isolated Orin NX emulator."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid


MODEL = os.environ.get("EDGE_OLLAMA_MODEL", "qwen3.5:2b")
LLAMACPP_DIGESTS = {
    "qwen3.5:2b": "e8bf47d40c5ba68baf8f3e503ee36710da6e8641cb0a670a508cff5b3f0cfbf7",
    "qwen3:1.7b": "3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6",
}
TOPIC = "/edge/perception/pose"
CORE = "127.0.0.1:8129"
AGENT = "127.0.0.1:8090"
ADAPTER = "127.0.0.1:8134"
SURVEY = "127.0.0.1:8139"


def require(condition, error):
    if not condition:
        raise RuntimeError(error)


def isolated_model():
    env = os.environ
    require(Path("/.dockerenv").is_file() and not Path("/var/run/docker.sock").exists()
            and env.get("EDGE_ORIN_EMULATION") == "1"
            and env.get("EDGE_SURVEY_MODE") == "isolated_gazebo"
            and env.get("EDGE_HARDWARE_AUTONOMY_ACK", "0") == "0"
            and env.get("ROS_LOCALHOST_ONLY") == "1"
            and re.fullmatch(r"[1-9][0-9]{0,2}", env.get("ROS_DOMAIN_ID", ""))
            and re.fullmatch(r"sdd058_[A-Za-z0-9_-]{1,30}", env.get("GZ_PARTITION", ""))
            and env.get("EDGE_CORE_BRIDGE_URL") == "http://" + CORE
            and env.get("EDGE_OLLAMA_URL") == "http://" + ADAPTER
            and env.get("EDGE_OLLAMA_MODEL") == MODEL, "isolated simulation required")
    url = env.get("EDGE_MODEL_LOCAL_URL", "")
    require(url in ("http://model:11434", "http://ollama:11434"), "local inference required")
    return url.removeprefix("http://")


def request(host, path, payload=None, expected=200):
    client = http.client.HTTPConnection(host, timeout=8)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        client.request("POST" if body else "GET", path, body, {"Content-Type": "application/json"})
        response = client.getresponse()
        require(response.status == expected, f"{path} returned HTTP {response.status}")
        return json.load(response)
    finally:
        client.close()


def check_idle():
    survey = request(SURVEY, "/status")
    require(survey["environment"] == "simulation" and not survey["tasks"], "nonempty or real site")
    core = request(CORE, "/v1/health")
    require(core["owner"] is None, "Core occupied")
    return core["odom_fresh"]


def task(text, route=None):
    key = "sdd191-" + uuid.uuid4().hex
    request(AGENT, "/agent/tasks", {"id": key, "text": text}, expected=202)
    deadline = time.monotonic() + 110
    while True:
        row = request(AGENT, "/agent/tasks?id=" + key)
        if row["state"] in ("SUCCEEDED", "BLOCKED", "FAILED", "CANCELED", "RECOVERY_REQUIRED"):
            break
        require(time.monotonic() < deadline, key + " did not finish")
        time.sleep(0.25)
    require(row["state"] == "SUCCEEDED" and len(row["steps"]) == 1 and not row["events_has_more"],
            f"{key} ended {row['state']} or incomplete event page")
    step = row["steps"][0]
    require(step["tool"] == "status" and step["operation_id"] == key + "/step/1"
            and step["status"] == "SUCCEEDED", "unexpected tool or operation")
    evidence = step["evidence"]
    require(evidence["source"] == TOPIC and evidence["stamp_ns"] > 0 and evidence["speed"] == 0,
            "missing stationary odometry")
    model_events = [event for event in row["events"] if event["kind"].startswith("model.")]
    require(row["provider"] == ("ollama/" + MODEL if route else "local"), "unexpected provider")
    result = dict(task=key, state=row["state"], provider=row["provider"], tool=step["tool"],
                  operation=step["operation_id"], stamp_ns=evidence["stamp_ns"], model_calls=0)
    if not route:
        require(not model_events, "deterministic query used a model")
        return result
    require([e["kind"] for e in model_events] == ["model.request", "model.response"],
            "expected exactly one completed model call")
    sent, received = [json.loads(e["payload"])["trace"] for e in model_events]
    body = sent["artifact"]["content"]
    response = received["artifact"]["content"]
    receipt = response["adapter"]
    require(body["model"] == response["model"] == receipt["upstream_model"] == MODEL
            and body["think"] is False and response["done"] is True and response["done_reason"] == "stop"
            and response["eval_count"] > 0 and response["prompt_eval_count"] > 0
            and receipt["route_sha256"] == route and receipt["task_id"] == key and receipt["event_id"]
            and sent["call_id"] == received["call_id"] == receipt["call_id"], "invalid adapter receipt")
    require(receipt.get("reported_model") == MODEL, "model identity mismatch")
    result["backend"] = receipt["provider"]
    result.update(model_calls=1, request_sha256=sent["artifact"]["sha256"], think=body["think"],
                  eval_count=response["eval_count"], prompt_eval_count=response["prompt_eval_count"],
                  duration_ms=received["duration_ms"], call_id=receipt["call_id"],
                  event_id=receipt["event_id"], adapter_version=receipt.get("adapter_version"),
                  reported_model=receipt.get("reported_model"), upstream_model=receipt["upstream_model"])
    return result


def exercise(outage=False):
    # Import ROS only after verifying the isolation flags and the running site.
    import rclpy
    from nav_msgs.msg import Odometry

    rclpy.init()
    node = rclpy.create_node("sdd191_stationary_fixture")
    publisher = node.create_publisher(Odometry, TOPIC, 5)
    stop = threading.Event()

    def publish():
        message = Odometry()
        message.header.frame_id = "odom"
        message.child_frame_id = "base_foot"
        message.pose.pose.orientation.w = 1.0
        while not stop.wait(0.1):
            message.header.stamp = node.get_clock().now().to_msg()
            publisher.publish(message)

    feeder = threading.Thread(target=publish, daemon=True)
    feeder.start()
    try:
        deadline = time.monotonic() + 20
        while not check_idle():
            require(feeder.is_alive() and time.monotonic() < deadline, "no odometry from fixture")
            time.sleep(0.2)
        route = request(ADAPTER, "/health")["route_sha256"]
        direct = task("现在在哪里")
        if outage:
            require(check_idle() and feeder.is_alive(), "stationary fixture interrupted")
            return direct
        inferred = task("请帮我读一下当前里程计，告诉我此刻底盘的速度和朝向好吗？", route)
        require(check_idle() and feeder.is_alive(), "stationary fixture interrupted")
        return dict(local=direct, inferred=inferred, route_sha256=route)
    finally:
        stop.set()
        feeder.join()
        node.destroy_node()
        rclpy.try_shutdown()


def direct_identity(model, alias=None):
    target = alias or MODEL
    served, = request(model, "/v1/models")["data"]
    props = request(model, "/props")
    digest = LLAMACPP_DIGESTS.get(target)
    require(digest is not None, "unverified llamacpp model")
    require(served["id"] == props["model_alias"] == target
            and served["meta"]["n_ctx"] == 8192 and props["total_slots"] == 1
            and props["model_path"] == "/cache/models/blobs/sha256-" + digest, "unexpected loaded model")
    # The launcher verifies this file before exec. /v1/models alone reports a configured alias.
    return dict(gguf_sha256=digest, build=props["build_info"], quantization=served["meta"]["ftype"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--outage", action="store_true", help="model must already be stopped")
    args = parser.parse_args()
    model = isolated_model()
    require(not check_idle(), "another odometry publisher is active")
    require(request(AGENT, "/agent/health")["transport"] == "http_bridge", "wrong Core transport")
    if args.outage:
        error = request(ADAPTER, "/api/chat", {
            "model": MODEL, "messages": [{"role": "user", "content": "Test availability"}],
            "think": False, "stream": False,
        }, expected=502)
        require(error.get("error") == "model.upstream_unavailable" and error.get("event_id"),
                "missing failure receipt")
        print(json.dumps(dict(disconnected=error, local=exercise(outage=True)), sort_keys=True))
        return
    backend = os.environ.get("EDGE_ORIN_BACKEND", "auto")
    if backend == "auto":
        backend = ("llamacpp" if os.environ.get("EDGE_OLLAMA_NUM_CTX") == "8192"
                   and os.environ.get("EDGE_OLLAMA_NUM_THREAD") == "2"
                   and os.environ.get("EDGE_OLLAMA_KEEP_ALIVE") != "0" else "ollama")
    if backend == "llamacpp":
        identity = direct_identity(model)
    else:
        weights, = [m for m in request(model, "/api/tags")["models"] if m["name"] == MODEL]
        require(re.fullmatch("[0-9a-f]{64}", weights["digest"]), "weights missing")
        identity = dict(model_digest=weights["digest"], quantization=weights["details"]["quantization_level"])
    missing = request(ADAPTER, "/api/chat", {
        "model": "sdd191-absent-" + uuid.uuid4().hex,
        "messages": [{"role": "user", "content": "probe"}],
    }, expected=404)
    require(missing["error"] == "model.route_missing" and missing["event_id"], "missing route not rejected")
    result = exercise()
    require(result["inferred"]["backend"] == backend, "different route")
    if backend == "llamacpp":
        require(identity == direct_identity(model), "model changed")
    else:
        loaded, = [m for m in request(model, "/api/ps")["models"] if m["name"] == MODEL]
        require(loaded["digest"] == identity["model_digest"], "loaded model changed")
    time.sleep(3)
    stale = request(CORE, "/v1/odometry", expected=503)
    require(not check_idle() and stale["code"] == "tool.odom_stale", "stale odometry not rejected")
    result.update(sdd=192, environment="simulation", core_owner=None, odometry_source=TOPIC,
                  missing_route=missing["error"], missing_route_event_id=missing["event_id"],
                  stopped_fixture=stale["code"], **identity)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
