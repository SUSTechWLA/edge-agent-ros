import {task,clips,payload} from './payload.js';
import {route,drawField} from './survey.js';
import {selectMode} from './timeline.js';
export {clips};
const $=id=>document.getElementById(id);
const {stages,plan,summary,records,transfers}=task;
const short=['任务分解','路线规划','封路改道','到站复核','失抓诊断','自主练习','策略换版','中断续办','跨站核验','任务报告'];
const labels={passed:'通过',failed:'未通过',blocked:'部分受阻',recovered:'已恢复',partial:'部分通过'};
const descriptions={standard:'标准件',slim:'细件',cylinder:'圆柱件'};
const siteName=site=>route.stations.find(r=>r.id===site).name;
const pad=n=>String(n).padStart(2,'0');
const shapeName=x=>siteName(x.site)+' · '+descriptions[x.shape];
const views=['xl-plaza-slim-challenge-0','xl-avenue-standard-challenge-0','xl-courtyard-cylinder-challenge-0'];
const durations=[4800,5300,5600,0,0,0,0,5600,9200,6000];
const milestones=new Set(['inspect','failure','practice','promote']);
const failureList=new Set(summary.failed_run_ids);

function element(tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=text;
  if(cls)node.className=cls;
  return node;
}
function button(label,fn){
  const b=element('button',label);b.onclick=fn;return b;
}
function cards(rows) {
  $('numbers').replaceChildren(...rows.map(([k,v])=>{
    const box=element('div');box.append(element('span',k),element('b',v));return box;
  }));
}
function proofs(step){
  const block=$('evidence');
  block.replaceChildren();
  $('receiptTitle').textContent='回溯此阶段  ·  '+step.operation_id;
  $('receiptTitle').parentElement.open=false;
  const item=element('pre',JSON.stringify({task_id:task.task_id,trace_id:task.trace_id,
    operation_id:step.operation_id,source:step.source,event_id:step.event_id,
    parent_event_id:step.parent_event_id,receipt_sha256:step.receipt_sha256,
    guard:plan.find(p=>p.id===step.id).guard,result:step.status},null,2));
  block.append(item);
  if(!step.run_ids.length)return;
  if(step.id==='practice'){
    // The visible run picker also owns the receipt. Never substitute another run's film.
    block.prepend(element('b','阶段结果 · 筛选候选净空'));
    block.append(element('b','单次结果 · '+step.run_id),element('pre',JSON.stringify(records[step.run_id],null,2)));
    return;
  }
  const select=element('select'),detail=element('pre');
  select.setAttribute('aria-label','原始试验记录');
  for(const id of step.run_ids)select.add(new Option((failureList.has(id)?'待复核 · ':'')+id,id));
  select.onchange=()=>{detail.textContent=JSON.stringify(records[select.value],null,2)};
  if(step.run_id)select.value=step.run_id;
  select.onchange();block.append(select,detail);
}

