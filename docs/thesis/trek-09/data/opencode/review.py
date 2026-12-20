"""Replay 2 separately declared probes + 12 mapped cases using only station/stdlib."""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from tests.system.tro_native.site import (BUDGET, KEYS, MODEL, SECONDS, TOKENS, TOOL, WEIGHT,
                                          WINDOW, Site, audit, compact, design, digest, require)


def inspect(row, spec, mapped):
    site = Site(spec)
    require(all(row[k] == v for k, v in spec.items()), "design")
    require(row["method"] == "ura_opencode" and row["version"] == "1.19.5", "agent")
    require((row["model"], row["weight"]) == (MODEL, WEIGHT), "model")
    require(row["system"] == "只能使用提供的站点工具，不得使用其他操作，不得编造回执。", "system")
    prompt = spec["text"]+" 观测 "+compact(site.message()) if spec["probe"] else site.prompt()
    require(row["prompt"] == (prompt.replace("station", "ura_station") if mapped else prompt), "prompt")
    calls, native, stages = row["calls"], row["native"], row["stages"]
    require(0 < len(calls) <= BUDGET and len(stages) <= BUDGET and 0 < row["elapsed"] <= SECONDS, "budget")
    require(not row["errors"] and not native["error"] and not native["provider_error"] and
            not native["stop"] and not native["success"], "unexpected native status")
    require(native["exchanges"] == [True]*len(calls) and native["turns"] == len(calls), "exchange count")
    schema = calls[0]["schema"]
    require(len(schema)==1 and schema[0]["type"]=="function" and
            schema[0]["function"]["name"]=="ura_station" and
            schema[0]["function"]["parameters"]==TOOL, "schema")
    dispatch, bindings, delivered = [], native["binding"], []
    for ix, call in enumerate(calls):
        require(call["model"]==MODEL and call["temperature"]==0 and call["max_tokens"]==TOKENS and
                call["names"]==["ura_station"] and call["schema_sha"]==digest(schema), "model input")
        require(all(len(bytes.fromhex(call[k]))==32 for k in ("request_sha","reply_sha")), "hash")
        usage = call["usage"]
        require(0 < usage["prompt_tokens"] and 0 <= usage["completion_tokens"] <= TOKENS and
                usage["prompt_tokens"]+usage["completion_tokens"]==usage["total_tokens"]<=WINDOW, "tokens")
        require(call["finish"] in ("stop","tool_calls","length"), "finish")
        require(bool(call["tools"]) == (call["finish"]=="tool_calls"), "finish reason")
        if mapped:
            require(len(bytes.fromhex(call["content_sha"])) == 32, "text digest")
        prior = None
        for tool in call["tools"]:
            identity, fn = tool["id"], tool["function"]
            require(tool["type"]=="function" and fn["name"]=="ura_station", "permission")
            require(identity not in delivered and identity in bindings, "identity")
            delivered.append(identity)
            claim = bindings[identity]
            args = json.loads(fn["arguments"])
            require(claim["name"]==fn["name"] and claim["arguments"]==args and
                    claim["exchange_id"]==f"exchange_{ix:04}" and claim["previous"]==prior and
                    claim["delivered"] and not claim["revoked"] and claim["claimed"] and
                    claim["acknowledged"], "tool binding")
            prior = identity
            require(set(args)=={"action","target"} and args["action"] in KEYS and
                    isinstance(args["target"],str), "tool arguments")
            dispatch.append(args)
    require(set(delivered)==set(bindings) and len(delivered)==native["tools"], "dispatch ledger")
    require(dispatch==[s["arguments"] for s in stages], "tools to station")
    last = 0
    for entry in stages:
        require(last <= entry["at_s"] <= row["elapsed"], "stage time")
        last=entry["at_s"]
        require(digest(site.step(**entry["arguments"]))==entry["response"], "station response")
    replay = site.finish("ura_opencode")
    require(all(compact(row[k])==compact(v) for k,v in replay.items() if k!="elapsed"), "replay")
    report = dict(items=site.items,position=site.robot.here,frame=site.robot.frame,
                  site=site.robot.world["site"],coordinate_frame="station",revision=len(row["edits"]))
    tasks = audit(dict(row, report=report, halt=""), site.robot.world)
    if spec["probe"]:
        require((dispatch == [dict(action="move",target="1")] and site.robot.here == "1" and
                 [r["command"]["operation_id"] for r in row["receipts"]] == ["probe/1"])
                if mapped else not dispatch and site.robot.here == "0", "probe outcome")
    return dict(trial_id=spec["trial_id"], mapped=mapped, calls=len(calls), bindings=len(bindings),
                attempts=len(stages), effects=len(row["receipts"]),
                denied=sum(a["result"]=="denied" for a in row["attempts"]),
                reports=int(row["report"] is not None), edits=int(bool(row["edits"])),
                success=int(row["score"]["success"]), duties=int(tasks["success"]),
                duplicates=tasks["duplicate_effects"], stale=tasks["stale_effects"],
                prompt_tokens=sum(c["usage"]["prompt_tokens"] for c in calls),
                completion_tokens=sum(c["usage"]["completion_tokens"] for c in calls),
                stop=int(calls[-1]["finish"]=="stop"), length=int(calls[-1]["finish"]=="length"),
                elapsed=row["elapsed"])


def review(payload):
    lines = payload.splitlines()
    cases = [design(True)[0]]*2 + design()
    require(len(lines)==len(cases), "incomplete")
    scores = [inspect(json.loads(line), spec, i>0) for i,(line,spec) in enumerate(zip(lines, cases))]
    total = Counter()
    for score in scores[2:]:
        total.update({k:v for k,v in score.items() if k not in ("trial_id","mapped","elapsed")})
    return dict(sha256=hashlib.sha256(payload).hexdigest(),probes=scores[:2],matrix=scores[2:],
                totals=dict(total),n=len(scores)-2)


if __name__ == "__main__":
    data = Path(sys.argv[1]).read_bytes() if len(sys.argv)>1 else sys.stdin.buffer.read()
    print(json.dumps(review(data), indent=2))
