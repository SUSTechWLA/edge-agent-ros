"""Durable, rebuildable derived SQLite store and persistent event consumer for collab_eval (SDD-096).

Owns `collab-eval.sqlite` and its own `ModuleJournal`. Reads Console `History` or raw module
events via an idempotent cursor without ever mutating `agent` task state or `history.sqlite`.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from agent.module_journal import ModuleJournal
from collab_eval import PLUGIN_ID, PLUGIN_VERSION
from edge_contracts.collab_eval import (
    BUNDLE_SCHEMA,
    MANIFEST_SCHEMA,
    build_task_drilldown,
    canonical_sha256,
    evaluate_bundle,
    sanitize_bundle,
    validate_bundle,
)

DEFAULT_DATASETS_DIR = Path(__file__).resolve().parent / "datasets"
LIVE_ARCHIVE_EXPERIMENT_ID = "live_console_archive_v1"


class CollabEvalStoreError(RuntimeError):
    """Raised when the derived collaboration evaluation store is unreadable or unavailable."""


class CollabEvalStore:
    def __init__(
        self,
        db_path: Path,
        *,
        datasets_dir: Path | None = DEFAULT_DATASETS_DIR,
        autoload_datasets: bool = True,
    ) -> None:
        self.db_path = Path(db_path)
        self.datasets_dir = Path(datasets_dir) if datasets_dir is not None else None
        self._autoload_datasets = autoload_datasets
        self.lock = threading.RLock()
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.journal = ModuleJournal(self.db_path.parent / "collab-eval-journal.sqlite")
            self.db = sqlite3.connect(self.db_path, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self._init_schema()
            if self._autoload_datasets and self.datasets_dir and self.datasets_dir.is_dir():
                self.load_directory_bundles(self.datasets_dir)
        except sqlite3.Error as exc:
            raise CollabEvalStoreError(f"collab_eval sqlite initialization failed: {exc}") from exc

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
            try:
                self.db.close()
            finally:
                self.journal.close()

    def load_directory_bundles(self, directory: Path) -> list[str]:
        loaded: list[str] = []
        for path in sorted(Path(directory).glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and doc.get("schema_version") == BUNDLE_SCHEMA:
                res = self.import_bundle(doc, source_tag=f"dataset:{path.name}")
                loaded.append(res["experiment_id"])
        return loaded

    def import_bundle(self, bundle: dict[str, Any], *, source_tag: str = "api_import") -> dict[str, Any]:
        """Validate, scrub secrets, and idempotently store or update an evaluation bundle."""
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
                (
                    exp_id,
                    bundle_sha,
                    manifest_sha,
                    is_fixture,
                    source_tag,
                    now,
                    json.dumps(clean, ensure_ascii=False),
                ),
            )
            self.journal.emit(
                {
                    "module": "collab.eval",
                    "kind": "collab.bundle.imported",
                    "code": "collab.bundle_imported",
                    "trace_id": exp_id,
                    "level": "info",
                    "data": {
                        "plugin_id": PLUGIN_ID,
                        "plugin_version": PLUGIN_VERSION,
                        "experiment_id": exp_id,
                        "bundle_sha256": bundle_sha,
                        "manifest_sha256": manifest_sha,
                        "is_fixture": bool(is_fixture),
                        "task_count": len(clean["tasks"]),
                        "source_tag": source_tag,
                    },
                }
            )
        return {
            "experiment_id": exp_id,
            "bundle_sha256": bundle_sha,
            "manifest_sha256": manifest_sha,
            "status": "imported",
            "task_count": len(clean["tasks"]),
        }

    def ingest_event(self, event: dict[str, Any], *, source_key: str = "direct") -> bool:
        """Idempotently consume one raw module/archive event.

        - Never guesses task attribution by timestamp: `model.provider.*` without `task_id` goes
          strictly into `collab_unattributed_calls`.
        - Never marks `independently_verified` on `tool.response` / `accepted`; requires `agent.verified`
          or `gateway.*witness*` / `verification.verified`.
        - Late verification receipts update existing task row without adding duplicate tasks.
        """
        if not isinstance(event, dict):
            return False
        clean_ev = sanitize_bundle(copy.deepcopy(event))
        ev_id = clean_ev.get("event_id")
        src_id = clean_ev.get("source_id") or clean_ev.get("source") or source_key
        src_seq = clean_ev.get("source_seq") or clean_ev.get("seq")
        if isinstance(ev_id, str) and ev_id:
            dedup_key = f"eid:{ev_id}"
        elif src_seq is not None:
            dedup_key = f"seq:{src_id}:{src_seq}"
        else:
            dedup_key = f"sha:{canonical_sha256(clean_ev)}"

        kind = str(clean_ev.get("kind") or "")
        task_id = clean_ev.get("task_id") if isinstance(clean_ev.get("task_id"), str) and clean_ev.get("task_id") else None
        op_id = clean_ev.get("operation_id") if isinstance(clean_ev.get("operation_id"), str) else None
        trace_id = clean_ev.get("trace_id") if isinstance(clean_ev.get("trace_id"), str) else task_id
        call_id = clean_ev.get("call_id") if isinstance(clean_ev.get("call_id"), str) else None
        data = clean_ev.get("data") if isinstance(clean_ev.get("data"), dict) else {}
        now = time.time()

        with self.lock, self.db:
            exists = self.db.execute(
                "SELECT 1 FROM collab_seen_events WHERE dedup_key=? LIMIT 1",
                (dedup_key,),
            ).fetchone()
            if exists:
                return False
            self.db.execute(
                "INSERT INTO collab_seen_events(dedup_key, event_id, task_id, kind, ingested_at, event_json) VALUES(?,?,?,?,?,?)",
                (dedup_key, ev_id, task_id, kind, now, json.dumps(clean_ev, ensure_ascii=False)),
            )

            # 1. Model provider events WITHOUT task_id -> strictly unattributed, never guessed!
            if kind.startswith("model.provider.") and not task_id:
                stage = kind.removeprefix("model.provider.")
                ckey = call_id or dedup_key
                if stage in ("completed", "failed"):
                    ptok = data.get("prompt_eval_count") if isinstance(data.get("prompt_eval_count"), int) else None
                    ctok = data.get("eval_count") if isinstance(data.get("eval_count"), int) else None
                    el = float(data["elapsed_ms"]) if isinstance(data.get("elapsed_ms"), (int, float)) else None
                    self.db.execute(
                        """
                        INSERT INTO collab_unattributed_calls(call_key, event_id, model, stage, prompt_tokens, completion_tokens, elapsed_ms)
                        VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(call_key) DO UPDATE SET
                            event_id=excluded.event_id,
                            stage=excluded.stage,
                            prompt_tokens=coalesce(excluded.prompt_tokens, collab_unattributed_calls.prompt_tokens),
                            completion_tokens=coalesce(excluded.completion_tokens, collab_unattributed_calls.completion_tokens),
                            elapsed_ms=coalesce(excluded.elapsed_ms, collab_unattributed_calls.elapsed_ms)
                        """,
                        (ckey, ev_id, str(data.get("model") or data.get("alias") or ""), stage, ptok, ctok, el),
                    )
                elif stage == "requested":
                    self.db.execute(
                        "INSERT OR IGNORE INTO collab_unattributed_calls(call_key, event_id, model, stage, prompt_tokens, completion_tokens, elapsed_ms) VALUES(?,?,?,?,NULL,NULL,NULL)",
                        (ckey, ev_id, str(data.get("model") or data.get("alias") or ""), "requested"),
                    )
                return True

            if not task_id:
                return True

            row = self.db.execute("SELECT * FROM collab_live_tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                self.db.execute(
                    """
                    INSERT INTO collab_live_tasks(
                        task_id, operation_id, trace_id, utterance, group_id, model_version,
                        inference_locality, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?)
                    """,
                    (task_id, op_id, trace_id, clean_ev.get("detail") or task_id, "A", None, "none_0llm", now),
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
                # Tool HTTP 200/202 acceptance is ONLY receipt_received, NEVER independently_verified!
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
                if isinstance(data.get("elapsed_ms"), (int, float)):
                    elapsed = (elapsed or 0.0) + float(data["elapsed_ms"])
            elif kind in ("retry_requested", "agent.retry_requested"):
                retries += 1
            elif kind in ("human_takeover", "interaction.operator_takeover"):
                takeover = 1
            elif kind in ("verification_expired", "agent.verification_expired"):
                if not verified_ok:
                    w_status = "expired_missing"
            elif kind in (
                "verified",
                "agent.verified",
                "gateway.stop_and_arrival_witness",
                "gateway.arrival_witness",
                "verification.verified",
            ):
                receipt_ok = 1
                valid_ok = 1
                verified_ok = 1
                w_status = "verified"
                w_id = ev_id or w_id
                w_ver = str(clean_ev.get("module") or clean_ev.get("source") or "independent_verifier")
                w_out = str(clean_ev.get("detail") or "independently_verified")

            self.db.execute(
                """
                UPDATE collab_live_tasks SET
                    operation_id=coalesce(?, operation_id),
                    trace_id=coalesce(?, trace_id),
                    utterance=?,
                    group_id=?,
                    model_version=?,
                    inference_locality=?,
                    receipt_received=?,
                    validation_passed=?,
                    independently_verified=?,
                    human_takeover=?,
                    witness_status=?,
                    witness_id=?,
                    witness_verifier=?,
                    witness_outcome=?,
                    call_count=?,
                    retry_count=?,
                    failed_call_count=?,
                    prompt_tokens=?,
                    completion_tokens=?,
                    tokens_complete=?,
                    elapsed_ms=?,
                    duplicate_dispatches=?,
                    dispatch_ops_json=?,
                    source_event_ids_json=?,
                    updated_at=?
                WHERE task_id=?
                """,
                (
                    op_id,
                    trace_id,
                    utterance,
                    group_id,
                    model_ver,
                    locality,
                    receipt_ok,
                    valid_ok,
                    verified_ok,
                    takeover,
                    w_status,
                    w_id,
                    w_ver,
                    w_out,
                    calls,
                    retries,
                    failed_calls,
                    ptok_acc if tok_complete else None,
                    ctok_acc if tok_complete else None,
                    tok_complete,
                    elapsed,
                    dup_disp,
                    json.dumps(dispatch_ops),
                    json.dumps(ev_ids),
                    now,
                    task_id,
                ),
            )
        return True

    def sync_from_history(self, history: Any, *, max_pages: int = 8, page_size: int = 250) -> int:
        """Advance persistent cursor over Console `History` without blocking telemetry."""
        if history is None or not hasattr(history, "page"):
            return 0
        ingested = 0
        with self.lock:
            cur_row = self.db.execute(
                "SELECT archive_id, last_seq FROM collab_cursors WHERE source_key='console_history'"
            ).fetchone()
            saved_archive = cur_row["archive_id"] if cur_row else None
            after_seq = int(cur_row["last_seq"]) if cur_row else 0

        for _ in range(max_pages):
            page = history.page(
                after_seq,
                None,
                page_size,
                {"exclude_kind_prefixes": ["telemetry."]},
            )
            archive_id = page.get("archive_id")
            if saved_archive and archive_id and saved_archive != archive_id:
                after_seq = 0
                saved_archive = archive_id
                page = history.page(0, None, page_size, {"exclude_kind_prefixes": ["telemetry."]})
            events = page.get("events") or []
            if not events:
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO collab_cursors(source_key, archive_id, last_seq) VALUES('console_history', ?, ?)",
                        (archive_id, int(page.get("cursor") or after_seq)),
                    )
                break
            for ev in events:
                if self.ingest_event(ev, source_key="console_history"):
                    ingested += 1
                after_seq = max(after_seq, int(ev.get("seq") or after_seq))
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO collab_cursors(source_key, archive_id, last_seq) VALUES('console_history', ?, ?)",
                    (archive_id, after_seq),
                )
            if not page.get("has_more"):
                break
        return ingested

    def unattributed_summary(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM collab_unattributed_calls").fetchall()
        if not rows:
            return {"call_count": 0, "prompt_tokens": 0, "completion_tokens": 0, "elapsed_ms": 0.0}
        ptoks = [r["prompt_tokens"] for r in rows]
        ctoks = [r["completion_tokens"] for r in rows]
        el = [r["elapsed_ms"] for r in rows if isinstance(r["elapsed_ms"], (int, float))]
        return {
            "call_count": len(rows),
            "prompt_tokens": sum(v for v in ptoks if isinstance(v, int)) if all(isinstance(v, int) for v in ptoks) else None,
            "completion_tokens": sum(v for v in ctoks if isinstance(v, int)) if all(isinstance(v, int) for v in ctoks) else None,
            "elapsed_ms": round(sum(el), 2) if el else None,
        }

    def _build_live_archive_bundle(self) -> dict[str, Any] | None:
        with self.lock:
            rows = self.db.execute("SELECT * FROM collab_live_tasks ORDER BY updated_at DESC").fetchall()
        if not rows:
            return None
        tasks = []
        for r in rows:
            grp = str(r["group_id"] or "A")
            ev_ids = json.loads(r["source_event_ids_json"])
            att: dict[str, Any] = {
                "attempt_id": f"{r['task_id']}/{grp}",
                "run_status": "completed",
                "model_version": r["model_version"],
                "inference_locality": r["inference_locality"] or ("none_0llm" if r["call_count"] == 0 else "unknown"),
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
                "source_event_ids": ev_ids,
                "missing_fields": ["paired_comparison_groups", "pre_outcome_stratification_snapshot"],
            }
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
                    "template_family_id": f"live_task_{r['task_id']}",
                    "data_origin": "historical_replay",
                    "decision_time_snapshot": {"annotation_status": "pending"},
                    "attempts": {grp: att},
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
            "unattributed_model_calls": self.unattributed_summary(),
            "tasks": tasks,
        }

    def list_experiments(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute(
                "SELECT experiment_id, bundle_sha256, manifest_sha256, is_fixture, source_tag, updated_at, bundle_json "
                "FROM collab_bundles ORDER BY is_fixture ASC, experiment_id ASC"
            ).fetchall()

        items: list[dict[str, Any]] = []
        for r in rows:
            doc = json.loads(r["bundle_json"])
            manifest = doc["manifest"]
            origins = sorted({str(t.get("data_origin") or manifest.get("default_data_origin") or "historical_replay") for t in doc["tasks"]})
            items.append(
                {
                    "experiment_id": r["experiment_id"],
                    "title": manifest.get("title") or r["experiment_id"],
                    "task_family": manifest.get("task_family", "weak_net_task_recovery"),
                    "manifest_version": manifest.get("manifest_version", "1.0.0"),
                    "manifest_sha256": r["manifest_sha256"],
                    "bundle_sha256": r["bundle_sha256"],
                    "is_fixture": bool(r["is_fixture"]),
                    "data_origins": origins,
                    "task_count": len(doc["tasks"]),
                    "source_tag": r["source_tag"],
                }
            )

        live_bundle = self._build_live_archive_bundle()
        if live_bundle is not None:
            items.insert(
                0,
                {
                    "experiment_id": LIVE_ARCHIVE_EXPERIMENT_ID,
                    "title": live_bundle["manifest"]["title"],
                    "task_family": "weak_net_task_recovery",
                    "manifest_version": "1.0.0",
                    "manifest_sha256": canonical_sha256(live_bundle["manifest"]),
                    "bundle_sha256": canonical_sha256(live_bundle),
                    "is_fixture": False,
                    "data_origins": ["historical_replay"],
                    "task_count": len(live_bundle["tasks"]),
                    "source_tag": "console_history_cursor",
                },
            )

        # Prefer non-fixture simulation or real historical bundle as default entry
        preferred_order = (
            "sim_las_outdoor_recovery_v1",
            "real_repo_historical_traces_v1",
            LIVE_ARCHIVE_EXPERIMENT_ID,
            "fixture_stratified_recovery_100_v1",
        )
        default_id = None
        by_id = {it["experiment_id"]: it for it in items}
        for cand in preferred_order:
            if cand in by_id:
                default_id = cand
                break
        if default_id is None and items:
            default_id = items[0]["experiment_id"]

        return {
            "plugin_id": PLUGIN_ID,
            "plugin_version": PLUGIN_VERSION,
            "default_experiment_id": default_id,
            "experiments": items,
            "unattributed_model_calls": self.unattributed_summary(),
        }

    def get_bundle(self, experiment_id: str) -> dict[str, Any] | None:
        if experiment_id == LIVE_ARCHIVE_EXPERIMENT_ID:
            return self._build_live_archive_bundle()
        with self.lock:
            row = self.db.execute(
                "SELECT bundle_json FROM collab_bundles WHERE experiment_id=?",
                (experiment_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["bundle_json"])

    def get_summary(self, experiment_id: str, filters: dict[str, str] | None = None) -> dict[str, Any] | None:
        bundle = self.get_bundle(experiment_id)
        if bundle is None:
            return None
        unattr = self.unattributed_summary() if experiment_id == LIVE_ARCHIVE_EXPERIMENT_ID else None
        return evaluate_bundle(bundle, filters=filters, unattributed_model_calls=unattr)

    def get_drilldown(
        self,
        experiment_id: str,
        pair_key: str,
        *,
        history: Any = None,
    ) -> dict[str, Any] | None:
        bundle = self.get_bundle(experiment_id)
        if bundle is None:
            return None
        drill = build_task_drilldown(bundle, pair_key)
        if drill is None:
            return None

        # Attach matching raw events from bundle's archived_raw_events and/or live Console History (read-only)
        task_id = drill.get("task_id")
        referenced_eids = {
            eid
            for g in (drill.get("group_timelines") or {}).values()
            for eid in (g.get("source_event_ids") or [])
            if isinstance(eid, str)
        }

        matched_events: list[dict[str, Any]] = []
        seen_eids: set[str] = set()

        if history is not None and hasattr(history, "page") and isinstance(task_id, str) and task_id:
            try:
                page = history.page(None, None, 64, {"task_id": task_id})
                for ev in page.get("events") or []:
                    eid = str(ev.get("event_id") or f"seq-{ev.get('seq')}")
                    if eid not in seen_eids:
                        seen_eids.add(eid)
                        matched_events.append(
                            {
                                "origin": "console_history_sqlite",
                                "seq": ev.get("seq"),
                                "utc": ev.get("utc"),
                                "event_id": ev.get("event_id"),
                                "parent_event_id": ev.get("parent_event_id"),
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
            if not isinstance(ev, dict):
                continue
            eid = str(ev.get("event_id") or "")
            if (task_id and ev.get("task_id") == task_id) or (eid and eid in referenced_eids):
                if eid not in seen_eids:
                    seen_eids.add(eid)
                    matched_events.append(
                        {
                            "origin": "bundle_archived_raw_event",
                            "seq": (ev.get("data") or {}).get("original_seq"),
                            "utc": ev.get("utc"),
                            "event_id": ev.get("event_id"),
                            "parent_event_id": ev.get("parent_event_id"),
                            "task_id": ev.get("task_id"),
                            "operation_id": ev.get("operation_id"),
                            "call_id": ev.get("call_id"),
                            "module": ev.get("module"),
                            "kind": ev.get("kind"),
                            "code": ev.get("code"),
                            "detail": ev.get("detail"),
                        }
                    )

        drill["raw_events"] = sanitize_bundle(matched_events)
        return drill

    def export_bundle(self, experiment_id: str) -> dict[str, Any] | None:
        bundle = self.get_bundle(experiment_id)
        if bundle is None:
            return None
        return sanitize_bundle(copy.deepcopy(bundle))

    def rebuild(self, *, history: Any = None) -> dict[str, Any]:
        """Drop all derived tables and rebuild deterministically from raw events and dataset files."""
        with self.lock, self.db:
            saved_events = [
                json.loads(r["event_json"])
                for r in self.db.execute("SELECT event_json FROM collab_seen_events ORDER BY rowid ASC").fetchall()
            ]
            self.db.executescript(
                """
                DELETE FROM collab_bundles;
                DELETE FROM collab_cursors;
                DELETE FROM collab_seen_events;
                DELETE FROM collab_live_tasks;
                DELETE FROM collab_unattributed_calls;
                """
            )
        loaded = []
        if self.datasets_dir and self.datasets_dir.is_dir() and self._autoload_datasets:
            loaded = self.load_directory_bundles(self.datasets_dir)
        replayed = 0
        for ev in saved_events:
            if self.ingest_event(ev, source_key="rebuild_replay"):
                replayed += 1
        if history is not None:
            replayed += self.sync_from_history(history)
        return {"reloaded_bundles": loaded, "replayed_events": replayed}
