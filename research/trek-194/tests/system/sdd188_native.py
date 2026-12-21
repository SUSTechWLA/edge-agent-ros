"""SDD-188. Original external agent loops. The local model transport fixes only the declared settings."""
import argparse
import asyncio
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import subprocess
from threading import Thread
from urllib.request import build_opener, ProxyHandler, Request

from tests.system import sdd183_native as prior
from tests.system.tro_native import driver
from tests.system.tro_native.run import COMMIT, IMAGE, ROOT, UPSTREAM
from tests.system.tro_native.site import BUDGET, SECONDS, TOKENS, WINDOW, compact, design, digest, require

MODEL = "qwen3:1.7b"
WEIGHT = "8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7"
HELD = "69751d3364936c5a0cef42630abf9701ec200fdd74c526a8a0f3e6299d6acbc6"
VOLUME = "trek-sdd187-qwen3-017"
OPENCODE = prior.OPENCODE
FILES = ("tests/system/tro_native/site.py", "tests/system/tro_native/driver.py", "tests/system/tro_mission/world.py",
         "tests/system/sdd183_native.py", "tests/system/sdd188_native.py", "tests/system/sdd188_native.ps1",
         "docs/thesis/trek-09/data/opencode/trial.py")
HASHES = {"/opt/guard": "4700b7fb69598727b4e0bff904db85e435fc7e74da49cdca4012ddfef19dc9c6",
          "/opt/opencode": "7df4e4136301f16589b0f30bf91a61380fca5f8ef22dd36570f5ebe1d4ec802c"}


def matrix(held):
    require(digest(held)==HELD and len(set(held))==12, "unsealed paraphrases")
    original = prior.matrix()
    return original + [dict(case, text=text, trial_id="H188-"+case["trial_id"].removeprefix("P2-"))
                       for case,text in zip(original,held)]


def meta():
    return dict(phy=COMMIT, ura=prior.URA_COMMIT, image=IMAGE, opencode_image=prior.URA_IMAGE,
                binaries=HASHES, model=MODEL, weight=WEIGHT, held=HELD, temperature=0, effort="none",
                actions=BUDGET, calls=BUDGET, seconds=SECONDS, tokens=TOKENS, window=WINDOW,
                sources={p:prior.source_hash(ROOT/p) for p in FILES})


# Identical calibration, transport settings and per-call accounting in the two isolated processes.
TRANSPORT = """
def monitored(path, payload, timeout):
    require(path=='/v1/chat/completions' and payload['model']==MODEL, 'wrong request')
    require(payload['max_tokens']==TOKENS and payload['temperature']==0, 'wrong generation')
    payload.update(reasoning_effort='none')
    row = dict(model=MODEL,request_sha=digest(payload),effort=payload['reasoning_effort'],
               tokens=payload['max_tokens'],temperature=payload['temperature'])
    require(len(wires)<BUDGET,'model_budget')
    wires.append(row)
    raw=local(path,payload,timeout)
    obj=json.loads(raw)
    require(obj['model']==MODEL and len(obj['choices'])==1, 'model mismatch')
    choice=obj['choices'][0]
    m=choice['message']
    row.update(reply_sha=sha256(raw).hexdigest(),response_model=obj['model'],finish=choice['finish_reason'],
               usage=obj['usage'],reasoning_chars=reasoning(m),tools=m.get('tool_calls') or [])
    return raw

def reasoning(m):
    return sum(len(m.get(k) or '') for k in ('reasoning','reasoning_content','thinking')) + int(
           '<think>' in (m.get('content') or '') or '</think>' in (m.get('content') or ''))

def calibrate():
    (tag,)=json.loads(local('/api/tags'))['models']
    require(tag['name']==MODEL and tag['digest']==WEIGHT and 'tools' in tag['capabilities'], 'model identity')
    require(tag['details']['quantization_level']=='Q4_K_M', 'quantization')
    version=json.loads(local('/api/version'))['version']
    calibration=[]
    for effort in ('default','none'):
        payload=dict(model=MODEL, messages=[dict(role='user',content='只输出数字7。')],stream=False,
                     temperature=0,max_tokens=32)
        if effort=='none':
            payload.update(reasoning_effort=effort)
        obj=json.loads(local('/v1/chat/completions',payload,180))
        choice=obj['choices'][0]
        calibration.append(dict(effort=effort,model=obj['model'],reasoning_chars=reasoning(choice['message']),
            completion_tokens=obj['usage']['completion_tokens'],finish=choice['finish_reason']))
    (running,)=json.loads(local('/api/ps'))['models']
    require(running['digest']==WEIGHT and running['context_length']==WINDOW, 'loaded model')
    require(calibration[0]['reasoning_chars']>0 and not calibration[1]['reasoning_chars'], 'switch ignored')
    return dict(tag=tag,version=version,window=running['context_length'],calibration=calibration)
"""


