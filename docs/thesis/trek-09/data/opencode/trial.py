"""Run only in the disposable, network-isolated trial container."""
import os, json, sys, tempfile, threading, time, hashlib, subprocess, http.client
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import asdict
from tests.system.tro_native.site import (Site, design, compact, digest, MODEL, WEIGHT, TOOL,
                                         BUDGET, TOKENS, WINDOW, SECONDS, require)
from uni_robot_agent.artifacts.store import ArtifactStore
from uni_robot_agent.agents import create_agent
from uni_robot_agent.context.prompt import Prompt
from uni_robot_agent.events import EventBus
from uni_robot_agent.execution import SerialToolExecutor
from uni_robot_agent.provider.gateway import ProviderGateway
from uni_robot_agent.tools.toolkit import ToolDef, ToolOutput, Toolkit

def local(path, body=None, timeout=30):
    with_lock = http.client.HTTPConnection('127.0.0.1', 11434, timeout=timeout)
    try:
        with_lock.request("GET" if body is None else "POST", path,
                          body if body is None else compact(body).encode(), {'Content-Type':'application/json'})
        resp = with_lock.getresponse()
        data = resp.read()
        require(resp.status == 200, 'local_status_' + str(resp.status))
        return data
    finally:
        with_lock.close()

def run(spec, directory):
    os.environ['HOME'] = str(directory/'home')
    Path(os.environ['HOME']).mkdir()
    os.environ.update(npm_config_registry='http://127.0.0.1:1/',BUN_CONFIG_REGISTRY='http://127.0.0.1:1/',npm_config_offline='true',npm_config_fetch_retries='0')
    s = Site(spec)
    calls, errors, stages = [], [], []
    lock = threading.Lock()
    def left():
        return SECONDS - (time.perf_counter() - s.t0)
    class Bridge(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return
        def do_POST(self):
            with lock:
                try:
                    require(left() > 0 and len(calls)<BUDGET, 'budget')
                    require(self.path=='/v1/chat/completions', 'unexpected_path')
                    inp = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    names = [t['function']['name'] for t in inp.get('tools',[]) if t['type']=='function']
                    require(inp['model']==MODEL, 'model')
                    require(names==['ura_station'] and len(inp['tools'])==1, 'tools:'+','.join(names))
                    inp.update(max_tokens=TOKENS, temperature=0, stream=False)
                    inp.pop('stream_options',None)
                    entry = dict(names=names, request_sha=digest(inp), schema_sha=digest(inp['tools']),
                                 max_tokens=inp['max_tokens'], temperature=inp['temperature'], tools=[])
                    if not calls:
                        require(prompt.system in str(inp['messages'][0]['content']) and
                                prompt.user in str(inp['messages'][-1]['content']), 'initial_prompts')
                        entry['schema']=inp['tools']
                    calls.append(entry)
                    raw = local(self.path, inp, min(58,left()))
                    obj = json.loads(raw)
                    require(obj['model']==MODEL and len(obj['choices'])==1, 'reply')
                    choice = obj['choices'][0]
                    body=choice['message'].get('content') or ''
                    entry.update(content_sha=digest(body), content_length=len(body.encode()), contains_station='station' in body, contains_ura='ura_station' in body)
                    entry.update(model=obj['model'], usage=obj['usage'], finish=choice['finish_reason'],
                                 reply_sha=hashlib.sha256(raw).hexdigest(), id=obj['id'],
                                 tools=choice['message'].get('tool_calls') or [])
                    require(obj['usage']['completion_tokens']<=TOKENS and obj['usage']['total_tokens']<=WINDOW, 'usage')
                    require(all(t['type']=='function' and t['function']['name']=='ura_station'
                                for t in entry['tools']), 'denied_tool')
                except Exception as exc:
                    errors.append('proxy:'+type(exc).__name__+(':'+str(exc)[:200] if type(exc)==ValueError else ''))
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
    def station(action,target):
        require(left()>0,'time_limit')
        out = s.step(action,target)
        stages.append(dict(arguments=dict(action=action,target=target), response=digest(out),
                           at_s=round(SECONDS-left(),4)))
        return ToolOutput(extra=out)
    toolkit = Toolkit()
    toolkit.register_tools([ToolDef(name='station',spec=dict(name='station',input_schema=TOOL,
        description='控制机器人走一步或执行一项任务，等待状态结果再决定下一步。完成时用 report。'),
        handler=station,readonly=False,provider_id='station')])
    bus=EventBus()
    toolkit.set_event_bus(bus)
    executor=SerialToolExecutor(toolkit)
    executor.bind_event_bus(bus)
    agent=create_agent('opencode',model=MODEL,binary='/opt/guard',expected_version='1.19.5',
                       timeout_s=left(),startup_timeout_s=60,api_key=None)
    runtime=agent.model_runtime('aliyun.chat_completions',bus)
    srv=ThreadingHTTPServer(('127.0.0.1',0),Bridge)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    artifacts=ArtifactStore(directory)
    gateway=ProviderGateway(f'http://127.0.0.1:{srv.server_port}/v1',trace_dir=directory/runtime.trace_directory,
        artifacts=artifacts,adapter=runtime.adapter,protocol=runtime.protocol,model_binding=runtime.binding,
        event_bus=bus,request_timeout_s=60,max_retries=0)
    prompt=Prompt(system='只能使用提供的站点工具，不得使用其他操作，不得编造回执。',
                  user=(spec['text']+' 观测 '+compact(s.message()) if spec['probe'] else s.prompt()).replace('station','ura_station'))
    result=None
    try:
        endpoint=gateway.start()
        result=agent.run(prompt=prompt,task=prompt.user,toolkit=toolkit,executor=executor,max_turns=BUDGET,
                         event_bus=bus,session_dir=directory,model_endpoint=endpoint)
    finally:
        for close in (agent.close,gateway.stop,executor.close,artifacts.close,srv.shutdown,srv.server_close):
            try:
                close()
            except Exception as exc:
                errors.append('close:'+type(exc).__name__)
    runtime.finalize_records(gateway,result,directory,bus)
    row=s.finish('ura_opencode')
    row.update(model=MODEL,weight=WEIGHT,version='1.19.5',prompt=prompt.user,system=prompt.system,
               calls=calls,stages=stages,errors=errors,
               native=dict(success=result.success,turns=result.turns_used,tools=result.tool_calls,
                           stop=result.stop_reason,error=bool(result.error),provider_error=bool(result.provider_error),
                           exchanges=[bool(r['complete']) for r in gateway.trace_records],
                           binding={k:asdict(v) for k,v in agent.binding.calls.items()}))
    print('RECORD '+json.dumps(row,separators=(',',':'),ensure_ascii=True),flush=True)

assert os.listdir('/sys/class/net')==['lo'] and os.geteuid()==65534
assert json.loads(local('/api/version'))['version']=='0.40.16'
(m,)=json.loads(local('/api/tags'))['models']
assert (m['model'],m['digest'])==(MODEL,WEIGHT)
assert 'tools' in json.loads(local('/api/show',dict(model=MODEL)))['capabilities']
assert subprocess.check_output(['/opt/guard','--version']).strip()==b'1.19.5'
assert sys.argv[1] in ('probe','matrix')
for spec in ([design(True)[0]] if sys.argv[1]=='probe' else design()):
    with tempfile.TemporaryDirectory(dir='/tmp') as base:
        run(spec,Path(base))
