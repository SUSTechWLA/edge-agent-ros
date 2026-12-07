import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {createInterface} from 'node:readline';
import {randomUUID} from 'node:crypto';
import {pathToFileURL} from 'node:url';

const webFile=name=>readFileSync(new URL('../../console/web/'+name,import.meta.url),'utf8');
const appSource=webFile('app.js');
function createDomStub(initialHash = '#monitor') {
  const elements = new Map();
  const storage = new Map();
  const makeEl = (tag = 'div', id = '') => {
    const el = {
      tagName: String(tag).toUpperCase(),
      id,
      className: '',
      textContent: '',
      value: '',
      href: '',
      target: '',
      hidden: false,
      disabled: false,
      open: false,
      dataset: {},
      style: { setProperty() {}, removeProperty() {} },
      children: [],
      attributes: {},
      classList: {
        add() {},
        remove() {},
        toggle() {},
        contains() { return false; },
      },
      append(...nodes) {
        this.children.push(...nodes);
      },
      appendChild(child) {
        this.children.push(child);
        return child;
      },
      replaceChildren(...nodes) {
        this.children = [...nodes];
      },
      querySelectorAll() {
        return [];
      },
      setAttribute(k, v) {
        this.attributes[k] = String(v);
      },
      getAttribute(k) {
        return this.attributes[k] ?? null;
      },
      removeAttribute(k) {
        delete this.attributes[k];
      },
      toggleAttribute(k, force) {
        const on = force === undefined ? !(k in this.attributes) : Boolean(force);
        if (on) this.attributes[k] = '';
        else delete this.attributes[k];
        return on;
      },
      addEventListener(type, fn) {
        this['_on_' + type] = fn;
      },
      focus() {},
      click() {
        if (typeof this.onclick === 'function') this.onclick({ preventDefault() {}, currentTarget: this });
        if(typeof this._on_click==='function')this._on_click({preventDefault(){},currentTarget:this});
      },
      showModal() {
        this.open = true;
      },
      close() {
        this.open = false;
      },
    };
    return el;
  };
  const getEl = id => {
    if (!elements.has(id)) elements.set(id, makeEl('div', id));
    return elements.get(id);
  };
  return { elements, storage, makeEl, getEl, initialHash };
}