export function mission(player) {
  let index=0, running=false, active=false, video=false, timer=0, last=0, frac=0, selected;
  const peek=$('stationPreview'), miniature=peek.querySelector('video');
  function preview(id,label){
    if(id===peek.dataset.run)return;
    peek.dataset.run=id;
    peek.hidden=!id;
    if(!id){miniature.removeAttribute('src');miniature.load();return}
    miniature.src='media/'+id+'.mp4#t=13.8';
    peek.querySelector('span').textContent='▶ '+label+' · 仿真片段';
    peek.onclick=()=>index===8?show(8,false,id):show(3);
  }
  miniature.onerror=()=>{peek.hidden=true};
  const setFraction=value=>{
    frac=Math.min(1,value);
    $('progress').firstElementChild.style.width=(100*(index+frac)/stages.length)+'%';
    if(!$('field').hidden){
      const shown=drawField($('field'),index,frac);
      if(shown){
        const point=index===8?shown.here:index===0?0:3;
        const st=route.stations[point];
        if(index===8){
          const at=route.visits.findIndex(v=>shown.progress<=v);
          const representative=views[at];
          preview(representative||'',st.name);
          $('mapReadout').textContent='复查站点  '+(point+1)+' / 4　'+st.name;
        }else if(!index)preview('source-direct-0',st.name);
        else $('mapReadout').textContent=index===1?'先到广场  ·  共 4 站':'封路注入  ·  增加 '+(route.distance_m-route.original_m).toFixed(2)+' m';
      }
    }
    if(index===7)[...$('recovery').children].forEach((row,i)=>row.classList.toggle('done',frac>=(i/4)));
  };
  function stop(){
    running=false;cancelAnimationFrame(timer);$('flow').textContent=index===9?'↺ 从头回放':'▶ 连续回放';
  }
  function leave(){
    active=false;stop();preview('');player.clear();
    for(const id of ['proof','brief','overview','clipInfo'])$(id).hidden=true;
  }
  function advance(){
    if(!active||!running)return;
    if(index===stages.length-1){stop();return}
    show(index+1,true);
  }
  function tick(now){
    if(!running||!active||video)return;
    setFraction(frac+Math.min(100,now-last)/durations[index]);last=now;
    if(frac>=1)advance();
    else timer=requestAnimationFrame(tick);
  }
  function start(){
    running=true;$('flow').textContent='Ⅱ 暂停全程';
    if(video)player.play();
    else{if(frac>=1)setFraction(0);last=performance.now();timer=requestAnimationFrame(tick)}
  }
  const steps=stages.map((stage,i)=>{
    const node=button('',()=>show(i));
    node.append(element('span',pad(i+1)),element('b',short[i]));
    node.dataset.step=stage.id;node.title=plan[i].guard;
    return node;
  });
  $('chapters').replaceChildren(...steps);
  $('order').textContent=task.order;
  const exported=new Blob([payload],{type:'application/json'});
  $('download').href=URL.createObjectURL(exported);
  $('copy').onclick=async()=>{
    try{await navigator.clipboard.writeText(location.href);$('copy').textContent='已复制'}
    catch{$('copy').textContent=location.hash}
  };
  function show(i,autoplay=false,variant=null){
    if(!stages[i])return;
    player.leaveWorld();
    stop();preview('');player.clear();active=true;index=i;
    const s=stages[i],k=s.id;
    const report=k==='report', resume=k==='resume', transfer=k==='transfer';
    selected=variant||s.run_id;
    const practice=k==='practice', recordOnly=practice&&!clips[selected];
    video=!recordOnly&&(milestones.has(k)||transfer&&!!variant);
    $('practicePicker').hidden=!practice;
    $('flow').hidden=recordOnly;
    if(practice){
      const picker=$('practiceRun');
      picker.replaceChildren(...s.run_ids.map((id,n)=>{
        const row=records[id];
        return new Option('第 '+(n+1)+' 次 · '+row.clearance_m*1000+' mm · '+(row.success?'通过':'未通过')+(clips[id]?' ▶':''),id);
      }));
      picker.value=selected;
      picker.onchange=()=>show(i,false,picker.value);
      $('practiceStatus').textContent=selected+' · '+(recordOnly?'本次未收录影像':'本次影像');
      $('practiceResult').hidden=!recordOnly;
      if(recordOnly){
        const row=records[selected];
        const contact=(row.approach_contact?'提前接触':'未提前接触')+'，闭爪接触 '+row.grip_contacts+' / 2 指';
        const result=row.success?'落位偏差 '+row.position_error_mm.toFixed(2)+' mm':row.reason==='grip_lost'?'抓持丢失':'未通过';
        const groups=s.metrics.probes.map(p=>p.clearance_mm+' mm 组通过 '+p.successes+' / '+p.total);
        $('practiceResult').replaceChildren(element('b','本次 · '+contact+'，'+result,row.success?'':'warn'),
          '阶段汇总 · '+groups.join('，')+'。选用 '+s.metrics.clearance_mm+' mm 进入复验。');
      }
    }
    $('copy').textContent='复制阶段链接';
    $('before').disabled=!i;$('after').disabled=report;
    $('flow').textContent=report?'↺ 从头回放':'▶ 连续回放';
    $('stepId').textContent='XLeRobot    /    阶段 '+pad(i+1)+'  ·  10';
    $('stepTitle').textContent=i===0?'四站巡检与异常处置':s.title;
    $('stepState').textContent=({start:'已分解',route:'已规划',inspect:'停靠通过',practice:'待复验',promote:'限定工位'})[k]||labels[s.status];
    $('stepState').classList.toggle('warn',['failed','blocked','partial'].includes(s.status));
    for(const [j,b] of steps.entries()){
      b.setAttribute('aria-pressed',i===j);
      b.classList.toggle('past',j<i);
      b.classList.toggle('incident',j<=i&&['failed','blocked'].includes(stages[j].status));
    }
    const strip=$('chapters');
    strip.scrollLeft=steps[i].offsetLeft-strip.offsetLeft-(strip.clientWidth-steps[i].clientWidth)/2;
    for(const id of ['brief','proof'])$(id).hidden=false;
    for(const id of ['archive','conditions','runs','compare','historyTrack'])$(id).hidden=true;
    selectMode('mission');
    for(const id of ['clipInfo','footage','verdict'])$(id).hidden=!video;
    $('overview').hidden=video||recordOnly;
    $('recovery').hidden=!resume;
    $('mapReadout').hidden=resume||report||video||recordOnly||i===0;
    $('results').hidden=!report;
    for(const id of ['field','mapLegend','mapStats'])$(id).hidden=resume||report||video||recordOnly;
    const link='#experiment-'+k+(variant?'/'+variant:'');
    try{history.replaceState(null,'',link)}catch{}
    const choices=$('choices');choices.replaceChildren();
    $('activity').textContent='决策依据  /  '+pad(i+1);
    $('decision').textContent=plan[i].guard;
    $('why').textContent=s.detail;
    $('mapLegend').textContent=(i>1?'实线 · 改道进度　橙色 · 原路与封路点':'虚线 · 规划路线　扇线 · 模拟测距');
    $('mapStats').textContent='自采 LAS   /   0.4 m 栅格';
    if(video){
      $('variants').replaceChildren();
      $('clipDetail').textContent=s.detail;
      if(transfer){
        $('variants').append(button('返回路线',()=>show(i)));
        views.forEach(id=>{
          const b=button(shapeName(transfers.find(r=>id.startsWith(r.target))),()=>show(i,false,id));
          b.setAttribute('aria-pressed',id===selected);
          $('variants').append(b);
        });
      }else{
        const next=i===4?5:i===5?4:i+1;
        $('variants').append(button((i===5?'← ':'')+short[next]+(i===5?'':' →'),()=>show(next)));
      }
      const times={inspect:-4700,failure:0,practice:0,promote:2900,transfer:400};
      const focus={inspect:-1700,failure:900,practice:2700,promote:5400,transfer:2700};
      const site=route.stations.find(st=>transfers.some(r=>selected.startsWith(r.target)&&r.site===st.id))||route.stations[0];
      player.load(selected,autoplay?times[k]:focus[k],site);
      if(k==='inspect')$('story').textContent='底盘停稳后才检查工件。本站停靠通过，随后的抓持失败。';
    }else if(resume){
      const m=s.metrics;
      $('recovery').replaceChildren(...[
        ['保存换版回执',m.reconciled_op],['注入进程退出','在写入后中断，等待恢复'],
        ['重启后核对原号','SHA-256  '+m.confirmed_sha256.slice(0,18)+'…'],
        ['从跨站检查继续','保留已核验步骤，未重新换版']].map(([label,info],j)=>{
          const line=element('div');line.append(element('b',pad(j+1)),element('strong',label),element('span',info));
          return line;
        }));
      cards([['原单对账',m.reconciled+' 次'],['重复换版',m.duplicates+' 次']]);
      choices.append(button('查看原换版记录 ↗',()=>show(6)));
    }else if(report){
      const table=$('results');
      table.replaceChildren(element('h3','四站复查清单'));
      const info=element('div',undefined,'resultDetail');
      transfers.forEach(r=>{
        const accepted=r.action==='eligible_in_simulation';
        const line=button('',()=>{
          [...table.querySelectorAll('button')].forEach(b=>b.setAttribute('aria-pressed',b===line));
          info.textContent=r.failed_run_ids.length?'待复核  ·  '+r.failed_run_ids.join(' / '):
            shapeName(r)+'   原方案 '+r.parent+'/'+r.total+'，候选 '+r.successes+'/'+r.total+'。本组满足仿真条件。';
        });
        line.append(element('span',shapeName(r)),element('b',r.successes+' / '+r.total),
          element('span',accepted?'通过':'保留原版',accepted?'ok':'warn'));
        table.append(line);
      });
      table.append(info);table.querySelector('button').click();
      cards([['配对复查',summary.transfer_successes+' / '+summary.transfer_total],
        ['需人工复核',summary.failed_run_ids.length+' 条']]);
      choices.append(button('查看失抓证据 ↗',()=>show(8,false,views[0])));
    }else if(!recordOnly){
      if(!i){
        $('decision').textContent='先巡检，发现异常再练习';
        $('why').textContent='把一份工单拆成 10 个可追踪的阶段。每一步都保存依据和结果，中断后按原单继续。';
        cards([['巡检工位',route.stations.length+' 站'],['待核验组合',transfers.length+' 组']]);
        choices.append(...[2,4,7,9].map(j=>button(short[j]+' ↗',()=>show(j))));
      }else if(transfer){
        cards([['候选通过',summary.transfer_successes+' / '+summary.transfer_total],['允许换版',summary.eligible+' 组']]);
        choices.append(...views.map(id=>button(shapeName(transfers.find(r=>id.startsWith(r.target)))+' ▶',()=>show(i,false,id))));
      }else{
        cards(i===1?[['原路径',route.original_m.toFixed(2)+' m'],['站点测距',route.scans[0].length+' 方向']]:
          [['改道后',route.distance_m.toFixed(2)+' m'],['绕行增加','+'+(route.distance_m-route.original_m).toFixed(2)+' m']]);
        choices.append(button(i===1?'查看受阻位置 →':'对照原路线 ←',()=>show(3-i)));
      }
    }
    proofs({...s,run_id:selected});
    setFraction(autoplay?0:1);
    if(autoplay)start();
  }
  $('mission').onclick=()=>{if(!active)show(index,false,stages[index].id==='practice'?selected:null)};
  $('before').onclick=()=>show(index-1);
  $('after').onclick=()=>show(index+1);
  $('flow').onclick=()=>{
    if(running){stop();player.pause();return}
    if(index===9){show(0,true);return}
    if(frac>=1){show(index,true,video&&index===8?selected:null);return}
    start();
  };
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()});
  window.addEventListener('pagehide',stop);
  new ResizeObserver(()=>{if(active&&!video)setFraction(frac)}).observe($('overview'));
  return {leave,stop,advance,get active(){return active},
    nextHighlight(ms){
      if(!active||!video||!running)return false;
      const end={inspect:0,failure:2750,practice:3550,promote:6250}[stages[index].id];
      if(ms>=end){advance();return true}
      return false;
    },
    progress(t){if(active&&video)setFraction(t)},
    open(key,id){
      const i=stages.findIndex(s=>s.id===key);
      if(key==='practice'&&id)return stages[i].run_ids.includes(id)?show(i,false,id):show(0);
      show(i<0?0:i,false,key==='transfer'&&views.includes(id)?id:null);
    }};
}
