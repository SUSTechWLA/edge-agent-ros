"""Atomically replace the session checkpoint owned by a survey worker, with optional SQLite WAL incremental store."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time


def _compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def checkpoint(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


class SessionWalStore:
    """Incremental SQLite WAL store eliminating full-file JSON fsync write amplification on edge eMMC/NVMe."""

    def __init__(self, json_path: Path, *, flush_interval_s: float = 15.0):
        self.json_path = Path(json_path)
        self.db_path = self.json_path.with_name(self.json_path.stem + ".wal.sqlite3")
        self.flush_interval_s = max(1.0, float(flush_interval_s))
        self._last_json_flush_mono = 0.0
        self._row_digests: dict[str, str] = {}
        self._terminal_seen: dict[str, tuple] = {}
        self.db = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5.0)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA cache_size=-2048;
            PRAGMA temp_store=MEMORY;
            CREATE TABLE IF NOT EXISTS session_rows (
              session_id TEXT PRIMARY KEY,
              seq INTEGER NOT NULL,
              payload TEXT NOT NULL,
              sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS store_meta (
              singleton INTEGER PRIMARY KEY CHECK(singleton=1),
              seq INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO store_meta VALUES(1, 0);
        """)

    def load(self) -> dict:
        rows_wal: dict = {}
        for sid, payload, sha in self.db.execute("SELECT session_id, payload, sha256 FROM session_rows ORDER BY rowid ASC"):
            obj = json.loads(payload)
            rows_wal[sid] = obj
            self._row_digests[sid] = sha
            self._terminal_seen[sid] = (obj.get("status"), obj.get("phase"))
        if self.json_path.is_file():
            try:
                rows_json = json.loads(self.json_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rows_json = {}
            if isinstance(rows_json, dict) and rows_json:
                if not rows_wal:
                    self.save(rows_json, force_json=False)
                    return rows_json
                for sid, val in rows_json.items():
                    if sid not in rows_wal:
                        rows_wal[sid] = val
        return rows_wal

    def save(self, sanitized_rows: dict, *, force_json: bool = False) -> int:
        dirty_items: list[tuple[str, str, str, tuple]] = []
        removed_ids = set(self._row_digests) - set(sanitized_rows)
        milestone_changed = bool(removed_ids)
        for sid, row in sanitized_rows.items():
            raw = _compact_json(row)
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            state_sig = (row.get("status"), row.get("phase"))
            if sid not in self._row_digests:
                milestone_changed = True
            elif self._terminal_seen.get(sid) != state_sig and (
                row.get("status") in ("SUCCEEDED", "BLOCKED", "RECOVERY_REQUIRED")
                or row.get("phase") == "SCAN_PAUSED"
            ):
                milestone_changed = True
            if self._row_digests.get(sid) != digest:
                dirty_items.append((sid, raw, digest, state_sig))

        bytes_written = 0
        if dirty_items or removed_ids:
            with self.db:
                seq = int(self.db.execute("SELECT seq FROM store_meta WHERE singleton=1").fetchone()[0]) + 1
                self.db.execute("UPDATE store_meta SET seq=? WHERE singleton=1", (seq,))
                for sid in removed_ids:
                    self.db.execute("DELETE FROM session_rows WHERE session_id=?", (sid,))
                for sid, raw, digest, _state_sig in dirty_items:
                    self.db.execute(
                        "INSERT INTO session_rows(session_id, seq, payload, sha256) VALUES(?,?,?,?) "
                        "ON CONFLICT(session_id) DO UPDATE SET seq=excluded.seq, payload=excluded.payload, sha256=excluded.sha256",
                        (sid, seq, raw, digest),
                    )
                    bytes_written += len(raw)
            # Advance in-memory digest cache ONLY after the SQLite transaction commits cleanly.
            for sid in removed_ids:
                self._row_digests.pop(sid, None)
                self._terminal_seen.pop(sid, None)
            for sid, _raw, digest, state_sig in dirty_items:
                self._row_digests[sid] = digest
                self._terminal_seen[sid] = state_sig

        now_m = time.monotonic()
        if force_json or milestone_changed or not self.json_path.is_file() or (
            dirty_items and (now_m - self._last_json_flush_mono) >= self.flush_interval_s
        ):
            checkpoint(self.json_path, sanitized_rows)
            self._last_json_flush_mono = now_m
        return bytes_written

    def close(self) -> None:
        try:
            self.db.close()
        except sqlite3.Error:
            pass
