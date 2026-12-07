"""Loopback service for stationary public-area observations and registered landmark proposals."""
import argparse
import base64
from collections import deque
from hashlib import sha256
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import math
import os
import re
from pathlib import Path
from threading import Lock,Thread
import time
from urllib import request as http

try:
    from exploration.public_scope import IDENTITY,NS,TTL,VERSION,View,check_request,classify,digest
except ImportError:  # Host unit tests without OpenCV/NumPy still exercise pure HTTP model receipt validation.
    VERSION = "1.0.2"
    NS = 10**9
    TTL = 90 * NS
    IDENTITY = ("task_id","robot_id","calibration_id","frame","epoch_ns","pose_source","map_source")
    View = check_request = classify = None

    def digest(value):
        return sha256(json.dumps(value,allow_nan=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def accepted_scope_models(configured=None) -> set[str]:
    raw = configured if configured is not None else os.getenv("EDGE_PUBLIC_SCOPE_MODELS", "deepseek-flash")
    if isinstance(raw, (set, list, tuple)):
        models = {str(m).strip() for m in raw if str(m).strip()}
    else:
        models = {item.strip() for item in str(raw).split(",") if item.strip()}
    return models or {"deepseek-flash"}


def infer(endpoint,capture,*,accepted_models=None):
    allowed = accepted_scope_models(accepted_models)
    body = dict(schema_version=1,capture_sha256=digest(capture.metadata),image_sha256=capture.metadata["image_sha256"],
                jpeg_b64=base64.b64encode(capture.jpeg).decode("ascii"))
    req = http.Request(endpoint,json.dumps(body).encode(),{"Content-Type":"application/json"})
    with http.build_opener(http.ProxyHandler({}),NoRedirect()).open(req,timeout=45) as response:
        raw = response.read(32769)
    if len(raw) > 32768:
        raise ValueError("visual_reply_size")
    result = json.loads(raw)
    receipt = result["adapter"]
    model_name = result.get("model")
    if (not isinstance(model_name, str) or model_name not in allowed or result.get("done_reason") != "stop" or
            receipt.get("upstream_model") != model_name or receipt.get("role_version") != "1.0.0"
            or len(receipt.get("source_sha256","")) != 64 or not all(receipt.get(k) for k in ("event_id","call_id","route_sha256"))):
        raise ValueError("visual_model_receipt_invalid")
    return result["observation"],receipt


def source_sha():
    paths = [Path(__file__).with_name(name) for name in ("public_scope.py","public_scope_ros.py","public_scope_service.py")]
    return sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()


class Station:
    def __init__(self,observer,model,source,evidence_dir=None):
        self.observer,self.model,self.source = observer,model,source
        self.views,self.calls,self.semantics = deque(maxlen=10),deque(maxlen=32),deque(maxlen=256)
        self.lock = Lock()
        self.running,self.completed,self.failure,self.last_clock = False,None,None,0
        self.evidence_dir = Path(evidence_dir)/"public-scope-v1" if evidence_dir is not None else None
        if self.evidence_dir:
            self.evidence_dir.mkdir(parents=True,exist_ok=True)

    def work(self,key,make_capture):
        try:
            capture = make_capture()
            prediction,receipt = self.model(capture)
            view = View(capture,prediction,receipt)
            capture.jpeg = b""
            with self.lock:
                self.completed = key,view
                self.failure = None
        except Exception:
            with self.lock:
                self.failure = (key,time.monotonic())
        finally:
            with self.lock:
                self.running = False

    def scope(self,body):
        check_request(body)
        def reply(decision,reason,now,refs=(),expires=None,boundary=None):
            observed_boundary = boundary or {}
            proof = dict(service=VERSION,source=self.source,request=body,decision=decision,reason=reason,views=list(refs),**observed_boundary)
            ref = digest(proof)
            if self.evidence_dir and refs:
                try:
                    with (self.evidence_dir/(ref+".tmp")).open("w",encoding="utf-8") as fp:
                        json.dump(proof,fp,sort_keys=True,allow_nan=False)
                    os.replace(self.evidence_dir/(ref+".tmp"),self.evidence_dir/(ref+".json"))
                    owned = (p for p in self.evidence_dir.glob("*.json") if re.fullmatch("[0-9a-f]{64}",p.stem) and not p.is_symlink())
                    files = sorted(owned,key=lambda p:p.stat().st_mtime)
                    for expired in files[:-256]:
                        expired.unlink()
                except OSError:
                    return dict(**body,decision="unknown",reason="scope_evidence_unavailable",evidence_ref=ref,
                                valid_until_ns=now+NS,service_version=VERSION,source_sha256=self.source)
            return dict(**body,decision=decision,reason=reason,service_version=VERSION,source_sha256=self.source,**observed_boundary,
                        evidence_ref=ref,
                        valid_until_ns=min(now+45*NS,expires) if expires is not None else now+2*NS)
        try:
            snap = self.observer.snapshot(body)
        except (TypeError,ValueError,KeyError,IndexError) as error:
            return reply("unknown",str(error)[:120],time.time_ns())
        now,pose = snap["now"],snap["pose"]
        key = tuple(body[k] for k in IDENTITY)+(digest(snap["gids"]),)
        with self.lock:
            if now < self.last_clock:
                self.views.clear()
                self.semantics.clear()
                self.completed = None
            self.last_clock = now
            if self.completed:
                finished,view = self.completed
                self.completed = None
                if finished == key and 0 <= now-view.capture.stamp < TTL and view.capture.stamp >= body["epoch_ns"]:
                    self.views.append((key,view))
                    for place in view.places:
                        image = view.capture.metadata["image_sha256"]
                        if not any(k == key and label == place["label"] and sha == image for k,label,sha,_ in self.semantics):
                            self.semantics.append((key,place["label"],image,place["pose"][:2]))
                            self.observer.publish(place)
            views = [v for k,v in self.views if k == key and 0 <= now-v.capture.stamp < TTL]
            current = []
            for v in reversed(views):
                sig = v.capture.signature
                if (math.dist(v.capture.pose[:2],pose[:2]) < 1.3 and math.cos(v.capture.pose[2]-pose[2]) > .961
                        and sum(abs(x-y) for x,y in zip(sig,snap["signature"]))/len(sig) < 20):
                    current.append(v)
            if self.failure and self.failure[0] == key and time.monotonic()-self.failure[1] < 12:
                return reply("unknown","visual_model_unavailable",now)
            if current:
                boundary = {}
                if current[0].scene == "public":
                    decision,reason = classify(body,views,boundary)
                else:
                    decision,reason = "unknown","current_public_context_unconfirmed"
                distance = math.dist(current[0].capture.pose[:2],pose[:2])
                new_view = distance >= .20 or math.cos(current[0].capture.pose[2]-pose[2]) < .990
                # A second baseline for newly seen places, then use the overlapping registered corridor until it ends.
                second = distance >= .65 and any(not any(k == key and name == place["label"] and
                    math.dist(point,place["pose"][:2]) >= .18 for k,name,_,point in self.semantics)
                    for place in current[0].places)
                if not (new_view and reason == "outside_observed_public_floor" or decision == "public" and second):
                    refs = [dict(view=v.evidence,model=v.receipt,registered_capture=v.capture.metadata,scene=v.scene,
                                 door_lines=[(a.tolist(),b.tolist(),kind) for a,b,kind in v.lines]) for v in views]
                    return reply(decision,reason,now,refs,min(v.capture.stamp+TTL for v in views),boundary)
            if not self.running:
                monotonic = time.monotonic()
                if (self.calls and monotonic-self.calls[-1] < 3 or
                        sum(t >= monotonic-300 for t in self.calls) >= 30):
                    return reply("unknown","vision_rate_limited",now)
                self.running = True
                self.calls.append(monotonic)
                Thread(target=self.work,args=(key,snap["capture"]),daemon=True).start()
            return reply("unknown","visual_observation_pending",now)


class Handler(BaseHTTPRequestHandler):
    def result(self,code,data):
        raw = json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()
        self.send_response(code)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/health":
            return self.result(404,{"error":"not_found"})
        station = self.server.station
        self.result(200,dict(version=VERSION,source_sha256=station.source,pending=station.running,
                             cached=len(station.views),model_failures=bool(station.failure)))

    def do_POST(self):
        if self.path != "/scope":
            return self.result(404,{"error":"not_found"})
        try:
            self.connection.settimeout(2)
            count = int(self.headers["Content-Length"])
            if not 1 <= count <= 8192 or self.headers.get("Transfer-Encoding"):
                raise ValueError("invalid_scope_request")
            body = json.loads(self.rfile.read(count))
            self.result(200,self.server.station.scope(body))
        except (KeyError,ValueError,TypeError,RecursionError):
            self.result(400,{"error":"invalid_scope_request"})

    def log_message(self,*args):
        pass


def main():
    import rclpy
    from rclpy.node import Node
    from exploration.public_scope_ros import Observer,registration
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("camera-owner","perception-owner","wheel-owner","receipt","urdf","urdf-sha256"):
        p.add_argument("--"+flag,required=True)
    p.add_argument("--scan-owner")
    p.add_argument("--scan-frame",default="laser_link")
    p.add_argument("--scan-origin-x",type=float,default=.08)
    for flag,val in dict(frame="explore_odom",color="/camera/camera/color/image_raw",depth="/camera/camera/aligned_depth_to_color/image_raw",
                         info="/camera/camera/color/camera_info",pose="/edge/perception/pose",map="/edge/perception/map",
                         wheel="/lingao/odom",scan="/scan",semantic="/edge/semantic/observation").items():
        p.add_argument("--"+flag,default=val)
    p.add_argument("--model-port",type=int,default=8134)
    p.add_argument("--port",type=int,default=8166)
    p.add_argument("--evidence-dir",required=True)
    args = p.parse_args()
    reg = registration(args.receipt,args.urdf,args.urdf_sha256)
    rclpy.init()
    node = Node("edge_public_scope",enable_rosout=False,start_parameter_services=False)
    observer = Observer(node,args,reg)
    endpoint = "http://127.0.0.1:"+str(args.model_port)+"/api/vision/indoor-scope"
    with ThreadingHTTPServer(("127.0.0.1",args.port),Handler) as server:
        server.station = Station(observer,lambda capture:infer(endpoint,capture),source_sha(),args.evidence_dir)
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            rclpy.spin(node)
        finally:
            server.shutdown()
            node.destroy_node()
            rclpy.shutdown()


if __name__ == "__main__":
    main()
