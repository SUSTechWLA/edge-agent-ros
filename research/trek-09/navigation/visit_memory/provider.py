"""SDD-153. A bounded, local SDD-006 verifier with a private observation history."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from edge_contracts.scene_graph import validate_entity_binding
from edge_contracts.skill_workflow import canonical_digest
from navigation.verifier_http import Server, payload

IDENTITY = dict(service="verify.visit", plugin_id="patrol.visit", plugin_version="1.0.0")
TOKEN = re.compile(r"[a-zA-Z0-9_.:-]{1,96}")
WINDOW_NS = 2_000_000_000
FIELDS = {"schema","source","clock","binding","task_id","trace_id","operation_id","stop_event_id",
          "sample_id","observed_ns","open","occupied"}


def spool(folder):
    """The trusted sensor owner publishes a closed, immutable file per tool operation."""
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("missing observation source")

    def read(operation_id):
        target = root / (canonical_digest(operation_id) + ".json")
        if target.is_symlink():
            raise ValueError("invalid sample")
        with target.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError("oversize sample")
        return payload(raw)
    return read


class VisitMemory:
    def __init__(self, database, reader, *, source, clock, limit=100000):
        if (not TOKEN.fullmatch(source) or not TOKEN.fullmatch(clock)
                or type(limit) is not int or not 1 <= limit <= 1_000_000):
            raise ValueError("invalid source, clock or capacity")
        self.database, self.read, self.limit = Path(database), reader, limit
        self.source, self.clock = source, clock
        self.scope = canonical_digest([IDENTITY,source,clock])
        self.path = "/verify/" + self.scope
        with closing(self._db()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS observations(
                operation TEXT PRIMARY KEY, request TEXT NOT NULL, scope TEXT NOT NULL,
                sample TEXT NOT NULL, entity TEXT NOT NULL, stamp INTEGER NOT NULL,
                outcome TEXT NOT NULL, evidence TEXT NOT NULL, conflict INTEGER NOT NULL DEFAULT 0,
                UNIQUE(scope,sample));
            CREATE INDEX IF NOT EXISTS recent_observation ON observations(scope,entity,stamp DESC);
            """)

    def _db(self):
        return sqlite3.connect(self.database, timeout=.35)

    def manifest(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid port")
        return dict(schema_version=1, id=IDENTITY["plugin_id"], version=IDENTITY["plugin_version"],
                    provides=[IDENTITY["service"]], requires=[], endpoint=f"http://127.0.0.1:{port}{self.path}")

    def latest(self, binding, now_ns):
        """Caller must use the same acquisition clock. Unknowns cannot authorize entry."""
        if type(now_ns) is not int or not 0 < now_ns < 2**63:
            raise ValueError("invalid acquisition time")
        entity = canonical_digest(validate_entity_binding(binding))
        with closing(self._db()) as db:
            rows = db.execute("""SELECT operation,stamp,evidence,conflict FROM observations
                WHERE scope=? AND entity=? ORDER BY stamp DESC LIMIT 2""", (self.scope, entity)).fetchall()
        if not rows:
            return None
        op, stamp, proof, conflict = rows[0]
        if conflict or not 0 <= now_ns-stamp <= WINDOW_NS or (len(rows)>1 and stamp==rows[1][1]):
            return None
        return dict(json.loads(proof), operation_id=op)

    def _observe(self, req, sample):
        ev = req["evidence"]
        stop, arrival = ev["stop_witness"], ev["arrival"]
        binding = validate_entity_binding(ev["entity_binding"])
        stamp = sample["observed_ns"]
        after = arrival["after_ns"]
        if (set(sample) != FIELDS or sample["schema"] != "edge.door_observation.v1"
                or sample["source"] != self.source or sample["clock"] != self.clock
                or not TOKEN.fullmatch(sample["sample_id"]) or sample["binding"] != binding
                or any(req[k] != sample[k] for k in ("task_id","trace_id","operation_id"))
                or not req["trace_id"] or req["arguments"] != {"place":binding["label"]}
                or not re.fullmatch(re.escape(req["task_id"])+r"/step/(?:[1-9]|1[0-6])",req["operation_id"])
                or not ev["motion_operation_id"]
                or not ev["motion_operation_id"] == stop["operation_id"] == arrival["operation_id"]
                or stop["verified"] is not True or stop["tool_operation_id"] != req["operation_id"]
                or not stop["event_id"] or not stop["event_id"] == sample["stop_event_id"] == arrival["stop_event_id"]
                or arrival["entity_id"] != binding["entity_id"]
                or not isinstance(stop["stamp_ns"],str) or not stop["stamp_ns"].isdecimal()
                or not all(type(n) is int for n in (stamp,after,arrival["observation_ns"],arrival["pose_stamp_ns"]))
                or not 0 < int(stop["stamp_ns"]) <= after < min(arrival["observation_ns"],arrival["pose_stamp_ns"])
                or not max(arrival["observation_ns"],arrival["pose_stamp_ns"]) <= stamp < 2**63
                or stamp-int(stop["stamp_ns"]) > WINDOW_NS or type(sample["open"]) is not bool
                or (sample["occupied"] is not None and type(sample["occupied"]) is not bool)):
            raise ValueError("observation_conflict")
        outcome = ("closed" if not sample["open"] else "unknown" if sample["occupied"] is None
                   else "occupied" if sample["occupied"] else "clear")
        return dict(place=binding["label"], entity_id=binding["entity_id"], map_id=binding["map_id"],
                    map_revision=binding["map_revision"], observed_ns=stamp, outcome=outcome,
                    source=self.source, clock=self.clock, sample_id=sample["sample_id"],
                    sample_sha256=canonical_digest(sample), stop_event_id=stop["event_id"])

    def reply(self, req):
        op = req["operation_id"]
        if (not isinstance(op,str) or not op or len(op)>128
                or any(req.get(k) != v for k,v in IDENTITY.items()) or req["dependencies"] != {}
                or req["tool"] != "navigate_survey_place" or req["outcomes"] != {"arrival":"observed_xy"}):
            raise ValueError("unexpected verifier request")

        def result(verdict, reason=None, evidence=None):
            return dict(IDENTITY, operation_id=op, verdict=verdict, evidence=evidence or dict(reason=reason))

        digest = canonical_digest(req)
        try:
            with closing(self._db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT scope,request,evidence FROM observations WHERE operation=?", (op,)).fetchone()
                if old:
                    if old[:2] != (self.scope,digest):
                        return result("fail", "operation_conflict")
                    return result("pass", evidence=json.loads(old[2]))
                if db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] >= self.limit:
                    return result("unknown", "capacity")
                sample = self.read(op)
                proof = self._observe(req, sample)
                entity = canonical_digest(sample["binding"])
                key = (self.scope, entity, proof["observed_ns"])
                same = db.execute("SELECT 1 FROM observations WHERE scope=? AND entity=? AND stamp=?",key).fetchone()
                reused = db.execute("SELECT 1 FROM observations WHERE scope=? AND sample=?",
                                    (self.scope,proof["sample_id"])).fetchone()
                if reused:
                    return result("fail","sample_reused")
                if same:
                    db.execute("UPDATE observations SET conflict=1 WHERE scope=? AND entity=? AND stamp=?",key)
                    return result("fail","time_conflict")
                db.execute("""INSERT INTO observations(operation,request,scope,sample,entity,stamp,outcome,evidence)
                              VALUES(?,?,?,?,?,?,?,?)""",
                           (op,digest,self.scope,proof["sample_id"],entity,proof["observed_ns"],
                            proof["outcome"],json.dumps(proof,ensure_ascii=False)))
                return result("pass", evidence=proof)
        except (OSError, sqlite3.Error, KeyError):
            return result("unknown","source_or_store_unavailable")
        except (ValueError,TypeError,OverflowError,RecursionError):
            return result("fail","invalid_observation")


def serve(memory, port):
    return Server(("127.0.0.1",port),memory)
