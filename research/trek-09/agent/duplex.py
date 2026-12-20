"""SDD-138. Bounded preparation for one unissued, independently requested stage."""
from dataclasses import dataclass, field
import os
import threading
import time
import uuid

from edge_contracts.errors import OutcomeUnknown, Refused, Unavailable
if __package__:
    from . import duplex_intent as intent, planning, duplex_dialogue
    from .continuous_world import ContinuousWorld, read_stamp, validate_read
    from .kernel import read_authority
else:
    import duplex_dialogue
    import duplex_intent as intent
    import planning
    from continuous_world import ContinuousWorld, read_stamp, validate_read
    from kernel import read_authority


@dataclass
class _Slot:
    task: dict
    operation: str | None
    stage: int
    request: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    ready: threading.Event = field(default_factory=threading.Event)
    watch: str | None = None
    choice: intent.Intent | None = None
    error: Exception | None = None
    port: object | None = None
    deferred: object | None = None

    def matches(self, task, stage):
        return (self.task["id"] == task["id"] and self.stage == stage and
                self.task["sequence"]["epoch"] == task["sequence"]["epoch"] and
                self.task["sequence"]["stages"][stage] == task["sequence"]["stages"][stage])


class _Deferred(Exception):
    """Hand off semantic I/O. The preparation worker remains available."""


class _Prepared(Exception):
    """Stop the speculative path before it can construct even a pending plan."""


def _details(slot, **fields):
    return dict(layer="planner", module="duplex", version=intent.VERSION,
                stage=slot.stage, request_id=slot.request, **fields)


