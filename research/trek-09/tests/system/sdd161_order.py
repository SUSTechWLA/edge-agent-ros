"""SDD-161. Standalone station and evaluator. No ROS or site configuration."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import gzip
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.parse import urlsplit
from uuid import uuid4

from edge_contracts.service_directory import ServiceSnapshot
from exploration.survey_providers import Handler, SurveyProviderHTTP, build_provider_endpoints
from navigation.open_floor import PLUGIN, SERVICE
from navigation.open_floor.journal import Journal
from tests.system.sdd161_world import World, SCENES
from tests.system.sdd161_review import (ORDER, EDITS, ROOT, plan, review, encode, require,
                                        digest, summarize, sources)


@contextmanager
def exploration(path):
    endpoints = build_provider_endpoints(path, role="frontier")
    with SurveyProviderHTTP(("127.0.0.1", 0), endpoints, Handler) as server:
        descriptor = dict(schema_version=1, id="test.frontier", provides=["exploration.frontier"],
                          requires=[], version="1.0.0", endpoint=f"http://127.0.0.1:{server.server_port}/frontier")
        (path/"test.frontier.json").write_bytes(encode(descriptor))
        thread = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


class Station:
    def __init__(self, root, task, trace):
        self.directory, self.db = root/"services", root/"mission.sqlite"
        self.directory.mkdir()
        self.task, self.trace = task, trace
        self.worker, self.port = None, 0

    def launch(self):
        self.worker = subprocess.Popen(
            [sys.executable, "-B", "-E", "-s", "-m", "navigation.open_floor.provider",
             "--directory", str(self.directory), "--db", str(self.db), "--port", str(self.port)],
            stdout=subprocess.PIPE, cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        manifest = json.loads(self.worker.stdout.readline())
        target = self.directory/(PLUGIN+".json")
        if self.port:
            require(json.loads(target.read_bytes()) == manifest, "provider_changed")
        else:
            target.write_bytes(encode(manifest))
            self.port = urlsplit(manifest["endpoint"]).port
            self.binding = ServiceSnapshot(self.directory).pin(SERVICE)["binding"]

    def stop(self):
        if self.worker:
            if self.worker.poll() is None:
                self.worker.kill()
            code = self.worker.wait(timeout=5)
            self.worker.stdout.close()
            self.worker = None
            return code

    def call(self, kind, key, **body):
        data = dict(task_id=self.task, trace_id=self.trace, binding=self.binding,
                    kind=kind, request_id=key, **body)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=6.)
        try:
            connection.request("POST", "/floor", encode(data), {"Content-Type":"application/json"})
            response = connection.getresponse()
            require(response.status == 200, f"{kind} {key} HTTP {response.status}")
            return json.loads(response.read())
        finally:
            connection.close()


def run_one(scene, mode, fault):
    world = World(scene)
    protocol = plan(scene, mode, fault, uuid4().hex)
    task = protocol["tasks"][0]["task_id"]
    trace = "trace-"+task
    run = dict(scene=scene, mode=mode, fault=fault, task_id=task, trace_id=trace,
               plan_sha256=digest(protocol), records=[], edits=[], timeline=[], checkpoint=None)
    with TemporaryDirectory(prefix="trek-161-") as root:
        station = Station(Path(root), task, trace)
        with exploration(station.directory):
            try:
                station.launch()
                run["binding"] = station.binding
                start = time.perf_counter_ns()

                def now():
                    return (time.perf_counter_ns()-start)//1000

                call = station.call
                run["start"] = call("start", "start", text=ORDER)
                for i in range(2049):
                    require(now() < 120_000_000, "timeout")
                    observation = world.observe()
                    key = f"step-{i}"
                    response = call("step", key, observation=observation)
                    cmd = response["command"]
                    if cmd is None:
                        require(response["summary"]["status"] == "RETURNED", str(response))
                        run.update(final_observation=observation, report=response["summary"]["report"],
                                   elapsed_us=now())
                        break
                    world.accept(cmd)
                    issued = now()
                    if not i and mode == "edited":
                        for request, rev, message, _, _, _ in EDITS:
                            t0 = now()
                            reply = call("dialogue", request, revision=rev, text=message)
                            run["edits"].append(dict(request_id=request, revision=rev, text=message,
                                                     reply=reply, sent_us=t0, answered_us=now()))
                    receipt = world.finish()
                    done = now()
                    if cmd["kind"] == "charge" and not run["checkpoint"]:
                        window = dict(before=call("read", "prior")["summary"], effect=receipt["event_id"])
                        if fault:
                            require(station.worker.poll() is None, "provider_missing_before_restart")
                            window["exit_code"] = station.stop()
                            station.launch()
                            window["reloaded"] = call("read", "restored")["summary"]
                            window["duplicate_step"] = call("step", key, observation=observation)
                            # The station owns the durable effect. Do not call execute again.
                            op = window["reloaded"]["operation_id"]
                            receipt = world.query(op)
                            require(receipt is not None, "unknown_effect")
                            window["query"] = dict(operation_id=op, event_id=receipt["event_id"])
                        run["checkpoint"] = window
                    confirmed = call("ack", f"ack-{i}", receipt=receipt)
                    run["records"].append(dict(observation=observation, command=cmd, receipt=receipt))
                    run["timeline"].append([issued, done, now()])
                    if run["checkpoint"] and "settled" not in run["checkpoint"]:
                        run["checkpoint"]["settled"] = confirmed["summary"]
                else:
                    raise ValueError("step_budget")
            finally:
                station.stop()
        with Journal(station.db) as log:
            # Only the offline test exports a copy after the writer exits.
            run["events"] = log.events(task)
            run["acceptances"] = world.acceptances
            run["queries"] = world.queries
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--create", type=Path)
    group.add_argument("--review", type=Path)
    args = parser.parse_args()
    dest = args.create or args.review
    if args.create:
        dest.mkdir(parents=True, exist_ok=False)
        (dest/"sources.json").write_bytes(encode(sources()))
    identity = json.loads((dest/"sources.json").read_bytes())
    require(identity == sources(), "source_or_fixture_drift")
    rows = []
    for scene in SCENES:
        for mode in ("original", "edited"):
            for fault in (False, True):
                path = dest/(f"{scene}-{mode}-"+("restart" if fault else "steady")+".json.gz")
                if args.create:
                    run = run_one(scene, mode, fault)
                    path.write_bytes(gzip.compress(encode(run), compresslevel=5, mtime=0))
                run = json.loads(gzip.decompress(path.read_bytes()))
                require((run["scene"], run["mode"], run["fault"]) == (scene, mode, fault), "wrong_condition")
                row = review(run)
                rows.append(row)
                print(path.name, row["frames"], row["elapsed_ms"], "ms", flush=True)
    result = summarize(rows)
    target = dest/"summary.json"
    if args.create:
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    else:
        require(encode(result) == encode(json.loads(target.read_bytes())), "summary_mismatch")
    print(json.dumps(result["totals"], ensure_ascii=False))


if __name__ == "__main__":
    main()
