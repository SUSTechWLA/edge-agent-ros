"""SDD-138: one bounded sampler of the existing read-only world.observe service."""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import threading
import time
import uuid

from edge_contracts.errors import OutcomeUnknown, Refused, failure
from edge_contracts.trace_content import encoded
from edge_contracts.world import SERVICE
if __package__:
    from . import world_context
else:
    import world_context


def _reject(reason):
    return failure(Refused, "连续观测不可用，本次预判失效。", "planner.world_" + reason, "planner")


def _streams(snapshot):
    # Keep typed values. Python equality would treat True and 1 as interchangeable.
    return {(entity["entity_id"], fact["predicate"], source["modality"], source["source_id"]):
            (source, encoded([fact["value"], fact["unit"], source["confidence"]]))
            for entity in snapshot["entities"] for fact in entity["facts"] for source in fact["sources"]}


def _changes(previous, current):
    if not previous:
        return []
    if previous.keys() != current.keys():
        raise _reject("source_changed")
    changed = set()
    for key, (new, value) in current.items():
        prior, old_value = previous[key]
        if (new.get("boot_id") != prior.get("boot_id") or new["capture_ms"] < prior["capture_ms"]
                or new["seq"] < prior["seq"] or new["seq"] == prior["seq"] and
                (value != old_value or encoded(new) != encoded(prior))):
            raise _reject("source_conflict")
        if value != old_value:
            changed.add(key[:2])
    return [dict(entity_id=e, predicate=p) for e, p in sorted(changed)]


def read_stamp(session, profile):
    """A small source watermark, without measured values, for a queued read."""
    snapshot = session.resolve()
    origins = []
    for key, (source, value) in sorted(_streams(snapshot).items()):
        origins.append([sha256(encoded([key, source.get("boot_id")])).hexdigest(),
                        source["seq"], source["capture_ms"], sha256(encoded(source)+value).hexdigest()])
    return dict(policy=getattr(session, "policy_sha256", None), profile=world_context.profile_digest(profile),
                sources=origins, observed=snapshot["observed_at_ms"], snapshot_id=snapshot["snapshot_id"],
                expires=min(f["expires_ms"] for e in snapshot["entities"] for f in e["facts"]))


def validate_read(previous, profile, trace):
    """Recheck a still-unissued semantic read, never a submitted operation."""
    session = world_context.configured_world(profile, trace)
    if (not session or not session.strict or not session.topics
            or previous["profile"] != world_context.profile_digest(profile)
            or previous["policy"] != getattr(session, "policy_sha256", None)):
        raise _reject("source_changed")
    session.resolve(trace)
    current = read_stamp(session, profile)
    if not previous["observed"] <= current["observed"] < previous["expires"]:
        raise _reject("expired")
    if len(previous["sources"]) != len(current["sources"]):
        raise _reject("source_changed")
    for old, new in zip(previous["sources"], current["sources"]):
        if (old[0] != new[0] or old[1] > new[1] or old[2] > new[2]
                or old[1] == new[1] and old[3] != new[3]):
            raise _reject("source_conflict")


@dataclass
class _Watch:
    key: str
    template: world_context.WorldSession
    parent: str | None
    deadline: float
    started: int = 0
    due: float = 0
    session: world_context.WorldSession | None = None
    streams: dict = field(default_factory=dict)
    observed_at: int = 0
    unknown: bool = False
    info: dict = field(default_factory=lambda: dict(samples=0, requests=0, changes=0, changed=[],
                                                    error=None, snapshot_id=None, expires_ms=None))