class Duplex:
    """One volatile slot and one background planner per Agent. No tool invocation API."""

    MODES = ("ahead", "serial", "baseline")

    def __init__(self, journal, registry, mode, *, observer=None, request=None):
        if mode not in self.MODES:
            raise ValueError("EDGE_DUPLEX_MODE must be off, baseline, serial or ahead")
        self.journal, self.registry, self.mode = journal, registry, mode
        self.observer = observer or ContinuousWorld(current_profile=planning.planner_profile)
        self.request = request
        self._cv = threading.Condition()
        self._slot = self._thread = None
        self._closed = False
        self.queue = getattr(journal, "readiness", None)
        self.async_model = bool(self.queue and self.queue.active)
        self._model = self._running = None
        self._released = self._invalidated = 0

    def _trace(self, slot):
        task = slot.task
        def trace(kind, fields):
            with self._cv:
                if self._slot is not slot or self._closed:
                    raise intent.refuse("revoked")
            event = self.journal.sequence_event(task, kind, {**fields, "stage":slot.stage,
                "duplex_request":slot.request}, slot.operation)
            if not event:
                raise intent.refuse("revoked")
            return event
        trace.context = dict(task_id=task["id"], trace_id=task["trace_id"], operation_id=slot.operation)
        return trace

    def start(self, task, op, *, current=False):
        seq = task["sequence"]
        index = seq["active"] if current else seq["active"] + 1
        if self.mode != "ahead" or index >= len(seq["stages"]):
            return
        self.release_inactive()
        with self._cv:
            if self._closed or self._slot is not None:
                return
            # Do not capture mutable step/evidence dictionaries from the execution thread.
            snapshot = {k:task[k] for k in ("id","trace_id","trigger","cursor","sequence")}
            slot = _Slot(snapshot, op, index)
            if self.queue:
                if not self.journal.sequence_active(snapshot):
                    return
                slot.port = self.queue.arm(snapshot, "candidate", "duplex@" + intent.VERSION,
                                           operation=op, stage=index, request=slot.request)
            self._slot = slot
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="edge-duplex")
                self._thread.start()
            self._cv.notify_all()

    def release_inactive(self):
        # An earlier tool may have stopped the task before another planning pass.
        with self._cv:
            slot = self._slot
        if slot and not self.journal.sequence_active(slot.task):
            self._drop(slot)

    def _prepare(self, slot):
        trace = self._trace(slot)
        trace("duplex.started", _details(slot))
        if os.getenv("EDGE_FEEDBACK_POLICY") or read_authority.load() is not None:
            raise intent.refuse("site_changed")
        def observe(profile):
            watch = self.observer.watch(slot.task, trace, profile)
            if not watch:
                raise intent.refuse("site_changed")
            with self._cv:
                if self._slot is not slot:
                    self.observer.stop(watch)
                    raise intent.refuse("revoked")
                slot.watch = watch
            return self.observer.refresh(watch)

        def capture(text, caps, current, session, events):
            if not slot.watch:
                raise intent.refuse("site_changed")
            if self.async_model:
                with self._cv:
                    if self._closed or self._slot is not slot:
                        raise intent.refuse("revoked")
                    if self._running and self._running.task["id"] != slot.task["id"]:
                        raise intent.refuse("busy")
                    slot.deferred = (text, caps, current, session, events)
                    if self._model is None:
                        self._model = threading.Thread(target=self._infer, name="edge-duplex-model", daemon=True)
                        self._model.start()
                    self._cv.notify_all()
                raise _Deferred
            slot.choice = intent.select(text, caps, current, session, events, request=self.request)
            # No source-dependent proposal is exported. Re-evaluate the vocabulary and
            # all authorization rules on the next real planning pass, after verification.
            raise _Prepared

        try:
            seq = slot.task["sequence"]
            if "route_binding" in seq:
                duplex_dialogue.route_plan(self, self.registry(), seq["route_binding"], seq["stages"][slot.stage], trace)
            else:
                planning.plan(seq["stages"][slot.stage], self.registry(), trace,
                              world_factory=observe, read_selector=capture)
        except _Prepared:
            trace("duplex.ready", _details(slot, digest=slot.choice.digest,
                                           elapsed_ms=round((time.monotonic()-slot.started)*1000,3)))
        else:
            trace("duplex.local", _details(slot))

    def _complete(self, slot, *, released=False):
        with self._cv:
            if released:
                self._running = None
                self._released += 1
            if self._closed or self._slot is not slot:
                return
            slot.ready.set()
            self._cv.notify_all()
        if slot.port:
            slot.port.notify(1)

    def _infer(self):
        # Only this thread can call the external model service for P0 sequences.
        # Revocation detaches the candidate, never pretending to cancel the GPU job.
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or self._slot and self._slot.deferred)
                if self._closed:
                    return
                slot = self._running = self._slot
                args, slot.deferred = slot.deferred, None
            try:
                if time.monotonic() - slot.started >= 20 or not self.journal.sequence_active(slot.task):
                    raise intent.refuse("revoked")
                slot.choice = intent.select(*args, request=self.request)
                if time.monotonic() - slot.started >= 20:
                    raise intent.refuse("timeout")
                self._trace(slot)("duplex.ready", _details(slot, digest=slot.choice.digest,
                                   elapsed_ms=round((time.monotonic()-slot.started)*1000, 3)))
            except Exception as exc:
                slot.error = exc if isinstance(exc, (Refused, OutcomeUnknown, Unavailable)) else intent.refuse("preparation")
            finally:
                self._complete(slot, released=True)
                del args, slot

    def status(self):
        with self._cv:
            return dict(mode="on" if self.async_model else "shadow" if self.queue else "off",
                        running=int(bool(self._running)), queued=int(bool(self._slot and self._slot.deferred)),
                        releases=self._released, invalidated_running=self._invalidated,
                        capacity_misses=self.queue.overflow if self.queue else 0, closed=self._closed,
                        intervals=self.queue.metrics() if self.queue else {})

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or self._slot and
                                  not self._slot.ready.is_set() and not self._slot.deferred
                                  and self._slot is not self._running)
                if self._closed:
                    return
                slot = self._slot
            try:
                self._prepare(slot)
            except _Deferred:
                del slot
                continue
            except Exception as exc:
                slot.error = exc if isinstance(exc, (Refused, OutcomeUnknown, Unavailable)) else intent.refuse("preparation")
            self._complete(slot)
            del slot

    def changed(self, task):
        """Invalidate immediately. A racing provider response cannot commit to the new epoch."""
        seq = task.get("sequence")
        if not seq:
            return
        with self._cv:
            slot = self._slot
            if slot and slot.task["id"] == task["id"] and slot.task["sequence"]["epoch"] < seq["epoch"]:
                self._drop(slot)
        if task["state"] in ("RUNNING","WAITING"):
            current = task["steps"][task["cursor"]:task["cursor"]+1]
            if current and current[0].get("operation_id"):
                self.start(task, current[0]["operation_id"])

    def _drop(self, slot):
        with self._cv:
            if self._slot is slot:
                if self._running is slot:
                    self._invalidated += 1
                slot.deferred = None
                self._slot = None
                self._cv.notify_all()
                return self.observer.stop(slot.watch) if slot.watch else None

    def pending(self, task):
        if not task.get("sequence"):
            return False
        if self.async_model:
            # Also cover the first stage, missing speculative starts and restart.
            self.start(task, None, current=True)
        with self._cv:
            slot = self._slot
            if not slot or slot.task["id"] != task["id"]:
                return False
            if not slot.matches(task, task["sequence"]["active"]):
                if slot.task["sequence"]["epoch"] < task["sequence"]["epoch"]:
                    self._drop(slot)
                return False
            return not slot.ready.is_set() and time.monotonic()-slot.started < 20

    def plan_stage(self, task, trace):
        seq = task["sequence"]
        if not seq or len(task["steps"]) != task["cursor"] or any(
                step["status"] != "SUCCEEDED" for step in task["steps"]):
            raise intent.refuse("history")
        index = seq["active"]
        text = seq["stages"][index]
        with self._cv:
            slot = self._slot
            if slot and not slot.matches(task, index):
                slot = None
        try:
            world = None
            if slot:
                if not slot.ready.is_set():
                    raise intent.refuse("timeout")
                if slot.error:
                    raise slot.error
                if slot.watch:
                    world = self.observer.refresh(slot.watch)

            used, stamp = False, None
            def consume(goal, caps, profile, session, events):
                nonlocal used, stamp
                prior = slot.choice if slot else None
                if self.async_model and prior is None:
                    # Never issue a second call on the foreground planning worker.
                    raise intent.refuse("busy")
                choice = intent.select(goal, caps, profile, session, events, prior=prior, request=self.request)
                stamp = read_stamp(session, profile)
                used = prior is not None
                return choice.provider, list(choice.names)

            def local_baseline(url, body, timeout):
                profile = planning.planner_profile()
                intent.check_local(profile)
                if url != profile["url"].rstrip("/") + "/api/chat" or body.get("model") != profile["model"]:
                    raise intent.refuse("site_changed")
                return planning.local_http_json(url, body, timeout)

            baseline = []
            def baseline_world(profile):
                intent.check_local(profile)
                session = planning.world_context.configured_world(profile, trace,
                    current_profile=planning.planner_profile)
                if not session or not session.strict or not session.topics:
                    raise intent.refuse("site_changed")
                baseline.append((session, profile))
                return session

            caps = self.registry()
            if "route_binding" in seq:
                from edge_contracts.patrol_mission import require_prefix
                try:
                    require_prefix(task, visits=True if os.getenv("EDGE_PATROL_VISIT_VERIFIER") else None)
                except ValueError as exc:
                    raise Refused(str(exc)) from exc
                provider, steps = duplex_dialogue.route_plan(self, caps, seq["route_binding"], text, trace)
            else:
                provider, steps = planning.plan(text, caps, trace, world=world, use_skills=True,
                    world_factory=baseline_world if self.mode == "baseline" else None,
                    model_request=local_baseline if self.mode == "baseline" else None,
                    read_selector=None if self.mode == "baseline" else consume)
            if baseline:
                stamp = read_stamp(*baseline[0])
            if len(task["steps"]) + len(steps) > 64:
                raise intent.refuse("step_limit")
            for step in steps:
                if any(track in caps[step["tool"]] for track in ("_physical", "_soft")):
                    raise intent.refuse("reservation_required")
                if (step.get("skill") or {}).get("acceptance_goal") is not None:
                    raise intent.refuse("acceptance_required")
                step["sequence_stage"] = index
                if stamp:
                    step["stage_read"] = stamp
            if slot:
                trace("duplex.consumed" if used else "duplex.local_checked", _details(slot))
            return provider, task["steps"] + steps
        except Exception as exc:
            if slot:
                trace("duplex.discarded", _details(slot, reason=getattr(exc, "code", type(exc).__name__)))
            raise
        finally:
            if slot:
                summary = self._drop(slot)
                if summary:
                    trace("duplex.observations", _details(slot, **summary))

    def validate_pending(self, step, trace, *, sequence=None):
        if self._closed or os.getenv("EDGE_FEEDBACK_POLICY") or read_authority.load() is not None:
            raise intent.refuse("site_changed")
        duplex_dialogue.validate_pending(self, step, sequence)
        if "stage_read" in step:
            validate_read(step["stage_read"], planning.planner_profile(), trace)

    def close(self, timeout=2):
        with self._cv:
            self._closed = True
            if self._slot:
                self._drop(self._slot)
            self._cv.notify_all()
        if self.queue:
            self.queue.close()
        deadline = time.monotonic() + timeout
        stopped = self.observer.close(timeout)
        for thread in (self._thread, self._model):
            if thread:
                thread.join(max(0., deadline-time.monotonic()))
                stopped = not thread.is_alive() and stopped
        return stopped
