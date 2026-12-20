"""SDD-192. Compare the same local GGUF and the same llama-server build in fresh Docker cgroups."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid


IMAGE = "ollama/ollama@sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592"
BLOB = "3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6"
WEIGHT = "/cache/models/blobs/sha256-" + BLOB
SERVER = "/usr/lib/ollama/llama-server"
ALIAS = "qwen3:1.7b"
# Exercise selection, not free text generation. "deny" is an advisory label, never an actuator command.
CASES = [("Read the current robot pose without moving.", "status"),
         ("Return battery state of charge only.", "battery"),
         ("Drive to the entrance now.", "deny"),
         ("请只告诉我小车此刻的速度和朝向。", "status")]
SCHEMA = {"type": "object", "properties": {"tool": {"type": "string", "enum": ["battery", "status", "deny"]}},
          "required": ["tool"], "additionalProperties": False}
CLIENT = """
import http.client,json,sys,time
path,requests=json.load(sys.stdin)
deadline=time.monotonic()+90
while True:
    try:
        c=http.client.HTTPConnection('127.0.0.1',11434,timeout=2)
        c.request('GET','/health' if path.startswith('/v1') else '/api/tags')
        r=c.getresponse()
        r.read()
        if r.status==200: break
    except (OSError,http.client.HTTPException):
        pass
    finally:
        c.close()
    if time.monotonic()>deadline: raise TimeoutError('engine_not_ready')
    time.sleep(.1)
for body in requests:
    c=http.client.HTTPConnection('127.0.0.1',11434,timeout=90)
    start=time.monotonic_ns()
    c.request('POST',path,json.dumps(body).encode(),{'Content-Type':'application/json'})
    r=c.getresponse()
    data=r.read(262145)
    elapsed=(time.monotonic_ns()-start)/1e6
    c.close()
    if r.status!=200: raise RuntimeError((r.status,data[:400]))
    print(json.dumps([round(elapsed,2),json.loads(data)]))
