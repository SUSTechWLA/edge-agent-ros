"""SDD-161. Private, local decision journal for the open-floor provider."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Callable

_APPLICATION_ID = 0x54524B46  # TRKF
_SCHEMA = 1


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("journal_invalid_id")


def _encode(value: dict) -> str:
    if not isinstance(value, dict):
        raise ValueError("journal_object_required")
    try:
        raw = json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    except TypeError as exc:
        raise ValueError("journal_invalid_json") from exc
    if json.loads(raw) != value:  # e.g. non-string keys silently rewritten by json.dumps
        raise ValueError("journal_lossy_json")
    return raw


def _digest(raw: str) -> str:
    return sha256(raw.encode("utf-8")).hexdigest()


def _event_id(task, trace, seq, request, payload, reply, state_digest, parent):
    fields = [_SCHEMA, task, trace, seq, request, payload, reply, state_digest, parent]
    return _digest(json.dumps(fields, ensure_ascii=False, separators=(",", ":")))


class Journal:
    """One connection per owning thread. Reducers must never perform I/O or dispatch actions."""

    def __init__(self, path: str | Path):
        fresh = str(path) == ":memory:" or not Path(path).exists()
        self._db = sqlite3.connect(path, timeout=0.25)
        self._version = None
        self._checked = {}
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                if fresh and not self._db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    self._db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                    self._db.execute(f"PRAGMA user_version={_SCHEMA}")
                    self._db.execute("""CREATE TABLE checkpoints (
                        task_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, seq INTEGER NOT NULL,
                        state TEXT NOT NULL, event_id TEXT NOT NULL)""")
                    self._db.execute("""CREATE TABLE events (
                        task_id TEXT NOT NULL, seq INTEGER NOT NULL, request_id TEXT NOT NULL,
                        payload TEXT NOT NULL, reply TEXT NOT NULL, state_digest TEXT NOT NULL,
                        parent_event_id TEXT, event_id TEXT NOT NULL,
                        PRIMARY KEY(task_id, seq), UNIQUE(task_id, request_id))""")
                self._check_schema()
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
        except BaseException:
            self.close()
            raise

    def _check_schema(self):
        tables = self._db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        if (self._db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                or self._db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA
                or {row[0] for row in tables} != {"checkpoints", "events"}):
            raise ValueError("journal_schema_mismatch")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self, write=False):
        if self._db.in_transaction:
            raise ValueError("journal_reentrant")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            # SQLite increments this value for commits by *other* connections.
            version = self._db.execute("PRAGMA data_version").fetchone()[0]
            if version != self._version:
                self._check_schema()
                self._checked.clear()
                self._version = version
            yield

    def _snapshot(self, task_id: str, *, export=False):
        """Validate the chain once per external change. Hot writes only read the indexed head."""
        _identifier(task_id)
        row = self._db.execute("SELECT trace_id,seq,state,event_id FROM checkpoints WHERE task_id=?",
                               (task_id,)).fetchone()
        if row is None:
            if self._db.execute("SELECT 1 FROM events WHERE task_id=? LIMIT 1", (task_id,)).fetchone():
                raise ValueError("journal_missing_checkpoint")
            return None, 0, None, None, []

        trace, seq, state, head = row
        _identifier(trace)
        if type(seq) is not int or seq < 1 or not isinstance(state, str):
            raise ValueError("journal_invalid_checkpoint")
        stamp = (trace, seq, _digest(state), head)
        records = []
        if export or self._checked.get(task_id) != stamp:
            parent, count, digest = None, 0, None
            rows = self._db.execute("""SELECT seq,request_id,payload,reply,state_digest,parent_event_id,event_id
                                       FROM events WHERE task_id=? ORDER BY seq""", (task_id,))
            for index, request, payload, reply, digest, prev, event in rows:
                count += 1
                if (index != count or prev != parent
                        or not all(isinstance(v, str) for v in (request, payload, reply, digest, event))
                        or event != _event_id(task_id, trace, index, request, payload, reply, digest, prev)):
                    raise ValueError("journal_invalid_event")
                if export:
                    records.append(dict(seq=index, task_id=task_id, trace_id=trace, request_id=request,
                                        payload=json.loads(payload), reply=json.loads(reply), state_digest=digest,
                                        event_id=event, parent_event_id=prev))
                parent = event
            if (trace, count, digest, parent) != stamp:
                raise ValueError("journal_checkpoint_mismatch")
            self._checked[task_id] = stamp
        return trace, seq, json.loads(state), head, records

    def load(self, task_id: str) -> dict | None:
        with self._transaction():
            return self._snapshot(task_id)[2]

    def events(self, task_id: str) -> list[dict]:
        with self._transaction():
            return self._snapshot(task_id, export=True)[4]

    def apply(self, task_id: str, trace_id: str, request_id: str, payload: dict,
              reduce: Callable[[dict | None], tuple[dict, dict]]) -> dict:
        """Commit exactly one decision per (task_id, request_id), or return the original reply."""
        _identifier(trace_id)
        _identifier(request_id)
        raw = _encode(payload)
        with self._transaction(write=True):
            trace, seq, state, parent, _ = self._snapshot(task_id)
            if trace is not None and trace != trace_id:
                raise ValueError("journal_trace_conflict")
            prior = self._db.execute("SELECT payload,reply FROM events WHERE task_id=? AND request_id=?",
                                     (task_id, request_id)).fetchone()
            if prior:
                if prior[0] != raw:
                    raise ValueError("journal_request_conflict")
                return json.loads(prior[1])

            updated, reply = reduce(state)
            state_raw, reply_raw = _encode(updated), _encode(reply)
            digest = _digest(state_raw)
            seq += 1
            event = _event_id(task_id, trace_id, seq, request_id, raw, reply_raw, digest, parent)
            self._db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                             (task_id, seq, request_id, raw, reply_raw, digest, parent, event))
            self._db.execute("""INSERT INTO checkpoints VALUES(?,?,?,?,?)
                                ON CONFLICT(task_id) DO UPDATE SET seq=excluded.seq,
                                state=excluded.state, event_id=excluded.event_id""",
                             (task_id, trace_id, seq, state_raw, event))
        self._checked[task_id] = (trace_id, seq, digest, event)
        return json.loads(reply_raw)
