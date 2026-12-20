"""SDD-101: SQLite-backed deterministic cross-energy-cycle patrol work-order runner.

Zero-LLM plugin module under `navigation/`: persists work-order state with canonical digest
integrity in SQLite, reconciles in-flight operations after network drops or process restarts
by original `operation_id`, handles low-battery diversion + occupied bay fallback + physical
contact/current charge confirmation + undocking, and validates mid-mission map revisions.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
from typing import Protocol

from edge_contracts import patrol_work_order as contract

RUNNER_VERSION = "1.2.1"


class PatrolSitePorts(Protocol):
    """Explicit dependency ports owned by external controller, charger, map store, and truth witness."""

    def read_energy_and_bays(self) -> dict: ...
    def read_active_map_revision(self) -> str: ...
    def preview_station_route(self, station: dict, map_revision: str) -> dict: ...
    def query_operation(self, operation_id: str) -> dict: ...
    def read_station_clock(self) -> dict: ...
    def read_station_observation(self, operation_id: str) -> dict: ...
    def dispatch_station(self, operation_id: str, station: dict, map_revision: str) -> dict: ...
    def stop_and_settle(self, operation_id: str, reason: str) -> dict: ...
    def dock_at_bay(self, operation_id: str, bay: dict, map_revision: str) -> dict: ...
    def sample_charge_session(self, bay_id: str, attempt: int) -> list[dict]: ...
    def undock_from_bay(self, operation_id: str, bay_id: str) -> dict: ...


class PatrolWorkOrderLedger:
    """SQLite WAL persistent store for `edge.patrol_work_order.v1` records."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.db_path))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS patrol_work_orders(
                   work_order_id TEXT PRIMARY KEY,
                   state TEXT NOT NULL,
                   payload TEXT NOT NULL,
                   ledger_digest TEXT NOT NULL
               )"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS patrol_events(
                   seq INTEGER PRIMARY KEY AUTOINCREMENT,
                   work_order_id TEXT NOT NULL,
                   kind TEXT NOT NULL,
                   operation_id TEXT,
                   detail TEXT NOT NULL
               )"""
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "PatrolWorkOrderLedger":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def save(self, record: dict, *, event_kind: str | None = None, operation_id: str | None = None,
             detail: dict | None = None) -> dict:
        sealed = contract.seal_work_order(record)
        contract.verify_work_order_integrity(sealed)
        encoded = json.dumps(sealed, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO patrol_work_orders(work_order_id, state, payload, ledger_digest)
                   VALUES(?, ?, ?, ?)
                   ON CONFLICT(work_order_id) DO UPDATE SET
                     state=excluded.state,
                     payload=excluded.payload,
                     ledger_digest=excluded.ledger_digest
                   WHERE patrol_work_orders.ledger_digest=?""",
                (sealed["work_order_id"], sealed["state"], encoded, sealed["ledger_digest"],
                 record.get("ledger_digest")),
            )
            if cursor.rowcount != 1:
                raise contract.PatrolWorkOrderError("ledger_write_conflict")
            if event_kind:
                self.db.execute(
                    """INSERT INTO patrol_events(work_order_id, kind, operation_id, detail)
                       VALUES(?, ?, ?, ?)""",
                    (sealed["work_order_id"], event_kind, operation_id,
                     json.dumps(detail or {}, sort_keys=True, ensure_ascii=False)),
                )
        return sealed

    def load(self, work_order_id: str) -> dict:
        row = self.db.execute(
            "SELECT payload, ledger_digest, state FROM patrol_work_orders WHERE work_order_id=?",
            (work_order_id,),
        ).fetchone()
        if row is None:
            raise contract.PatrolWorkOrderError(f"work_order_not_found:{work_order_id}")
        raw_payload, stored_digest, stored_state = row
        try:
            record = json.loads(raw_payload)
        except ValueError as exc:
            raise contract.PatrolWorkOrderError("corrupt_ledger_json") from exc
        if not isinstance(record, dict) or record.get("ledger_digest") != stored_digest:
            raise contract.PatrolWorkOrderError("ledger_digest_mismatch")
        contract.verify_work_order_integrity(record)
        if record.get("work_order_id") != work_order_id or record["state"] != stored_state:
            raise contract.PatrolWorkOrderError("ledger_index_mismatch")
        return record

    def events(self, work_order_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT seq, kind, operation_id, detail FROM patrol_events WHERE work_order_id=? ORDER BY seq",
            (work_order_id,),
        ).fetchall()
        return [
            {"seq": seq, "kind": kind, "operation_id": op_id, "detail": json.loads(detail)}
            for seq, kind, op_id, detail in rows
        ]