export function bootAppSandbox({ fetchImpl, initialHash = '#monitor', preStorage = {} } = {}) {
  const { elements, storage, makeEl, getEl } = createDomStub(initialHash);
  for (const [k, v] of Object.entries(preStorage)) storage.set(k, v);
  const location = { hash: initialHash, search: '' };
  const localStorage = {
    getItem: k => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: k => storage.delete(k),
  };
  const document = {
    hidden: false,
    title: '',
    readyState: 'complete',
    documentElement: makeEl('html'),
    getElementById: id => getEl(id),
    createElement: tag => makeEl(tag),
    createElementNS: (_ns, tag) => makeEl(tag),
    createDocumentFragment: () => makeEl('fragment'),
    querySelector: () => makeEl('div'),
    querySelectorAll: () => [],
  };
  const sandbox = {
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    Date,
    JSON,
    URLSearchParams,
    Option: function Option(text = '', value = '') { this.text = text; this.value = value; },
    AbortSignal: { timeout: () => ({}) },
    crypto: {
      randomUUID: () => 'task-fixed-uuid-001',
      getRandomValues: arr => arr.fill(1),
    },
    localStorage,
    sessionStorage: { getItem: () => null, setItem: () => {} },
    location,
    history: { replaceState: (_s, _t, url) => { if (typeof url === 'string' && url.startsWith('#')) location.hash = url; } },
    document,
    requestAnimationFrame: fn => fn(),
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    open: () => null,
    scrollTo: () => {},
    addEventListener: () => {},
    edgePlugins: {
      ready: () => Promise.resolve(),
      get: () => null,
      status: () => ({ plugins: [], declared: 0, services: [], errors: [] }),
    },
    fetch: fetchImpl || (async url => {
      const payload = String(url).startsWith('/api/state')
        ? { environment: 'hardware', robot_id: 'lingao', now: '2026-12-07T04:00:00Z', task_proxy_mode: 'proxy', sources: {} }
        : { events: [] };
      return { ok: true, status: 200, json: async () => payload, text: async () => JSON.stringify(payload) };
    }),
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  runInNewContext(appSource, sandbox);
  return { sandbox, elements, storage, location, getEl };
}

// The command driver only supplies browser I/O. Task submission, reconciliation,
// target selection and receipt matching all run the production page scripts.
async function serve(baseUrl) {
  const base=new URL(baseUrl);
  if(!['127.0.0.1','localhost','[::1]'].includes(base.hostname))throw new Error('simulation listener must be loopback');
  let browser, offlineLookup=false, dropResponse=false;
  let requests=[];
  const evaluate=code=>runInNewContext(code,browser.sandbox);
  const inFlight=new Set();
  const fetchPage=async(path,options={})=>{
    const method=options.method || 'GET';
    const row={method,path:String(path)};
    if(options.body)row.body=JSON.parse(options.body);
    requests.push(row);
    if(offlineLookup && path.startsWith('/agent/tasks?')){
      row.status=503;
      return new Response(JSON.stringify({error:'simulated connection unavailable'}),{status:503});
    }
    const response=await fetch(new URL(path,base),{...options,signal:AbortSignal.timeout(10000)});
    row.status=response.status;
    if(dropResponse && method==='POST' && path==='/agent/tasks'){
      dropResponse=false;
      await response.arrayBuffer();
      throw new Error('accepted response lost');
    }
    return response;
  };
  function request(path,options){
    const result=fetchPage(path,options);
    inFlight.add(result);
    result.then(()=>inFlight.delete(result),()=>inFlight.delete(result));
    return result;
  }
  async function reload() {
    const preStorage=browser?Object.fromEntries(browser.storage):{};
    browser=bootAppSandbox({fetchImpl:request,preStorage});
    browser.sandbox.crypto.randomUUID=randomUUID;
    evaluate(webFile('cockpit-semantics.js'));
    evaluate(webFile('monitor-roam-atlas.js'));
    await evaluate('initialStateRead');
  }
  async function pick(command) {
    const atlas=browser.sandbox.EdgeMonitorAtlas;
    const binding=command.entity_binding;
    atlas.setMode('landmarks');
    await atlas.refreshExplorationAtlas(true);
    const id='landmark:'+binding.entity_id;
    if(atlas.getState().selectedEntityKey!==id)atlas.selectEntity(id);
    const walk=(node,match)=>node && (match(node)?node:(node.children || []).map(child=>walk(child,match)).find(Boolean));
    const go=walk(browser.getEl('monitor-semantic-ribbon'),el=>el.dataset?.entityId===binding.entity_id &&
      el.dataset?.nlPrompt?.startsWith('前往'));
    if(!go)throw new Error('confirmed landmark unavailable: '+id);
    go.click();
    const input=browser.getEl('task-text');
    if(input.dataset.mapRevision!==binding.map_revision || input.dataset.mapId!==binding.map_id ||
        input.dataset.entityLabel!==binding.label)throw new Error('rendered map selection differs from requested landmark');
  }
  async function run(cmd){
    requests=[];
    if(cmd.action==='reload'){
      offlineLookup=Boolean(cmd.offline_lookup);
      await reload();
    }else{
      if(!browser)await reload();
      if(cmd.offline_lookup!==undefined)offlineLookup=Boolean(cmd.offline_lookup);
      if(cmd.action==='pick' || (cmd.action==='submit' && cmd.entity_binding))await pick(cmd);
      if(cmd.action==='submit'){
        const field=browser.getEl('task-text');
        if(cmd.text && !cmd.entity_binding){field.value=cmd.text;field._on_input?.();}
        dropResponse=Boolean(cmd.drop_response);
        await browser.getEl('task-form').onsubmit({preventDefault(){}});
      }else if(cmd.action==='poll'){
        offlineLookup=Boolean(cmd.offline_lookup);
        await evaluate('poll()');
        await evaluate('taskRecord ? refreshTask(taskRecord.id,true) : Promise.resolve()');
        await evaluate('refreshMotionWitness(true)');
      }else if(cmd.action==='pause'||cmd.action==='resume'){
        const control=cmd.action==='pause'?browser.sandbox.pauseTaskById:browser.sandbox.resumeTaskById;
        await control(cmd.task_id);
        await evaluate('poll()');
        await evaluate('refreshMotionWitness(true)');
      }else if(!['state','pick','exit'].includes(cmd.action))throw new Error('unknown command '+cmd.action);
    }
    while(inFlight.size)await Promise.allSettled([...inFlight]);
    const task=evaluate('taskRecord');
    return {ok:true,task_id:task?.id||null,pending_id:evaluate('pendingTask()?.id || null'),
      task_state:task?.state||null,motion:task?evaluate('describeTaskMotionState(taskRecord,liveOk?live:null,motionMission)'):null,
      feedback:browser.getEl('task-feedback').textContent,notice:browser.getEl('notice').textContent,
      draft:browser.getEl('task-text').value,requests};
  }
  for await(const line of createInterface({input:process.stdin,crlfDelay:Infinity})){
    if(!line.trim())continue;
    let cmd;
    try{cmd=JSON.parse(line);process.stdout.write(JSON.stringify(await run(cmd))+'\n');}
    catch(error){process.stdout.write(JSON.stringify({ok:false,error:error.message,requests})+'\n');}
    if(cmd?.action==='exit')break;
  }
}
if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href)await serve(process.argv[2]);

