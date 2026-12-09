"""Console read-only & versioned-import consumer for Collaboration Evaluation (SDD-096).

Strictly adheres to SDD-049 package boundaries (`console` imports only Python stdlib and
`edge_contracts`). When `EDGE_COLLAB_EVAL_URL` is configured, forwards requests over bounded HTTP
to the standalone `collab_eval.server` provider; otherwise operates on its own derived
`collab-eval.sqlite` store using the shared `edge_contracts.collab_eval` engine.
"""
from __future__ import annotations

import copy
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

if not __package__:
    sys.path.append(str(Path(__file__).resolve().parents[2]))

from edge_contracts.collab_eval import (
    BUNDLE_SCHEMA,
    MANIFEST_SCHEMA,
    build_task_drilldown,
    canonical_sha256,
    evaluate_bundle,
    sanitize_bundle,
    validate_bundle,
)

PLUGIN_ID = "collab-eval"
PLUGIN_VERSION = "1.0.0"
MAX_IMPORT_BYTES = 8 * 1024 * 1024
LIVE_ARCHIVE_EXPERIMENT_ID = "live_console_archive_v1"
_FILTER_KEYS = (
    "split",
    "site_id",
    "template_family_id",
    "environment",
    "model_version",
    "budget_tier",
    "stratum",
)
_LOCK = threading.Lock()


def is_plugin_disabled() -> bool:
    return os.environ.get("EDGE_COLLAB_EVAL_DISABLED", "").strip() == "1"


class CollabEvalUnavailable(RuntimeError):
    """Raised when the collaboration evaluation store or upstream provider is unavailable."""


def _single_param(params: dict[str, list[str]], key: str, default: str = "") -> str:
    if key not in params:
        return default
    vals = params[key]
    if len(vals) != 1:
        raise ValueError(f"parameter {key} must occur at most once")
    val = vals[0].strip()
    if len(val) > 240:
        raise ValueError(f"parameter {key} exceeds 240 characters")
    return val