class PatrolWorkOrderRunner:
    """Deterministic 0-LLM state machine advancing a persistent patrol work order one step at a time."""

    def __init__(self, ledger: PatrolWorkOrderLedger, ports: PatrolSitePorts):
        self.ledger = ledger
        self.ports = ports

    def _record_fault(self, wo: dict, kind: str, detail: dict) -> None:
        wo["fault_events"].append({"kind": kind, **copy.deepcopy(detail)})

    def _escalate_intervention(self, wo: dict, reason: str, detail: dict) -> dict:
        wo["state"] = "HUMAN_INTERVENTION_REQUIRED"
        wo["interventions"].append({"reason": reason, "detail": copy.deepcopy(detail)})
        return self.ledger.save(wo, event_kind="intervention.required",
                                operation_id=detail.get("operation_id"), detail={"reason": reason, **detail})

    def _rebind_map_if_changed(self, wo: dict) -> tuple[dict, bool]:
        try:
            live_rev = self.ports.read_active_map_revision()
        except (OSError, ValueError):
            live_rev = None
        if not isinstance(live_rev, str) or not live_rev.strip():
            return self._escalate_intervention(wo, "map_revision_unavailable", {}), False
        if live_rev == wo["map_revision"]:
            return wo, True
        old_rev = wo["map_revision"]
        wo["state"] = "REBINDING_MAP"
        self._record_fault(wo, "map_revision_changed", {"from": old_rev, "to": live_rev})
        # step() reconciles every outstanding key before this branch.
        if wo.get("active_operation") is not None:
            raise contract.PatrolWorkOrderError("map_rebind_with_inflight_operation")

        remaining = wo["stations"][wo["cursor_index"]:]
        previews = []
        for st in remaining:
            try:
                pv = self.ports.preview_station_route(copy.deepcopy(st), live_rev)
            except (OSError, ValueError):
                pv = None
            if not (isinstance(pv, dict) and pv.get("reachable") is True and pv.get("map_revision") == live_rev
                    and pv.get("station_id") == st["station_id"] and pv.get("route_digest")):
                return self._escalate_intervention(
                    wo,
                    "map_revision_station_invalid",
                    {"station_id": st["station_id"], "old_revision": old_rev, "new_revision": live_rev},
                ), False
            previews.append({"station_id": st["station_id"], "route_digest": pv.get("route_digest")})

        wo["map_revision"] = live_rev
        wo["map_revision_history"].append({
            "from": old_rev,
            "revision": live_rev,
            "reason": "revalidated_remaining_stations",
            "revalidated_stations": [p["station_id"] for p in previews],
        })
        wo["state"] = "RUNNING"
        wo = self.ledger.save(
            wo,
            event_kind="map.rebound",
            detail={"from": old_rev, "to": live_rev, "revalidated": previews},
        )
        return wo, True

    def _await_evidence(self, wo: dict, reason: str) -> dict:
        """Persist the unresolved operation. Further attempts query the original key only."""
        active = wo["active_operation"]
        attempts = active.get("unverified_count", 0) + 1
        active["unverified_count"] = attempts
        detail = {"operation_id": active["operation_id"], "reason": reason, "attempt": attempts}
        self._record_fault(wo, "operation.unverified", detail)
        if attempts >= 3:
            return self._escalate_intervention(wo, reason, detail)
        return self.ledger.save(wo, event_kind="operation.unverified",
                                operation_id=active["operation_id"], detail=detail)

    def _station_clock(self) -> dict:
        reader = getattr(self.ports, "read_station_clock", None)
        if not callable(reader):
            raise contract.PatrolWorkOrderError("station_observer_clock_missing")
        return contract.station_clock(reader())

    def _map_current(self, wo: dict) -> bool:
        try:
            return self.ports.read_active_map_revision() == wo["map_revision"]
        except (ValueError, OSError):
            return False

    def _seal_station_from_receipt(self, wo: dict, receipt: dict) -> dict:
        active = wo["active_operation"]
        station = wo["stations"][wo["cursor_index"]]
        op_id = contract.station_operation_id(wo["work_order_id"], station["station_id"])
        if (active.get("station_id") != station["station_id"] or active["operation_id"] != op_id
                or active.get("map_revision") != wo["map_revision"]):
            return self._await_evidence(wo, "station_binding_mismatch")
        observer = getattr(self.ports, "read_station_observation", None)
        try:
            contract.check_station_receipt(active, receipt, wo["policy"]["arrival_tolerance_m"])
            if not callable(observer):
                return self._await_evidence(wo, "station_observer_missing")
            # The independent reader receives only an original key, never the expected target or a result.
            packet = observer(op_id)
            if not self._map_current(wo):
                return self._escalate_intervention(wo, "station_map_changed_during_operation", {"operation_id": op_id})
            observed = contract.verify_station_observation(
                active=active, station=station, receipt=receipt, observation=packet,
                clock=self._station_clock(), policy=wo["policy"])
        except contract.PatrolWorkOrderError as exc:
            return self._await_evidence(wo, str(exc))
        except (OSError, ValueError):
            return self._await_evidence(wo, "station_observer_unavailable")

        wo["completed_stations"].append({
            "station_id": receipt["station_id"], "operation_id": receipt["operation_id"],
            "map_revision": receipt["map_revision"], "witness_verified": True,
            "controller_residual_m": receipt["controller_residual_m"],
            "stopped_quiet_samples": receipt["stopped_quiet_samples"],
            "controller_source_id": receipt["source_id"], "controller_terminal_ns": receipt["terminal_ns"],
            "observation": observed,
        })
        wo["cursor_index"] += 1
        wo["active_operation"] = None
        wo["state"] = "SUCCEEDED" if wo["cursor_index"] == len(wo["stations"]) else "RUNNING"
        return self.ledger.save(
            wo, event_kind="station.sealed", operation_id=op_id,
            detail={"station_id": station["station_id"], "cursor_index": wo["cursor_index"],
                    "witness_id": observed["witness_id"], "runner_version": RUNNER_VERSION},
        )

    def _seal_charge_cycle(self, wo: dict, pending: dict, undock_op: str) -> dict:
        verdict = pending.get("charge_verdict") or {}
        wo["charge_cycles"].append({
            "cycle_index": int(pending["cycle_index"]),
            "station_anchor": pending["station_anchor"],
            "bay_id": str(pending["bay_id"]),
            "skipped_bays": list(pending.get("skipped_bays") or []),
            "dock_operation_id": str(pending["dock_operation_id"]),
            "undock_operation_id": str(undock_op),
            "attempts_used": int(pending.get("attempts_used") or 1),
            "contact_and_current_confirmed": True,
            "final_soc_pct": verdict.get("final_soc_pct"),
            "valid_consecutive_samples": verdict.get("valid_consecutive_samples"),
            "undock_verified": True,
        })
        wo["pending_charge_cycle"] = None
        wo["active_operation"] = None
        wo["state"] = "RUNNING"
        return self.ledger.save(
            wo,
            event_kind="charge.cycle_completed",
            operation_id=undock_op,
            detail=wo["charge_cycles"][-1],
        )

    def _accept_charge_receipt(self, wo: dict, receipt: dict) -> dict:
        active = wo["active_operation"]
        pending = wo.get("pending_charge_cycle")
        if not isinstance(pending, dict):
            return self._await_evidence(wo, "charge_checkpoint_missing")
        kind, op_id = active["kind"], active["operation_id"]
        if kind not in ("dock", "reseat", "undock"):
            return self._await_evidence(wo, "charge_operation_unknown")
        bay_id = pending["bay_id"]
        is_undock = kind == "undock"
        role = f"reseat_{pending['attempts_used']}" if kind == "reseat" else kind
        expected = contract.charge_operation_id(wo["work_order_id"], pending["cycle_index"], role, bay_id)
        if (not isinstance(receipt, dict)
                or active.get("bay_id") != bay_id or active.get("map_revision") != wo["map_revision"]
                or op_id != expected or any(receipt.get(k) != active[k] for k in ("operation_id", "bay_id", "map_revision"))
                or receipt.get("state") != "SUCCEEDED"
                or receipt.get("undocked" if is_undock else "docked") is not True):
            return self._await_evidence(wo, "charge_receipt_unverified")
        if is_undock:
            if pending["phase"] != "UNDOCK_DISPATCHING" or (pending.get("charge_verdict") or {}).get("confirmed") is not True:
                return self._await_evidence(wo, "charge_not_confirmed")
            return self._seal_charge_cycle(wo, pending, op_id)
        pending["contact_operation_id"] = op_id
        pending["phase"] = "DOCKED_CONTACT_CONFIRMED"
        wo["state"] = "CHARGING"
        wo["active_operation"] = None
        return self.ledger.save(wo, event_kind="charge.docked", operation_id=op_id, detail={"bay_id": bay_id})

    def _reconcile_active_operation(self, wo: dict) -> dict:
        active = wo["active_operation"]
        op_id = active["operation_id"]
        try:
            status = self.ports.query_operation(op_id)
            if not isinstance(status, dict) or status.get("found") is not True:
                return self._await_evidence(wo, "operation_result_unknown")
            if status.get("operation_id") != op_id:
                return self._await_evidence(wo, "operation_identity_mismatch")
            self._record_fault(wo, "reconciled_inflight_operation", {"operation_id": op_id, "kind": active["kind"]})
            if active["kind"] == "station":
                if status.get("state") in ("ACCEPTED", "RUNNING"):
                    # Stopping an in-flight command never grants permission to reissue or mark it complete.
                    if not active.get("stop_requested"):
                        settled = self.ports.stop_and_settle(op_id, reason="reconcile_after_disconnect")
                        active["stop_requested"] = True
                        if (not isinstance(settled, dict) or settled.get("operation_id") != op_id
                                or settled.get("stopped") is not True):
                            return self._await_evidence(wo, "operation_stop_unverified")
                    return self._await_evidence(wo, "operation_terminal_missing")
                return self._seal_station_from_receipt(wo, status)
            return self._accept_charge_receipt(wo, status)
        except contract.PatrolWorkOrderError:
            raise
        except (OSError, ValueError):
            return self._await_evidence(wo, "operation_query_unavailable")

    def _dispatch_dock(self, wo: dict, op_id: str, kind: str) -> dict:
        pending = wo["pending_charge_cycle"]
        bay_id = pending["bay_id"]
        if not self._map_current(wo):
            return self._escalate_intervention(wo, "charge_map_changed", {"operation_id": op_id})
        wo["state"] = "DIVERTING_TO_CHARGE"
        wo["active_operation"] = {"kind": kind, "operation_id": op_id, "bay_id": bay_id,
                                  "map_revision": wo["map_revision"]}
        wo = self.ledger.save(
            wo, event_kind="charge.diverted" if kind == "dock" else "charge.reseat_dispatching",
            operation_id=op_id, detail={"bay_id": bay_id, "skipped_bays": pending.get("skipped_bays", [])})
        try:
            result = self.ports.dock_at_bay(op_id, copy.deepcopy(pending["bay"]), wo["map_revision"])
        except (OSError, ValueError) as exc:
            self._record_fault(wo, "dock_ack_lost", {"operation_id": op_id, "error": str(exc)})
            return self.ledger.save(wo, event_kind="charge.dock_ack_lost", operation_id=op_id,
                                    detail={"bay_id": bay_id, "error": str(exc)})
        return self._accept_charge_receipt(wo, result)

    @staticmethod
    def _charge_checkpoint_bound(wo: dict, pending: dict) -> bool:
        """A valid digest alone cannot bind a phase to its physical operation."""
        cycle, bay = pending.get("cycle_index"), pending.get("bay_id")
        phase, count = pending.get("phase"), pending.get("attempts_used")
        active, policy = wo.get("active_operation"), wo["policy"]
        if (type(cycle) is not int or cycle != len(wo["charge_cycles"]) + 1
                or type(count) is not int or not 0 <= count <= policy["max_dock_reseat_attempts"] + 1
                or not isinstance(bay, str) or not bay or not isinstance(pending.get("bay"), dict)
                or pending["bay"].get("bay_id") != bay
                or pending.get("map_revision", wo["map_revision"]) != wo["map_revision"]):
            return False

        def operation(role: str) -> str:
            return contract.charge_operation_id(wo["work_order_id"], cycle, role, bay)

        def inflight(kind: str, role: str) -> bool:
            return (isinstance(active, dict) and active.get("kind") == kind
                    and active.get("operation_id") == operation(role) and active.get("bay_id") == bay
                    and active.get("map_revision") == wo["map_revision"])

        if pending.get("dock_operation_id") != operation("dock"):
            return False
        if phase != "UNDOCK_DISPATCHING" and pending.get("undock_operation_id") is not None:
            return False
        if phase == "DOCK_DISPATCHING":
            return (wo["state"] == "DIVERTING_TO_CHARGE" and count == 0 and inflight("dock", "dock")
                    and pending.get("contact_operation_id") is None and pending.get("charge_verdict") is None)
        if phase == "DOCKED_CONTACT_CONFIRMED":
            # A reseat in flight still refers to the *previous* confirmed contact.
            if count > policy["max_dock_reseat_attempts"] or pending.get("charge_verdict") is not None:
                return False
            if active is not None:
                if (wo["state"] != "DIVERTING_TO_CHARGE" or count == 0
                        or not inflight("reseat", f"reseat_{count}")):
                    return False
                count -= 1
            elif wo["state"] != "CHARGING":
                return False
        elif phase in ("CHARGING_CONFIRMED", "UNDOCK_DISPATCHING"):
            verdict = pending.get("charge_verdict")
            if (wo["state"] != "UNDOCKING" or count < 1 or not isinstance(verdict, dict)
                    or verdict.get("confirmed") is not True
                    or type(verdict.get("valid_consecutive_samples")) is not int
                    or verdict["valid_consecutive_samples"] < policy["min_charge_samples"]
                    or type(verdict.get("final_soc_pct")) not in (int, float)
                    or not policy["target_resume_soc_pct"] <= verdict["final_soc_pct"] <= 100):
                return False
            if phase == "UNDOCK_DISPATCHING":
                if pending.get("undock_operation_id") != operation("undock") or not inflight("undock", "undock"):
                    return False
            elif active is not None:
                return False
            count -= 1
        else:
            return False
        return pending.get("contact_operation_id") == operation(f"reseat_{count}" if count else "dock")

    def _read_charge_verdict(self, wo: dict, attempt: int) -> dict | None:
        pending, policy = wo["pending_charge_cycle"], wo["policy"]
        contact, bay = pending.get("contact_operation_id"), pending["bay_id"]
        try:
            samples = self.ports.sample_charge_session(bay, attempt)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if (not contact or not isinstance(samples, list) or not samples
                or any(not isinstance(row, dict) or row.get("operation_id") != contact
                       or row.get("bay_id") != bay or row.get("map_revision") != wo["map_revision"]
                       for row in samples)):
            return None
        return contract.verify_charge_completion(
            samples, min_charge_current_a=policy["min_charge_current_a"],
            min_samples=policy["min_charge_samples"], target_resume_soc_pct=policy["target_resume_soc_pct"])

    def _advance_pending_charge_cycle(self, wo: dict, *, stop_after_phase: str | None = None) -> dict:
        pending = wo.get("pending_charge_cycle")
        if not isinstance(pending, dict):
            return wo
        cycle_idx = int(pending["cycle_index"])
        bay_id = str(pending["bay_id"])
        dock_op = str(pending["dock_operation_id"])
        policy = wo["policy"]

        # Only a recovered checkpoint reaches this branch. An already dispatched
        # undock is reconciled by its original key in step(), never sent again.
        if pending["phase"] == "CHARGING_CONFIRMED":
            detail = {"operation_id": pending["contact_operation_id"]}
            if not self._map_current(wo):
                return self._escalate_intervention(wo, "charge_map_changed", detail)
            try:
                energy = self.ports.read_energy_and_bays()
                soc = energy.get("soc_pct") if isinstance(energy, dict) else None
            except (OSError, ValueError):
                soc = None
            if type(soc) not in (int, float) or not policy["target_resume_soc_pct"] <= soc <= 100:
                return self._escalate_intervention(wo, "charge_resume_energy_unverified", detail)
            check = self._read_charge_verdict(wo, pending["attempts_used"])
            if not check or check["confirmed"] is not True:
                return self._escalate_intervention(wo, "charge_resume_contact_unverified", detail)
            pending["charge_verdict"] = check
            pending["resume_soc_pct"] = soc

        # Phase 1: Dock at selected bay (idempotent by dock_op)
        if pending["phase"] == "DOCK_DISPATCHING":
            wo = self._dispatch_dock(wo, dock_op, "dock")
            if wo["state"] != "CHARGING" or stop_after_phase == "DOCKED_CONTACT_CONFIRMED":
                return wo
            pending = wo["pending_charge_cycle"]

        # Phase 2: Confirm physical contact + charging current + target SoC
        if pending["phase"] == "DOCKED_CONTACT_CONFIRMED":
            max_attempts = int(policy["max_dock_reseat_attempts"]) + 1
            charge_verdict = None
            attempts_used = 0
            for attempt in range(pending["attempts_used"] + 1, max_attempts + 1):
                attempts_used = attempt
                charge_verdict = self._read_charge_verdict(wo, attempt)
                if charge_verdict is None:
                    return self._escalate_intervention(wo, "charge_samples_unbound",
                                                       {"operation_id": pending.get("contact_operation_id")})
                if charge_verdict["confirmed"]:
                    break
                self._record_fault(
                    wo,
                    "charge_confirmation_rejected",
                    {"bay_id": bay_id, "attempt": attempt, "reason": charge_verdict["reason"]},
                )
                if attempt < max_attempts:
                    reseat_op = contract.charge_operation_id(wo["work_order_id"], cycle_idx, f"reseat_{attempt}", bay_id)
                    pending["attempts_used"] = attempt
                    wo = self._dispatch_dock(wo, reseat_op, "reseat")
                    if wo["state"] != "CHARGING":
                        return wo
                    pending = wo["pending_charge_cycle"]

            if not (charge_verdict and charge_verdict["confirmed"]):
                return self._escalate_intervention(
                    wo,
                    "physical_charge_unconfirmed",
                    {"bay_id": bay_id, "attempts": attempts_used, "last_verdict": charge_verdict},
                )

            pending["phase"] = "CHARGING_CONFIRMED"
            pending["attempts_used"] = attempts_used
            pending["charge_verdict"] = charge_verdict
            wo["pending_charge_cycle"] = pending
            wo["state"] = "UNDOCKING"
            wo = self.ledger.save(
                wo,
                event_kind="charge.confirmed_pending_undock",
                operation_id=dock_op,
                detail={"bay_id": bay_id, "attempts_used": attempts_used, "final_soc_pct": charge_verdict["final_soc_pct"]},
            )
            if stop_after_phase == "CHARGING_CONFIRMED":
                return wo

        # Phase 3: Durable undock with pre-persisted undock_op and ACK-drop reconciliation
        if pending["phase"] == "CHARGING_CONFIRMED":
            undock_op = contract.charge_operation_id(
                wo["work_order_id"], cycle_idx, "undock", bay_id
            )
            if not self._map_current(wo):
                return self._escalate_intervention(wo, "charge_map_changed", {"operation_id": undock_op})
            if (pending.get("charge_verdict") or {}).get("confirmed") is not True:
                return self._escalate_intervention(wo, "charge_not_confirmed", {"operation_id": undock_op})
            pending["phase"] = "UNDOCK_DISPATCHING"
            pending["undock_operation_id"] = undock_op
            wo["pending_charge_cycle"] = pending
            wo["state"] = "UNDOCKING"
            wo["active_operation"] = {
                "kind": "undock",
                "operation_id": undock_op,
                "bay_id": bay_id,
                "map_revision": wo["map_revision"],
            }
            wo = self.ledger.save(
                wo,
                event_kind="charge.undock_dispatching",
                operation_id=undock_op,
                detail={"bay_id": bay_id, "contact_operation_id": pending["contact_operation_id"],
                        "resume_soc_pct": pending.get("resume_soc_pct"), "runner_version": RUNNER_VERSION},
            )
            try:
                undock_res = self.ports.undock_from_bay(undock_op, bay_id)
            except (OSError, ValueError) as exc:
                self._record_fault(wo, "undock_ack_lost", {"operation_id": undock_op, "error": str(exc)})
                return self.ledger.save(
                    wo,
                    event_kind="charge.undock_ack_lost",
                    operation_id=undock_op,
                    detail={"bay_id": bay_id, "error": str(exc)},
                )
            return self._accept_charge_receipt(wo, undock_res)

        return wo

    def _run_charge_cycle(self, wo: dict, selected_bay: dict, skipped_bays: list[dict], *,
                          stop_after_phase: str | None = None) -> dict:
        cycle_idx = len(wo["charge_cycles"]) + 1
        bay_id = str(selected_bay["bay_id"])
        dock_op = contract.charge_operation_id(wo["work_order_id"], cycle_idx, "dock", bay_id)
        wo["pending_charge_cycle"] = {
            "cycle_index": cycle_idx,
            "map_revision": wo["map_revision"],
            "station_anchor": contract.charge_station_anchor(wo, wo["cursor_index"]),
            "bay": copy.deepcopy(selected_bay),
            "bay_id": bay_id,
            "skipped_bays": list(skipped_bays),
            "dock_operation_id": dock_op,
            "phase": "DOCK_DISPATCHING",
            "attempts_used": 0,
            "charge_verdict": None,
            "undock_operation_id": None,
        }
        return self._advance_pending_charge_cycle(wo, stop_after_phase=stop_after_phase)

    def step(self, work_order_id: str, *, stop_after_charge_phase: str | None = None) -> dict:
        """Advance a work order by one deterministic checkpointed step."""
        wo = self.ledger.load(work_order_id)
        if wo["state"] in ("SUCCEEDED", "HUMAN_INTERVENTION_REQUIRED", "RECOVERY_REQUIRED"):
            return wo

        if wo["state"] in ("DIVERTING_TO_CHARGE", "CHARGING", "UNDOCKING") and not isinstance(wo.get("pending_charge_cycle"), dict):
            return self._escalate_intervention(wo, "charge_checkpoint_missing", {
                "previous_state": wo["state"], "active_operation": wo.get("active_operation"),
            })

        pending = wo.get("pending_charge_cycle")
        if isinstance(pending, dict):
            if not self._charge_checkpoint_bound(wo, pending):
                return self._escalate_intervention(wo, "charge_checkpoint_unbound", {})
            if wo["cursor_index"] >= len(wo["stations"]):
                return self._escalate_intervention(wo, "charge_station_anchor_mismatch", {"cursor_index": wo["cursor_index"]})
            anchor = contract.charge_station_anchor(wo, wo["cursor_index"])
            if "station_anchor" not in pending:
                pending["station_anchor"] = anchor
                wo = self.ledger.save(wo, event_kind="charge.legacy_anchor_recorded", detail=anchor)
            elif pending["station_anchor"] != anchor:
                return self._escalate_intervention(wo, "charge_station_anchor_mismatch", {"cursor_index": wo["cursor_index"]})

        # 1. Reconcile any active in-flight operation (station, dock, or undock) before any new dispatch
        active = wo.get("active_operation")
        if active is not None:
            # An in-flight query can issue a stop. Bind the original station before
            # asking the controller, not only after it reports a successful arrival.
            if not isinstance(pending, dict):
                cursor = wo["cursor_index"]
                station = wo["stations"][cursor]["station_id"] if cursor < len(wo["stations"]) else None
                if (pending is not None or not station or not isinstance(active, dict)
                        or active.get("kind") != "station" or active.get("station_id") != station
                        or active.get("map_revision") != wo["map_revision"]
                        or active.get("operation_id") != contract.station_operation_id(work_order_id, station)):
                    return self._escalate_intervention(wo, "station_checkpoint_unbound", {"cursor_index": cursor})
            return self._reconcile_active_operation(wo)

        # A dispatch phase without its original active key cannot be restarted from an old checkpoint.
        if pending is not None:
            if (not isinstance(pending, dict) or pending.get("phase") not in ("DOCKED_CONTACT_CONFIRMED", "CHARGING_CONFIRMED")
                    or not pending.get("contact_operation_id")):
                return self._escalate_intervention(wo, "charge_checkpoint_unbound", {})
            return self._advance_pending_charge_cycle(wo, stop_after_phase=stop_after_charge_phase)

        # 2. Check live map revision before dispatching next motion
        wo, map_ok = self._rebind_map_if_changed(wo)
        if not map_ok or wo["state"] == "SUCCEEDED":
            return wo

        if wo["cursor_index"] >= len(wo["stations"]):
            wo["state"] = "SUCCEEDED"
            return self.ledger.save(wo, event_kind="work_order.succeeded")

        next_station = wo["stations"][wo["cursor_index"]]
        sid = next_station["station_id"]
        # Defensive invariant: never re-dispatch an already sealed station
        if any(c["station_id"] == sid for c in wo["completed_stations"]):
            raise contract.PatrolWorkOrderError(f"attempted_reexecution_of_completed_station:{sid}")

        # Check site compatibility before issuing any movement, including a charging diversion.
        op_id = contract.station_operation_id(wo["work_order_id"], sid)
        if not callable(getattr(self.ports, "read_station_observation", None)):
            return self._escalate_intervention(wo, "station_observer_missing", {"operation_id": op_id})
        try:
            fence = self._station_clock()
        except (ValueError, OSError):
            return self._escalate_intervention(wo, "station_observer_unavailable", {"operation_id": op_id})

        # 3. Evaluate deterministic energy & charging-bay gate before launching leg
        energy = self.ports.read_energy_and_bays()
        gate = contract.evaluate_energy_and_dock_gate(
            soc_pct=energy["soc_pct"],
            next_leg_soc_pct=next_station["estimated_leg_soc_pct"],
            reserve_soc_pct=wo["policy"]["reserve_soc_pct"],
            charging_bays=energy.get("charging_bays") or [],
        )
        if gate["action"] == "HUMAN_INTERVENTION_REQUIRED":
            return self._escalate_intervention(wo, gate["reason"], gate)
        if gate["action"] == "DIVERT_TO_CHARGE":
            return self._run_charge_cycle(
                wo,
                gate["selected_bay"],
                gate.get("skipped_bays") or [],
                stop_after_phase=stop_after_charge_phase,
            )

        # 4. Dispatch next station leg with deterministic idempotent operation_id persisted BEFORE send
        if not self._map_current(wo):
            return self._escalate_intervention(wo, "station_map_changed_before_dispatch", {"operation_id": op_id})
        wo["state"] = "RUNNING"
        wo["active_operation"] = {
            "kind": "station",
            "observation_fence": fence,
            "station_id": sid,
            "operation_id": op_id,
            "map_revision": wo["map_revision"],
        }
        wo = self.ledger.save(
            wo,
            event_kind="station.dispatching",
            operation_id=op_id,
            detail={"station_id": sid, "map_revision": wo["map_revision"]},
        )

        try:
            receipt = self.ports.dispatch_station(op_id, next_station, wo["map_revision"])
        except (OSError, ValueError) as exc:
            # Weak network / HTTP 503 / ACK drop: keep active_operation persisted for original-key reconciliation!
            self._record_fault(wo, "network_ack_lost", {"operation_id": op_id, "error": str(exc)})
            wo = self.ledger.save(
                wo,
                event_kind="station.ack_lost",
                operation_id=op_id,
                detail={"station_id": sid, "error": str(exc)},
            )
            return wo

        return self._seal_station_from_receipt(wo, receipt)

    def run_until_terminal_or_limit(self, work_order_id: str, *, max_steps: int = 32) -> dict:
        wo = self.ledger.load(work_order_id)
        for _ in range(max_steps):
            if wo["state"] in ("SUCCEEDED", "HUMAN_INTERVENTION_REQUIRED", "RECOVERY_REQUIRED"):
                return wo
            wo = self.step(work_order_id)
        return wo
