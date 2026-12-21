"""SDD-187. Temporary, dedicated Agent. Use only with synthetic cases and loopback services."""

import json
import os
import tempfile
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

from agent.initiative import attached
from agent.mission_advice import Advice
from edge_contracts.mission_order import digest
from navigation.initiative import semantics
from navigation.initiative.runtime import installed
from tests.system.sdd181_agent import ROOT, serve, service

MODEL = "qwen3:1.7b"
PARAMS = dict(
    model=MODEL, timeout_s=40, think=False, options=dict(num_ctx=16384, num_predict=256, temperature=0)
)


def check(site, report):
    snapshot = site.view()
    expected = dict(effects=site.receipts, here=snapshot["here"], revision=0, energy=snapshot["energy"])
    return (
        digest({k: report[k] for k in expected}) == digest(expected)
        and report["refusal"] is None
        and site.audit()["success"] is True
    )


def run(text, site, adapter_url, *, factory=None, verify=None, setup=None, timeout=90, approval=None,
        adaptive=False, compact=False):
    if verify is None:
        verify = getattr(site, "verify", None) or (lambda report: check(site, report))
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        catalog = root / "catalog"
        env = dict(
            EDGE_PLUGIN_DIR=str(catalog),
            EDGE_CONTRACT_DIR=str(catalog / "contract"),
            EDGE_TRACE_CONTENT="redacted",
            EDGE_SKILL_DIR=str(ROOT / "plugins" / "skills"),
            EDGE_SKILL_WORKFLOWS="1",
        )
        stack.enter_context(patch.dict(os.environ, env))
        for key in list(os.environ):
            if key not in env and key.startswith("EDGE_"):
                del os.environ[key]
        provider = stack.enter_context(installed(site, verify, catalog, root / "station.db",
                                                 adaptive=adaptive, compact=compact))
        journal = service.open_journal(root)
        stack.callback(journal.owner.close)
        stack.callback(journal.db.close)
        if factory is None:

            def factory(authorize):
                roles = semantics.roles(site.catalog(), adaptive=adaptive, compact=compact)
                return Advice(dict(PARAMS, url=adapter_url), roles, authorize)

        advisor = stack.enter_context(
            attached(
                journal,
                service.runtime_plugins,
                service.registry,
                provider,
                factory,
                task_id="shift",
                order_sha256=approval or digest(text),
                adaptive=adaptive,
            )
        )
        if setup:
            setup(stack, journal, provider, catalog)
        server = ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
        server.journal = journal
        addr = f"http://127.0.0.1:{serve(stack, server)}/agent/tasks"
        stop = Event()
        for planner, verification in ((True, False), (False, False), (False, True)):
            thread = Thread(
                target=service.worker,
                args=(journal, service._BaseRobot(), planner, verification, lambda: not stop.is_set()),
                daemon=True,
            )
            thread.start()
            stack.callback(thread.join)
        stack.callback(stop.set)
        opener = build_opener(ProxyHandler({}))
        start = monotonic()
        body = json.dumps({"id": "shift", "text": text}).encode()
        with opener.open(
            Request(addr, data=body, headers={"Content-Type": "application/json"}), timeout=5
        ) as reply:
            if reply.status != 202:
                raise ValueError("submit")
        while True:
            with opener.open(addr + "?id=shift", timeout=5) as reply:
                task = json.load(reply)
            if (
                task["state"] in ("BLOCKED", "RECOVERY_REQUIRED", "CANCELED", "SUCCEEDED")
                or monotonic() - start >= timeout
            ):
                break
            sleep(0.05)
        report = provider.report or {}
        return dict(
            text=text,
            state=task["state"],
            detail=task["detail"],
            calls=advisor.records,
            elapsed_ms=round(1000 * (monotonic() - start)),
            llm_calls=task["llm_calls"],
            events=[e["kind"] for e in task["events"]],
            steps=[
                dict(
                    operation=s.get("operation_id"),
                    status=s["status"],
                    checks=[d["verdict"] for d in s["verification"].get("decisions", [])],
                )
                for s in task["steps"]
            ],
            goals=(provider.assignment or {}).get("goals"),
            receipt_sha256=digest(report),
            choice=report.get("transfer"),
            effects=site.receipts,
            audit=site.audit(),
        )