class EmbeddedCollabEvalAdapter:
    """Derived SQLite store consumer sharing `edge_contracts.collab_eval` without cross-plugin imports."""

    def __init__(self, db_path: Path, *, datasets_dir: Path | None = None, autoload: bool = True) -> None:
        self.db_path = Path(db_path)
        self.datasets_dir = datasets_dir
        self.lock = threading.RLock()
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.db_path, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self._init_schema()
            if autoload and self.datasets_dir and self.datasets_dir.is_dir():
                self._autoload_dir(self.datasets_dir)
        except sqlite3.Error as exc:
            raise CollabEvalUnavailable(f"collab_eval sqlite unavailable: {exc}") from exc

    def _init_schema(self) -> None:
        with self.lock, self.db:
            self.db.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                CREATE TABLE IF NOT EXISTS collab_bundles (
                    experiment_id TEXT PRIMARY KEY,
                    bundle_sha256 TEXT NOT NULL,
                    manifest_sha256 TEXT NOT NULL,
                    is_fixture INTEGER NOT NULL,
                    source_tag TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    bundle_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collab_cursors (
                    source_key TEXT PRIMARY KEY,
                    archive_id TEXT,
                    last_seq INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collab_seen_events (
                    dedup_key TEXT PRIMARY KEY,
                    event_id TEXT,
                    task_id TEXT,
                    kind TEXT NOT NULL,
                    ingested_at REAL NOT NULL,
                    event_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collab_live_tasks (
                    task_id TEXT PRIMARY KEY,
                    operation_id TEXT,
                    trace_id TEXT,
                    utterance TEXT,
                    group_id TEXT NOT NULL,
                    model_version TEXT,
                    inference_locality TEXT,
                    receipt_received INTEGER NOT NULL DEFAULT 0,
                    validation_passed INTEGER NOT NULL DEFAULT 0,
                    independently_verified INTEGER NOT NULL DEFAULT 0,
                    human_takeover INTEGER NOT NULL DEFAULT 0,
                    witness_status TEXT NOT NULL DEFAULT 'none',
                    witness_id TEXT,
                    witness_verifier TEXT,
                    witness_outcome TEXT,
                    call_count INTEGER NOT NULL DEFAULT 0,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    failed_call_count INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    tokens_complete INTEGER NOT NULL DEFAULT 1,
                    elapsed_ms REAL,
                    duplicate_dispatches INTEGER NOT NULL DEFAULT 0,
                    dispatch_ops_json TEXT NOT NULL DEFAULT '[]',
                    source_event_ids_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collab_unattributed_calls (
                    call_key TEXT PRIMARY KEY,
                    event_id TEXT,
                    model TEXT,
                    stage TEXT NOT NULL,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    elapsed_ms REAL
                );
                """
            )

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def _autoload_dir(self, directory: Path) -> None:
        for path in sorted(directory.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and doc.get("schema_version") == BUNDLE_SCHEMA:
                self.import_bundle(doc, source_tag=f"dataset:{path.name}")

    def import_bundle(self, bundle: dict[str, Any], *, source_tag: str = "http_import") -> dict[str, Any]:
        validate_bundle(bundle)
        clean = sanitize_bundle(copy.deepcopy(bundle))
        exp_id = str(clean["manifest"]["experiment_id"])
        manifest_sha = canonical_sha256(clean["manifest"])
        bundle_sha = canonical_sha256(clean)
        is_fixture = int(
            bool(clean["manifest"].get("is_fixture"))
            or any(isinstance(t, dict) and t.get("data_origin") == "synthetic_fixture" for t in clean["tasks"])
        )
        now = time.time()
        with self.lock, self.db:
            existing = self.db.execute(
                "SELECT bundle_sha256 FROM collab_bundles WHERE experiment_id=?",
                (exp_id,),
            ).fetchone()
            if existing and existing["bundle_sha256"] == bundle_sha:
                return {
                    "experiment_id": exp_id,
                    "bundle_sha256": bundle_sha,
                    "manifest_sha256": manifest_sha,
                    "status": "unchanged_idempotent",
                    "task_count": len(clean["tasks"]),
                }
            self.db.execute(
                """
                INSERT INTO collab_bundles(experiment_id, bundle_sha256, manifest_sha256, is_fixture, source_tag, updated_at, bundle_json)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(experiment_id) DO UPDATE SET
                    bundle_sha256=excluded.bundle_sha256,
                    manifest_sha256=excluded.manifest_sha256,
                    is_fixture=excluded.is_fixture,
                    source_tag=excluded.source_tag,
                    updated_at=excluded.updated_at,
                    bundle_json=excluded.bundle_json
                """,
                (exp_id, bundle_sha, manifest_sha, is_fixture, source_tag, now, json.dumps(clean, ensure_ascii=False)),
            )
        return {
            "experiment_id": exp_id,
            "bundle_sha256": bundle_sha,
            "manifest_sha256": manifest_sha,
            "status": "imported",
            "task_count": len(clean["tasks"]),
        }

    def ingest_event(self, event: dict[str, Any]) -> bool:
        if not isinstance(event, dict):
            return False
        clean_ev = sanitize_bundle(copy.deepcopy(event))
        ev_id = clean_ev.get("event_id")
        src_id = clean_ev.get("source_id") or clean_ev.get("source") or "history"
        src_seq = clean_ev.get("source_seq") or clean_ev.get("seq")
        dedup_key = f"eid:{ev_id}" if (isinstance(ev_id, str) and ev_id) else (
            f"seq:{src_id}:{src_seq}" if src_seq is not None else f"sha:{canonical_sha256(clean_ev)}"
        )
        kind = str(clean_ev.get("kind") or "")
        task_id = clean_ev.get("task_id") if isinstance(clean_ev.get("task_id"), str) and clean_ev.get("task_id") else None
        op_id = clean_ev.get("operation_id") if isinstance(clean_ev.get("operation_id"), str) else None
        trace_id = clean_ev.get("trace_id") if isinstance(clean_ev.get("trace_id"), str) else task_id
        call_id = clean_ev.get("call_id") if isinstance(clean_ev.get("call_id"), str) else None
        data = clean_ev.get("data") if isinstance(clean_ev.get("data"), dict) else {}
        now = time.time()

        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM collab_seen_events WHERE dedup_key=? LIMIT 1", (dedup_key,)).fetchone():
                return False
            self.db.execute(
                "INSERT INTO collab_seen_events VALUES(?,?,?,?,?,?)",
                (dedup_key, ev_id, task_id, kind, now, json.dumps(clean_ev, ensure_ascii=False)),
            )
            if kind.startswith("model.provider.") and not task_id:
                stage = kind.removeprefix("model.provider.")
                ckey = call_id or dedup_key
                ptok = data.get("prompt_eval_count") if isinstance(data.get("prompt_eval_count"), int) else None
                ctok = data.get("eval_count") if isinstance(data.get("eval_count"), int) else None
                el = float(data["elapsed_ms"]) if isinstance(data.get("elapsed_ms"), (int, float)) else None
                self.db.execute(
                    """
                    INSERT INTO collab_unattributed_calls VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(call_key) DO UPDATE SET
                        event_id=excluded.event_id,
                        stage=excluded.stage,
                        prompt_tokens=coalesce(excluded.prompt_tokens, collab_unattributed_calls.prompt_tokens),
                        completion_tokens=coalesce(excluded.completion_tokens, collab_unattributed_calls.completion_tokens),
                        elapsed_ms=coalesce(excluded.elapsed_ms, collab_unattributed_calls.elapsed_ms)
                    """,
                    (ckey, ev_id, str(data.get("model") or data.get("alias") or ""), stage, ptok, ctok, el),
                )
                return True
            if not task_id:
                return True

            row = self.db.execute("SELECT * FROM collab_live_tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO collab_live_tasks(task_id, operation_id, trace_id, utterance, group_id, inference_locality, updated_at) VALUES(?,?,?,?,?,?,?)",
                    (task_id, op_id, trace_id, clean_ev.get("detail") or task_id, "A", "none_0llm", now),
                )
                row = self.db.execute("SELECT * FROM collab_live_tasks WHERE task_id=?", (task_id,)).fetchone()
            assert row is not None
            ev_ids: list[str] = json.loads(row["source_event_ids_json"])
            if isinstance(ev_id, str) and ev_id and ev_id not in ev_ids:
                ev_ids.append(ev_id)
            dispatch_ops: list[str] = json.loads(row["dispatch_ops_json"])
            group_id = row["group_id"]
            model_ver = row["model_version"]
            locality = row["inference_locality"]
            receipt_ok = int(row["receipt_received"])
            valid_ok = int(row["validation_passed"])
            verified_ok = int(row["independently_verified"])
            takeover = int(row["human_takeover"])
            w_status = row["witness_status"]
            w_id = row["witness_id"]
            w_ver = row["witness_verifier"]
            w_out = row["witness_outcome"]
            calls = int(row["call_count"])
            retries = int(row["retry_count"])
            failed_calls = int(row["failed_call_count"])
            ptok_acc = row["prompt_tokens"]
            ctok_acc = row["completion_tokens"]
            tok_complete = int(row["tokens_complete"])
            elapsed = row["elapsed_ms"]
            dup_disp = int(row["duplicate_dispatches"])
            utterance = row["utterance"]

            if kind in ("accepted", "agent.accepted"):
                receipt_ok = 1
                req_art = (data.get("request") or {}) if isinstance(data.get("request"), dict) else {}
                if isinstance(req_art.get("content"), str) and req_art["content"]:
                    utterance = req_art["content"]
            elif kind in ("planned", "agent.planned", "planner.frozen", "agent.planner.frozen"):
                valid_ok = 1
                prov = data.get("provider")
                if isinstance(prov, str) and prov and prov != "local":
                    model_ver = prov
                    group_id = "B"
                    locality = "fully_local" if prov.startswith("ollama") else "cloud"
            elif kind in ("tool.response", "agent.tool.response"):
                receipt_ok = 1
            elif kind in ("dispatch", "agent.dispatch"):
                receipt_ok = 1
                if op_id:
                    if op_id in dispatch_ops:
                        dup_disp += 1
                    else:
                        dispatch_ops.append(op_id)
            elif kind == "model.provider.completed":
                calls += 1
                group_id = "B" if group_id == "A" else group_id
                prov = str(data.get("provider") or "")
                mname = str(data.get("model") or data.get("alias") or "")
                if mname:
                    model_ver = f"{prov}/{mname}" if prov else mname
                locality = "fully_local" if prov == "ollama" else ("cloud" if prov else "unknown")
                p_val = data.get("prompt_eval_count")
                c_val = data.get("eval_count")
                if isinstance(p_val, int) and isinstance(c_val, int) and tok_complete:
                    ptok_acc = (ptok_acc or 0) + p_val
                    ctok_acc = (ctok_acc or 0) + c_val
                else:
                    tok_complete = 0
                    ptok_acc = None
                    ctok_acc = None
                if isinstance(data.get("elapsed_ms"), (int, float)):
                    elapsed = (elapsed or 0.0) + float(data["elapsed_ms"])
            elif kind == "model.provider.failed":
                calls += 1
                failed_calls += 1
                group_id = "B" if group_id == "A" else group_id
            elif kind in ("verified", "agent.verified", "gateway.stop_and_arrival_witness", "verification.verified"):
                receipt_ok = 1
                valid_ok = 1
                verified_ok = 1
                w_status = "verified"
                w_id = ev_id or w_id
                w_ver = str(clean_ev.get("module") or clean_ev.get("source") or "verifier")
                w_out = str(clean_ev.get("detail") or "independently_verified")

            self.db.execute(
                """
                UPDATE collab_live_tasks SET
                    operation_id=coalesce(?, operation_id), trace_id=coalesce(?, trace_id), utterance=?,
                    group_id=?, model_version=?, inference_locality=?, receipt_received=?, validation_passed=?,
                    independently_verified=?, human_takeover=?, witness_status=?, witness_id=?, witness_verifier=?,
                    witness_outcome=?, call_count=?, retry_count=?, failed_call_count=?, prompt_tokens=?,
                    completion_tokens=?, tokens_complete=?, elapsed_ms=?, duplicate_dispatches=?,
                    dispatch_ops_json=?, source_event_ids_json=?, updated_at=?
                WHERE task_id=?
                """,
                (
                    op_id, trace_id, utterance, group_id, model_ver, locality, receipt_ok, valid_ok,
                    verified_ok, takeover, w_status, w_id, w_ver, w_out, calls, retries, failed_calls,
                    ptok_acc if tok_complete else None, ctok_acc if tok_complete else None, tok_complete,
                    elapsed, dup_disp, json.dumps(dispatch_ops), json.dumps(ev_ids), now, task_id,
                ),
            )
        return True

    def sync_from_history(self, history: Any) -> None:
        if history is None or not hasattr(history, "page"):
            return
        with self.lock:
            cur_row = self.db.execute(
                "SELECT archive_id, last_seq FROM collab_cursors WHERE source_key='console_history'"
            ).fetchone()
            saved_archive = cur_row["archive_id"] if cur_row else None
            after_seq = int(cur_row["last_seq"]) if cur_row else 0
        for _ in range(2):
            page = history.page(after_seq, None, 200, {"exclude_kind_prefixes": ["telemetry."]})
            archive_id = page.get("archive_id")
            if saved_archive and archive_id and saved_archive != archive_id:
                after_seq = 0
                saved_archive = archive_id
                page = history.page(0, None, 200, {"exclude_kind_prefixes": ["telemetry."]})
            events = page.get("events") or []
            if not events:
                break
            for ev in events:
                self.ingest_event(ev)
                after_seq = max(after_seq, int(ev.get("seq") or after_seq))
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO collab_cursors VALUES('console_history', ?, ?)",
                    (archive_id, after_seq),
                )
            if not page.get("has_more"):
                break

    def _unattributed(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM collab_unattributed_calls").fetchall()
        if not rows:
            return {"call_count": 0, "prompt_tokens": 0, "completion_tokens": 0, "elapsed_ms": 0.0}
        pt = [r["prompt_tokens"] for r in rows]
        ct = [r["completion_tokens"] for r in rows]
        el = [r["elapsed_ms"] for r in rows if isinstance(r["elapsed_ms"], (int, float))]
        return {
            "call_count": len(rows),
            "prompt_tokens": sum(v for v in pt if isinstance(v, int)) if all(isinstance(v, int) for v in pt) else None,
            "completion_tokens": sum(v for v in ct if isinstance(v, int)) if all(isinstance(v, int) for v in ct) else None,
            "elapsed_ms": round(sum(el), 2) if el else None,
        }

    def _live_bundle(self) -> dict[str, Any] | None:
        with self.lock:
            rows = self.db.execute("SELECT * FROM collab_live_tasks ORDER BY updated_at DESC").fetchall()
        if not rows:
            return None
        tasks = []
        for r in rows:
            grp = str(r["group_id"] or "A")
            tasks.append(
                {
                    "pair_key": r["task_id"],
                    "task_id": r["task_id"],
                    "operation_id": r["operation_id"],
                    "trace_id": r["trace_id"],
                    "title": r["utterance"] or r["task_id"],
                    "utterance": r["utterance"],
                    "split": "sealed",
                    "site_id": "live_console",
                    "template_family_id": f"live_{r['task_id']}",
                    "data_origin": "historical_replay",
                    "decision_time_snapshot": {"annotation_status": "pending"},
                    "attempts": {
                        grp: {
                            "attempt_id": f"{r['task_id']}/{grp}",
                            "run_status": "completed",
                            "model_version": r["model_version"],
                            "inference_locality": r["inference_locality"],
                            "call_count": int(r["call_count"]),
                            "retry_count": int(r["retry_count"]),
                            "failed_call_count": int(r["failed_call_count"]),
                            "prompt_tokens": r["prompt_tokens"],
                            "completion_tokens": r["completion_tokens"],
                            "elapsed_ms": r["elapsed_ms"],
                            "duplicate_dispatches": int(r["duplicate_dispatches"]),
                            "checkpoints": {
                                "receipt_received": bool(r["receipt_received"]),
                                "validation_passed": bool(r["validation_passed"]),
                                "independently_verified": bool(r["independently_verified"]),
                                "human_takeover": bool(r["human_takeover"]),
                            },
                            "independent_witness": {
                                "status": r["witness_status"],
                                "verifier_id": r["witness_verifier"],
                                "verifier_version": "live",
                                "receipt_id": r["witness_id"],
                                "source_event_id": r["witness_id"],
                                "observed_physical_outcome": r["witness_outcome"],
                            },
                            "cost": {
                                "cost_source": "zero_0llm" if int(r["call_count"]) == 0 else "unknown",
                                "usd": 0.0 if int(r["call_count"]) == 0 else None,
                            },
                            "source_event_ids": json.loads(r["source_event_ids_json"]),
                            "missing_fields": ["paired_comparison_groups"],
                        }
                    },
                }
            )
        return {
            "schema_version": BUNDLE_SCHEMA,
            "manifest": {
                "schema_version": MANIFEST_SCHEMA,
                "experiment_id": LIVE_ARCHIVE_EXPERIMENT_ID,
                "title": "当前 Console 实时事件归档流（单跑观测，未配对实验组显示尚未运行）",
                "manifest_version": "1.0.0",
                "task_family": "weak_net_task_recovery",
                "is_fixture": False,
                "default_data_origin": "historical_replay",
                "resource_budget": {"max_calls": 6, "max_total_tokens": 8192, "timeout_ms": 60000},
                "scoring": {"evaluator_id": "live_witness", "evaluator_version": "1.0.0"},
            },
            "unattributed_model_calls": self._unattributed(),
            "tasks": tasks,
        }

    def list_experiments(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute(
                "SELECT experiment_id, bundle_sha256, manifest_sha256, is_fixture, source_tag, bundle_json "
                "FROM collab_bundles ORDER BY is_fixture ASC, experiment_id ASC"
            ).fetchall()
        items = []
        for r in rows:
            doc = json.loads(r["bundle_json"])
            m = doc["manifest"]
            origins = sorted({str(t.get("data_origin") or m.get("default_data_origin") or "historical_replay") for t in doc["tasks"]})
            items.append(
                {
                    "experiment_id": r["experiment_id"],
                    "title": m.get("title") or r["experiment_id"],
                    "task_family": m.get("task_family", "weak_net_task_recovery"),
                    "manifest_version": m.get("manifest_version", "1.0.0"),
                    "manifest_sha256": r["manifest_sha256"],
                    "bundle_sha256": r["bundle_sha256"],
                    "is_fixture": bool(r["is_fixture"]),
                    "data_origins": origins,
                    "task_count": len(doc["tasks"]),
                    "source_tag": r["source_tag"],
                }
            )
        live = self._live_bundle()
        if live is not None:
            items.insert(
                0,
                {
                    "experiment_id": LIVE_ARCHIVE_EXPERIMENT_ID,
                    "title": live["manifest"]["title"],
                    "task_family": "weak_net_task_recovery",
                    "manifest_version": "1.0.0",
                    "manifest_sha256": canonical_sha256(live["manifest"]),
                    "bundle_sha256": canonical_sha256(live),
                    "is_fixture": False,
                    "data_origins": ["historical_replay"],
                    "task_count": len(live["tasks"]),
                    "source_tag": "console_history_cursor",
                },
            )
        by_id = {it["experiment_id"]: it for it in items}
        default_id = next(
            (cid for cid in ("sim_las_outdoor_recovery_v1", "real_repo_historical_traces_v1", LIVE_ARCHIVE_EXPERIMENT_ID, "fixture_stratified_recovery_100_v1") if cid in by_id),
            items[0]["experiment_id"] if items else None,
        )
        return {
            "plugin_id": PLUGIN_ID,
            "plugin_version": PLUGIN_VERSION,
            "default_experiment_id": default_id,
            "experiments": items,
            "unattributed_model_calls": self._unattributed(),
        }

    def get_bundle(self, experiment_id: str) -> dict[str, Any] | None:
        if experiment_id == LIVE_ARCHIVE_EXPERIMENT_ID:
            return self._live_bundle()
        with self.lock:
            row = self.db.execute("SELECT bundle_json FROM collab_bundles WHERE experiment_id=?", (experiment_id,)).fetchone()
        return json.loads(row["bundle_json"]) if row else None

    def handle_get(self, path: str, params: dict[str, list[str]], *, history: Any = None) -> tuple[int, dict[str, Any], dict[str, str]]:
        if is_plugin_disabled():
            return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"}, {})
        try:
            self.sync_from_history(history)
            if path == "/api/collab-eval/experiments":
                return (200, self.list_experiments(), {})

            listing = self.list_experiments()
            exp_id = _single_param(params, "experiment_id", listing.get("default_experiment_id") or "")

            if path == "/api/collab-eval/summary":
                if not exp_id:
                    return (200, {"empty_store": True, "experiments": []}, {})
                bundle = self.get_bundle(exp_id)
                if bundle is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                filters = {k: _single_param(params, k, "") for k in _FILTER_KEYS}
                unattr = self._unattributed() if exp_id == LIVE_ARCHIVE_EXPERIMENT_ID else None
                return (200, evaluate_bundle(bundle, filters=filters, unattributed_model_calls=unattr), {})

            if path == "/api/collab-eval/tasks":
                if not exp_id:
                    return (200, {"experiment_id": None, "tasks": []}, {})
                bundle = self.get_bundle(exp_id)
                if bundle is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                filters = {k: _single_param(params, k, "") for k in _FILTER_KEYS}
                case_tag = _single_param(params, "case_tag", "")
                rows = evaluate_bundle(bundle, filters=filters)["tasks"]
                if case_tag:
                    rows = [r for r in rows if r.get("case_tag") == case_tag]
                return (200, {"experiment_id": exp_id, "total": len(rows), "tasks": rows}, {})

            if path == "/api/collab-eval/task-drilldown":
                pair_key = _single_param(params, "pair_key", "")
                if not exp_id or not pair_key:
                    raise ValueError("experiment_id and pair_key are required")
                bundle = self.get_bundle(exp_id)
                if bundle is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                drill = build_task_drilldown(bundle, pair_key)
                if drill is None:
                    return (404, {"error": "collab_eval.task_not_found", "pair_key": pair_key}, {})
                task_id = drill.get("task_id")
                referenced = {
                    eid
                    for g in (drill.get("group_timelines") or {}).values()
                    for eid in (g.get("source_event_ids") or [])
                    if isinstance(eid, str)
                }
                matched: list[dict[str, Any]] = []
                seen: set[str] = set()
                if history is not None and hasattr(history, "page") and isinstance(task_id, str) and task_id:
                    try:
                        for ev in (history.page(None, None, 64, {"task_id": task_id}).get("events") or []):
                            eid = str(ev.get("event_id") or f"seq-{ev.get('seq')}")
                            if eid not in seen:
                                seen.add(eid)
                                matched.append(
                                    {
                                        "origin": "console_history_sqlite",
                                        "seq": ev.get("seq"),
                                        "utc": ev.get("utc"),
                                        "event_id": ev.get("event_id"),
                                        "task_id": ev.get("task_id"),
                                        "operation_id": ev.get("operation_id"),
                                        "call_id": ev.get("call_id"),
                                        "module": ev.get("module") or ev.get("source"),
                                        "kind": ev.get("kind"),
                                        "code": ev.get("code"),
                                        "detail": ev.get("detail"),
                                    }
                                )
                    except Exception:
                        pass
                for ev in bundle.get("archived_raw_events") or []:
                    if isinstance(ev, dict):
                        eid = str(ev.get("event_id") or "")
                        if ((task_id and ev.get("task_id") == task_id) or (eid and eid in referenced)) and eid not in seen:
                            seen.add(eid)
                            matched.append(
                                {
                                    "origin": "bundle_archived_raw_event",
                                    "seq": (ev.get("data") or {}).get("original_seq"),
                                    "utc": ev.get("utc"),
                                    "event_id": ev.get("event_id"),
                                    "task_id": ev.get("task_id"),
                                    "operation_id": ev.get("operation_id"),
                                    "call_id": ev.get("call_id"),
                                    "module": ev.get("module"),
                                    "kind": ev.get("kind"),
                                    "code": ev.get("code"),
                                    "detail": ev.get("detail"),
                                }
                            )
                drill["raw_events"] = sanitize_bundle(matched)
                return (200, drill, {})

            if path == "/api/collab-eval/export":
                if not exp_id:
                    raise ValueError("experiment_id is required")
                bundle = self.get_bundle(exp_id)
                if bundle is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                safe_name = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in exp_id)[:80]
                headers = {}
                if _single_param(params, "download", "1") == "1":
                    headers["Content-Disposition"] = f'attachment; filename="collab-eval-{safe_name}.json"'
                return (200, sanitize_bundle(copy.deepcopy(bundle)), headers)

            return (404, {"error": "collab_eval.unknown_endpoint"}, {})
        except ValueError as exc:
            return (400, {"error": "collab_eval.invalid_query", "message": str(exc)}, {})
        except (CollabEvalUnavailable, sqlite3.Error, OSError) as exc:
            return (503, {"error": "collab_eval.unavailable", "message": str(exc)}, {})

    def handle_post(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        if is_plugin_disabled():
            return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"})
        if os.environ.get("EDGE_CONSOLE_OBSERVE_ONLY") == "1":
            return (403, {"error": "collab_eval.observe_only", "message": "当前只读观察模式禁止导入数据包"})
        if path != "/api/collab-eval/import":
            return (404, {"error": "collab_eval.unknown_endpoint"})
        try:
            return (200, self.import_bundle(body, source_tag="http_import"))
        except ValueError as exc:
            msg = str(exc)
            code = "collab_eval.unsupported_schema" if "schema_version" in msg else "collab_eval.invalid_bundle"
            return (400, {"error": code, "message": msg})
        except (CollabEvalUnavailable, sqlite3.Error, OSError) as exc:
            return (503, {"error": "collab_eval.unavailable", "message": str(exc)})


def _proxy_upstream(method: str, path: str, params: dict[str, list[str]], body: Any = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    dest = urlsplit(os.environ["EDGE_COLLAB_EVAL_URL"])
    cls = http.client.HTTPSConnection if dest.scheme == "https" else http.client.HTTPConnection
    conn = cls(dest.hostname, dest.port, timeout=6)
    try:
        q = urlencode([(k, v) for k, vals in params.items() for v in vals])
        full_path = dest.path.rstrip("/") + path + (f"?{q}" if q else "")
        wire = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if wire is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, full_path, body=wire, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise CollabEvalUnavailable("collab_eval upstream response exceeds 4 MiB")
        extra = {}
        cd = resp.getheader("Content-Disposition")
        if cd:
            extra["Content-Disposition"] = cd
        return (resp.status, json.loads(raw.decode("utf-8")) if raw else {}, extra)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return (503, {"error": "collab_eval.unavailable", "message": str(exc)}, {})
    finally:
        conn.close()


def resolve_adapter(observer: Any) -> EmbeddedCollabEvalAdapter:
    existing = getattr(observer, "collab_eval", None)
    if isinstance(existing, EmbeddedCollabEvalAdapter):
        return existing
    with _LOCK:
        existing = getattr(observer, "collab_eval", None)
        if isinstance(existing, EmbeddedCollabEvalAdapter):
            return existing
        env_db = os.environ.get("EDGE_COLLAB_EVAL_DB", "").strip()
        if env_db:
            db_path = Path(env_db)
        else:
            hist = getattr(observer, "history", None)
            hist_path = getattr(hist, "path", None)
            db_path = (
                hist_path.parent / "collab-eval.sqlite"
                if isinstance(hist_path, Path)
                else Path(tempfile.gettempdir()) / f"edge-collab-eval-{os.getpid()}.sqlite"
            )
        env_ds = os.environ.get("EDGE_COLLAB_EVAL_DATASETS_DIR")
        if env_ds is not None:
            ds_dir = Path(env_ds) if env_ds.strip() else None
            autoload = bool(env_ds.strip())
        else:
            ds_dir = Path(__file__).resolve().parents[2] / "collab_eval" / "datasets"
            autoload = True
        adapter = EmbeddedCollabEvalAdapter(db_path, datasets_dir=ds_dir, autoload=autoload)
        setattr(observer, "collab_eval", adapter)
        return adapter


def dispatch_get(observer: Any, path: str, params: dict[str, list[str]], history: Any) -> tuple[int, dict[str, Any], dict[str, str]]:
    if is_plugin_disabled():
        return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"}, {})
    if os.environ.get("EDGE_COLLAB_EVAL_URL", "").strip():
        return _proxy_upstream("GET", path, params)
    return resolve_adapter(observer).handle_get(path, params, history=history)


def dispatch_post(observer: Any, path: str, body: Any) -> tuple[int, dict[str, Any]]:
    if is_plugin_disabled():
        return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"})
    if os.environ.get("EDGE_CONSOLE_OBSERVE_ONLY") == "1":
        return (403, {"error": "collab_eval.observe_only", "message": "当前只读观察模式禁止导入数据包"})
    if os.environ.get("EDGE_COLLAB_EVAL_URL", "").strip():
        code, payload, _ = _proxy_upstream("POST", path, {}, body=body)
        return (code, payload)
    return resolve_adapter(observer).handle_post(path, body)
