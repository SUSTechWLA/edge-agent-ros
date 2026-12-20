"""SDD-161. Local decision service. The caller owns execution and reconciliation."""
import argparse
from http.client import HTTPException
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from edge_contracts.service_directory import PluginUnavailable, ServiceSnapshot
from edge_contracts.trace_content import encoded
from navigation.verifier_http import Server

from . import PLUGIN, SERVICE, VERSION, policy
from .client import frontier_client
from .journal import Journal


FRONTIER = "exploration.frontier"
_REQUIRED = {"kind", "task_id", "trace_id", "request_id", "binding"}
_FIELDS = {"start": {"text"}, "step": {"observation"}, "ack": {"receipt"},
           "dialogue": {"text", "revision"}, "read": set()}


class _NeedFrontier(Exception):
    """Leave the write transaction before issuing the optional read-only query."""


class Provider:
    path = "/floor"

    def __init__(self, directory, journal):
        self.directory = Path(directory)
        self.journal = journal
        self.manifest = None

    def descriptor(self, port):
        self.manifest = dict(schema_version=1, id=PLUGIN, version=VERSION, provides=[SERVICE],
                             requires=[FRONTIER], endpoint=f"http://127.0.0.1:{port}{self.path}", draining=False)
        return self.manifest.copy()

    def _pin(self, kind, binding):
        catalog = ServiceSnapshot(self.directory, observing=True)
        # A pinned lookup alone would allow new decisions while draining.
        pinned = catalog.pin(SERVICE, binding if kind in ("read", "ack") else None)
        if (pinned["binding"] != binding or pinned["plugin_id"] != PLUGIN
                or dict(catalog.entries[PLUGIN], draining=False) != self.manifest):
            raise ValueError("floor_binding_unavailable")
        endpoint = pinned["dependencies"][FRONTIER]["endpoint"]
        url = urlsplit(endpoint)
        if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port
                or url.path != "/frontier" or url.port == urlsplit(pinned["endpoint"]).port):
            raise ValueError("floor_invalid_frontier_endpoint")
        return endpoint

    def reply(self, request):
        try:
            return self._reply(request)
        except (PluginUnavailable, sqlite3.Error, OSError, HTTPException, IndexError) as exc:
            raise ValueError("floor_service_unavailable") from exc

    def _reply(self, request):
        kind = request["kind"]
        if (kind not in _FIELDS or set(request) != _REQUIRED | _FIELDS[kind]
                or not all(policy.text(request[key]) for key in _REQUIRED)):
            raise ValueError("floor_invalid_request")
        task, trace, binding = request["task_id"], request["trace_id"], request["binding"]
        endpoint = self._pin(kind, binding)

        def check(state):
            if (state is None or state["task_id"] != task or state["trace_id"] != trace
                    or state["version"] != VERSION or state["binding"] != binding):
                raise ValueError("floor_checkpoint_unavailable")
            return state

        if kind == "read":
            return dict(summary=policy.summary(check(self.journal.load(task))), replayed=False)

        replayed = True
        query = result = None

        def frontier(args):
            if query is None or encoded(args) != query:
                raise _NeedFrontier(args)
            return result

        def reduce(state):
            nonlocal replayed
            response = dict(replayed=False)
            if kind == "start":
                if state is not None:
                    raise ValueError("floor_task_exists")
                state = policy.start(task, trace, binding, request["text"])
            else:
                check(state)
                if kind == "step":
                    policy.issue(state, request["observation"], frontier)
                    response["command"] = state["pending"]
                elif kind == "ack":
                    policy.acknowledge(state, request["receipt"])
                else:
                    response["decision"] = policy.dialogue(state, request["revision"], request["text"])
            response["summary"] = policy.summary(state)
            replayed = False
            return state, response

        while True:
            try:
                response = self.journal.apply(task, trace, request["request_id"], request, reduce)
                break
            except _NeedFrontier as need:
                if query is not None:
                    raise ValueError("floor_frontier_input_changed") from need
                args, = need.args
                query = encoded(args)
                result = frontier_client(endpoint)(args)
                self._pin(kind, binding)

        if replayed:
            response.update(replayed=True, summary=policy.summary(check(self.journal.load(task))))
            if kind == "step":
                response["command"] = None
        elif response.get("command"):
            self._pin(kind, binding)
        return response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    with Journal(args.db) as journal:
        provider = Provider(args.directory, journal)
        with Server(("127.0.0.1", args.port), provider) as server:
            print(json.dumps(provider.descriptor(server.server_port)), flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
