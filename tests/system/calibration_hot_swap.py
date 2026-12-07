"""Run one Station and two independent immutable compute releases on loopback, with no ROS devices."""
import argparse
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT/"calibration/station"
TASK = "field-calibration-fixture"
CAPS = {name: "calibration.method.four_hole_"+name for name in ("original", "updated")}


def request(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=15) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        return exc.code, json.load(exc)


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def ok(url, body=None):
    status, row = request(url, body)
    check(status == 200, (url, status, row))
    return row


def process_server(role, root, profile, owners, pipe, block, entered, done):
    # Each release imports its own bundle once. Nothing installs executable code in the station.
    methods = root/("original" if role=="station" else role)
    sys.path.insert(0,str(methods))
    os.environ.update(EDGE_AGENT_URL=owners, EDGE_MOTION_LOCK_URL=owners, EDGE_CALIBRATION_METHOD_DIR=str(methods))
    from calibration import board_provider
    from calibration.board_session import SessionHandler, Station
    from calibration.methods import selected
    if role=="station":
        station = Station(profile, root/"state", root/"services")
        handler = SessionHandler
        def dispatch(path, body):
            return station.poll(path.lstrip("/"), body)
    else:
        handler = board_provider.Handler
        def dispatch(path, body):
            action = body.get("action") if path=="/method" else path.lstrip("/")
            if action=="detect" and block.is_set():
                entered.set()
                if not done.wait(10):
                    raise ValueError("fixture provider wait expired")
            reply = board_provider.dispatch_compute(profile, SITE/"recognizers", path, body)
            with (root/(role+".jsonl")).open("a", encoding="utf8") as stream:
                stream.write(json.dumps({"action":action, "pid":os.getpid(), "path":path})+"\n")
            return reply
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.dispatch = dispatch
        if role=="station":
            server.station = station
        pipe.send((f"http://127.0.0.1:{server.server_port}", selected(profile).sha256, os.getpid()))
        pipe.close()
        server.serve_forever()


