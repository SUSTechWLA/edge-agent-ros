"""HTTP service adapter for Console `/api/collab-eval/*` endpoints (SDD-096).

100% read-only on GET routes (zero LLM calls, zero robot actions). Supports online disable via
`EDGE_COLLAB_EVAL_DISABLED=1` and fault isolation returning HTTP 503 `collab_eval.unavailable`
without affecting any other Console endpoint.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from typing import Any

from collab_eval.store import CollabEvalStore, CollabEvalStoreError

MAX_IMPORT_BYTES = 8 * 1024 * 1024
_FILTER_KEYS = (
    "split",
    "site_id",
    "template_family_id",
    "environment",
    "model_version",
    "budget_tier",
    "stratum",
)
_SERVICE_LOCK = threading.Lock()


def is_plugin_disabled() -> bool:
    return os.environ.get("EDGE_COLLAB_EVAL_DISABLED", "").strip() == "1"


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


class CollabEvalService:
    def __init__(self, db_path: Path, *, datasets_dir: Path | None = None, autoload_datasets: bool = True) -> None:
        if datasets_dir is None:
            self.store = CollabEvalStore(db_path, autoload_datasets=autoload_datasets)
        else:
            self.store = CollabEvalStore(db_path, datasets_dir=datasets_dir, autoload_datasets=autoload_datasets)

    def close(self) -> None:
        self.store.close()

    def handle_get(
        self,
        path: str,
        params: dict[str, list[str]],
        *,
        history: Any = None,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        """Return `(http_status, json_payload, extra_headers)`."""
        if is_plugin_disabled():
            return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"}, {})

        try:
            if history is not None:
                self.store.sync_from_history(history, max_pages=2, page_size=200)

            if path == "/api/collab-eval/experiments":
                return (200, self.store.list_experiments(), {})

            listing = self.store.list_experiments()
            default_exp = listing.get("default_experiment_id") or ""
            exp_id = _single_param(params, "experiment_id", default_exp)

            if path == "/api/collab-eval/summary":
                if not exp_id:
                    return (
                        200,
                        {
                            "empty_store": True,
                            "experiments": [],
                            "message": "当前尚无已导入的协作评测实验或历史轨迹",
                        },
                        {},
                    )
                filters = {k: _single_param(params, k, "") for k in _FILTER_KEYS}
                report = self.store.get_summary(exp_id, filters=filters)
                if report is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                return (200, report, {})

            if path == "/api/collab-eval/tasks":
                if not exp_id:
                    return (200, {"experiment_id": None, "tasks": []}, {})
                filters = {k: _single_param(params, k, "") for k in _FILTER_KEYS}
                case_tag = _single_param(params, "case_tag", "")
                report = self.store.get_summary(exp_id, filters=filters)
                if report is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                rows = report["tasks"]
                if case_tag:
                    rows = [r for r in rows if r.get("case_tag") == case_tag]
                return (
                    200,
                    {
                        "experiment_id": exp_id,
                        "total": len(rows),
                        "tasks": rows,
                    },
                    {},
                )

            if path == "/api/collab-eval/task-drilldown":
                pair_key = _single_param(params, "pair_key", "")
                if not exp_id or not pair_key:
                    raise ValueError("experiment_id and pair_key are required")
                drill = self.store.get_drilldown(exp_id, pair_key, history=history)
                if drill is None:
                    return (
                        404,
                        {"error": "collab_eval.task_not_found", "experiment_id": exp_id, "pair_key": pair_key},
                        {},
                    )
                return (200, drill, {})

            if path == "/api/collab-eval/export":
                if not exp_id:
                    raise ValueError("experiment_id is required for export")
                exported = self.store.export_bundle(exp_id)
                if exported is None:
                    return (404, {"error": "collab_eval.experiment_not_found", "experiment_id": exp_id}, {})
                safe_name = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in exp_id)[:80]
                headers = {}
                if _single_param(params, "download", "1") == "1":
                    headers["Content-Disposition"] = f'attachment; filename="collab-eval-{safe_name}.json"'
                return (200, exported, headers)

            return (404, {"error": "collab_eval.unknown_endpoint"}, {})
        except ValueError as exc:
            return (400, {"error": "collab_eval.invalid_query", "message": str(exc)}, {})
        except (CollabEvalStoreError, sqlite3.Error, OSError) as exc:
            return (503, {"error": "collab_eval.unavailable", "message": str(exc)}, {})

    def handle_post(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        if is_plugin_disabled():
            return (404, {"error": "collab_eval.disabled", "message": "多模型协作评测插件已禁用"})
        if os.environ.get("EDGE_CONSOLE_OBSERVE_ONLY") == "1":
            return (403, {"error": "collab_eval.observe_only", "message": "当前只读观察模式禁止导入数据包"})
        if path != "/api/collab-eval/import":
            return (404, {"error": "collab_eval.unknown_endpoint"})
        try:
            receipt = self.store.import_bundle(body, source_tag="http_import")
            return (200, receipt)
        except ValueError as exc:
            msg = str(exc)
            code = "collab_eval.unsupported_schema" if "schema_version" in msg else "collab_eval.invalid_bundle"
            return (400, {"error": code, "message": msg})
        except (CollabEvalStoreError, sqlite3.Error, OSError) as exc:
            return (503, {"error": "collab_eval.unavailable", "message": str(exc)})


def resolve_console_collab_service(observer: Any) -> CollabEvalService:
    """Lazily attach a `CollabEvalService` onto an Observer or test fixture namespace."""
    existing = getattr(observer, "collab_eval", None)
    if isinstance(existing, CollabEvalService):
        return existing
    with _SERVICE_LOCK:
        existing = getattr(observer, "collab_eval", None)
        if isinstance(existing, CollabEvalService):
            return existing
        env_db = os.environ.get("EDGE_COLLAB_EVAL_DB", "").strip()
        if env_db:
            db_path = Path(env_db)
        else:
            hist = getattr(observer, "history", None)
            hist_path = getattr(hist, "path", None)
            if isinstance(hist_path, Path):
                db_path = hist_path.parent / "collab-eval.sqlite"
            else:
                db_path = Path(tempfile.gettempdir()) / f"edge-collab-eval-{os.getpid()}.sqlite"
        env_ds = os.environ.get("EDGE_COLLAB_EVAL_DATASETS_DIR")
        if env_ds is not None:
            svc = CollabEvalService(
                db_path,
                datasets_dir=Path(env_ds) if env_ds.strip() else None,
                autoload_datasets=bool(env_ds.strip()),
            )
        else:
            svc = CollabEvalService(db_path)
        setattr(observer, "collab_eval", svc)
        return svc
