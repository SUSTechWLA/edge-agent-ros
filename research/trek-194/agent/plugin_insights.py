"""SDD-108 AC-10. On-demand metadata only. Never authorizes unload or probes a device."""
from collections import defaultdict
import json
import math
import re
import sqlite3
import threading
import time

from edge_contracts.descriptor import binding
from edge_contracts.trace_content import clean_text
if __package__:
    from .kernel import catalog, host, task_facts
else:
    from kernel import catalog, host, task_facts


_GATE = threading.BoundedSemaphore(1)
_ACTIVE = (*task_facts.STATES["active"], "PAUSED", "RECOVERY_REQUIRED")
_MAX_PLUGINS = 128
_MAX_TASKS = 48
_MAX_EVENTS = 256
_MAX_REPLY = 768 * 1024  # Console forwards up to 1 MiB.
_MAX_READ = 4 * 1024 * 1024


def _label(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.:+-]{1,128}", value) and clean_text(value) == value:
        return value
    return None


def _digest(value):
    return value if isinstance(value, str) and re.fullmatch("(?:sha256:)?[a-f0-9]{64}", value) else None


def _count(value):
    return value if type(value) is int and 0 <= value < 2**31 else 0


def _provider_resources(raw):
    """Allow only provider measurements with a source and browser-safe epoch."""
    if not isinstance(raw, dict) or raw.get("scope") != "provider_reported":
        raise ValueError("missing provider attribution")
    result = {"scope": "provider_reported"}
    for key in ("observed_at_ms", "cpu_seconds", "rss_mib", "gpu_mib", "inference_p95_ms", "inference_samples"):
        if key not in raw and key != "observed_at_ms":
            continue
        value = raw.get(key)
        if value is None and key != "observed_at_ms":
            result[key] = None
            continue
        if key in ("observed_at_ms", "inference_samples"):
            valid = type(value) is int and 0 <= value < 2**53
        else:
            valid = ((type(value) is int and 0 <= value < 2**53)
                     or (type(value) is float and math.isfinite(value) and value >= 0))
        if not valid:
            raise ValueError("invalid resource observation")
        result[key] = value
    return result


def _latency(samples):
    n = len(samples)
    return {"tool_latency_samples": n, "tool_latency_p95_ms": sorted(samples)[math.ceil(.95*n)-1] if n else None}


def _names(refs, *, services_only=False):
    # Event subscriptions are not service dependencies.
    if not isinstance(refs, list):
        raise ValueError("invalid references")
    names = []
    for item in refs:
        if isinstance(item, dict):
            if services_only and item.get("type") != "service":
                continue
            item = item.get("name")
        name = _label(item)
        if name and name not in names:
            names.append(name)
        if len(names) > 64:
            raise ValueError("excessive references")
    return names