def run():
    from calibration.board_provider import encode_frame
    from edge_contracts.calibration_method import description_digest
    from four_hole_scene import K, POSES, cloud, render

    ctx = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory(prefix="calibration-swap-") as temp, ExitStack() as cleanup:
        root = Path(temp)
        registry = root/"services"
        registry.mkdir()
        profile = json.loads((SITE/"lingao-orin-nx-mobile.example.json").read_bytes())
        for key in ("front_placement","capture_navigation","extrinsics","view_tracking"):
            profile.pop(key, None)
        for role in CAPS:
            directory = root/role
            directory.mkdir()
            data = json.loads((SITE/"methods/four_hole_board.json").read_bytes())
            # Identical manifests, different executable bytes and a measurable release-specific result.
            data["entrypoints"]["score_view_geometry"] = "fixture_method:score"
            source = ("from calibration.circle_target import score_view_geometry\n"
                      "def score(planes):\n"
                      f"    return dict(score_view_geometry(planes), witness_release={role!r})\n")
            (directory/"fixture_method.py").write_text(source,encoding="utf8")
            (directory/"four_hole_board.json").write_text(json.dumps(data), encoding="utf8")

        operations, lock_calls = {}, []
        owner = dict(state="RUNNING", locked=False, unsettled_operations=0)
        rgb = render(*POSES[0])
        xyz = cloud(*POSES[0],"left").astype("float32")
        frame_id = profile["solver"]["camera_frame"]
        frame_num = 0

        class Owners(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, row):
                payload = json.dumps(row).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path=="/agent/tasks":
                    return self.reply({"state":owner["state"],"steps":list(operations.values()), "id":TASK})
                if path=="/lock-status":
                    return self.reply(dict(owner, task_id=owner.get("task_id", TASK) if owner["locked"] else None))
                self.send_error(404)

            def do_POST(self):
                nonlocal frame_num
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path=="/operator-lock":
                    check(body["task_id"]==TASK, "unexpected physical owner")
                    lock_calls.append(body["operation_id"])
                    owner["locked"] = True
                    owner["operation_id"] = body["operation_id"]
                    return self.reply(dict(owner, task_id=TASK))
                if self.path=="/snapshot":
                    frame_num += 1
                    stamp = 100_000_000_000+frame_num*250_000_000
                    frames = dict(camera=frame_id, **profile["solver"]["lidar_frames"])
                    frame = dict(rgb=rgb, k=K, clouds={"front":xyz}, stamp_ns=stamp,
                                 stamps_ns={key:stamp for key in (*frames, "info")}, frames=frames)
                    return self.reply({"archive":encode_frame(frame),"streams":{}})
                if self.path=="/live-frame":
                    return self.reply(dict(available=True,source="live_camera",frame_id=frame_id,
                                           camera_id=profile["camera"]["id"],robot_id=profile["robot_id"],
                                           environment=profile["environment"]))
                self.send_error(404)

        aux = cleanup.enter_context(ThreadingHTTPServer(("127.0.0.1",0), Owners))
        threading.Thread(target=aux.serve_forever,daemon=True).start()
        cleanup.callback(aux.shutdown)
        base = f"http://127.0.0.1:{aux.server_port}"

        def start(role):
            pipe, send = ctx.Pipe(duplex=False)
            block, entered, done = (ctx.Event() for _ in range(3))
            p = ctx.Process(target=process_server,args=(role,root,profile,base,send,block,entered,done))
            p.start()
            send.close()
            def stop():
                done.set()
                p.terminate()
                p.join(5)
                pipe.close()
            cleanup.callback(stop)
            check(pipe.poll(15), "startup "+role)
            url, sha, pid = pipe.recv()
            return dict(url=url,sha=sha,pid=pid,process=p,block=block,entered=entered,done=done)

        def manifest(name, capability, endpoint, *, draining=False):
            row = dict(schema_version=1,id=name,version="1",provides=[capability],requires=[],endpoint=endpoint)
            if draining:
                row["draining"] = True
            tmp = registry/(name+".tmp")
            tmp.write_text(json.dumps(row), encoding="utf8")
            dest = registry/(name+".json")
            tmp.replace(dest)
            return dest

        a = start("original")
        def publish(role, provider, draining=False):
            return manifest("board.method."+role, CAPS[role], provider["url"]+"/method",draining=draining)
        publish("original",a)
        manifest("fixture.frame","calibration.synced_frame",base+"/snapshot")
        manifest("fixture.preview","calibration.live_rgb_preview",base+"/live-frame")
        manifest("fixture.detector","perception.target_detection",a["url"]+"/detect")
        manifest("fixture.measure","calibration.board_plane_measurement",a["url"]+"/measure-board")
        station = start("station")
        url = station["url"]
        def run_step(number, kind, wait=True):
            op = TASK+f"/step/{number}"
            args = {"target":"four_hole_board"} if kind=="observe" else {}
            operations[op] = dict(operation_id=op, args=args, version="1",
                                  tool={"observe":"observe_target","record":"record_board_sample"}[kind],
                                  feedback={"goal":{"tool":"verify_sensor_extrinsics"}})
            body = dict(operation_id=op,version="1",arguments=args,trace={"task_id":TASK,"parent_event_id":op+"/intent"})
            deadline = time.monotonic()+50
            while True:
                status, reply = request(url+"/"+kind,body)
                if status!=200 or reply["state"]!="RUNNING" or not wait:
                    return status, reply
                check(time.monotonic()<deadline, ("timeout",kind,op))
                time.sleep(.12)

        def upgrade(role, suffix):
            preview = ok(url+"/method-upgrade?"+urlencode({"task_id":TASK, "method_service":CAPS[role]}))
            keys = ("task_id","old_method_sha256","new_method_sha256","old_profile_sha256","new_profile_sha256",
                    "method_service","expected_binding")
            return {**{k:preview[k] for k in keys}, "operation_id":TASK+"/method-upgrade/"+suffix,
                    "confirmed":True, "acquire_maintenance_lock":True,"reason":"isolated acceptance "+suffix}

        def calls(role, action):
            file = root/(role+".jsonl")
            return sum(json.loads(line)["action"]==action for line in file.read_text().splitlines()) if file.exists() else 0

        def ledger():
            return json.loads((root/"state/sessions.json").read_bytes())

        status, recorded = run_step(1,"record")
        check(status==200 and recorded.get("evidence",{}).get("accepted_poses")==1, recorded)
        old = ledger()["tasks"][TASK]
        archive = old["poses"][0]["sha256"]
        folder = root/"state/captures"/TASK
        manifest_file = folder/(archive+".json")
        raw = json.loads(manifest_file.read_bytes())
        check(raw["method_sha256"]==a["sha"] and len(raw["measurement_windows"])==2, raw.keys())
        media = [manifest_file, *(folder/(f["sha256"]+".npz") for f in raw["frames"])]
        check(all(hashlib.sha256(f.read_bytes()).hexdigest()==f.stem for f in media), "source archive digest")
        b = start("updated")
        active_manifest = publish("updated",b)
        check(len({a["pid"],b["pid"],station["pid"]})==3 and a["sha"]!=b["sha"], "release instances")
        source_hashes, descriptions = {}, {}
        for name, provider in (("original",a), ("updated",b)):
            advertised = ok(provider["url"]+"/method",dict(schema_version=1, action="describe", arguments={}))
            descriptions[name] = advertised["result"]
            declared = advertised["result"]["source_modules"]["fixture_method"]
            source_hashes[name] = hashlib.sha256((root/name/"fixture_method.py").read_bytes()).hexdigest()
            check(declared==source_hashes[name] and advertised["method_sha256"]==provider["sha"], advertised)
            planes = [{"center_m":[x, 0., 1.], "normal":[0., 0., 1.], "offset_m":1.} for x in (0., .5)]
            score = ok(provider["url"]+"/method",dict(schema_version=1,action="score_view_geometry",
                       method_sha256=provider["sha"],expected_description_sha256=description_digest(descriptions[name]),
                       arguments={"planes":planes}))
            check(score["result"]["witness_release"]==name, score)
        req = upgrade("updated","forward")
        check(req["new_method_sha256"]==b["sha"] and req["old_method_sha256"]==a["sha"], req)
        check(calls("updated","describe")>0 and ledger()["tasks"][TASK]==old,"installation mutated task")
        current = descriptions["updated"]
        bad_source = request(b["url"]+"/method",dict(schema_version=1,action="detect",method_sha256="0"*64,
                             expected_description_sha256=description_digest(current),arguments={}))
        check(bad_source==(422,{"error":"calibration_algorithm_binding_changed"}),bad_source)
        sources = {**current["source_modules"], "calibration.view_planner":"0"*64}
        stale = description_digest(dict(current, source_modules=sources))
        bad_release = request(b["url"]+"/method",dict(schema_version=1,action="score_view_geometry",
                              method_sha256=b["sha"],expected_description_sha256=stale,arguments={"planes":planes}))
        check(bad_release==(422,{"error":"calibration_provider_release_identity_changed"})
              and calls("updated","score_view_geometry")==1, bad_release)
        owner["state"]="PAUSED"
        wrong_sha = request(url+"/method-upgrade", dict(req,new_method_sha256="0"*64))
        check(wrong_sha==(422,{"error":"method_upgrade_source_identity_changed"}) and not lock_calls, wrong_sha)
        check(request(url+"/method-upgrade", dict(req,expected_binding="0"*64))[0]!=200 and not lock_calls,
              "wrong registry binding touched maintenance lock")
        owner["unsettled_operations"] = 1
        check(request(url+"/method-upgrade",req)[0]!=200 and not lock_calls, "unsettled chassis admitted")
        owner.update(unsettled_operations=0, locked=True, task_id="another-task")
        check(request(url+"/method-upgrade",req)[0]!=200 and not lock_calls, "foreign lock admitted")
        owner.update(locked=False, task_id=TASK)
        owner["state"]="RUNNING"
        a["block"].set()
        check(run_step(2,"observe",False)[1]["state"]=="RUNNING" and a["entered"].wait(8),"legacy call not admitted")
        owner["state"]="PAUSED"
        inflight = request(url+"/method-upgrade",req)
        check(inflight==(422,{"error":"method_upgrade_requires_idle_locked_task"}) and not lock_calls, inflight)
        a["done"].set()
        owner["state"]="RUNNING"
        check(run_step(2,"observe")[1]["state"]=="SUCCEEDED" and not calls("updated","detect"),"old task redirected")
        owner["state"]="PAUSED"
        ack = ok(url+"/method-upgrade",req)
        check(ack["archived_pose_count"]==1 and ack["accepted_poses"]==0 and lock_calls, ack)
        num_locks = len(lock_calls)
        check(ok(url+"/method-upgrade",req)==ack and len(lock_calls)==num_locks,"upgrade replay repeated lock")
        check(request(url+"/method-upgrade",dict(req,reason="different"))[0]!=200,"same operation with different input")
        state = ledger()
        check(state["tasks"][TASK]["poses"]==[] and state["method_upgrades"][req["operation_id"]]["archived_task"]["poses"]==old["poses"],
              "sample ownership changed")
        check(state["ops"][TASK+"/step/1"]["evidence"]==recorded["evidence"], "original receipt changed")
        check(all(hashlib.sha256(f.read_bytes()).hexdigest()==f.stem for f in media), "old raw evidence changed")
        owner["state"]="RUNNING"
        b["block"].set()
        check(run_step(3,"observe",False)[1]["state"]=="RUNNING" and b["entered"].wait(8),"new provider not reached")
        publish("updated",b,draining=True)
        b["done"].set()
        admitted = run_step(3,"observe")[1]
        check(admitted["state"]=="SUCCEEDED","draining interrupted admitted operation")
        check(run_step(3,"observe")[1]==admitted and calls("updated","detect")==1,"duplicate dispatch")
        def rejected(n, detections):
            code, row = run_step(n,"observe")
            check((code>=400 or row["state"]=="BLOCKED") and calls("updated","detect")==detections, (code,row))
            return row.get("detail") or row.get("error")
        draining = rejected(4,1)
        publish("updated",b)
        b["done"].clear()
        b["entered"].clear()
        check(run_step(5,"observe",False)[1]["state"]=="RUNNING" and b["entered"].wait(8),"in-flight provider call")
        manifest("board.method.updated",CAPS["updated"],b["url"]+"/different-release")
        b["done"].set()
        rebound = rejected(5,2)
        active_manifest.unlink()
        removed = rejected(6,2)
        check("draining" in draining and "binding" in rebound and "0 installed providers" in removed,
              (draining,rebound,removed))
        check(ok(url+"/live-frame")["available"],"unrelated camera service stopped")
        owner["state"]="PAUSED"
        undo = upgrade("original","rollback")
        rolled = ok(url+"/method-upgrade",undo)
        check(rolled["new_method_sha256"]==a["sha"] and rolled["accepted_poses"]==0
              and rolled["calibration_epoch"]!=ack["calibration_epoch"],rolled)
        owner["state"]="RUNNING"
        previous = calls("original","detect")
        check(run_step(7,"observe")[1]["state"]=="SUCCEEDED" and calls("original","detect")==previous+1,
              "rollback did not reach the original process")
        check(all(p["process"].is_alive() and p["process"].pid==p["pid"] for p in (station,a,b)), "process replaced")
        return dict(passed=True,scope="loopback processes, synthetic images, clouds, task and chassis-lock owner",
                    station_pid=station["pid"],provider_pids=[a["pid"],b["pid"]],fixture_source_sha256=source_hashes,
                    method_sha256=[a["sha"],b["sha"]], archived_samples=ack["archived_pose_count"],
                    archived_sample_sha256=archive,archived_media_verified=len(media),new_epoch_samples=ack["accepted_poses"],
                    admission_errors=dict(wrong_method=wrong_sha[1]["error"],wrong_auxiliary_source=bad_release[1]["error"],
                                          inflight_upgrade=inflight[1]["error"],
                                          draining=draining,inflight_binding_changed=rebound,removed=removed),
                    preview_after_withdrawal=True,
                    maintenance_lock_requests=lock_calls,forward_epoch=ack["calibration_epoch"],
                    rollback_epoch=rolled["calibration_epoch"],updated_detection_calls=calls("updated","detect"))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = run()
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with args.out.open("x", encoding="utf8") as stream:
            stream.write(output+"\n")
    print(output)
