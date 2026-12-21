"""Run all SDD-187/190 orders once in a fresh directory, against one isolated local backend."""
import argparse
import json
import tempfile
from hashlib import sha256
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from agent.mission_advice import Advice
from edge_contracts.live_mission import require
from navigation.initiative import semantics
from tests.system import sdd187_study as original
from tests.system.orin_qwen_probe import direct_identity
from tests.system.sdd187_study import MODEL, ROOT, WEIGHT, read, write
from tests.system.sdd189_adapter import local_adapter

URL = "http://127.0.0.1:11434"
OPTIONS = dict(num_ctx=8192, num_thread=2, num_predict=256, temperature=0)
PROFILE = dict(original.PARAMS, options=OPTIONS)
SEALED = ROOT / "docs/evidence/sdd188/held.json"
EXTRA = (
    "tests/system/sdd193_study.py", "tests/system/sdd183_native.py", "tests/system/sdd188_native.py",
    "tests/system/orin_qwen_probe.py", "model_provider/llamacpp/orin.sh",
    "model_provider/llamacpp/routes.json", "model_provider/upstream.py",
    "edge_contracts/frontier_brain.py", "compose/emulate-orin-nx.yaml",
)


def freeze(provider):
    require(provider in ("llamacpp", "ollama"), "local_only")
    sources = original.freeze()["sources"]
    for name in EXTRA:
        sources[name] = sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return dict(parameters=PROFILE, provider=provider, sources=sources, timeout_s=90)


def identity(provider):
    if provider == "llamacpp":
        return direct_identity("127.0.0.1:11434")
    meta = original.identity(URL)
    with build_opener(ProxyHandler({})).open(URL + "/api/ps", timeout=5) as response:
        running, = json.load(response)["models"]
    require(running["digest"] == WEIGHT and running["context_length"] == 8192, "ollama_context")
    return meta


def warm(provider):
    body = dict(model=MODEL, stream=False, messages=[dict(role="user", content="只输出数字7。")])
    if provider == "ollama":
        path = "/api/chat"
        body.update(think=False, options=OPTIONS)
    else:
        path = "/v1/chat/completions"
        body.update(temperature=0, max_tokens=256, chat_template_kwargs=dict(enable_thinking=False))
    request = Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=80) as response:
        require(json.load(response)["model"] == MODEL, "warmup")


def study(folder, provider):
    folder.mkdir(parents=True, exist_ok=False)
    frozen = freeze(provider)
    write(folder / "freeze.json", frozen)
    held = read(SEALED)
    trials = list(original.trials(held))
    require(len(trials) == 54, "matrix")
    warm(provider)
    meta = identity(provider)
    write(folder / "opened.json", dict(model=meta, rewrites=held))
    routes = dict(schema_version=1, routes={MODEL: dict(provider=provider, model=MODEL)})
    if provider == "llamacpp":
        require(routes == read(ROOT / "model_provider/llamacpp/routes.json"), "routes")

    def factory(site, adapter):
        def create(authorize):
            return Advice(dict(PROFILE, url=adapter), semantics.roles(site.catalog()), authorize, routes=routes)
        return create

    with tempfile.TemporaryDirectory() as tmp, local_adapter(tmp, URL, MODEL, provider=provider) as adapter:
        for trial in trials:
            require(identity(provider) == meta, "model_changed")
            row = original.run_trial(*trial, adapter, factory)
            write(folder / (row["key"] + ".json"), row)
            print(row["key"], row["state"], row["llm_calls"], len(row["effects"]), row["elapsed_ms"],
                  [c["error"] for c in row["calls"] if c["error"]], flush=True)
    require(identity(provider) == meta and freeze(provider) == read(folder / "freeze.json"), "changed")
    write(folder / "completed.json", dict(count=len(trials), unchanged=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("provider", choices=("llamacpp", "ollama"))
    args = parser.parse_args()
    study(args.folder, args.provider)
