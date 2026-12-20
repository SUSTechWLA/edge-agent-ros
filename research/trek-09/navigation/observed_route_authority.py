"""SDD-102 opt-in controller with source-bound, post-transition witnesses."""
import json
import math
import sqlite3
from pathlib import Path
from typing import Protocol

from navigation.route_authority import RouteAuthority


VERSION = "1.2.0"
MAX_OBSERVATION_AGE_NS = 500_000_000
MAX_STATIONARY_ANGULAR_RAD_S = 0.02


class ObservationSource(Protocol):
    """Trusted caller-side adapter. A clock identity must change across clock resets."""

    def clock(self) -> tuple[str, str, int]:
        """Return source identity, clock epoch, and current acquisition time (ns)."""
        ...

    def witness(self, witness_id: str) -> dict:
        """Retrieve immutable observations attributed at acquisition, by their source ID."""
        ...

    def action_result(self, receipt_id: str) -> dict:
        """Retrieve a terminal receipt linked to the original downstream action by its owner."""
        ...

    def action_acceptance(self, receipt_id: str) -> dict:
        """Retrieve the actual downstream goal-accepted receipt for the pinned UUID."""
        ...


def _eligibility(db, operation_id, epoch, binding_digest):
    decision = {"allowed": False, "operation_id": operation_id, "epoch": epoch,
                "binding_digest": binding_digest, "active_epoch": None}
    if (not isinstance(operation_id, str) or not operation_id or type(epoch) is not int
            or epoch < 1 or not isinstance(binding_digest, str) or not binding_digest):
        return {**decision, "reason": "missing_command_identity"}
    try:
        row = db.execute("""
            SELECT o.state,a.epoch,json_extract(o.binding,'$.epoch'),
                   json_extract(o.binding,'$.binding_digest'),f.action_uuid
            FROM operations o CROSS JOIN active_map a LEFT JOIN observation_fences f
              ON f.operation_id=o.id AND f.phase='arrival' WHERE o.id=?
        """, (operation_id,)).fetchone()
    except sqlite3.Error:
        return {**decision, "reason": "authority_unavailable"}
    if row is None:
        return {**decision, "reason": "unknown_operation"}
    allowed = (row[0] == "ACCEPTED" and row[1] == row[2] == epoch and row[3] == binding_digest
               and bool(row[4]))
    return {**decision, "allowed": allowed, "active_epoch": row[1],
            "reason": "eligible" if allowed else "inactive_or_unbound"}


class RouteOutputReader:
    """Read-only consumer connection. The producer must supply the command's own identity."""

    def __init__(self, db_path):
        self.db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.005)

    def output_eligibility(self, operation_id, epoch, binding_digest):
        return _eligibility(self.db, operation_id, epoch, binding_digest)

    def close(self):
        self.db.close()


