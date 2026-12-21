"""Task ledger, owner lock and additive migrations for the Agent kernel."""
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid

from edge_contracts.errors import Refused, failure
from edge_contracts.scene_graph import validate_entity_binding
from edge_contracts.soft_transport import SoftError
from edge_contracts.task_acceptance import canonical_digest
from edge_contracts.trace_content import artifact, clean_text, sanitized
from .authorization import check_id
from .readiness import ReadyQueue
from . import host, sequence as stage_state
from .acceptance import admit, enabled
from .task_facts import read_task, detail_events, feedback_block_retryable


def utc():
    return datetime.now(timezone.utc).isoformat()


def trigger_input(data):
    if not isinstance(data,dict) or set(data)-{"kind","id","source","parent_task_id","parent_event_id","trace_id","read_only_tool"}:
        raise ValueError("trigger 格式无效")
    for field in ("kind","source","id",*set(data).intersection(("parent_task_id","parent_event_id","trace_id"))):
        value=data.get(field)
        if not isinstance(value,str) or not re.fullmatch(r"[\w.:-]{1,128}",value):
            raise ValueError("trigger."+field+" 格式无效")
    if not re.fullmatch(r"[a-z][a-z0-9_.-]{0,31}",data["kind"]):
        raise ValueError("trigger.kind 格式无效")
    if data["source"] == "plugin.supervisor" and (data["kind"] != "agent" or
            not {"parent_task_id","parent_event_id","trace_id","read_only_tool"} <= data.keys()):
        raise ValueError("自主续办需要父任务、发布事件、原 trace 和只读工具绑定")
    if "read_only_tool" in data:
        pin = data["read_only_tool"]
        if isinstance(pin, dict) and set(pin) == {"id", "binding"}:
            if (data["source"] != "plugin.supervisor" or not isinstance(pin["id"], str)
                    or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", pin["id"])
                    or not isinstance(pin["binding"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin["binding"])):
                raise ValueError("invalid read-only software release binding")
            return data
        if (not isinstance(pin,dict) or set(pin)!={"id","version"} or not isinstance(pin["version"],str)
                or not re.fullmatch(r"[0-9a-f]{64}",pin["version"])):
            raise ValueError("trigger.read_only_tool 格式无效")
        check_id(pin["id"])
    return data


def _stored_goal(task):
    record = task.get("acceptance")
    return record.get("submitted_goal", record.get("goal")) if isinstance(record, dict) else None


class Journal:
    def __init__(self, directory, *, readiness="off"):
        directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as on_failure:
            self.owner = on_failure.enter_context((directory / "agent.lock").open("a+b"))
            if os.name == "nt":
                import msvcrt
                self.owner.seek(0)
                msvcrt.locking(self.owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.lock = threading.RLock()
            self._work_cond = threading.Condition(self.lock)
            self._dialogue_pending = {}
            self._work_gen = 0
            self.db = sqlite3.connect(directory / "tasks.db", check_same_thread=False)
            on_failure.callback(self.db.close)
            self.readiness = None  # schema repair may call save() before activation
            self._initialize_schema()
            if readiness != "off":
                self.readiness = ReadyQueue(self, readiness)
            elif self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ready_waits'").fetchone():
                # A previous enabled host may have crashed between a hint and its claim.
                ReadyQueue(self, "shadow").close()
            on_failure.pop_all()

    def _initialize_schema(self):
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA busy_timeout=5000;
            CREATE TABLE IF NOT EXISTS audit_identity(singleton INTEGER PRIMARY KEY CHECK(singleton=1),id TEXT NOT NULL);
            INSERT OR IGNORE INTO audit_identity VALUES(1,lower(hex(randomblob(16))));
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, text TEXT, state TEXT, detail TEXT,
                provider TEXT, steps TEXT, cursor INTEGER, retries INTEGER, due REAL, created TEXT, updated TEXT,
                acceptance TEXT);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, utc TEXT, task_id TEXT,
                step INTEGER, kind TEXT, detail TEXT, operation_id TEXT, payload TEXT NOT NULL DEFAULT '{}');
            CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id,seq);
            -- SDD-147. read_task counts all model requests, even outside
            -- the current event page. Keep ordinary tool polls out of that scan.
            CREATE INDEX IF NOT EXISTS events_model_requests_by_task ON events(task_id)
                WHERE kind='model.request';
            CREATE INDEX IF NOT EXISTS events_dialogue_by_task ON events(task_id,seq)
                WHERE kind='dialogue';
            CREATE TABLE IF NOT EXISTS dialogue_consults(
                task_id TEXT NOT NULL, request_id TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                call_id TEXT NOT NULL, PRIMARY KEY(task_id, request_id));
            CREATE INDEX IF NOT EXISTS tasks_ready ON tasks(state,due,created);
            CREATE TABLE IF NOT EXISTS soft_settlements(operation TEXT PRIMARY KEY, pin TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS soft_plan_intents(task TEXT PRIMARY KEY, plan TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS read_operator_intents(task TEXT PRIMARY KEY, intent TEXT NOT NULL,
                author_attempts INTEGER NOT NULL DEFAULT 0, program TEXT, feedback TEXT);
            CREATE TABLE IF NOT EXISTS task_triggers(
              task_id TEXT PRIMARY KEY REFERENCES tasks(id), kind TEXT NOT NULL, source TEXT NOT NULL,
              source_key TEXT NOT NULL, context TEXT NOT NULL, trace_id TEXT NOT NULL,
              UNIQUE(kind,source,source_key));
        """)
        if "payload" not in {r[1] for r in self.db.execute("PRAGMA table_info(events)")}:
            self.db.execute("ALTER TABLE events ADD COLUMN payload TEXT NOT NULL DEFAULT '{}'")
            self.db.commit()
        if "event_id" not in {r[1] for r in self.db.execute("PRAGMA table_info(events)")}:
            self.db.execute("ALTER TABLE events ADD COLUMN event_id TEXT")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_by_id ON events(event_id) WHERE event_id IS NOT NULL")
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(tasks)")}
        for name in ("acceptance", "skill", "program", "sequence"):
            if name not in columns:
                self.db.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT")
        self.db.commit()
        settlement_fields = {r[1] for r in self.db.execute("PRAGMA table_info(soft_settlements)")}
        for name, declaration in (("next_attempt","REAL NOT NULL DEFAULT 0"),
                                  ("attempts","INTEGER NOT NULL DEFAULT 0"), ("last_code","TEXT"),
                                  ("unissued","INTEGER NOT NULL DEFAULT 0")):
            if name not in settlement_fields:
                self.db.execute(f"ALTER TABLE soft_settlements ADD COLUMN {name} {declaration}")
        self.db.execute("CREATE INDEX IF NOT EXISTS soft_settlements_due ON soft_settlements(next_attempt)")
        self.db.commit()
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 1:
            self.repair_nonfinite_steps()
        self.quarantine_unreadable_active_steps()
        # An unreadable explicit request must never restart as a single free-text task.
        rows = self.db.execute("""SELECT id FROM tasks WHERE sequence IS NOT NULL
                               AND state IN ('PLANNING','RUNNING','WAITING','PAUSED','BLOCKED')""").fetchall()
        for row in rows:
            task = self.get(row["id"])
            if not task["sequence"]:
                self.save(task, "RECOVERY_REQUIRED", "阶段记录损坏，保留原操作等待核对",
                          kind="error", diagnostic={"code":"journal.invalid_sequence","origin":"journal"})

    def quarantine_unreadable_active_steps(self):
        # SQLite JSON predicates in queue selection must never let one damaged legacy task
        # stop another. Preserve the exact original record for offline diagnosis.
        rows = self.db.execute("""SELECT id,steps FROM tasks WHERE state IN ('PLANNING','RUNNING','WAITING')
            AND CASE WHEN json_valid(steps) THEN json_type(steps) IS NOT 'array' ELSE 1 END""").fetchall()
        for row in rows:
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS quarantined_steps(task_id TEXT PRIMARY KEY, original_steps BLOB)")
                self.db.execute("INSERT INTO quarantined_steps VALUES(?,?)", (row["id"], row["steps"]))
                self.db.execute("UPDATE tasks SET steps='[]' WHERE id=?", (row["id"],))
                self.save(self.get(row["id"]), "RECOVERY_REQUIRED", "活动任务的步骤记录无法读取，原文已隔离",
                          kind="steps_quarantined",diagnostic={"code":"journal.invalid_steps","origin":"journal"})

    def repair_nonfinite_steps(self):
        # Older providers could produce NaN/Infinity, making a confirmed task unreadable.
        # Preserve historical events and tag each invalid measurement in its original place.
        with self.db:
            for row in self.db.execute("SELECT id,steps FROM tasks WHERE json_valid(steps)=0").fetchall():
                try:
                    steps=json.loads(row["steps"],parse_constant=lambda token: {"invalid_number":token})
                except (TypeError, ValueError):
                    # Unrelated database corruption requires recovery from the original backup.
                    continue
                task=self.get(row["id"])
                task["steps"]=steps
                original_hash=hashlib.sha256(row["steps"].encode()).hexdigest()
                self.save(task,"RECOVERY_REQUIRED","历史步骤含非有限数值，需对照原始执行证据复核",
                          kind="evidence_corrected",diagnostic={"code":"tool.legacy_invalid_evidence",
                          "origin":"journal","original_steps_sha256":original_hash})
            self.db.execute("PRAGMA user_version=1")

    def get(self, key):
        with self.lock:
            return read_task(self.db, key)

    def task_state(self, key):
        """Polling only. Never use this projection to authorize a retry or execution."""
        with self.lock:
            row = self.db.execute("""
                SELECT t.id,t.state,t.text,t.detail,t.updated,t.cursor,
                       COALESCE(NULLIF(tr.trace_id,''),t.id) AS trace_id
                FROM tasks t LEFT JOIN task_triggers tr ON tr.task_id=t.id WHERE t.id=?
            """, (key,)).fetchone()
            return dict(row) if row else None

    def create(self,key,text,trigger=None,*,entity_binding=None,acceptance=None,
               skill=None,program=None,sequence=None,route_binding=None):
        with self.lock, self.db:
            if route_binding is not None and sequence is None:
                raise Refused("阶段授权必须绑定到阶段任务")
            if sequence is not None:
                if (type(key) is not str or not re.fullmatch(r"[\w.-]{1,96}", key)
                        or any(x is not None for x in (trigger, entity_binding, acceptance, skill, program))):
                    raise Refused("分阶段请求必须使用独立任务 ID 和明确的用户授权")
                sequence = stage_state.initial(sequence, text, route_binding=route_binding)
            if skill is not None or program is not None:
                if (trigger is not None or entity_binding is not None
                        or (skill is not None and program is not None)):
                    raise Refused("显式技能和任务程序只能作为独立用户请求提交")
                if skill is not None and (not isinstance(skill, dict) or not isinstance(skill.get("digest"), str)
                                          or not re.fullmatch("[a-f0-9]{64}", skill["digest"])):
                    raise Refused("技能请求缺少有效的版本摘要")
            if trigger is not None:
                trigger=trigger_input(trigger)
            if entity_binding is not None:
                if trigger is not None:
                    raise ValueError("地图点选须由用户任务发起")
                entity_binding = validate_entity_binding(entity_binding)
            identity=trigger or {"kind":"user","source":"user","id":key}
            if identity["id"] is not None:
                origin=self.db.execute("""SELECT task_id FROM task_triggers WHERE kind=? AND source=? AND source_key=?""",
                    (identity["kind"],identity["source"],identity["id"])).fetchone()
                if origin:
                    if key is not None and key!=origin[0]:
                        raise Refused("同一触发已绑定其他任务 ID")
                    key=origin[0]
            key=key or uuid.uuid4().hex
            existing = self.get(key)
            if program is not None:
                from .program_runtime import validate_request
                program = validate_request(program, admission=existing is None)
            if existing is None and acceptance is not None and not enabled():
                raise failure(Refused, "acceptance.disabled: task-level acceptance is disabled",
                              "acceptance.disabled", "deployment")
            # Replays keep their original admission identity across feature switches.
            # A workflow may add stricter runtime goals without changing the request.
            check_goal = enabled() or existing is not None
            goal = admit(acceptance, key) if acceptance is not None and check_goal else None
            if entity_binding is not None:
                trigger = {"kind":"user","source":"user","id":key,"entity_binding":entity_binding}
            if existing:
                if (existing["text"]!=text or existing.get("entity_binding") != entity_binding
                        or ("sequence" in existing) != (sequence is not None)
                        or (sequence is not None and
                            (existing["sequence"].get("original_sha256") != sequence["original_sha256"]
                             or existing["sequence"].get("route_binding") != sequence.get("route_binding")))
                        or canonical_digest(existing.get("skill")) != canonical_digest(skill)
                        or canonical_digest(existing.get("program")) != canonical_digest(program)
                        or (trigger is not None and existing["trigger"]!=trigger)
                        or canonical_digest(_stored_goal(existing)) != canonical_digest(goal)):
                    raise Refused("同一任务 ID 已用于不同请求或触发来源")
                return existing
            if self.readiness and self.readiness.closed:
                raise Refused("全双工调度正在停接，禁止受理新任务")
            trigger=trigger or {"kind":"user","source":"user","id":key}
            parent=self.get(trigger["parent_task_id"]) if trigger.get("parent_task_id") else None
            if trigger["source"] == "plugin.supervisor" and (not parent or parent["state"] != "BLOCKED"
                    or parent["steps"] or parent["text"] != text or key != trigger["id"]):
                raise Refused("自主续办必须匹配尚无步骤的原始阻塞任务、目标和触发 ID")
            parent_event=trigger.get("parent_event_id")
            if parent_event:
                row=self.db.execute("SELECT task_id FROM events WHERE event_id=?",(parent_event,)).fetchone()
                if row:
                    if trigger.get("parent_task_id",row[0])!=row[0]:
                        raise Refused("父事件与父任务不一致")
                    parent=self.get(row[0])
            if parent and trigger.get("trace_id",parent["trace_id"])!=parent["trace_id"]:
                raise Refused("trace_id 与本地父任务不一致")
            trace_id=parent["trace_id"] if parent else trigger.get("trace_id") or key
            now = utc()
            self.db.execute("""INSERT INTO tasks(id,text,state,detail,provider,steps,cursor,retries,due,
                               created,updated,acceptance,skill,program,sequence)
                               VALUES(?,?,'PLANNING','等待生成计划',NULL,'[]',0,0,0,?,?,?,?,?,?)""",
                            (key,text,now,now,
                             json.dumps({"goal":goal,"submitted_goal":goal,"result":None},ensure_ascii=False)
                             if goal is not None else None,
                             json.dumps(skill,allow_nan=False) if skill is not None else None,
                             json.dumps(program,allow_nan=False) if program is not None else None,
                             json.dumps(sequence,ensure_ascii=False) if sequence is not None else None))
            self.db.execute("INSERT INTO task_triggers VALUES(?,?,?,?,?,?)",
                (key,trigger["kind"],trigger["source"],trigger["id"],json.dumps(trigger),trace_id))
            task=self.get(key)
            request = {"request":artifact(text)}
            if sequence is not None:
                request["sequence"] = {**stage_state.position(sequence), "count":len(sequence["stages"]),
                                       "original_sha256":sequence["original_sha256"]}
            if route_binding is not None:
                request["route_binding"] = route_binding
            self.append(task,"accepted","已受理任务",request,step=0)
            created = self.get(key)
        self.notify_work()
        return created

    def append(self,task,kind,detail,payload,*,step,op=None,trace=None):
        """Caller owns the transaction, so state and causal event commit together."""
        prior=self.db.execute("SELECT event_id FROM events WHERE task_id=? ORDER BY seq DESC LIMIT 1",
                              (task["id"],)).fetchone()
        event_id=uuid.uuid4().hex
        trigger=task["trigger"]
        parent_id=prior[0] if prior else (trigger or {}).get("parent_event_id")
        envelope={"schema_version":1,"module":"agent","layer":"task","code":"agent."+kind,
                  **(trace or {}),"event_id":event_id,"trace_id":task["trace_id"],
                  "parent_event_id":parent_id,"trigger":trigger}
        self.db.execute("""INSERT INTO events(utc,task_id,step,kind,detail,operation_id,payload,event_id)
                           VALUES(?,?,?,?,?,?,?,?)""",
            (utc(),task["id"],step,kind,clean_text(detail)[:1200],op,
             json.dumps({**payload,"trace":envelope},ensure_ascii=False),event_id))
        return event_id

    def exchange_event(self,task,kind,trace,operation_id):
        with self.lock,self.db:
            if trace.get("module")=="edge_core.submit_mission" and kind in ("ros.request","ros.response"):
                self.db.execute("UPDATE tasks SET steps=? WHERE id=?",
                                (json.dumps(task["steps"]),task["id"]))
            if "diagnosis" in trace:
                trace={**trace,"code":trace["diagnosis"]["code"]}
            return self.append(task,kind,trace.get("diagnosis",{}).get("message",kind),{},
                               step=task["cursor"],op=operation_id,trace=trace)

    def sequence_active(self, task):
        """Is this generation still active? No decision about dispatch or authority."""
        with self.lock:
            row = self.db.execute("SELECT state,sequence FROM tasks WHERE id=?", (task["id"],)).fetchone()
            if not row or row["state"] not in ("PLANNING", "RUNNING", "WAITING") or not row["sequence"]:
                return False
            try:
                sequence = json.loads(row["sequence"])
            except (TypeError, ValueError, RecursionError):
                return False
            expected = task.get("sequence") or {}
            return (isinstance(sequence, dict) and type(expected.get("epoch")) is int
                    and sequence.get("epoch") == expected["epoch"])

    def sequence_event(self, task, kind, trace, operation_id):
        """Record read-only speculation without letting a stale callback overwrite a terminal event."""
        with self.lock, self.db:
            if not self.sequence_active(task):
                return None
            return self.append(task, kind, trace.get("diagnosis", {}).get("message", kind),
                               {"sequence":stage_state.position(task["sequence"])},
                               step=task["cursor"], op=operation_id, trace=trace)

    def _store_sequence(self, key, sequence):
        # Wake a planning slot waiting for a candidate. Keep transport retry backoff.
        self.db.execute("""UPDATE tasks SET sequence=?, updated=?,
                           due=CASE WHEN state='PLANNING' AND retries=0 THEN 0 ELSE due END
                           WHERE id=?""",
                        (json.dumps(sequence, ensure_ascii=False), utc(), key))

    def revise(self, key, revision, from_stage, stages):
        """Compare and replace a future suffix. A repeated CAS may only read the current record."""
        if type(revision) is not int or revision < 0 or type(from_stage) is not int or from_stage < 1:
            raise ValueError("revision 必须为非负整数，from_stage 必须指向未开始的阶段")
        stages = stage_state.validate_stages(stages, minimum=1)
        started = time.monotonic_ns()
        digest = canonical_digest([revision, from_stage, stages])
        with self.lock, self.db:
            task = self.get(key)
            if task is None:
                raise KeyError(key)
            sequence = task.get("sequence")
            if not sequence:
                raise Refused("仅支持修改显式分阶段任务")
            if "route_binding" in sequence:
                raise Refused("受限路线必须通过原任务对话入口修改")
            if revision != sequence["revision"]:
                # Keep request identity across restarts, even after more than one later revision.
                replay = self.db.execute("""SELECT 1 FROM events WHERE task_id=? AND kind='sequence_revised'
                    AND json_extract(payload,'$.request_sha256')=? LIMIT 1""", (key, digest)).fetchone()
                if replay:
                    return task
                raise Refused("任务修订号已变，请重新读取")
            self._replace_tail_locked(task, from_stage, stages, digest)
            result = self.get(key)
        if self.readiness:
            self.readiness.revised(started)
        self.notify_work()
        return result

    def _replace_tail_locked(self, task, from_stage, stages, digest):
        key, sequence = task["id"], task["sequence"]
        if self.readiness and self.readiness.closed:
            raise Refused("全双工调度正在停接，禁止修改后续目标")
        if (task["state"] not in ("PLANNING", "RUNNING", "WAITING", "PAUSED")
                or (task["state"] == "PAUSED" and task["resume_state"] not in ("RUNNING", "PLANNING"))):
            raise Refused("当前任务状态不允许修改后续阶段")
        if not sequence["active"] < from_stage < len(sequence["stages"]):
            raise Refused("只能替换尚未开始的已有阶段及其尾部")
        sequence["stages"] = stage_state.validate_stages(sequence["stages"][:from_stage] + stages)
        if self.readiness:
            self.readiness.forget_locked(key, "candidate")
        sequence["revision"] += 1
        sequence["epoch"] += 1
        self._store_sequence(key, sequence)
        pending = task["steps"][task["cursor"]:]
        self.append(task, "sequence_revised", "已修订尚未开始的阶段", {
            "sequence":stage_state.position(sequence), "from_stage":from_stage,
            "count":len(sequence["stages"]), "request_sha256":digest,
        }, step=task["cursor"], op=pending[0].get("operation_id") if pending else None)

    def _dialogue_receipt(self, request, digest):
        key, rid = request["id"], request["request_id"]
        prior = self.db.execute("""SELECT payload FROM events WHERE task_id=? AND kind='dialogue'
            AND json_extract(payload,'$.request_id')=? LIMIT 1""", (key, rid)).fetchone()
        receipt = json.loads(prior[0]) if prior else None
        reserved = self.db.execute("""SELECT request_sha256 FROM dialogue_consults
            WHERE task_id=? AND request_id=?""", (key, rid)).fetchone()
        if (receipt and receipt["request_sha256"] != digest) or (reserved and reserved[0] != digest):
            raise Refused("同一对话请求号已用于其他内容")
        return receipt, reserved

    def dialogue(self, request, decide, *, consult=None):
        """Coalesce an optional read-only consultation without blocking other requests.

        The journal has a single process owner. A durable reservation without a
        local waiter or a decision is indeterminate after a crash. Never replay it.
        """
        if consult is None:
            return self._apply_dialogue(request, decide)
        identity = request["id"], request["request_id"]
        digest = canonical_digest(request)
        with self.lock:
            task = self.get(identity[0])
            if not task:
                raise KeyError(identity[0])
            if task["trace_id"] != request["trace_id"]:
                raise Refused("任务追踪号已变，请重新读取")
            prior, reserved = self._dialogue_receipt(request, digest)
            if prior:
                return self._apply_dialogue(request, decide)
            if reserved:
                waiter = self._dialogue_pending.get(identity)
                if waiter is None:
                    raise Refused("原咨询结果未知，请核对后发起新的查询")
            else:
                waiter = None
                call_id = uuid.uuid4().hex
                with self.db:
                    self.db.execute("INSERT INTO dialogue_consults VALUES(?,?,?,?)", (*identity, digest, call_id))
                self._dialogue_pending[identity] = threading.Event()
        if waiter is not None:
            if not waiter.wait(4):
                raise Refused("原咨询仍在处理，请按原请求号查询")
            with self.lock:
                if not self._dialogue_receipt(request, digest)[0]:
                    raise Refused("原咨询结果未知，请核对后发起新的查询")
            return self._apply_dialogue(request, decide)
        try:
            consult(call_id)
            return self._apply_dialogue(request, decide, call_id=call_id)
        finally:
            with self.lock:
                self._dialogue_pending.pop(identity).set()

    def _apply_dialogue(self, request, decide, *, call_id=None):
        """Apply a validated proposal once, under the same lock as stage advancement.

        The callback is pure. Catalog/transport I/O and waking the duplex engine
        stay out of the journal transaction. Read responses never advance a step.
        """
        key, rid = request["id"], request["request_id"]
        digest = canonical_digest(request)
        started = time.monotonic_ns()
        change = None
        with self.lock, self.db:
            task = self.get(key)
            if not task:
                raise KeyError(key)
            if task["trace_id"] != request["trace_id"]:
                raise Refused("任务追踪号已变，请重新读取")
            receipt, reserved = self._dialogue_receipt(request, digest)
            if receipt:
                reply = receipt["reply"]
            else:
                if reserved and call_id is None:
                    raise Refused("原咨询尚无决定，请按原请求号核对")
                proposal = decide(task)
                reply = {name: proposal[name] for name in ("decision", "detail", "code")}
                reply.update(id=key, trace_id=task["trace_id"], request_id=rid)
                seq = task.get("sequence") or {}
                if reply["decision"] == "revised":
                    if (not seq.get("route_binding") or seq["revision"] != request["revision"]
                            or seq["active"] != request["active"]):
                        raise Refused("当前阶段或修订已变化，请重新读取")
                    suffix = stage_state.validate_stages(proposal["stages"], minimum=1)
                    self._replace_tail_locked(task, proposal["from_stage"], suffix, digest)
                    change = self.get(key)
                if seq:
                    reply["position"] = stage_state.position(seq)
                pending = task["steps"][task["cursor"]:task["cursor"]+1]
                self.append(task, "dialogue", "已处理任务对话", {
                    "request_id":rid, "request_sha256":digest, "reply":reply,
                    **({"call_id":call_id} if call_id else {}),
                }, step=task["cursor"], op=pending[0].get("operation_id") if pending else None)
                if call_id:
                    self.db.execute("DELETE FROM dialogue_consults WHERE task_id=? AND request_id=? AND call_id=?",
                                    (key, rid, call_id))
            # A retried receipt identifies the original decision, but must never
            # repopulate the Console with an obsolete route.
            if task.get("sequence"):
                reply = {**reply, "sequence":task["sequence"]}
        if change:
            if self.readiness:
                self.readiness.revised(started)
            self.notify_work()
        return reply, change

    def provider_context(self,task,op):
        with self.lock:
            row=self.db.execute("SELECT event_id FROM events WHERE task_id=? AND operation_id=? AND kind='dispatch' ORDER BY seq LIMIT 1",
                                (task["id"],op)).fetchone()
        return {"trace_id":task["trace_id"],"task_id":task["id"],"parent_event_id":row[0] if row else None,
                "trigger":task.get("trigger") or {}}

    def notify_work(self):
        """Wake waiting planning/execution/verification workers immediately on ledger transitions (SDD-094)."""
        with self._work_cond:
            self._work_gen += 1
            self._work_cond.notify_all()

    def due(self, planning, verifying=False):
        states = ("PLANNING","PLANNING") if planning else ("RUNNING","WAITING")
        # One executor and one verifier consume disjoint durable step states. Slow evidence
        # storage cannot occupy the thread responsible for dispatch or ROS polling.
        queue = ""
        if not planning:
            condition = "IS" if verifying else "IS NOT"
            queue = f" AND json_extract(steps,'$[' || cursor || '].status') {condition} 'VERIFYING'"
        with self.lock:
            row=self.db.execute("SELECT id FROM tasks WHERE state IN (?,?) AND due<=?" + queue +
                                " ORDER BY due,created LIMIT 1",
                                (*states,time.time())).fetchone()
            return self.get(row[0]) if row else None

    def wait_due(self, planning, verifying=False, timeout=0.2, keep_running=None):
        """Block on Condition until a due task is ready or timeout expires, eliminating 200 ms poll latency."""
        states = ("PLANNING", "PLANNING") if planning else ("RUNNING", "WAITING")
        queue = ""
        if not planning:
            condition = "IS" if verifying else "IS NOT"
            queue = f" AND json_extract(steps,'$[' || cursor || '].status') {condition} 'VERIFYING'"
        deadline = time.monotonic() + max(0.005, float(timeout))
        with self._work_cond:
            while True:
                if self.readiness and self.readiness.closed:
                    return None
                now = time.time()
                row = self.db.execute(
                    "SELECT id FROM tasks WHERE state IN (?,?) AND due<=?" + queue + " ORDER BY due,created LIMIT 1",
                    (*states, now),
                ).fetchone()
                if row:
                    if self.readiness and not verifying and not self.readiness.claim_locked(row[0], planning):
                        continue
                    return self.get(row[0])
                if keep_running is not None and not keep_running():
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return None
                nxt = self.db.execute(
                    "SELECT MIN(due) FROM tasks WHERE state IN (?,?) AND due>?" + queue,
                    (*states, now),
                ).fetchone()
                wait_s = remaining
                if nxt and nxt[0] is not None:
                    wait_s = min(wait_s, max(0.002, float(nxt[0]) - now))
                self._work_cond.wait(timeout=wait_s)

    def retry(self,key):
        with self.lock:
            if self.readiness and self.readiness.closed:
                raise Refused("全双工调度正在停接，禁止重试")
            task = self.get(key)
            if task is None:
                raise KeyError(key)
            if not task["can_retry"]:
                raise Refused("仅可续办因暂时故障耗尽重试的任务")
            task["retries"] = 0
            op = None
            pending = task["cursor"] < len(task["steps"])
            if pending:
                step = task["steps"][task["cursor"]]
                op = step.get("operation_id")
                if task.get("can_reconcile_motion"):
                    step["reconcile_only"] = True
                if op:
                    step["resumed_at"] = time.time()
            self.save(task,"RUNNING" if pending else "PLANNING","操作员已请求用原任务继续核对",
                      kind="retry_requested",op=op)
            return self.get(key)

    def pause(self, key, reason=None):
        with self.lock, self.db:
            task = self.get(key)
            if task is None:
                raise KeyError(key)
            if task["state"] == "PAUSED":
                return task
            if not task.get("can_pause"):
                raise Refused("已结束的任务无法暂停")
            reason_text = clean_text(reason)[:240] if isinstance(reason, str) and reason.strip() else ""
            prior = task["state"]
            pending = task["cursor"] < len(task["steps"])
            if prior == "PLANNING":
                resume_state = "PLANNING"
            elif prior in ("RUNNING", "WAITING"):
                resume_state = "RUNNING"
            elif prior == "BLOCKED":
                resume_state = ("RUNNING" if pending else "PLANNING") if task.get("can_retry") else "BLOCKED"
            else:
                resume_state = "RECOVERY_REQUIRED"
            op = task["steps"][task["cursor"]].get("operation_id") if pending else None
            now = utc()
            detail = f"操作员已暂停任务（{reason_text}）" if reason_text else "操作员已暂停任务，当前进度已保存，可随时恢复"
            self.db.execute("UPDATE tasks SET state='PAUSED', detail=?, updated=? WHERE id=?",
                            (clean_text(detail)[:1200], now, key))
            payload = {
                "provider": task["provider"],
                "prior_state": prior,
                "state": "PAUSED",
                "resume_state": resume_state,
                "reason": reason_text,
                "retries": task["retries"],
                "paused_at": now,
                "can_retry_before_pause": bool(task.get("can_retry")),
            }
            if task.get("sequence"):
                task["sequence"]["epoch"] += 1
                self._store_sequence(key, task["sequence"])
                payload["sequence"] = stage_state.position(task["sequence"])
            if self.readiness:
                self.readiness.forget_locked(key)
            self.append(task, "paused", detail, payload, step=task["cursor"], op=op)
            paused = self.get(key)
        self.notify_work()
        return paused

    def resume(self, key):
        with self.lock, self.db:
            if self.readiness and self.readiness.closed:
                raise Refused("全双工调度正在停接，禁止恢复")
            task = self.get(key)
            if task is None:
                raise KeyError(key)
            if task["state"] != "PAUSED":
                raise Refused("仅可恢复处于暂停状态的任务")
            pending = task["cursor"] < len(task["steps"])
            target = task.get("resume_state")
            if target not in ("PLANNING", "RUNNING", "BLOCKED", "RECOVERY_REQUIRED"):
                target = "RUNNING" if pending else "PLANNING"
            op = None
            if pending:
                step = task["steps"][task["cursor"]]
                op = step.get("operation_id")
                if target == "RUNNING" and op:
                    step["resumed_at"] = time.time()
            if target in ("PLANNING", "RUNNING"):
                task["retries"] = 0
            detail = (
                "操作员已恢复任务，继续执行"
                if target in ("PLANNING", "RUNNING")
                else "操作员已解除暂停，回到暂停前的待处理状态"
            )
            self.save(task, target, detail, delay=0, kind="resumed", op=op)
            return self.get(key)

    def save(self,t, state, detail, delay=0, kind=None, op=None, diagnostic=None, tool_response=None,
             unissued_pins=(), acceptance=None, advance_sequence=False, receipt_wait=False):
        now=utc()
        with self.lock,self.db:
            row = self.db.execute("SELECT state,cursor,sequence FROM tasks WHERE id=?", (t["id"],)).fetchone()
            prior = row["state"]
            if self.readiness and self.readiness.closed and kind == "dispatch":
                return False
            if kind == "sequence_wait":
                # A background read has no state transition to report. A delayed planner
                # must not move the deadline of a paused or newly revised task.
                if (not row["sequence"] or not t.get("sequence") or prior != "PLANNING"
                        or state != "PLANNING" or row["cursor"] != t["cursor"]
                        or json.loads(row["sequence"])["epoch"] != t["sequence"]["epoch"]):
                    return False
                self.db.execute("UPDATE tasks SET due=? WHERE id=?", (time.time()+delay, t["id"]))
                if self.readiness:
                    self.readiness.park_locked(t["id"], "candidate")
                return True
            sequence = None
            if row["sequence"] is not None and t.get("sequence"):
                # Holds the same owner lock as pause/revise. Use the current suffix, never the
                # worker's potentially stale snapshot, even when recording a late in-flight proof.
                sequence = json.loads(row["sequence"])
                if kind in ("planned", "dispatch") or (t.get("state") == "PLANNING"
                        and kind in ("blocked", "retry", "retry_exhausted", "error") and op is None):
                    expected = ("RUNNING", "WAITING") if kind == "dispatch" else ("PLANNING",)
                    if (prior not in expected or row["cursor"] != t["cursor"]
                            or t["sequence"]["epoch"] != sequence["epoch"]):
                        return False
                if kind == "resumed":
                    sequence["epoch"] += 1
                    self._store_sequence(t["id"], sequence)
                if advance_sequence:
                    if (kind != "verified" or state != "PLANNING" or row["cursor"]+1 != t["cursor"]
                            or t["cursor"] != len(t["steps"]) or sequence["active"] != t["sequence"]["active"]
                            or sequence["active"]+1 >= len(sequence["stages"])
                            or op != f"{t['id']}/step/{t['cursor']}"
                            or t["steps"][-1].get("operation_id") != op
                            or t["steps"][-1].get("status") != "SUCCEEDED"):
                        raise Refused("阶段进度与原操作回执不一致")
                    sequence["active"] += 1
                    self._store_sequence(t["id"], sequence)
            held_paused = False
            held_resume_state = None
            if prior == "PAUSED" and kind != "resumed":
                if state not in ("SUCCEEDED", "CANCELED", "FAILED", "RECOVERY_REQUIRED"):
                    held_paused = True
                    if state == "WAITING":
                        held_resume_state = "RUNNING"
                    elif state in ("PLANNING", "RUNNING"):
                        held_resume_state = state
                    elif state == "BLOCKED":
                        all_fb_ok = (
                            bool(t["steps"])
                            and t["cursor"] == len(t["steps"])
                            and all(s.get("feedback") and s.get("status") == "SUCCEEDED" for s in t["steps"])
                        )
                        code = (diagnostic or {}).get("code")
                        if all_fb_ok and feedback_block_retryable(t, code):
                            held_resume_state = "PLANNING"
                        else:
                            held_resume_state = "BLOCKED"
                    else:
                        held_resume_state = "RUNNING" if t["cursor"] < len(t["steps"]) else "PLANNING"
                    state = "PAUSED"
                    detail = f"任务已暂停（在途步骤结果已安全保留：{clean_text(detail)[:200]}）"
                    delay = 0
            if unissued_pins:
                saved = self.db.execute("SELECT plan FROM soft_plan_intents WHERE task=?", (t["id"],)).fetchone()
                dispatched = self.db.execute("SELECT 1 FROM events WHERE task_id=? AND kind='dispatch' LIMIT 1",
                                             (t["id"],)).fetchone()
                proposal = json.loads(saved[0])[1] if saved else []
                expected = [dict(step["soft_pin"],reservation_id=f"{t['id']}/step/{index}")
                            for index,step in enumerate(proposal,1) if "soft_pin" in step]
                if (prior == "PLANNING" and state == "BLOCKED" and kind == "blocked" and not t["steps"]
                        and not dispatched and expected == unissued_pins):
                    self.db.executemany("""INSERT OR IGNORE INTO soft_settlements(operation,pin,next_attempt,unissued)
                        VALUES(?,?,?,1)""", ((pin["reservation_id"],json.dumps(pin),time.time()) for pin in unissued_pins))
                else:
                    self.append(t,"admission_cleanup_withheld","预约与本机原计划不一致，保留原绑定待核对",{},step=None)
            if tool_response is not None:
                self.append(t, "tool.response", "tool.response", {}, step=t["cursor"], op=op, trace=tool_response)
            if acceptance is not None:
                # The acceptance event precedes the terminal event, so the task latest event stays terminal.
                self.db.execute("UPDATE tasks SET acceptance=? WHERE id=?",
                                (json.dumps(acceptance,ensure_ascii=False,allow_nan=False),t["id"]))
                self.append(t,"acceptance","任务级验收已记录",{"acceptance":sanitized(acceptance)},
                            step=t["cursor"]-1 if t["cursor"]>0 else None,
                            op=(acceptance.get("result") or {}).get("operation_id"))
            if kind is None and prior!=state:
                kind="transition"
            self.db.execute("""UPDATE tasks SET state=?,detail=?,provider=?,steps=?,cursor=?,retries=?,due=?,updated=? WHERE id=?""",
                (state,clean_text(detail)[:1200],t["provider"],json.dumps(t["steps"]),t["cursor"],t["retries"],time.time()+delay,now,t["id"]))
            if self.readiness:
                if state == "WAITING" and receipt_wait:
                    self.readiness.park_locked(t["id"], "receipt")
                else:
                    self.readiness.forget_locked(t["id"], "receipt")
                if state not in ("PLANNING", "RUNNING", "WAITING") or kind == "planned":
                    self.readiness.forget_locked(t["id"], "candidate")
            if kind == "planned":
                self.db.execute("DELETE FROM soft_plan_intents WHERE task=?", (t["id"],))
            if kind in ("verified","blocked","canceled"):
                # The journal owner releases a proven terminal step, and any
                # never-dispatched steps abandoned behind it. Unknowns keep their pin.
                # An acceptance block still releases the step that was independently proven.
                closed = (t["steps"][t["cursor"]-1:t["cursor"]] if kind == "verified" or acceptance is not None
                          else t["steps"][t["cursor"]:])
                for step in closed:
                    pin = step.get("soft_pin") or step.get("physical_pin")
                    if pin:
                        self.db.execute("INSERT OR IGNORE INTO soft_settlements(operation,pin,next_attempt) VALUES(?,?,?)",
                                        (pin["reservation_id"],json.dumps(pin),time.time()))
            if kind:
                index = t["cursor"]-1 if kind=="verified" else t["cursor"]
                payload = {"provider":t["provider"],"prior_state":prior,"state":state,"retries":t["retries"]}
                if sequence is not None:
                    payload["sequence"] = stage_state.position(sequence)
                if held_paused:
                    payload["held_paused"] = True
                    payload["resume_state"] = held_resume_state
                if diagnostic:
                    payload["diagnostic"]=sanitized({k:v for k,v in diagnostic.items() if k!="proposal"})
                    if "proposal" in diagnostic:
                        payload["diagnostic"]["proposal_artifact"]=artifact(diagnostic["proposal"])
                if kind=="planned":
                    # Prior completed steps already have full evidence in their own verified events
                    # and in tasks.steps; keep incremental planned events bounded O(N) instead of O(N^2).
                    payload["steps"]=[project_step(s, include_evidence=i>=t["cursor"]) for i,s in enumerate(t["steps"])]
                elif op and 0 <= index < len(t["steps"]):
                    payload["step"]=project_step(t["steps"][index])
                trace={}
                if diagnostic and diagnostic.get("code"):
                    if kind in ("evidence_corrected","steps_quarantined"):
                        layer = "journal"
                    elif diagnostic["code"].startswith(("verification.","plugin.","acceptance.")):
                        layer = "verification"
                    else:
                        layer = "planner" if op is None else "tool"
                    trace={"layer":layer,"code":diagnostic["code"],
                           "diagnosis":payload["diagnostic"]}
                self.append(t,kind,detail,payload,step=index,op=op,trace=trace)
        self.notify_work()

    def soft_intent(self, task, candidate=None):
        with self.lock,self.db:
            if candidate is not None:
                self.db.execute("INSERT OR IGNORE INTO soft_plan_intents VALUES(?,?)",
                                (task,json.dumps(candidate,allow_nan=False)))
            row = self.db.execute("SELECT plan FROM soft_plan_intents WHERE task=?",(task,)).fetchone()
            return json.loads(row[0]) if row else None

    def operator_intent(self, task, intent=None):
        with self.lock,self.db:
            if intent is not None:
                self.db.execute("INSERT OR IGNORE INTO read_operator_intents(task,intent) VALUES(?,?)",
                                (task,json.dumps(intent, allow_nan=False)))
            row = self.db.execute("SELECT intent,program,feedback FROM read_operator_intents WHERE task=?", (task,)).fetchone()
            return ({"intent":json.loads(row[0]), "program":json.loads(row[1]) if row[1] else None,
                     "feedback":json.loads(row[2]) if row[2] else None} if row else None)

    def author_attempt(self, task):
        with self.lock,self.db:
            cur = self.db.execute("UPDATE read_operator_intents SET author_attempts=author_attempts+1"
                                  " WHERE task=? AND author_attempts<2 AND program IS NULL", (task,))
            if cur.rowcount != 1:
                raise failure(Refused, "本任务的算子创作预算已用尽", "operator.attempts_exhausted", "read-operators")
            return self.db.execute("SELECT author_attempts FROM read_operator_intents WHERE task=?", (task,)).fetchone()[0]

    def save_operator_program(self, task, program):
        with self.lock,self.db:
            self.db.execute("UPDATE read_operator_intents SET program=? WHERE task=? AND program IS NULL",
                            (json.dumps(program, allow_nan=False), task))

    def operator_feedback(self, task, feedback):
        with self.lock,self.db:
            self.db.execute("UPDATE read_operator_intents SET feedback=? WHERE task=? AND program IS NULL",
                            (json.dumps(feedback, allow_nan=False), task))

    def settle_soft_batch(self, stop):
        with self.lock:
            rows = self.db.execute("""SELECT operation,pin,attempts,last_code,unissued FROM soft_settlements
                WHERE next_attempt <= ? ORDER BY next_attempt,rowid LIMIT 64""",(time.time(),)).fetchall()
        for op, raw, attempts, previous_code, unissued in rows:
            if stop.is_set():
                break
            code = None
            try:
                pin = json.loads(raw)
                if not isinstance(pin,dict) or pin.get("reservation_id") != op:
                    raise ValueError("stored settlement pin mismatch")
                if host.call_for(pin,"settle_unissued" if unissued else "settle") is not True:
                    code = "plugin.settlement_unconfirmed"
            except SoftError as exc:
                code = exc.code if isinstance(exc.code,str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}",exc.code) else "plugin.transport"
            except (TypeError, ValueError, RecursionError):
                code = "plugin.settlement_pin_invalid"
            with self.lock,self.db:
                if code:
                    due = time.time() + min(60, 2 ** min(attempts,6))
                    self.db.execute("""UPDATE soft_settlements SET next_attempt=?,attempts=attempts+1,
                        last_code=? WHERE operation=?""",(due,code,op))
                else:
                    self.db.execute("DELETE FROM soft_settlements WHERE operation=?",(op,))
                if code != previous_code:
                    task_id, _, number = op.rpartition("/step/")
                    task = self.get(task_id) or {"id":task_id or "soft.settlements","trace_id":task_id or op,"trigger":None}
                    kind = "settlement_deferred" if code else "settlement_recovered"
                    self.append(task,kind,"插件结算待重试" if code else "原操作已确认结算",
                                {"attempt":attempts+1,"code":code or "plugin.settlement_recovered","previous_code":previous_code},
                                step=int(number)-1 if number.isdecimal() and len(number)<10 else None,op=op)

    def settle_soft(self, stop):
        while not stop.wait(.3):
            self.settle_soft_batch(stop)

    def event_page(self, key, after=None, limit=128):
        with self.lock:
            return detail_events(self.db, key, after, limit)


def project_step(step, *, include_evidence=True):
    result=dict(step)
    if not include_evidence:
        for key in ("evidence","verification","physical_cap","soft_cap"):
            result.pop(key, None)
    for key in ("args","evidence"):
        if key in result:
            captured=artifact(result[key])
            result[key]=captured.get("content",captured)
    if "verification" in result:
        captured = artifact(result["verification"])
        result["verification"] = captured.get("content", captured)
    return result
