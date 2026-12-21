"""Ordinary Agent + v1 adapter + an independent witness. Only loopback, temporary simulation data."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from navigation.mission.runtime import installed
from tests.system.sdd181_station import INSPECT, DELIVER, TAUGHT, Station, check
from tests.system.sdd183_study import install_fixture

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
import service


def serve(stack, server):
    stack.callback(server.server_close)
    worker = Thread(target=server.serve_forever, args=(.02,), daemon=True)
    worker.start()
    stack.callback(worker.join, 3)
    stack.callback(server.shutdown)
    return server.server_port


def run(text, station, *, learned=False, witness=True, isolate=None):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (root/"runtime").mkdir()
        (root/"approval").mkdir()
        skill = install_fixture(root/"approval") if learned else None
        env = dict(EDGE_PLUGIN_DIR=str(root), EDGE_CONTRACT_DIR=str(root), EDGE_TRACE_CONTENT="redacted",
                   EDGE_SKILL_DIR=str(ROOT/"plugins"/"skills"), EDGE_SKILL_WORKFLOWS="1")
        if skill:
            env.update(EDGE_MISSION_SKILL=str(skill[0]), EDGE_MISSION_SKILL_SHA256=skill[1])
        stack.enter_context(patch.dict(os.environ, env))
        for key in list(os.environ):
            if key not in env and key.startswith("EDGE_"):
                del os.environ[key]
        provider, _ = stack.enter_context(installed(station, root, root/"site.db", skill=skill))
        if isolate:
            stack.enter_context(patch.object(provider, "reply", isolate(provider)))
        if not witness:
            (root/"runtime"/"trek.mission-witness.json").unlink()
        journal = service.open_journal(root)
        stack.callback(journal.owner.close)
        stack.callback(journal.db.close)
        server = ThreadingHTTPServer(("127.0.0.1",0),service.Handler)
        server.journal = journal
        addr = f"http://127.0.0.1:{serve(stack,server)}/agent/tasks"
        stop = Event()
        for planner, verification in ((True,False),(False,False),(False,True)):
            thread = Thread(target=service.worker, args=(journal,service._BaseRobot(),planner,verification,
                            lambda: not stop.is_set()),daemon=True)
            thread.start()
            stack.callback(thread.join,5)
        stack.callback(stop.set)
        opener = build_opener(ProxyHandler({}))
        body = json.dumps({"id":"shift", "text":text}).encode()
        with opener.open(Request(addr,data=body,headers={"Content-Type":"application/json"}),timeout=5) as reply:
            check(reply.status == 202, "submit")
        deadline = monotonic()+25
        while True:
            with opener.open(addr+"?id=shift",timeout=5) as reply:
                result = json.load(reply)
            if result["state"] in ("BLOCKED","RECOVERY_REQUIRED","CANCELED","SUCCEEDED"):
                break
            if monotonic() >= deadline:
                raise TimeoutError((result["state"],result["detail"]))
            sleep(.04)
        return dict(text=text, state=result["state"], detail=result["detail"], llm_calls=result["llm_calls"],
                    events=[e["kind"] for e in result["events"]],
                    steps=[dict(operation=s.get("operation_id"),status=s["status"],
                                checks=[d["verdict"] for d in s["verification"].get("decisions",[])],
                                candidate=s.get("evidence")) for s in result["steps"]],
                    station_checks=station.checks)


def exercise(home=None):
    factory = None
    shipment = DELIVER
    if home:
        sys.path.insert(0,str(home/"lib"))
        from tests.system.sdd182_physics import Mobile, assets
        assets(home)
        factory = lambda: Mobile(home,.020,"改送到实验室")
        shipment = DELIVER.replace("蓝色工具箱","试件")
    station = Station(loss=True,mobile=factory)
    text = TAUGHT.rstrip("。")+"；然后"+shipment
    accepted = run(text,station,learned=True)
    check(accepted["state"]=="SUCCEEDED", str(accepted))
    check(accepted["station_checks"]==["shift/step/1","shift/step/2"], "wrong_sequence")
    a,b = (row[3] for row in station.records.values())
    check(len(a.queries)==1 and a.charges>=2 and len(b.receipts)>0, "missing_recovery")
    negative = run(INSPECT.rstrip("。")+"；然后"+shipment,Station(reject=True,mobile=factory))
    check(negative["state"]=="BLOCKED" and len(negative["station_checks"])==1
          and negative["steps"][1]["operation"] is None, "continued_after_rejection")
    return dict(accepted=accepted, rejected=negative, sensor_events=a.events, original_queries=a.queries,
                floor_charges=a.charges, floor_effects=len(a.effects), mobile_effects=len(b.receipts),
                mobile_physics=bool(home), mobile_frames=sum(len(row["frames"]) for row in b.history) if home else 0)


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--assets",type=Path)
    ap.add_argument("--out",type=Path)
    args=ap.parse_args()
    output=exercise(args.assets)
    if args.out:
        args.out.parent.mkdir(exist_ok=True,parents=True)
        with args.out.open("x",encoding="utf-8") as handle:
            json.dump(output,handle,ensure_ascii=False,indent=2)
    print(output["accepted"]["state"],output["rejected"]["state"],output["mobile_frames"])
