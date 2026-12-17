'use strict';
const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const menu = one('.menu');
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  menu.setAttribute('aria-label', open?'关闭导航':'打开导航');
  menu.textContent = open?'×':'☰';
  one('#links').classList.toggle('open',open);
}
menu.onclick = () => toggleMenu(menu.getAttribute('aria-expanded')!=='true');
one('header').addEventListener('click', e=>{ if(e.target.closest('a'))toggleMenu(false) });
document.addEventListener('keydown', e=>{ if(e.key==='Escape')toggleMenu(false) });
function select(attr, callback, initial) {
  const buttons=all('[data-'+attr+']');
  const pick=id=>{
    for(const btn of buttons) {
      const active=Number(btn.dataset[attr])===id;
      btn.classList.toggle('active',active);
      btn.setAttribute('aria-pressed',String(active));
    }
    callback(id);
  };
  for(const btn of buttons) btn.onclick=()=>pick(Number(btn.dataset[attr]));
  pick(initial);
  return pick;
}

// SDD-117. Architecture explanations reference separate experiments, never live control.
function architecture(){
  const map=one('#arch-map'), wires=one('.arch-wires');
  const paths=all('#system [data-path]'), nodes=all('#arch-map [data-node]');
  const docs='https://github.com/SUSTechWLA/edge-agent-ros/blob/main/docs/';
  const sources={
    learn:['查看六站对照','harness.html#learning'],
    run:['查看自主探索','survey/index.html?at=indoor'],
    proof:['查看中断与恢复','missions/index.html?at=restart'],
    skill:['查看技能固化条件','https://github.com/SUSTechWLA/edge-agent-ros/blob/main/skill_consolidator/README.md'],
    gate:['核对本轮验收',docs+'testing/sdd142-survey.md'],
    code:['查看受限软件插件实验',docs+'testing/event-driven-evolution.md'],
    gap:['查看能力缺口处理',docs+'plugin-evolution-operations.md'],
    release:['查看版本与回退机制',docs+'plugin-manager.md'],
    catalog:['查看插件执行契约',docs+'specs/SDD-074-deterministic-skill-workflows.md']
  };
  const details={
    run:['01 / EXECUTION','一次指令怎样落到动作','端侧先匹配已登记的能力。复杂意图才请求模型提出计划，Harness 检查适用条件，Core 复核授权后经 ROS 下发动作。','六站探路 · 仿真','一次意图理解，15 个父任务步骤，6 个观测子任务，7 段底盘运动。','结果未知时，先按原操作号查证。','run'],
    learn:['02 / LEARNING','把成功方法留给下一次','从有独立见证的成功任务提取重复步骤，把站点和对象换成参数。候选技能还需与旧方法在同类任务上对照。','只读技能复用 · 配对仿真','六站探路的子规划请求从 6 次降至 1 次。两轮顶层模型都调用 1 次。','复用读取方法，每一站都要重新测量。','learn'],
    code:['03 / CODING AGENT','新能力从哪里来','Harness 把受阻原因与接口约束交给开发机。Coding Agent 可查阅契约，提交受限的软件候选，随后由独立样本验收。','插件实验 · 文本处理','已有声明无法表达需求时，生成受限函数和工具清单。核验样本由部署方另行提供。','编写者没有现场发布权或 ROS 控制权。','code'],
    reject:['04 / ROLLBACK','哪些改进会被拦下','逐组比较旧版和候选。未达标的组保留旧版，只有通过的范围才可申请换版。上线后发现退化可撤回并重核绑定。','抓放迁移 · 分组复验','候选通过 45 / 48 个布局。按组复验，6 组中仅 4 组满足条件，另 2 组保留原策略。','保留旧版也需要重新检查当前任务能否执行。','gate'],
    intent:['EDGE / INTENT','先把目标说清楚','从自然语言提取目标、动作约束和完成标准。常规任务直接匹配，意图有歧义时请求澄清。','例 · 自选路线','“自己挑条能走的路探一探三十米”给出距离和目标，实际朝向由每段最新测距决定。','语言模型只能提出候选。','run'],
    harness:['EDGE / HARNESS','优先复用确定性能力','按现场可用的工具和技能组织步骤，关联任务、子任务与操作。能力不够时，保留带上下文的受阻原因。','例 · 观测复用','第二站复用了读取位置和净空的技能。输入来自这一站的新观测。','复用流程时仍要核对当前权限。','learn'],
    control:['CORE / ROS','执行前再次检查','空间检查复核地图版本、局部净空和状态新鲜度。底层控制保留最终授权与制停权。','例 · 路障试算','在第六段前方放置路障，自主探索可以改选方向。只允许直行时，距离不够就停下。','网页只重算本次候选方向。','run'],
    proof:['EDGE / VERIFICATION','把动作回执和实际结果对上','执行后核查独立观测。回执丢失时沿用原操作身份查询，避免同一动作被重复派发。','例 · 跨重启续办','第一站完成后两个 Agent 同时中断。恢复后按原操作核对，首段移动只派发一次。','只验证了进程重启，底层服务保持运行。','proof'],
    traces:['LEARNING / EVIDENCE','筛选可信的成功经验','轨迹固化插件读取已见证的成功记录，按任务与轨迹去重，保留工具、效果和参数的来源。','离线固化 · 输入门槛','相同记录重复投递只能计一次。重复模式至少需要两条独立成功轨迹。','六站只读技能复用另有实验条件。','skill'],
    skill:['LEARNING / SKILL','从重复步骤提炼技能','识别可复用的工具组合，将具体站名和物体替换为变量，生成可检查的声明式工作流。','候选评测 · 分类对照','比较总成功率、每一类任务的成功率和模型成本。单类退化也会阻止发布。','执行前仍要获取当前任务的新观测。','skill'],
    gap:['EVOLUTION / EVENT','把能力缺口记录下来','工具无法满足请求时，记录受阻任务、目标、已有接口和拒绝依据。先确认已有声明能否覆盖需求。','例 · 软件工具缺失','只有缺少能力的部分进入候选设计。临时断连、旧数据和授权不足有各自的恢复路径。','记录事件不会自动授予执行权。','gap'],
    coding:['DEVELOPMENT / MCP','开发机上的 Coding Agent','通过只读接口查看公开定义和约束，围绕缺口编写候选实现及测试。现场独立检查候选的来源、权限和适用范围。','研发边界 · 受限软件','自动编写的验证范围是指定类型的纯软件工具。六站探路没有调用外部编码智能体。','开发机不能改写现场任务账本或直控机器人。','code'],
    candidate:['EVOLUTION / CANDIDATE','候选带着版本和来源进入验收','声明式技能和新软件插件各有输入输出契约、版本与适用范围。测试结果需要绑定到被检查的内容。','例 · 内容变了怎么办','改动候选实现后，原来针对旧摘要的审批不能用来发布新版。','候选文件就绪不代表现场已启用。','gap'],
    gate:['REVIEW / EVALUATION','在独立任务上对照新旧版本','按候选类型选择未参与生成的样本和回归任务。检查原有能力是否丢失，限制可启用范围。','例 · 跨工位复查','6 组各 8 个布局。候选合计成功 45 次，但只有 4 组满足整组条件。','单次成功不足以覆盖其他工位。','gate'],
    publish:['RELEASE / APPROVAL','批准具体版本，保留回退入口','把验收结果与人工或已授权策略的批准摘要关联。按现场范围启用版本，异常时可撤回并恢复旧版。','换版与在途任务','新请求核对新绑定。进行中的操作仍按原号对账，避免因切换再次执行。','发布插件不授予具体任务的运动权限。','release'],
    registry:['RUNTIME / BINDING','下一次任务重新发现能力','使用方检查可用版本、健康与依赖。新任务只选择匹配的能力，撤回后不能继续沿用失效绑定。','例 · 技能撤回','目录已更新，还要检查真实消费者是否停止接收旧版本的新请求。','已知结果和原操作记录仍保留。','catalog']
  };
  const fields=['level','function','explain','case-title','case-text','limit'];
  const source=one('#arch-source');
  details.all=[...fields.map(id=>one('#'+id).textContent),'learn'];

  // Edges name their owners explicitly. Only the selected evidence path is animated.
  const links=[
    ['intent','harness','run'],['harness','control','run'],['control','proof','run'],
    ['proof','harness','run','reconcile'],
    ['proof','traces','learn'],['traces','skill','learn'],['skill','candidate','learn'],
    ['harness','gap','code'],['gap','coding','code'],['coding','candidate','code'],
    ['candidate','gate','version'],['gate','publish','version'],['publish','registry','version'],
    ['registry','harness','version','bind'],['gate','registry','reject','keep']
  ];
  const groups={run:['run'],learn:['learn','version'],code:['code','version'],reject:['version','reject']};
  let active='all';
  function paint(){
    const lit=new Set();
    map.classList.toggle('highlight',active!=='all');
    links.forEach(([from,to,lane],i)=>{
      const edge=wires.children[i];
      const on=active==='all'||(groups[active]?groups[active].includes(lane):[from,to].includes(active));
      edge.classList.toggle('visible',on);
      edge.firstElementChild.classList.toggle('is-lit',on);
      if(on){lit.add(from);lit.add(to)}
    });
    nodes.forEach(b=>b.classList.toggle('muted',!lit.has(b.dataset.node)));
  }
  function choose(key){
    active=key;
    for(const b of [...nodes,...paths])b.setAttribute('aria-pressed',String((b.dataset.node||b.dataset.path)===key));
    fields.forEach((id,index)=>one('#'+id).textContent=details[key][index]);
    const [title,url]=sources[details[key][6]];
    source.textContent=title+' →';
    source.href=url;
    paint();
    // Keep the selected node in context and expose its explanation below a small diagram.
    if(!groups[key] && key!=='all' && matchMedia('(max-width:1110px)').matches){
      one('#arch-detail').scrollIntoView({block:'nearest',behavior:'instant'});
    }
  }
  const svg=(name,attrs)=>{
    const el=document.createElementNS('http://www.w3.org/2000/svg',name);
    for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);
    return el;
  };
  // Use the actual button bounds so text resizing and the mobile two-column layout
  // keep each arrow attached to its source and destination.
  function draw(){
    const frame=map.getBoundingClientRect();
    const rect={};
    for(const el of nodes){
      const b=el.getBoundingClientRect();
      const x=b.left-frame.left,y=b.top-frame.top;
      rect[el.dataset.node]={x,y,r:x+b.width,b:y+b.height,c:x+b.width/2,m:y+b.height/2};
    }
    const narrow=rect.proof.y>rect.intent.y+1;
    wires.replaceChildren();
    for(const [from,to,lane,kind] of links){
      const a=rect[from],b=rect[to],w=frame.width;
      let points,label;
      if(kind==='reconcile'&&!narrow){
        points=[[a.c,a.y],[a.c,20],[b.c,20],[b.c,b.y]];
        label=[(a.c+b.c)/2,24,'回执未决 · 按原操作对账'];
      }else if(kind==='bind'&&narrow){
        points=[[a.x,a.m],[7,a.m],[7,13],[b.c,13],[b.c,b.y]];
        label=[w*.38,16,'重新绑定'];
      }else if(kind==='bind'||kind==='reconcile'){
        const mid=(a.y+b.b)/2;
        points=[[a.c,a.y],[a.c,mid],[b.c-15,mid],[b.c-15,b.b]];
        if(!narrow)label=[(a.c+b.c)/2,mid+4,'重新绑定'];
      }else if(kind==='keep'&&!narrow){
        const y=frame.height-19;
        points=[[a.c,a.b],[a.c,y],[11,y],[11,b.m],[b.x,b.m]];
        label=[(a.c+11)/2,y+4,'未通过 · 保留旧版'];
      }else if(kind==='keep'){
        const mid=(a.b+b.y)/2;
        points=[[a.c-18,a.b],[a.c-18,mid],[b.c,mid],[b.c,b.y]];
        label=[w/2,mid+3,'保留旧版'];
      }else if(narrow&&to==='gap'){
        points=[[a.r,a.m],[w-7,a.m],[w-7,b.m],[b.r,b.m]];
      }else if(Math.abs(a.y-b.y)<1){
        points=a.c<b.c?[[a.r,a.m],[b.x,b.m]]:[[a.x,a.m],[b.r,b.m]];
      }else{
        const x=a.c+(from==='harness'||(narrow&&from==='gate')?14:0);
        points=a.m<b.m?[[x,a.b],[x,b.y]]:[[x,a.y],[x,b.b]];
      }
      const [x,y]=points.at(-1),[px,py]=points.at(-2);
      const angle=Math.atan2(y-py,x-px)*180/Math.PI;
      const g=svg('g',{class:'arch-'+lane});
      const path=svg('path',{'data-edge':from+'-'+to,d:'M'+points.map(p=>p.join(' ')).join(' L')});
      g.append(path,svg('polygon',{points:'0,0 -7,-4 -7,4',transform:'translate('+x+' '+y+') rotate('+angle+')'}));
      if(label){
        const text=svg('text',{x:label[0],y:label[1]});
        text.textContent=label[2];
        g.append(text);
      }
      wires.append(g);
    }
    paint();
  }
  draw();
  for(const b of [...nodes,...paths])b.onclick=()=>choose(b.dataset.node||b.dataset.path);
  new ResizeObserver(draw).observe(map);
}
architecture();
function preview() {
  const clip=one('#still'),button=one('#clip');
  let disabled=reduced.matches;
  const label=()=>{
    button.textContent=clip.paused?'播放速览':'暂停速览';
    button.setAttribute('aria-pressed',String(!clip.paused));
  };
  function start(){
    if(!clip.hasAttribute('src'))clip.src='survey/preview.mp4';
    clip.play().catch(label);
  }
  button.onclick=()=>{disabled=!clip.paused;disabled?clip.pause():start()};
  clip.onplay=clip.onpause=label;
  const watch=new IntersectionObserver(entries=>{
    for(const e of entries){
      if(!e.isIntersecting)clip.pause();
      else if(!disabled)start();
    }
  },{threshold:.2});
  watch.observe(clip);
  reduced.addEventListener('change',e=>{if(e.matches){disabled=true;clip.pause()}});
}
preview();

