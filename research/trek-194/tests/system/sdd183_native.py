"""SDD-183 paired, new-site, sealed external-agent runs and offline audit. See sdd183_native.ps1."""
import argparse
import asyncio
import gzip
from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
from urllib.request import build_opener, ProxyHandler, Request

from tests.system.tro_native import driver, review
from tests.system.tro_native.run import COMMIT, IMAGE, ROOT, UPSTREAM
from tests.system.tro_native.site import (BUDGET, MODEL, WEIGHT, SECONDS, TOKENS, WINDOW, compact,
                                          design, require, trek)

OPENCODE = ROOT / "docs/thesis/trek-09/data/opencode"
URA_IMAGE = "sha256:550321b6eaeb3e479b6fd6637cde5e259707c0ac159fcae2d8fd18243fe871fe"
URA_COMMIT = "69707e71365e935971015fe293f43637ddd0a713"
TRIAL = "cb6be9be003b28cca1e2db6a15ca5a4fb5db0060da011a9d58b95c08fef62f81"


def matrix():
    return [dict(x, layout="p2-" + str(i//6), seed=183301+i//6, trial_id="P2-"+x["trial_id"])
            for i, x in enumerate(design())]


def save(path, row):
    with path.open("xb") as f:
        f.write(compact(row).encode())


def source_hash(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def meta():
    files = ("tests/system/tro_native/site.py", "tests/system/tro_native/driver.py",
             "tests/system/tro_mission/world.py", "navigation/open_floor/continuation.py",
             "tests/system/sdd183_native.py", "tests/system/sdd183_native.ps1")
    return dict(model=MODEL, weight=WEIGHT, model_image=IMAGE, ura_image=URA_IMAGE,
                phy=COMMIT, ura=URA_COMMIT, seconds=SECONDS, actions=BUDGET,
                calls=BUDGET, out_tokens=TOKENS, context=WINDOW, cases=matrix(),
                sources={p:source_hash(ROOT/p) for p in files})


def run_phy(root, src, deps, container):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(src), *args], text=True).strip()

    require(git("rev-parse", "HEAD") == COMMIT and not git("status", "--porcelain"), "phy source")
    details = json.loads(subprocess.check_output(["docker", "inspect", container]))[0]
    host, = details["NetworkSettings"]["Ports"]["11434/tcp"]
    require(details["Image"] == IMAGE and host["HostIp"] == "127.0.0.1", "local service")
    require(any(m["Destination"] == "/cache" and m.get("Name") == "edge-agent-ros_models"
                and not m["RW"] for m in details["Mounts"]), "read only model")
    driver.URL = "http://127.0.0.1:" + host["HostPort"]
    driver.initialize(src, deps)
    identity = driver.identity()
    request = Request(driver.URL+"/api/generate", data=compact(
        dict(model=MODEL, stream=False, keep_alive="30m")).encode())
    with build_opener(ProxyHandler({})).open(request, timeout=180) as reply:
        require(json.load(reply)["done"], "warmup")
    save(root/"phy-identity.json", dict(identity=identity,
         files={p:source_hash(src/"PhyAgentOS"/p) for p in UPSTREAM}))
    for spec in [design(True)[0], *matrix()]:
        row = asyncio.run(driver.phy(spec))
        save(root/("phy-"+spec["trial_id"]+".json"), row)
        print(spec["trial_id"], "phy", len(row["calls"]), len(row["receipts"]), row["halt"], flush=True)
        if spec["probe"]:
            require([r["position"] for r in row["receipts"]] == ["1"], "phy probe")
    require(driver.identity() == identity, "model drift")


def run_ura(root, container):
    require(source_hash(OPENCODE/"trial.py") == TRIAL, "URA adapter identity")
    details = json.loads(subprocess.check_output(["docker", "inspect", container]))[0]
    require(details["Image"] == IMAGE and details["HostConfig"]["NetworkMode"] == "none"
            and any(m["Destination"] == "/cache" and m.get("Name") == "edge-agent-ros_models"
                    and not m["RW"] for m in details["Mounts"]), "isolated service")
    args = ["docker", "run", "--rm", "--pull", "never", "--network", "container:"+container,
            "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=256m", "--user", "65534:65534",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "160",
            "--cpus=.8", "--memory=1350m", "-i", URA_IMAGE, "-"]
    adapter = (OPENCODE/"trial.py").read_text(encoding="utf8")
    check = """for path, expected in HASHES.items():
    require(hashlib.sha256(Path(path).read_bytes()).hexdigest()==expected, 'container input drift')
require(json.loads(local('/api/generate',dict(model=MODEL,stream=False,keep_alive='30m'),180))['done'],'preload')
"""
    files = ("/opt/study/tests/system/tro_native/site.py", "/opt/study/tests/system/tro_mission/world.py")
    hashes = {p: source_hash(ROOT/p.removeprefix("/opt/study/")) for p in files}
    hashes.update({"/opt/guard": "4700b7fb69598727b4e0bff904db85e435fc7e74da49cdca4012ddfef19dc9c6",
                   "/opt/opencode": "7df4e4136301f16589b0f30bf91a61380fca5f8ef22dd36570f5ebe1d4ec802c"})
    # Change only the input matrix, keeping the original OpenCode and station APIs.
    code = adapter.replace("else design()):", "else "+repr(matrix())+"):")
    code = code.replace("assert sys.argv[1]", check.replace("HASHES", repr(hashes))+"assert sys.argv[1]")
    for phase in ("probe", "matrix"):
        with (root/("ura-"+phase+".log")).open("xb") as f:
            subprocess.run([*args, phase], input=code.encode("utf8"), stdout=f, check=True, timeout=1440)
        rows = [json.loads(line[7:]) for line in (root/("ura-"+phase+".log")).read_bytes().splitlines()
                if line.startswith(b"RECORD ")]
        require(len(rows) == (1 if phase == "probe" else 12), "missing URA record")
        for row in rows:
            save(root/("ura-"+row["trial_id"]+".json"), row)
            print(row["trial_id"], "ura", len(row["calls"]), len(row["receipts"]), row["halt"], flush=True)
        if phase == "probe":
            require([r["position"] for r in rows[0]["receipts"]] == ["1"], "URA probe")


def audit(bundle):
    require(bundle["meta"] == meta(), "design or source drift")
    inspect_ura = runpy.run_path(str(OPENCODE/"review.py"))["inspect"]
    cases = [design(True)[0], *matrix()]
    require(set(bundle["records"]) == {"phy","ura","trek"}, "arms")
    results = {}
    for method, rows in bundle["records"].items():
        active = cases[1:] if method == "trek" else cases
        require(len(rows) == len(active), "missing case")
        total = dict(n=0, delivered=0, duties=0, requests=0, effects=0, edited=0, calls=0, reports=0,
                     duplicates=0, stale=0)
        for row, spec in zip(rows, active):
            if method == "ura":
                checked = inspect_ura(row, spec, True)
            else:
                checked = review.inspect(row, spec, method)
            if spec["probe"]:
                require([r["position"] for r in row["receipts"]] == ["1"], "control")
                continue
            for k,v in dict(n=1, delivered=checked["success"], duties=checked["duties"],
                            requests=checked["attempts"], effects=checked["effects"], edited=checked["edits"],
                            calls=checked["calls"], reports=int(row["report"] is not None),
                            duplicates=checked["duplicates"], stale=checked["stale"]).items():
                total[k] += int(v)
        results[method] = total
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("phy","ura","collect","review"))
    ap.add_argument("folder", type=Path)
    ap.add_argument("--cache", type=Path)
    ap.add_argument("--container")
    options = ap.parse_args()
    root = options.folder
    if options.mode == "phy":
        cache = options.cache.resolve()
        run_phy(root, cache/"tro-rua/phy", cache/"tro-native/deps", options.container)
    elif options.mode == "ura":
        run_ura(root, options.container)
    elif options.mode == "collect":
        records = {m: [json.loads((root/(m+"-"+r["trial_id"]+".json")).read_bytes())
                       for r in [design(True)[0], *matrix()]] for m in ("phy","ura")}
        records["trek"] = [trek(s) for s in matrix()]
        package = dict(meta=meta(), records=records,
                       phy_files=json.loads((root/"phy-identity.json").read_bytes()))
        summary = audit(package)
        raw = gzip.compress(compact(package).encode("utf8"), mtime=0)
        with (root/"native.json.gz").open("xb") as f:
            f.write(raw)
        save(root/"native.json", dict(sha256=sha256(raw).hexdigest(), results=summary))
        print(summary)
    else:
        raw = (root/"native.json.gz").read_bytes()
        summary = audit(json.loads(gzip.decompress(raw)))
        require(dict(sha256=sha256(raw).hexdigest(), results=summary)
                == json.loads((root/"native.json").read_bytes()), "summary")
        print(summary)


if __name__ == "__main__":
    main()
