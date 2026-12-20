"""Exercise the real loopback decision service with a simulated site. No ROS commands."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from edge_contracts.live_mission import SERVICE
from edge_contracts.service_directory import ServiceSnapshot
from navigation.open_floor.journal import Journal
from .world import World, ORDER, check, digest, graph, wire


class SiteClient:
    def __init__(self, root):
        self.root = Path(root)
        self.db = self.root/"tasks.db"
        self.server = None

    def open(self, port=0):
        self.server = subprocess.Popen([sys.executable, "-B", "-m", "navigation.open_floor.live_provider",
                                        "--directory", self.root, "--db", self.db, "--port", str(port)],
                                       stdout=subprocess.PIPE)
        self.entry = json.loads(self.server.stdout.readline())
        self.port = urlsplit(self.entry["endpoint"]).port
        self.publish(False)
        self.binding = ServiceSnapshot(self.root).pin(SERVICE)["binding"]

    def publish(self, draining):
        (self.root/(self.entry["id"]+".json")).write_bytes(wire(dict(self.entry, draining=draining)))

    def close(self):
        if self.server:
            self.server.kill()
            self.server.wait(timeout=10)
            self.server.stdout.close()
            self.server = None

    def send(self, kind, rid, *, status=200, **data):
        req = dict(kind=kind, request_id=rid, task_id="live", trace_id="t", binding=self.binding)
        req.update(data)
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=10)) as client:
            client.request("POST", "/live", wire(req), {"Content-Type": "application/json"})
            response = client.getresponse()
            check(response.status == status, f"{kind} HTTP {response.status} expected {status}")
            if status == 200:
                return json.loads(response.read())


def exercise(root, emit=print):
    with closing(SiteClient(root)) as api:
        api.open()
        pinned = api.binding
        w = World(graph(174901), "live", 174901, "located")
        emit(ORDER)
        current = api.send("start", "init", text=ORDER, site=w.site)["summary"]
        api.send("start", "other", text=ORDER, task_id="other", trace_id="t2", site=w.site)
        api.send("read", "bad", trace_id="stranger", status=400)
        api.send("step", "invalid", view=dict(w.view(0), complete=False), status=400)
        lookup, notes = None, []
        while True:
            frame, view = current["frame"], w.view(current["as_of"])
            step = api.send("step", f"s{frame}", view=view)
            c = step["command"]
            if not c:
                current = step["summary"]
                break
            if view["changes"]:
                emit(f"动作 {frame} 后收到变化通知 {view['changes']}")
                notes.append(view["changes"])
            w.admit(c, "t", pinned)
            edit = w.edit()
            if edit:
                emit(f"动作 {frame+1} 在途，{edit}")
                api.send("edit", f"e{frame}", text=edit, revision=current["revision"])
            receipt = w.apply()
            if not lookup and c["kind"] == "charge":
                api.close()
                api.open(api.port)
                check(api.binding == pinned, "replacement_binding")
                again = api.send("step", f"s{frame}", view=view)
                check(again["replayed"] and not again["command"], "duplicate_intent")
                api.publish(True)
                api.send("start", "denied", task_id="other2", text=ORDER, site=w.site, status=400)
                api.send("step", "denied", view=view, status=400)
                lookup = api.send("read", "outstanding")["summary"]["operation_id"]
                emit(f"充电后确认丢失，终止并重启决策进程。按原号 {lookup} 从站点读取充电回执。")
                receipt = w.effects[lookup]
                api.send("ack", "wrong", receipt=dict(receipt, stopped=False), status=400)
            current = api.send("ack", f"a{frame}", receipt=receipt)["summary"]
            if c["operation_id"] == lookup:
                check(api.send("ack", f"a{frame}", receipt=receipt)["replayed"], "ack_replay")
                api.publish(False)
        score = w.verdict(current["report"])
        check(score["delivered"] and lookup and len(notes) == 3, "incomplete_delivery")
        check(api.send("read", "other", task_id="other", trace_id="t2")["summary"]["frame"] == 0,
              "unrelated_task")
    with Journal(api.db) as journal:
        events = journal.events("live")
        check(len(events) == score["effects"]*2+score["edits"]+2, "event_count")
        check(len(journal.events("other")) == 1 and not journal.events("other2"), "extra_operation")
        check(all(b["parent_event_id"] == a["event_id"] for a,b in zip(events, events[1:])), "broken_chain")
    emit(f"站点核验通过。共 {score['effects']} 次动作，{score['charges']} 次充电，"
         f"{score['verified']} 次异常复核，当前应交 {score['required']} 项。")
    return dict(score=score, lookup=lookup, changes=notes, report=current["report"],
                journal_count=len(events), journal_sha256=digest(events)), events


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        result, log = exercise(tmp)
        if len(sys.argv) == 2:
            dest = Path(sys.argv[1])
            dest.mkdir(parents=True, exist_ok=False)
            (dest/"report.json").write_bytes(wire(result))
            (dest/"events.json").write_bytes(wire(log))