function studio(){
  const host=one('#model'),canvas=host.querySelector('canvas'),tools=one('.toolbar');
  const tag=one('.lidar-tag'),grasp=one('#grasp');
  let view=null,spin=!reduced.matches,active=true,exploded=false,wire=false,detail=false;
  function mode(expand,focus){
    exploded=expand;detail=focus;
    host.classList.toggle('detail',detail);
    grasp.hidden=!detail;
    grasp.setAttribute('aria-pressed','false');
    grasp.textContent='云台俯视';
    one('#explode').textContent=exploded?'收起':'分解';
    one('#lidar').textContent=detail?'返回整车':'共架特写';
    one('#explode').setAttribute('aria-pressed',String(exploded));
    one('#lidar').setAttribute('aria-pressed',String(detail));
  }
  const setSpin=on=>{
    spin=on;
    one('#orbit').textContent=on?'暂停旋转':'自动旋转';
    one('#orbit').setAttribute('aria-pressed',String(on));
    view?.spin(on);
  };
  function fallback(){
    mode(false,false);
    tools.hidden=true;
    canvas.hidden=true;
    host.classList.remove('loaded');
    view?.dispose();
    view=null;
  }
  const refresh=()=>view?.suspend(document.hidden||!active);
  function load(){
    try{
      view=window.EdgeModel.createRover(canvas,{
        lite:matchMedia('(max-width:790px)').matches,
        onLidar(x,y,focus){
          tag.hidden=focus>0||x>.65||y<.042||y>.86;
          if(!tag.hidden){
            tag.style.setProperty('--lx',x*100+'%');
            tag.style.setProperty('--ly',y*100+'%');
          }
        },
        onInteract:()=>setSpin(false),onError:fallback
      });
      if(!view)return fallback();

      canvas.addEventListener('webglcontextlost',fallback,{once:true});
      if(new URLSearchParams(location.search).get('view')==='rig'){
        mode(false,true);
        view.lidar(true,true);
      }else setSpin(spin);
      one('#orbit').onclick=()=>setSpin(!spin);
      one('#lidar').onclick=()=>{
        mode(false,!detail);
        view.lidar(detail,reduced.matches);
      };
      grasp.onclick=()=>{
        const down=grasp.getAttribute('aria-pressed')!=='true';
        view.grasp(down,reduced.matches);
        grasp.setAttribute('aria-pressed',String(down));
        grasp.textContent=down?'云台回正':'云台俯视';
      };
      one('#explode').onclick=()=>{
        mode(!exploded,false);
        view.expand(exploded,reduced.matches);
      };
      one('#mesh').onclick=e=>{
        wire=!wire;view.wire(wire);e.currentTarget.setAttribute('aria-pressed',String(wire));
      };
      one('#reset').onclick=()=>{
        view.reset();wire=false;
        mode(false,false);
        one('#mesh').setAttribute('aria-pressed','false');
        setSpin(false);
      };
      canvas.onkeydown=e=>{
        const delta={ArrowDown:[0,-.14],ArrowUp:[0,.14],ArrowLeft:[-.18,0],ArrowRight:[.18,0]}[e.key];
        if(delta){e.preventDefault();view.rotate(...delta)}
      };
      document.addEventListener('visibilitychange',refresh);
      reduced.addEventListener('change',e=>{if(e.matches)setSpin(false)});
      new IntersectionObserver(([item])=>{active=item.isIntersecting;refresh()}).observe(host);
      refresh();
      tools.hidden=false;
      requestAnimationFrame(()=>{ if(view)host.classList.add('loaded') });
    }catch{fallback()}
  }
  if(navigator.connection?.saveData||!window.WebGL2RenderingContext)return fallback();
  const script=document.createElement('script');
  script.onload=load;script.onerror=fallback;script.src='robot.js?v=rig-1';
  document.head.appendChild(script);
}
studio();
