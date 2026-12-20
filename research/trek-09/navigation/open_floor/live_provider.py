"""SDD-174. Optional, locally registered, non-actuating decision service."""
import argparse
import json
from pathlib import Path
import sqlite3

from edge_contracts.live_mission import PLUGIN, SERVICE, STATE_VERSION, VERSION, name, require
from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from navigation.verifier_http import Server

from . import live_policy as policy
from .journal import Journal

_FIELDS = {"start": {"site", "text"}, "edit": {"text", "revision"},
           "step": {"view"}, "ack": {"receipt"}, "read": set()}
_IDS = {"task_id", "trace_id", "binding", "request_id", "kind"}


def summary(s):
    cmd = s["pending"]
    return dict(revision=s["revision"], frame=s["frame"], as_of=s["cursor"],
                operation_id=cmd["operation_id"] if cmd else None, here=s["here"],
                pending_sites=len(s["dirty"]), observed_sites=len(s["graph"]),
                sweeps=s["sweeps"], fallback_scans=s["fallbacks"], report=s["report"])


class Provider:
    path = "/live"

    def __init__(self, directory, journal):
        self.directory, self.journal = Path(directory), journal
        self.manifest = None

    def descriptor(self, port):
        self.manifest = dict(schema_version=1, id=PLUGIN, version=VERSION, provides=[SERVICE],
                             requires=[], endpoint=f"http://127.0.0.1:{port}{self.path}", draining=False)
        return dict(self.manifest)

    def pin(self, kind, binding):
        registry = ServiceSnapshot(self.directory, observing=True)
        current = registry.pin(SERVICE, binding if kind in ("ack", "read") else None)
        require(current["binding"] == binding and current["plugin_id"] == PLUGIN and
                dict(registry.entries[PLUGIN], draining=False) == self.manifest, "binding_unavailable")

    def reply(self, data):
        try:
            return self.process(data)
        except (PluginUnavailable, sqlite3.Error, OSError) as exc:
            raise ValueError("live_unavailable") from exc

    def process(self, data):
        kind, task, trace, binding = (data[k] for k in ("kind", "task_id", "trace_id", "binding"))
        extras = {"final_sweep"} if kind == "start" and "final_sweep" in data else set()
        require(kind in _FIELDS and set(data) == _IDS | _FIELDS[kind] | extras and
                all(name(data[k]) for k in _IDS), "bad_request")
        self.pin(kind, binding)

        def checked(s):
            require(s and (s["task_id"], s["trace_id"], s["binding"], s["version"]) ==
                    (task, trace, binding, STATE_VERSION), "no_checkpoint")
            return s

        if kind == "read":
            return dict(summary=summary(checked(self.journal.load(task))), replayed=False)
        replayed = True

        def reduce(s):
            nonlocal replayed
            command = None
            if kind == "start":
                require(s is None, "task_exists")
                s = policy.start(task, trace, binding, data["site"], data["text"],
                                 final_sweep=data.get("final_sweep", False))
            else:
                checked(s)
                if kind == "step":
                    command = policy.issue(s, data["view"])
                elif kind == "ack":
                    policy.acknowledge(s, data["receipt"])
                else:
                    policy.revise(s, data["text"], data["revision"])
            # Recheck before committing an intention so a drain observed
            # during decision-making cannot strand an undispatched command.
            if command:
                self.pin(kind, binding)
            replayed = False
            return s, dict(summary=summary(s), command=command, replayed=False)

        result = self.journal.apply(task, trace, data["request_id"], data, reduce)
        if replayed:
            result.update(replayed=True, command=None, summary=summary(checked(self.journal.load(task))))
        if result["command"]:
            self.pin(kind, binding)
        return result


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--directory", type=Path, required=True)
    args.add_argument("--db", type=Path, required=True)
    args.add_argument("--port", type=int, default=0)
    options = args.parse_args()
    with Journal(options.db) as journal:
        provider = Provider(options.directory, journal)
        with Server(("127.0.0.1", options.port), provider) as server:
            print(json.dumps(provider.descriptor(server.server_port)), flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