class Observation:
    def __init__(self):
        self.rows = {}
        self.service_providers = defaultdict(list)
        self.errors = []
        self.truncated = False
        self.incomplete = False
        self.durations = defaultdict(list)
        self.consumed = 0
        self.links = 0

    def error(self, source, code):
        record = {"source": source, "code": code}
        if record not in self.errors:
            self.errors.append(record)

    def plugin(self, source, raw, *, claimed=(), historical=False):
        key, version = _label(raw.get("id")), _label(raw.get("version"))
        if not key:
            self.error(source, "insights.invalid_id")
            return None
        identity = (source, key, version)
        if identity in self.rows:
            return self.rows[identity]
        if len(self.rows) >= _MAX_PLUGINS:
            self.truncated = True
            return None
        state = _label(raw.get("status"))
        frozen = max(_count(raw.get("frozen")), _count(raw.get("reservations")))
        row = dict(id=key, version=version, source=source,
                   health=_label(raw.get("health")) or "unknown",
                   lifecycle=_label(raw.get("lifecycle")) or ("absent" if historical else "legacy"),
                   availability=_label(raw.get("availability")) or state or "unknown",
                   draining=raw.get("draining") is True or state == "draining",
                   generation=_label(raw.get("generation")), content_digest=_digest(raw.get("content_digest")),
                   binding=_digest(raw.get("binding")), frozen=frozen, inflight=_count(raw.get("inflight")),
                   provides=_names([*raw.get("provides", []), *claimed]),
                   requires=_names(raw.get("requires", []), services_only=True),
                   dependencies=[], missing=[], blockers=[], active_tasks=[], history=[])
        if raw.get("resources") is not None:
            try:
                row["resources"] = _provider_resources(raw["resources"])
            except ValueError:
                self.error(source, "insights.invalid_resources")
        for reason, blocked in (("owner_unavailable", historical), ("frozen", frozen),
                                ("in_flight", row["inflight"]), ("draining", row["draining"]),
                                ("cleanup_failed", raw.get("cleanup_failed")),
                                ("physical_handoff", source == "physical"),
                                ("legacy_manual_check", source in ("v1_tool", "v1_service", "derived"))):
            if blocked:
                row["blockers"].append(reason)
        self.rows[identity] = row
        if source in ("v1_service", "v2_soft") and not historical:
            for name in _names(raw.get("provides", []), services_only=True):
                self.service_providers[source, name].append(row)
        return row

    def discover(self, services):
        try:
            faults = []
            views = host.views(failures=faults)
            for fault in faults:
                self.error(fault["source"], fault["code"])
        except (host.SoftError, RecursionError):
            self.error("tracks", "insights.catalog_unavailable")
            views = (None, None)
        claims = set()
        for source, view in zip(("v2_soft", "physical"), views):
            if view is None:
                continue
            try:
                by_owner = defaultdict(list)
                for name, owner in view["claims"].items():
                    if _label(name) and _label(owner):
                        by_owner[owner].append(name)
                        claims.add(name)
                for raw in view["plugins"]:
                    self.plugin(source, raw, claimed=by_owner[raw["id"]])
            except (KeyError, ValueError, TypeError, AttributeError):
                self.error(source, "insights.invalid_catalog")
        try:
            for raw in services(observing=True).public()["plugins"]:
                self.plugin("v1_service", raw)
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            self.error("v1_service", "insights.catalog_unavailable")
        try:
            for name, cap in catalog.registry(legacy_only=True).items():
                if name in claims or cap is catalog.BASE.get(name):
                    continue
                source = "v1_tool" if cap.get("endpoint") else "derived"
                self.plugin(source, dict(id=name, provides=[name], version=cap["version"], binding=binding(cap)))
        except (OSError, KeyError, ValueError, TypeError):
            self.error("v1_tool", "insights.catalog_unavailable")
        for row in self.rows.values():
            for name in row["requires"]:
                choices = self.service_providers[row["source"], name]
                dependency = choices[0] if len(choices) == 1 else None
                available = bool(dependency and not dependency["draining"]
                                 and dependency["availability"] in ("available", "ready"))
                row["dependencies"].append({"name": name, "provider": dependency["id"] if dependency else None,
                                            "available": available})
                if not available:
                    row["missing"].append(name)
                for owner in choices:
                    if "dependency" not in owner["blockers"]:
                        owner["blockers"].append("dependency")

    def record(self, source, pin, task, step, active, *, dependency=False):
        key = _label(pin.get("plugin_id"))
        version = _label(pin.get("version") or pin.get("plugin_version"))
        if not key or not version:
            self.error("tasks", "insights.invalid_pin")
            self.incomplete |= active
            return
        row = self.plugin(source, dict(id=key, version=version, availability="unavailable"), historical=True)
        if row is None:
            self.incomplete |= active
            return
        if active:
            reason = "pending_reconciliation" if task["state"] == "RECOVERY_REQUIRED" else "active_task"
            if reason not in row["blockers"]:
                row["blockers"].append(reason)
        records = row["active_tasks" if active else "history"]
        if len(records) >= 8 or self.links >= 384:
            self.truncated = True
            return
        op = step.get("operation_id") or pin.get("reservation_id")
        if not isinstance(op, str) or not re.fullmatch(re.escape(task["id"]) + r"/step/[1-9]\d{0,8}", op):
            op = None
        entry = dict(plugin_id=key, task_id=task["id"], trace_id=_label(task["trace_id"]),
                     operation_id=op, tool=_label(step.get("tool")), state=_label(task["state"]),
                     step_state=_label(step.get("status")), version=version, binding=_digest(pin.get("binding")),
                     role="dependency" if dependency else "provider")
        evidence = step.get("evidence")
        for field in ("model_digest", "profile_digest", "calibration_digest", "content_digest"):
            entry[field] = _digest(pin.get(field))
            if field != "content_digest" and not dependency and not entry[field] and isinstance(evidence, dict):
                entry[field] = _digest(evidence.get(field))
        if not dependency and not entry["model_digest"] and isinstance(evidence, dict):
            entry["model_digest"] = _digest(evidence.get("model_sha256"))
        if not dependency and op and entry["binding"]:
            self.durations[(task["id"], op, entry["tool"], entry["binding"])].append(row)
        self.links += 1
        records.append(entry)

    def step(self, task, step, active):
        for name, source in (("soft_pin", "v2_soft"), ("physical_pin", "physical")):
            if name not in step:
                continue
            pin = step[name]
            self.record(source, pin, task, step, active)
            if source == "v2_soft":
                for owner, fields in pin.get("dependencies", {}).items():
                    if owner != pin["plugin_id"]:
                        dep = dict(plugin_id=owner, version=fields[0], content_digest=fields[1],
                                   reservation_id=pin.get("reservation_id"))
                        self.record(source, dep, task, step, active, dependency=True)
            break
        else:
            # Legacy steps have no provider pin. Only attribute exact current binding matches.
            for source in ("v1_tool", "derived"):
                key = (source, step.get("tool"), step.get("version"))
                row = self.rows.get(key)
                if row and row["binding"] and row["binding"] == step.get("binding"):
                    self.record(source, dict(plugin_id=row["id"], version=row["version"],
                                             binding=row["binding"]), task, step, active)
        for pin in step.get("verification", {}).get("pins", []):
            self.record("v1_service", pin, task, step, active, dependency=True)

    def ledger(self, db, samples):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Use the owner's state index for current work. Latest history is independently bounded.
        positions = {}
        for state in _ACTIVE:
            rows = db.execute("SELECT rowid FROM tasks WHERE state=? ORDER BY due,created LIMIT ?",
                              (state, _MAX_TASKS + 1))
            for pos, in rows:
                if len(positions) >= _MAX_TASKS:
                    self.truncated = self.incomplete = True
                    break
                positions[pos] = True
        for pos, in db.execute("SELECT rowid FROM tasks ORDER BY rowid DESC LIMIT ?", (_MAX_TASKS,)):
            positions.setdefault(pos, False)
        join = "LEFT JOIN task_triggers tr ON tr.task_id=t.id" if "task_triggers" in tables else ""
        trace = "coalesce(tr.trace_id,t.id)" if join else "t.id"
        sql = f"""SELECT t.id,t.state,t.cursor,{trace} AS trace_id,
            CASE WHEN length(CAST(t.steps AS BLOB))<=? THEN t.steps END AS steps
            FROM tasks t {join} WHERE t.rowid=?"""
        for pos, current in positions.items():
            task = db.execute(sql, (task_facts.MAX_CONTEXT_BYTES, pos)).fetchone()
            raw = task["steps"]
            if not isinstance(raw, str) or len(raw) + self.consumed > _MAX_READ:
                self.truncated = True
                self.incomplete |= current
                continue
            self.consumed += len(raw)
            try:
                steps = json.loads(raw)
                if not _label(task["id"]) or not isinstance(steps, list) or len(steps) > 128:
                    raise ValueError("invalid task")
                for index, step in enumerate(steps):
                    active = task["state"] in _ACTIVE and index >= task["cursor"]
                    self.step(task, step, active)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
                self.error("tasks", "insights.invalid_task")
                self.incomplete |= current

        if "events" not in tables:
            self.error("events", "insights.events_missing")
            return
        for task_id, op, raw in db.execute("""SELECT task_id,operation_id,
               CASE WHEN kind='tool.response' AND length(CAST(payload AS BLOB))<=32768 THEN payload END
               FROM events ORDER BY seq DESC LIMIT ?""", (_MAX_EVENTS,)):
            if not raw:
                continue
            try:
                trace = json.loads(raw)["trace"]
                duration = trace["duration_ms"]
                if (trace["layer"] != "tool" or type(duration) not in (int, float)
                        or not 0 <= duration < 86400000):
                    raise ValueError("invalid tool response")
                samples.append(duration)
                key = (task_id, op, trace["module"], _digest(trace.get("binding")))
                for row in self.durations.get(key, []):
                    row.setdefault("_samples", []).append(duration)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                self.error("events", "insights.invalid_response")

    def snapshot(self, task_db, services, rss_mib):
        self.discover(services)
        samples = []
        try:
            if task_db is None:
                raise OSError("task database missing")
            with task_facts.read_db(task_db) as db:
                self.ledger(db, samples)
        except (OSError, sqlite3.Error):
            self.incomplete = True
            self.error("tasks", "insights.ledger_unavailable")
        if self.incomplete:
            self.error("tasks", "insights.incomplete_active_set")
        resources = dict(scope="agent_process", cpu_seconds=round(time.process_time(), 4), rss_mib=rss_mib,
                         gpu_mib=None, inference_p95_ms=None, **_latency(samples))
        result = dict(schema_version=1, observed_at_ms=time.time_ns() // 1000000, degraded=bool(self.errors),
                      errors=self.errors, resources=resources, plugins=[], truncated=self.truncated,
                      window=dict(recent_tasks=_MAX_TASKS, active_tasks=_MAX_TASKS, events=_MAX_EVENTS))
        remaining = _MAX_REPLY - 8192
        for row in sorted(self.rows.values(), key=lambda r: not r["active_tasks"]):
            if self.incomplete:
                row["blockers"].append("history_incomplete")
            row.update(_latency(row.pop("_samples", [])))
            remaining -= len(json.dumps(row).encode()) + 2
            if remaining < 0:
                result["truncated"] = True
                break
            result["plugins"].append(row)
        return result


def read(task_db, services, rss_mib):
    if not _GATE.acquire(blocking=False):
        return 503, {"code": "insights.busy"}
    try:
        return 200, Observation().snapshot(task_db, services, rss_mib)
    finally:
        _GATE.release()
