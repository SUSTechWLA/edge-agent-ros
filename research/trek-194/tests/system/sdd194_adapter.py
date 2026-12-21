"""SDD-194. Synthetic station only. Record upstream counts without messages, headers or IDs of users."""
import json
from pathlib import Path
import re
import sys
from threading import Lock
from time import monotonic

LOCAL = "qwen3:1.7b"
CLOUD = "deepseek-flash"
MODES = dict(A="local", B="cloud", C="local", D="cloud", E="hybrid", F="hybrid",
             G="cloud", H="local", probe="cloud")
BUDGET = dict(A=0, B=210, C=0, D=280, E=140, F=0, G=48, H=0, probe=4)


def routes(arm):
    model = {}
    if MODES[arm] != "cloud":
        model[LOCAL] = dict(provider="llamacpp", model=LOCAL)
    if MODES[arm] != "local":
        model[CLOUD] = dict(provider="deepseek", model=CLOUD)
    return dict(schema_version=1, routes=model)


def serve(arm, out):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "model_provider"))
    import provider

    lock = Lock()
    remaining = BUDGET[arm]
    meter = out / "meter.jsonl"
    meter.touch(exist_ok=False)

    class Metered(provider.Adapter):
        def invoke(self, path, body, transport=provider.contact, correlation=None):
            def measure(name, protocol, payload):
                nonlocal remaining
                if (path != "/api/chat" or not correlation or correlation.get("task_id") != "shift"
                        or not correlation.get("call_id") or payload.get("max_tokens") != 256):
                    raise provider.Fault("request_invalid")
                if name == "deepseek":
                    with lock:
                        if (remaining < 1 or payload.get("model") != CLOUD
                                or payload.get("thinking") != {"type": "disabled"}
                                or payload.get("response_format") != {"type": "json_object"}):
                            raise provider.Fault("request_invalid")
                        remaining -= 1
                tick = monotonic()
                row = dict(call_id=correlation["call_id"], provider=name, input_sha256=provider.digest(body))
                try:
                    reply = transport(name, protocol, payload)
                    model = reply.get("model")
                    if isinstance(model, str) and re.fullmatch(r"(?:deepseek-|qwen)[a-zA-Z0-9._:-]{1,60}", model):
                        row["model"] = model
                    usage = reply.get("usage") or {}
                    row["usage"] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens",
                                    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
                                    if type(usage.get(k)) is int and usage[k] >= 0}
                    row["stop"] = any(c.get("finish_reason") == "stop" for c in reply.get("choices", []))
                    return reply
                except provider.Fault as exc:
                    row.update(error=exc.reason, status=exc.upstream_status)
                    raise
                finally:
                    row["ms"] = round(1000 * (monotonic() - tick))
                    with lock, meter.open("a", encoding="utf-8") as file:
                        print(json.dumps(row, sort_keys=True), file=file)

            return super().invoke(path, body, measure, correlation)

    directory = Path("/tmp/sim")
    directory.mkdir()
    (directory / "routes.json").write_text(json.dumps(routes(arm)))
    with provider.writer_lock(directory):
        journal = provider.ModuleJournal(directory / "module-events.sqlite")
        try:
            provider.read_routes(directory)
            with provider.Server(("127.0.0.1", 8134), Metered(directory, journal)) as server:
                print("ready", flush=True)
                server.serve_forever()
        finally:
            journal.close()


if __name__ == "__main__":
    serve(sys.argv[1], Path("/out"))
