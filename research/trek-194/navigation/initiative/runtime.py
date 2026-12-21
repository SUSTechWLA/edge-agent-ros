"""SDD-187. One admitted task per site instance and independent acceptance on a different port."""

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as Wait
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from threading import RLock, Thread

from edge_contracts import initiative as contract
from edge_contracts.descriptor import binding
from edge_contracts.live_mission import require
from edge_contracts.mission_order import digest, encode
from navigation.verifier_http import Server

from . import semantics, session


class Provider:
    path = "/initiative"

    def __init__(self, site, db, *, adaptive=False, compact=False):
        require(type(compact) is bool and (adaptive or not compact), "invalid_compact_mode")
        self._compact = compact
        require(type(adaptive) is bool, "invalid_adaptive_mode")
        self._adaptive = adaptive
        self.site, self.db = site, Path(db)
        self.catalog = deepcopy(site.catalog())
        self.lock = RLock()
        self.worker = ThreadPoolExecutor(1)
        self.assignment = self.job = self.identity = self.final = self.report = None
        self.draining = True

    @property
    def adaptive(self):
        return self._adaptive

    def attach(self, active, resolve, reviewing):
        require(self.draining and self.assignment is None, "already_active")
        self.active, self.resolve, self.reviewing = active, resolve, reviewing
        self.draining = False

    def stop(self):
        self.draining = True
        self.worker.shutdown(wait=True)

    def propose(self, text, task, trace, ask):
        with self.lock:
            require(not self.draining and not self.assignment, "station_occupied")
            goals = semantics.decompose(text, self.catalog, ask, adaptive=self.adaptive, compact=self._compact)
            args = contract.arguments(
                text, goals, self.catalog, task, trace, binding(self.manifest), adaptive=self.adaptive
            )
            self.assignment = dict(
                order=text,
                task_id=task,
                trace_id=trace,
                arguments=deepcopy(args),
                catalog=self.catalog,
                goals=goals,
            )
            return args

    def validate_assignment(self, args):
        """Recheck a published proposal without waiting on an in-flight worker."""
        a = self.assignment
        if a is None or self.draining:
            return False
        try:
            return (
                a["catalog"] == self.catalog == self.site.catalog()
                and args == a["arguments"] == contract.arguments(
                    a["order"], a["goals"], a["catalog"], a["task_id"], a["trace_id"],
                    binding(self.manifest), adaptive=self.adaptive,
                )
            )
        except (KeyError, TypeError, ValueError, OSError):
            return False

    def _process(self, request):
        identity = self.identity
        op = identity["operation_id"]

        def active():
            return not self.draining and self.active(request) and self.catalog == self.site.catalog()

        try:
            report = session.run(
                self.db,
                "initiative/" + digest(op),
                identity,
                self.assignment,
                self.site,
                lambda *args: self.resolve(request, *args),
                active,
                adaptive=self.adaptive,
            )
        except OSError:
            return None
        except (TypeError, ValueError, KeyError):
            # A failed actuator reply may still represent a real effect.
            from navigation.open_floor.journal import Journal

            with Journal(self.db) as journal:
                s = journal.load("initiative/" + digest(op))
                if s and s["pending"]:
                    return None
            return dict(state="BLOCKED", operation_id=op, detail="station_or_evidence_unavailable")
        if report is None:
            return None
        if report["refusal"]:
            return dict(state="BLOCKED", operation_id=op, detail="needs_clarification")
        self.report = report
        evidence = dict(
            identity=identity,
            report_sha256=digest(report),
            actions=len(report["effects"]),
            here=report["here"],
            revision=report["revision"],
        )
        return dict(state="SUCCEEDED", operation_id=op, evidence=evidence)

    def reply(self, request):
        with self.lock:
            a = self.assignment
            op = request["operation_id"]
            require(
                a
                and set(request) == {"operation_id", "arguments", "version", "trace"}
                and op == a["task_id"] + "/step/1"
                and request["arguments"] == a["arguments"]
                and request["version"] == contract.VERSION
                and all(a[k] == request["trace"][k] for k in ("task_id", "trace_id")),
                "wrong_order",
            )
            identity = dict(
                operation_id=op,
                trace=request["trace"],
                request=digest(request),
                binding=binding(self.manifest),
            )
            require(self.identity is None or identity == self.identity, "operation_conflict")
            if self.final:
                return deepcopy(self.final)
            if self.job is None:
                require(not self.draining and self.active(request), "not_authorized")
                self.identity = deepcopy(identity)
                self.job = self.worker.submit(self._process, deepcopy(request))
            try:
                self.final = self.job.result(timeout=0.25)
                self.job = None
            except Wait:
                pass
            return (
                deepcopy(self.final)
                if self.final
                else dict(operation_id=op, state="RUNNING", detail="pending")
            )