class ContinuousWorld:
    """One worker, one replaceable slot. No queued jobs, historical frames or tool dispatch.

    watch() starts acquisition without waiting for the network. refresh() fences a
    handoff with a read begun after that call. A failed watch cannot self-heal:
    its candidate must be abandoned before another watch may supply evidence.
    """

    def __init__(self, *, interval_ms=250, current_profile=None, max_samples=240, max_age_s=60, wait_s=1.0):
        if (type(interval_ms) is not int or not 20 <= interval_ms <= 5000
                or type(max_samples) is not int or not 1 <= max_samples <= 4096
                or type(max_age_s) not in (int, float) or not 0 < max_age_s <= 600
                or type(wait_s) not in (int, float) or not 0 < wait_s <= 10):
            raise ValueError("invalid world observation budget")
        self.interval, self.current_profile = interval_ms / 1000, current_profile
        self.capacity, self.duration, self.wait_s = max_samples, max_age_s, wait_s
        self._condition = threading.Condition()
        self._closed, self._thread, self._slot = False, None, None

    def watch(self, task, trace, profile):
        with self._condition:
            if self._closed:
                raise _reject("stopped")
        template = world_context.configured_world(deepcopy(profile), trace, task, current_profile=self.current_profile)
        if template is None:
            return None
        for ids in (task, getattr(trace, "context", None)):
            if isinstance(ids, dict) and (
                    (ids.get("task_id") or ids.get("id") or template.task_id) != template.task_id
                    or (ids.get("trace_id") or template.trace_id) != template.trace_id):
                raise _reject("mismatch")
        key = uuid.uuid4().hex
        parent = trace("world.watch", dict(layer="world", module=SERVICE, watch_id=key,
                       interval_ms=round(1000*self.interval), max_samples=self.capacity,
                       max_age_s=self.duration)) if trace else None
        with self._condition:
            if self._closed:
                raise _reject("stopped")
            self._slot = _Watch(key, template, parent, time.monotonic()+self.duration)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="edge-world-watch")
                self._thread.start()
            self._condition.notify_all()
        return key

    def _fail(self, slot, exc):
        if not slot.info["error"]:
            slot.info["error"] = getattr(exc, "code", None) or "planner.world_unavailable"
            slot.unknown = isinstance(exc, OutcomeUnknown)
            slot.session = None
            self._condition.notify_all()

    def _check(self, key):
        slot = self._slot
        if slot is None or slot.key != key:
            raise _reject("stopped")
        if time.monotonic() >= slot.deadline:
            self._fail(slot, _reject("expired"))
        if slot.info["error"]:
            raise failure(OutcomeUnknown if slot.unknown else Refused, "连续观测已失效，请重新核验。",
                          slot.info["error"], "planner")
        return slot

    def _sample(self, slot):
        # Each attempt uses a pristine SDD-113 session with the original policy
        # closure. Never discover and silently adopt a replacement route here.
        session = copy(slot.template)
        generation = slot.started
        receipt_ids = {}

        def guard():
            with self._condition:
                self._check(slot.key)
                if slot.info["samples"] > generation:
                    raise _reject("superseded")
            if slot.template.guard:
                slot.template.guard()

        def receipt(kind, fields):
            # One durable parent for all samples. Only the last request identity
            # and counters are retained, never raw artifacts or a per-tick DB log.
            if kind == "world.request":
                with self._condition:
                    self._check(slot.key)
                    slot.info["requests"] += 1
                    receipt_ids.update(last_request_id=fields["request_id"], last_call_id=fields["call_id"])
            return slot.parent

        session.guard = guard
        receipt.context = dict(task_id=session.task_id, trace_id=session.trace_id)
        snapshot = session.resolve(receipt)
        streams = _streams(snapshot)
        changed = _changes(slot.streams, streams)
        if snapshot["observed_at_ms"] < slot.observed_at:
            raise _reject("expired")
        with self._condition:
            self._check(slot.key)
            slot.session, slot.streams = session, streams
            slot.observed_at = snapshot["observed_at_ms"]
            slot.info.update(samples=slot.started, changes=slot.info["changes"]+bool(changed),
                             changed=changed, snapshot_id=snapshot["snapshot_id"], **receipt_ids,
                             expires_ms=min(f["expires_ms"] for e in snapshot["entities"] for f in e["facts"]))
            self._condition.notify_all()

    def _run(self):
        while True:
            with self._condition:
                if self._closed:
                    return
                slot = self._slot
                if not slot or slot.info["error"]:
                    self._condition.wait()
                    continue
                now = time.monotonic()
                if now >= slot.deadline:
                    self._fail(slot, _reject("expired"))
                    continue
                if slot.due > now:
                    self._condition.wait(min(slot.deadline, slot.due)-now)
                    continue
                if slot.started >= self.capacity:
                    self._fail(slot, _reject("capacity"))
                    continue
                slot.started += 1
                slot.due = now + self.interval
            try:
                self._sample(slot)
            except Exception as exc:
                with self._condition:
                    self._fail(slot, exc)

    def latest(self, key):
        with self._condition:
            slot = self._check(key)
            if slot.session is None:
                raise _reject("pending")
            session = copy(slot.session)
        try:
            session.resolve()  # revalidate clock, route, binding, draining and TTL
        except Exception as exc:
            with self._condition:
                if getattr(exc, "code", None) == "planner.world_superseded":
                    raise
                self._fail(slot, exc)
                self._check(key)
        return session

    def refresh(self, key):
        with self._condition:
            slot = self._check(key)
            deadline = min(slot.deadline, time.monotonic()+self.wait_s)
            required = slot.started + 1
            slot.due = 0
            self._condition.notify_all()
            while slot.info["samples"] < required:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._fail(slot, _reject("timeout"))
                self._check(key)
                self._condition.wait(max(0, remaining))
        return self.latest(key)

    def summary(self, key):
        with self._condition:
            if self._slot is None or self._slot.key != key:
                raise _reject("stopped")
            return dict(deepcopy(self._slot.info), watch_id=key)

    def stop(self, key):
        with self._condition:
            if self._slot is None or self._slot.key != key:
                return None
            info = self.summary(key)
            self._slot = None
            self._condition.notify_all()
            return info

    def close(self, timeout=1):
        with self._condition:
            self._closed, self._slot = True, None
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True
