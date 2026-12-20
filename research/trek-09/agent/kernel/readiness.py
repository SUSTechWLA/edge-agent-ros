"""SDD-146. Journal-owned readiness side table. No external ingress or dispatch."""
from collections import deque
from dataclasses import asdict
import json
import sqlite3
import time
import uuid

from edge_contracts.readiness import ReadyPort, WaitKey


class ReadyQueue:
    """Exactly one owner and one worker per queue, as in Journal.wait_due.

    The producer holds a private in-process callback, not a database handle.
    Rows exist only while needed. Restarts forget every callback and use
    persisted task state. All *_locked methods share the Journal transaction.
    """
    LIMIT = 64

    def __init__(self, journal, mode):
        if mode not in ("shadow", "on"):
            raise ValueError("invalid readiness mode")
        self.owner = journal
        self.db = journal.db
        self.boot = uuid.uuid4().hex
        self.active = mode == "on"
        self.closed = False
        self.overflow = 0
        self._claims = {}
        self._samples = {k: deque(maxlen=64) for k in ("revision", "receipt", "candidate")}
        with journal.lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS ready_waits(
                task TEXT, kind TEXT, generation TEXT NOT NULL, context TEXT NOT NULL,
                deadline INTEGER NOT NULL, seen INTEGER DEFAULT 0, consumed INTEGER DEFAULT 0,
                parked INTEGER DEFAULT 0, fallback REAL, received INTEGER, PRIMARY KEY(task,kind))""")
            if "received" not in {r[1] for r in self.db.execute("PRAGMA table_info(ready_waits)")}:
                self.db.execute("ALTER TABLE ready_waits ADD COLUMN received INTEGER")
            # Never carry a monotonic timestamp across processes.
            self._reset_locked()

    def metrics(self):
        """Last 64 local intervals per kind. An empty sample has no latency."""
        with self.owner.lock:
            out = {}
            for kind, values in self._samples.items():
                ms = sorted(round(n/1e6, 4) for n in values)
                n = len(ms)
                out[kind] = dict(n=n, p95_ms=ms[(95*n-1)//100] if n else None,
                                 max_ms=ms[-1] if n else None)
            return out

    def revised(self, started):
        elapsed = time.monotonic_ns() - started
        with self.owner.lock:
            self._samples["revision"].append(elapsed)

    def begin(self, task, kind, op=None):
        # Called at the actual query boundary, not when a sleeping worker wakes.
        with self.owner.lock:
            pending = self._claims.pop(kind, None)
            if pending and pending[:2] == (task["id"], op):
                self._samples[kind].append(time.monotonic_ns() - pending[2])

    def _reset_locked(self):
        self._claims.clear()
        for row in self.db.execute("SELECT * FROM ready_waits WHERE parked=1 AND seen>consumed"):
            self._restore_locked(row)
        self.db.execute("DELETE FROM ready_waits")

    def close(self):
        with self.owner.lock, self.db:
            self.closed = True
            self._reset_locked()
        self.owner.notify_work()

    def _row(self, task_id, kind):
        return self.db.execute("SELECT * FROM ready_waits WHERE task=? AND kind=?",
                               (task_id, kind)).fetchone()

    def arm(self, task, kind, binding, *, operation=None, stage=None, request=None, lifetime=20.):
        """Register before I/O. Never attach to an unknown or unissued operation."""
        if kind not in ("receipt", "candidate") or not binding or not 0 < lifetime <= 86400:
            return None
        identity = task["id"]
        with self.owner.lock, self.db:
            if self.closed:
                return None
            current = self.owner.get(identity)
            if not current or current["state"] not in ("RUNNING", "WAITING", "PLANNING"):
                return None
            seq = current.get("sequence") or {}
            if current["trace_id"] != task["trace_id"]:
                return None
            if kind == "candidate":
                if (not seq or not self.owner.sequence_active(task) or
                        stage not in (seq["active"], seq["active"]+1) or
                        stage >= len(seq["stages"]) or not request):
                    return None
            else:
                index = current["cursor"]
                step = current["steps"][index:index+1]
                if (current["state"] == "PLANNING" or not step or step[0]["status"] != "RUNNING"
                        or not operation or step[0].get("operation_id") != operation
                        or step[0].get("binding") != binding):
                    return None
                stage = seq.get("active", 0)
            row = self._row(identity, kind)
            # Rechecks preserve the provider's watermark and the original dispatch
            # generation. A tail revision must not invalidate its still-active action.
            if row and kind == "receipt":
                original = WaitKey(**json.loads(row["context"]))
                if (original.operation_id == operation and original.binding == binding
                        and original.boot_id == self.boot):
                    return self._port(original) if time.monotonic_ns() < original.deadline_ns else None
            if not row and self.db.execute("SELECT count(*) FROM ready_waits").fetchone()[0] >= self.LIMIT:
                self.overflow += 1
                if self.overflow == 1:
                    self.owner.append(current, "ready.capacity", "就绪等待已满，保留定时回查",
                                      {"limit":self.LIMIT}, step=current["cursor"], op=operation)
                return None
            parent = self.db.execute("""SELECT event_id FROM events WHERE task_id=?
                AND (? IS NULL OR (operation_id=? AND kind='dispatch')) ORDER BY seq DESC LIMIT 1""",
                (identity, operation, operation)).fetchone()
            if not parent:
                return None
            key = WaitKey(identity, current["trace_id"], operation, parent[0], request or uuid.uuid4().hex,
                          kind, seq.get("revision", 0), seq.get("epoch", 0), stage, binding, self.boot,
                          uuid.uuid4().hex, time.monotonic_ns()+int(lifetime*1e9))
            self.db.execute("""INSERT OR REPLACE INTO ready_waits(task,kind,generation,context,deadline)
                VALUES(?,?,?,?,?)""", (identity, kind, key.generation, json.dumps(asdict(key)), key.deadline_ns))

        return self._port(key)

    def _port(self, key):
        def deliver(presented, sequence):
            # Object identity is local provenance. Never deserialize this callback.
            if presented is not key or type(sequence) is not int or not 0 < sequence < 2**63:
                return False
            try:
                return self._receive(key, sequence)
            except sqlite3.Error:
                # A failed optional hint must not turn an issued action into a retry.
                return False

        return ReadyPort(key, deliver)

    def _receive(self, key, sequence):
        received = time.monotonic_ns()
        with self.owner.lock, self.db:
            if self.closed or time.monotonic_ns() >= key.deadline_ns:
                return False
            row = self._row(key.task_id, key.kind)
            if not row or row["generation"] != key.generation or row["seen"] >= sequence:
                return False
            task = self.owner.get(key.task_id)
            if not task or task["state"] not in ("PLANNING", "RUNNING", "WAITING"):
                return False
            if key.kind == "candidate":
                seq = task.get("sequence") or {}
                if seq.get("epoch") != key.epoch or seq["active"] > key.stage:
                    return False
            else:
                steps = task["steps"][task["cursor"]:task["cursor"]+1]
                if (not steps or steps[0].get("operation_id") != key.operation_id
                        or steps[0].get("binding") != key.binding or steps[0]["status"] != "RUNNING"):
                    return False
            self.db.execute("""UPDATE ready_waits SET seen=?, received=coalesce(received,?)
                             WHERE task=? AND kind=?""", (sequence, received, key.task_id, key.kind))
            wake = self.active and row["parked"]
            if wake:
                self._advance_locked(key.task_id)
            # Log at most one hint per generation, even on provider bursts.
            if not row["seen"]:
                self.owner.append(task, "ready.hint", "已收到回查提示", {
                    "key": asdict(key), "sequence":sequence, "early":not bool(row["parked"]),
                    "shadow":not self.active}, step=task["cursor"], op=key.operation_id)
        if wake:
            self.owner.notify_work()
        return True

    def _advance_locked(self, task_id):
        self.db.execute("UPDATE tasks SET due=min(due,?) WHERE id=?", (time.time(), task_id))

    def _restore_locked(self, row):
        expected = "PLANNING" if row["kind"] == "candidate" else "WAITING"
        self.db.execute("UPDATE tasks SET due=? WHERE id=? AND state=? AND due<?",
                        (row["fallback"], row["task"], expected, row["fallback"]))

    def park_locked(self, task_id, kind):
        row = self._row(task_id, kind)
        if not row or row["deadline"] <= time.monotonic_ns():
            return
        self.db.execute("""UPDATE ready_waits SET parked=1,
            fallback=(SELECT due FROM tasks WHERE id=?) WHERE task=? AND kind=?""",
            (task_id, task_id, kind))
        if self.active and row["seen"] > row["consumed"]:
            self._advance_locked(task_id)

    def claim_locked(self, task_id, planning):
        """Consume the watermark with ownership. Restore timer on lease loss."""
        kind = "candidate" if planning else "receipt"
        self._claims.pop(kind, None)
        row = self._row(task_id, kind)
        if not row or not row["parked"]:
            return True
        with self.db:
            if self.active and row["seen"] > row["consumed"]:
                self._restore_locked(row)
                if row["deadline"] <= time.monotonic_ns():
                    self.forget_locked(task_id, kind)
                    return time.time() >= row["fallback"]
                key = json.loads(row["context"])
                self._claims[kind] = (task_id, None if planning else key["operation_id"], row["received"])
            self.db.execute("UPDATE ready_waits SET parked=0,consumed=seen,received=NULL WHERE task=? AND kind=?",
                            (task_id, kind))
        return True

    def forget_locked(self, task_id, kind=None):
        if kind:
            self.db.execute("DELETE FROM ready_waits WHERE task=? AND kind=?", (task_id, kind))
        else:
            self.db.execute("DELETE FROM ready_waits WHERE task=?", (task_id,))