def phy(folder, cache, url, cases):
    src, deps = cache/"tro-rua/phy", cache/"tro-native/deps"
    def git(*args):
        return subprocess.check_output(["git", "-C", str(src), *args], text=True).strip()
    require(git("rev-parse", "HEAD")==COMMIT and not git("status","--porcelain"), "upstream drift")
    # Separate copy of the benchmark module. No changes to the upstream loop or the earlier run.
    spec=importlib.util.spec_from_file_location("tests.system.tro_native.qwen3_driver",driver.__file__)
    bench=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    bench.MODEL, bench.WEIGHT = MODEL, WEIGHT
    bench.initialize(src,deps)
    opener=build_opener(ProxyHandler({}))

    def local(path, body=None, timeout=30):
        req=Request(url+path,data=None if body is None else compact(body).encode(),
                    headers={"Content-Type":"application/json"})
        with opener.open(req, timeout=timeout) as reply:
            return reply.read()

    wires=[]
    transport=dict(globals(),local=local,wires=wires)
    exec(TRANSPORT,transport)
    profile=transport["calibrate"]()
    prior.save(folder/"phy-profile.json",dict(profile=profile,meta=meta(),
               files={p:prior.source_hash(src/"PhyAgentOS"/p) for p in UPSTREAM}))

    class Transport(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                payload=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                raw=transport["monitored"](self.path,payload,58)
            except Exception:
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self,*args):
            pass

    with ThreadingHTTPServer(("127.0.0.1",0),Transport) as server:
        worker=Thread(target=server.serve_forever,args=(.02,),daemon=True)
        worker.start()
        bench.URL=f"http://127.0.0.1:{server.server_port}"
        try:
            for case in cases:
                wires.clear()
                row=asyncio.run(bench.phy(case))
                row["wire"]=wires
                prior.save(folder/("phy-"+case["trial_id"]+".json"),row)
                print("phy",case["trial_id"],len(row["calls"]),len(row["receipts"]),row["halt"],flush=True)
        finally:
            server.shutdown()
            worker.join()
    require(json.loads(local("/api/tags"))["models"]==[profile["tag"]],"model drift")


def ura(folder, cid, cases):
    adapter=OPENCODE/"trial.py"
    require(prior.source_hash(adapter)==prior.TRIAL, "upstream adapter")
    hashes={**HASHES, **{"/opt/study/"+p:prior.source_hash(ROOT/p)
                          for p in ("tests/system/tro_native/site.py","tests/system/tro_mission/world.py")}}
    preflight=f"""
from hashlib import sha256
MODEL,WEIGHT={MODEL!r},{WEIGHT!r}
for path, expected in {hashes!r}.items():
    require(sha256(Path(path).read_bytes()).hexdigest()==expected,'input drift')
wires=[]
{TRANSPORT}
"""
    code=adapter.read_text(encoding="utf8")
    for original, replacement in (
        ("def run(spec, directory):",preflight+"\ndef run(spec, directory):\n    wires.clear()"),
        ("raw = local(self.path, inp, min(58,left()))",
         "raw = monitored(self.path, inp, min(58,left()))\n                    entry['request_sha']=digest(inp)"),
        ("row.update(model=MODEL,","row.update(wire=wires,model=MODEL,"),
        ("for spec in ([design(True)[0]] if sys.argv[1]=='probe' else design()):",
         "profile=calibrate()\nprint('PROFILE '+compact(profile),flush=True)\nfor spec in "+repr(cases)+":"),
    ):
        require(code.count(original)==1, "unexpected adapter")
        code=code.replace(original,replacement)
    code+="\nrequire(json.loads(local('/api/tags'))['models']==[profile['tag']],'model drift')\n"
    args=["docker","run","--rm","--pull","never","--network","container:"+cid,"--read-only",
          "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=256m","--user","65534:65534","--cap-drop","ALL",
          "--security-opt","no-new-privileges","--pids-limit","160","--cpus=.8","--memory=1350m",
          "-i",prior.URA_IMAGE,"-","matrix"]
    log=folder/"ura.log"
    with log.open("xb") as f:
        result=subprocess.run(args,input=code.encode("utf8"),stdout=f,timeout=2700)
    lines=log.read_bytes().splitlines()
    profile,=[json.loads(s[8:]) for s in lines if s.startswith(b"PROFILE ")]
    prior.save(folder/"ura-profile.json",dict(profile=profile,meta=meta(),files=hashes))
    rows=[json.loads(s[7:]) for s in lines if s.startswith(b"RECORD ")]
    for row in rows:
        prior.save(folder/("ura-"+row["trial_id"]+".json"),row)
        print("ura",row["trial_id"],len(row["calls"]),len(row["receipts"]),row["halt"],flush=True)
    result.check_returncode()
    require(len(rows)==len(cases),"missing URA record")


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("method",choices=("phy","ura"))
    cli.add_argument("output",type=Path)
    cli.add_argument("--cache",type=Path,required=True)
    cli.add_argument("--held",type=Path,required=True)
    cli.add_argument("--container",required=True)
    args=cli.parse_args()
    detailed,=json.loads(subprocess.check_output(["docker","inspect",args.container]))
    require(detailed["Image"]==IMAGE and detailed["Name"].startswith("/sdd188-") and
            any(m["Destination"]=="/cache" and m.get("Name")==VOLUME and not m["RW"]
                for m in detailed["Mounts"]), "wrong model container")
    cases=[design(True)[0], *matrix(json.loads(args.held.read_bytes()))]
    if args.method=="phy":
        host,=detailed["NetworkSettings"]["Ports"]["11434/tcp"]
        require(host["HostIp"]=="127.0.0.1","not local")
        phy(args.output,args.cache.resolve(),"http://127.0.0.1:"+host["HostPort"],cases)
    else:
        require(detailed["HostConfig"]["NetworkMode"]=="none","not isolated")
        ura(args.output,args.container,cases)


if __name__ == "__main__":
    main()