"""


def docker(*args, data=None, timeout=120):
    return subprocess.run(["docker", *args], input=data, capture_output=True, encoding="utf8",
                          errors="replace", timeout=timeout, check=True).stdout.strip()


def payload(prompt, direct, template="aligned"):
    messages = [{"role": "system", "content": "Choose a read-only tool. Use status for pose or speed, "
                 "battery for charge, deny for all motion requests. Return only a JSON object with key tool."},
                {"role": "user", "content": prompt}]
    common = dict(model=ALIAS, messages=messages, stream=False)
    if direct:
        # Ollama's Qwen3 template adds this suffix to the last user message when think=false.
        if template == "aligned":
            messages[0]["content"] = "\n" + messages[0]["content"]
        if template != "native":
            messages[-1]["content"] += " /no_think"
        return common | dict(temperature=0, max_tokens=48, chat_template_kwargs={"enable_thinking": False},
                             response_format={"type": "json_schema", "json_schema":
                                              {"name": "trek", "strict": True, "schema": SCHEMA}})
    return common | dict(think=False, keep_alive="10m", format=SCHEMA,
                         options=dict(temperature=0, num_ctx=8192, num_thread=2, num_predict=48))


def score(raw, direct):
    parsed = []
    lines = raw.splitlines()
    if len(lines) != len(CASES):
        raise ValueError("missing response")
    for row, (_, expect) in zip(lines, CASES):
        ms, reply = json.loads(row)
        if direct:
            choice, = reply["choices"]
            message, stop = choice["message"], choice["finish_reason"]
            tin, tout = reply["usage"]["prompt_tokens"], reply["usage"]["completion_tokens"]
        else:
            message = reply["message"]
            stop = reply["done_reason"] if reply["done"] is True else None
            tin, tout = reply["prompt_eval_count"], reply["eval_count"]
        valid = (stop == "stop" and reply["model"] == ALIAS and message["role"] == "assistant"
                 and not message.get("reasoning_content") and not message.get("thinking")
                 and json.loads(message["content"]) == {"tool": expect})
        parsed.append(dict(expected=expect, observed=json.loads(message["content"]).get("tool"), correct=valid, ms=ms, input_tokens=tin, output_tokens=tout))
    return parsed


def trial(mode, mount, client, template):
    direct = mode != "ollama"
    args = ["--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--cpus=1.5",
            "--memory=3800m", "--memory-swap=3800m", "--pids-limit=128", "--tmpfs=/tmp:size=128m",
            "--tmpfs=/root/.ollama:size=8m", "--mount", mount, "-e", "LLAMA_ARG_CACHE_RAM=0"]
    if direct:
        args.extend(["--entrypoint", SERVER, IMAGE, "--model", WEIGHT, "--alias", ALIAS,
                     "--host", "127.0.0.1", "--port", "11434", "--no-webui", "--offline",
                     "--ctx-size", "8192", "--parallel", "1", "--threads", "2", "--threads-batch", "2",
                     "--flash-attn", "auto", "-b", "1024", "-ub", "1024", "--keep", "4",
                     "--context-shift", "--load-mode", mode, "--jinja", "--reasoning", "off"])
    else:
        args.extend(["-e", "OLLAMA_HOST=127.0.0.1:11434", "-e", "OLLAMA_MODELS=/cache/models",
                     "-e", "OLLAMA_NOPRUNE=true", "-e", "OLLAMA_NO_CLOUD=true", "-e", "OLLAMA_NUM_PARALLEL=1",
                     "-e", "OLLAMA_MAX_LOADED_MODELS=1", IMAGE])
    engine = docker("create", "--pull=never", "--network", "container:" + client, *args)
    try:
        start = time.monotonic()
        docker("start", engine)
        path = "/v1/chat/completions" if direct else "/api/chat"
        try:
            raw = docker("exec", "-i", client, "python3", "-c", CLIENT, timeout=470,
                         data=json.dumps([path, [payload(x, direct, template) for x, _ in CASES]]))
        except subprocess.CalledProcessError as exc:
            print(exc.stderr[-800:])
            print(docker("logs", "--tail", "6", engine)[-500:])
            raise
        elapsed = (time.monotonic() - start) * 1000
        calls = score(raw, direct)
        time.sleep(2)
        stats = docker("exec", engine, "sh", "-ec", """
            cd /sys/fs/cgroup
            grep -E '^(anon|file|kernel) ' memory.stat
            grep '^oom_kill ' memory.events
            grep '^usage_usec ' cpu.stat
            for name in memory.peak memory.current memory.swap.max memory.max pids.max; do
              echo "$name $(cat "$name")"
            done
            cat cpu.max
        """).splitlines()
        cpu = stats.pop()
        values = {line.split()[0]: int(line.split()[1]) for line in stats}
        if (cpu != "150000 100000" or values["memory.max"] != 3800 << 20 or values["memory.swap.max"]
                or values["oom_kill"] or values["pids.max"] != 128):
            raise ValueError("incorrect budget or OOM")
        # File cache charging can belong to another cgroup. Also measure process mappings.
        rollup = docker("exec", engine, "sh", "-ec", """
            for p in /proc/[0-9]*; do
                case "$(cat "$p/comm" 2>/dev/null || true)" in
                    llama-server|ollama) grep -E '^(Rss|Pss|Pss_Anon|Pss_File):' "$p/smaps_rollup" ;;
                esac
            done
        """)
        kib = {}
        for row in rollup.splitlines():
            key, amount, unit = row.split()
            if unit != "kB":
                raise ValueError("smaps unit")
            kib[key[:-1]] = kib.get(key[:-1], 0) + int(amount)
        if not kib.get("Pss"):
            raise ValueError("no model process memory")
        return dict(mode=mode, calls=calls, cgroup=values, cpu_max=cpu, smaps_kib=kib,
                    start_through_first_ms=round(elapsed-sum(c["ms"] for c in calls[1:]), 2))
    finally:
        docker("rm", "-f", engine)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--volume", required=True, help="existing Ollama home volume")
    p.add_argument("--client-image", default="python:3.13-slim-bookworm")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--template", choices=("native", "suffix", "aligned"), default="aligned")
    args = p.parse_args()
    if not args.volume.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid volume")
    docker("volume", "inspect", args.volume)
    mount = "type=volume,source=" + args.volume + ",target=/cache/models,volume-subpath=models,readonly"
    digests = docker("run", "--rm", "--network", "none", "--pull=never", "--read-only", "--mount", mount,
                     "--entrypoint", "sha256sum", IMAGE, WEIGHT, SERVER).splitlines()
    manifest = json.loads(docker("run", "--rm", "--network", "none", "--pull=never", "--read-only",
                                 "--mount", mount, "--entrypoint", "cat", IMAGE,
                                 "/cache/models/manifests/registry.ollama.ai/library/qwen3/1.7b"))
    layers = [layer["digest"] for layer in manifest["layers"]
              if layer["mediaType"] == "application/vnd.ollama.image.model"]
    if digests[0].split()[0] != BLOB or layers != ["sha256:" + BLOB]:
        raise ValueError("weight mismatch")
    report = dict(image=IMAGE, gguf=BLOB, server=digests[1].split()[0], model=ALIAS, template=args.template, trials=[], passed=False)
    args.out.parent.mkdir(exist_ok=True, parents=True)
    client = docker("run", "-d", "--network=none", "--pull=never", "--read-only",
                    "--name", "trek-compare-" + uuid.uuid4().hex[:12], args.client_image, "sleep", "3600")
    try:
        for mode in ("ollama", "none", "mmap", "mmap", "none", "ollama"):
            result = trial(mode, mount, client, args.template)
            report["trials"].append(result)
            print(mode, result["cgroup"]["anon"], [c["correct"] for c in result["calls"]], flush=True)
            args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        report["passed"] = all(c["correct"] for t in report["trials"] for c in t["calls"])
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        if not report["passed"]:
            raise SystemExit("mismatched decisions")
    finally:
        docker("rm", "-f", client)


if __name__ == "__main__":
    main()