class Witness:
    path = "/verify"

    def __init__(self, provider, check):
        self.provider, self.check = provider, check
        self.decisions = {}

    def reply(self, request):
        p = self.provider
        stamp = {k: request[k] for k in ("plugin_id", "plugin_version", "operation_id", "service")}
        ok = False
        with p.lock:
            key = digest(request)
            if key in self.decisions:
                return deepcopy(self.decisions[key])
            if (
                not self.decisions
                and not p.draining
                and p.final
                and p.final.get("state") == "SUCCEEDED"
                and request.get("dependencies") == {}
                and stamp["plugin_id"] == p.peer["id"]
                and stamp["plugin_version"] == contract.VERSION
                and stamp["service"] == contract.VERIFY
                and stamp["operation_id"] == p.identity["operation_id"]
                and request["arguments"] == p.assignment["arguments"]
                and request["tool"] == p.manifest["id"]
                and all(request[k] == p.assignment[k] for k in ("task_id", "trace_id"))
                and request["outcomes"] == contract.OUTCOMES
                and digest(request["evidence"]) == digest(p.final["evidence"])
                and digest(p.report) == request["evidence"]["report_sha256"]
                and p.reviewing(request)
            ):
                # Mark started before consulting the owner. Never submit a second report.
                self.decisions[key] = dict(stamp, verdict="unknown", evidence=dict(verified=False))
                ok = self.check(deepcopy(p.report)) is True and p.reviewing(request)
                self.decisions[key] = dict(
                    stamp,
                    verdict="pass" if ok else "fail",
                    evidence=dict(verified=ok, sha256=digest(p.report)),
                )
                return deepcopy(self.decisions[key])
        return dict(stamp, verdict="fail", evidence=dict(verified=False))


@contextmanager
def installed(site, verify, directory, db, *, adaptive=False, compact=False):
    """Publish only in a new dedicated registry. Never replace other registrations or policies."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=False)
    (root / "runtime").mkdir()
    with ExitStack() as stack:

        def publish(path, data):
            raw = encode(data)
            with path.open("xb") as f:
                f.write(raw)

            def remove():
                if path.is_file() and not path.is_symlink() and path.read_bytes() == raw:
                    path.unlink()

            stack.callback(remove)

        def listen(handler):
            server = Server(("127.0.0.1", 0), handler)
            stack.callback(server.server_close)
            thread = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}" + handler.path

        provider = Provider(site, db, adaptive=adaptive, compact=compact)
        stack.callback(provider.stop)
        provider.peer = dict(
            schema_version=1,
            id="trek.initiative-review",
            version=contract.VERSION,
            provides=[contract.VERIFY],
            requires=[],
            draining=False,
            endpoint=listen(Witness(provider, verify)),
        )
        provider.manifest = dict(
            id="trek_initiative",
            version=contract.VERSION,
            accepts_trace=True,
            effect="idempotent",
            description="在授权模拟站点按原委托探索并提交可核验报告",
            parameters=contract.PARAMETERS,
            outcomes=contract.OUTCOMES,
            endpoint=listen(provider),
        )
        (root / "contract").mkdir()
        publish(
            root / "contract" / "verification-policy.json",
            dict(schema_version=1, tools={}, outcomes={key: [contract.VERIFY] for key in contract.OUTCOMES}),
        )
        publish(root / "runtime" / "trek.initiative-review.json", provider.peer)
        publish(root / "trek_initiative.json", provider.manifest)
        try:
            yield provider
        finally:
            provider.draining = True