class ObservedRouteAuthority(RouteAuthority):
    """One trusted source and connection per worker; source clocks need not be wall clocks."""

    def __init__(self, db_path, *, source: ObservationSource, planner_fn=None):
        super().__init__(db_path, planner_fn=planner_fn)
        self.source = source
        self._approved = None
        self.db.create_function("observation_verified", 3, self._verified)
        self.db.create_function("observation_attestation", 0, lambda: self._approved[7] if self._approved else None)
        try:
            with self._transaction():
                configured = self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_fences'").fetchone()
                if not configured and self.db.execute("SELECT 1 FROM operations LIMIT 1").fetchone():
                    raise ValueError("existing_legacy_operations")
                self.db.execute("""
                    CREATE TABLE IF NOT EXISTS observation_fences(
                        operation_id TEXT NOT NULL, phase TEXT NOT NULL, binding_digest TEXT NOT NULL,
                        source_id TEXT NOT NULL, clock_id TEXT NOT NULL, floor_ns INTEGER NOT NULL,
                        action_result_id TEXT, witness_id TEXT, action_uuid TEXT, evidence_json TEXT,
                        PRIMARY KEY(operation_id,phase))
                """)
                self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS original_action_uuid
                    ON observation_fences(action_uuid) WHERE phase='admission'""")
                self.db.execute("""
                    CREATE TRIGGER IF NOT EXISTS require_verified_observation BEFORE UPDATE OF state ON operations
                    WHEN NEW.state IN ('STOPPED','COMPLETED') AND NEW.state != OLD.state
                    BEGIN
                        SELECT CASE WHEN observation_verified(NEW.id,NEW.witness,NEW.state) != 1
                            THEN RAISE(ABORT,'source_verified_observations_required') END;
                        UPDATE observation_fences SET witness_id=NEW.witness,evidence_json=observation_attestation()
                            WHERE operation_id=NEW.id
                            AND phase=CASE NEW.state WHEN 'STOPPED' THEN 'stop' ELSE 'arrival' END;
                    END
                """)
        except BaseException:
            self.close()
            raise

    def _verified(self, operation_id, witness_id, state):
        if self._approved is None or self._approved[:3] != (operation_id, witness_id, state):
            return 0
        source, clock, now = self._clock()
        _, _, _, expected_source, expected_clock, first, last, _ = self._approved
        return int((source, clock) == (expected_source, expected_clock)
                   and last <= now <= first + MAX_OBSERVATION_AGE_NS)

    def _clock(self):
        source, clock, now = self.source.clock()
        if not all(isinstance(item, str) and item for item in (source, clock)) or type(now) is not int or now < 1:
            raise ValueError("invalid_source_clock")
        return source, clock, now

    def fence(self, operation_id, phase):
        row = self.db.execute("SELECT * FROM observation_fences WHERE operation_id=? AND phase=?",
                              (operation_id, phase)).fetchone()
        if row is None:
            return None
        result = dict(row)
        evidence = result.pop("evidence_json")
        result["observations"] = json.loads(evidence) if evidence else []
        return result

    def _install_fence(self, op, phase, clock, receipt_id=None, action_uuid=None):
        self.db.execute("""
            INSERT INTO observation_fences(operation_id,phase,binding_digest,source_id,clock_id,floor_ns,
                                          action_result_id,action_uuid)
            VALUES(?,?,?,?,?,?,?,?)
        """, (op["operation_id"], phase, op["binding_digest"], *clock, receipt_id, action_uuid))

    def accept(self, operation_id):
        op = super().accept(operation_id)
        if op["state"] == "ACCEPTED":
            # The first transaction has already committed. A crash here delays sample eligibility.
            with self._transaction():
                op = self.get(operation_id)
                if op["state"] == "ACCEPTED" and not self.fence(operation_id, "admission"):
                    self._install_fence(op, "admission", self._clock())
        return op

    def output_eligibility(self, operation_id, epoch, binding_digest):
        return _eligibility(self.db, operation_id, epoch, binding_digest)

    def bind_action(self, operation_id, action_uuid):
        """Pin the dispatcher's original UUID before submitting that action downstream."""
        if not isinstance(action_uuid, str) or not action_uuid:
            raise ValueError("action_binding_required")
        with self._transaction():
            fence = self.fence(operation_id, "admission")
            if not fence:
                raise ValueError("acceptance_fence_missing")
            if fence["action_uuid"] == action_uuid:
                return fence
            if fence["action_uuid"] or self.get(operation_id)["state"] != "ACCEPTED":
                raise ValueError("original_action_conflict")
            try:
                self.db.execute("UPDATE observation_fences SET action_uuid=? WHERE operation_id=? AND phase='admission'",
                                (action_uuid, operation_id))
            except sqlite3.IntegrityError as exc:
                raise ValueError("original_action_conflict") from exc
            return self.fence(operation_id, "admission")

    def confirm_action_accepted(self, operation_id, receipt_id):
        """Start collection for arrival only after the action owner accepted the pinned UUID."""
        with self._transaction():
            op = self.get(operation_id)
            prior = self.fence(operation_id, "arrival")
            if prior:
                if prior["action_result_id"] != receipt_id:
                    raise ValueError("action_receipt_conflict")
                return prior
            admission = self.fence(operation_id, "admission")
            if not admission or op["state"] not in ("ACCEPTED", "STOP_REQUIRED"):
                raise ValueError("acceptance_fence_missing")
            result = self.source.action_acceptance(receipt_id)
            clock = self._clock()
            self._check_lineage(result, admission, clock)
            stamp = result.get("stamp_ns")
            if (not isinstance(receipt_id, str) or not receipt_id or result.get("receipt_id") != receipt_id
                    or result.get("status") != "ACCEPTED" or type(stamp) is not int
                    or not admission["floor_ns"] < stamp <= clock[2]):
                raise ValueError("original_action_acceptance_required")
            self._install_fence(op, "arrival", clock, receipt_id, admission["action_uuid"])
            return self.fence(operation_id, "arrival")

    def arm_stop(self, operation_id, receipt_id):
        """Open the stop window only after the provider has observed the original action terminate."""
        with self._transaction():
            op = self.get(operation_id)
            prior = self.fence(operation_id, "stop")
            if prior:
                if prior["action_result_id"] != receipt_id:
                    raise ValueError("action_receipt_conflict")
                return prior
            if op["state"] != "STOP_REQUIRED":
                raise ValueError("witness_state_mismatch")
            accept = self.fence(operation_id, "arrival")
            if not accept:
                raise ValueError("acceptance_fence_missing")
            result = self.source.action_result(receipt_id)
            clock = self._clock()
            self._check_lineage(result, accept, clock)
            stamp = result.get("stamp_ns")
            if (not isinstance(receipt_id, str) or not receipt_id or result.get("receipt_id") != receipt_id
                    or result.get("status") not in ("CANCELED", "ABORTED", "SUCCEEDED")
                    or type(stamp) is not int or not accept["floor_ns"] < stamp <= clock[2]):
                raise ValueError("original_action_terminal_required")
            self._install_fence(op, "stop", clock, receipt_id, accept["action_uuid"])
            return self.fence(operation_id, "stop")

    @staticmethod
    def _check_lineage(packet, fence, clock):
        if (not isinstance(packet, dict) or not fence["action_uuid"] or any(packet.get(key) != fence[key] for key in
                ("operation_id", "binding_digest", "source_id", "clock_id", "action_uuid"))
                or clock[:2] != (fence["source_id"], fence["clock_id"])):
            raise ValueError("observation_lineage_mismatch")

    def _witness(self, operation_id, witness_id, samples, from_state, to_state):
        if samples is not None:
            raise ValueError("use_trusted_observation_source")
        op = self.get(operation_id)
        if op["state"] == to_state and op["witness_id"] == witness_id:
            return op
        if op["state"] != from_state:
            raise ValueError("witness_state_mismatch")
        phase = "stop" if to_state == "STOPPED" else "arrival"
        fence = self.fence(operation_id, phase)
        if not fence:
            raise ValueError("observation_fence_missing")
        packet = self.source.witness(witness_id)
        clock = self._clock()
        self._check_lineage(packet, fence, clock)
        if packet.get("witness_id") != witness_id or packet.get("phase") != phase:
            raise ValueError("witness_purpose_mismatch")
        records = packet.get("samples")
        if not isinstance(records, (list, tuple)) or len(records) != 3:
            raise ValueError("three_stationary_observations_required")
        frame_id = self.db.execute("SELECT json_extract(payload,'$.grid.frame') FROM maps WHERE revision=?",
                                   (op["revision"],)).fetchone()[0]
        if not frame_id:
            raise ValueError("bound_observation_frame_missing")
        evidence = []
        for record in records:
            if (not isinstance(record, dict) or type(record.get("stamp_ns")) is not int
                    or not fence["floor_ns"] < record["stamp_ns"] <= clock[2]
                    or clock[2] - record["stamp_ns"] > MAX_OBSERVATION_AGE_NS):
                raise ValueError("observation_outside_window")
            if record.get("frame_id") != frame_id:
                raise ValueError("observation_frame_mismatch")
            angular = record.get("angular_rad_s")
            if (type(angular) not in (float, int) or not math.isfinite(angular)
                    or abs(angular) > MAX_STATIONARY_ANGULAR_RAD_S):
                raise ValueError("witness_not_angularly_stationary")
            evidence.append({key: record[key] for key in ("stamp_ns", "xy", "speed_mps", "angular_rad_s", "frame_id")})
        # State and uniqueness are rechecked by the original CAS under its own write lock.
        self._approved = (operation_id, witness_id, to_state, *clock[:2],
                          records[0]["stamp_ns"], records[-1]["stamp_ns"], json.dumps(evidence, allow_nan=False))
        try:
            return super()._witness(operation_id, witness_id, records, from_state, to_state)
        finally:
            self._approved = None
