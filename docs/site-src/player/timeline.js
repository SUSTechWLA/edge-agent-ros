// One local, de-identified export. Events are overlays: a recovered action can still fail.
const stories={
  fault:['GRIP LOST','抓持丢失','等待更多证据','机械臂完成抓放动作，工件却没能被持续握住。独立核验将这一轮记为失败，继续使用原策略。'],
  train:['PRACTICE','第四次失抓','触发自主练习','按原号找回回执，抓放仍判失败。隔离练习与验证用时 97.66 秒，组合验证由 9/16 升至 16/16。'],
  promote:['ACTIVATED','策略切换','首次成功交付','新策略从本窗口开始使用。此次抓持、放置和稳定性检查均通过，前四次失败仍计入累计结果。'],
  verified:['VERIFIED','工件交付','独立核验通过','底盘前往补料端，返回工位后停稳。机械臂依据相机观测完成抓放，工件稳定落在目标位置。'],
  reconcile:['RECONCILED','回执找回','本次交付成功','动作回执丢失，系统按原操作号核对结果，避免重复派发。本次物体核验也通过，与第 4 次失抓不同。'],
  charge:['CHARGING','进站补能','返回工位','模拟充电持续 15 分钟。确认接触、电流和电量恢复后，底盘返回工位，完成本次抓放。'],
  both:['RECONCILED','进站补能','回执已对账','有效充电 15 分钟。抓放期间回执丢失，系统按原操作号核对，物体检查通过。'],
  interrupt:['RECOVERY','充电中断','恢复后续办','充电接触断开 30 秒，期间只计耗电。恢复后补足 15 分钟有效充电，返回工位完成抓放。'],
  final:['COMPLETE','72 小时','一条连续任务','同一工位完成 212 次抓放。37 次补能、8 次充电中断和 18 次原号对账均可在事件列表回查。']
};
const pad=n=>String(n).padStart(2,'0');
const time=n=>pad(Math.floor(n/3))+':'+pad(n%3*20);
const status=r=>r.learning==='trigger'?'原版 · 触发练习':r.learning==='promoted'?'晋级版':'原版';
const pick=(r,i,total)=>i===total-1?'final':r.learning_ms?'train':r.result==='FAILED'?'fault':
   i===4?'promote':r.interrupted_ms?'interrupt':r.charge_ms?r.reconciled?'both':'charge':r.reconciled?'reconcile':'verified';

export function timeline(root,entries,changed){
  const $=s=>root.querySelector(s), total=entries.length;
  const slider=$('#slider'),play=$('#play'),sheet=$('dialog'),events=$('#events');
  const chart=$('#chart'),rail=$('#rail'),tip=$('#tip');
  let at=0,timer=0,playing=false,current='',width,height;
  const counts={success:0,confirmed:0,charges:0,breaks:0,distance:0};
  const cumulative=entries.map(r=>{
    counts.success+=+(r.result==='SUCCEEDED');
    counts.confirmed+=r.reconciled;
    counts.distance+=r.distance_m;
    counts.charges+=+(r.charge_ms>0);
    counts.breaks+=+(r.interrupted_ms>0);
    return {...counts};
  });
  // Put every distinct paragraph in the same grid cell. The longest sets the height even off-screen.
  const panels={};
  for(const [id,[,first,second,copy]] of Object.entries(stories)){
    const panel=document.createElement('section'),title=document.createElement('h2');
    const sub=document.createElement('span'),text=document.createElement('p');
    sub.textContent=second;title.append(first,sub);text.textContent=copy;
    panel.append(title,text);panel.setAttribute('aria-hidden','true');
    $('#stories').append(panel);panels[id]=panel;
  }
  for(const [label,filter] of [['失抓',r=>r.result==='FAILED'],['新策略',(_,i)=>i===4],
    ['回执对账',r=>r.reconciled],['充电中断',r=>r.interrupted_ms],['全部补能',r=>r.charge_ms]]){
    const group=document.createElement('optgroup');
    group.label=label+' · '+entries.filter(filter).length;
    entries.forEach((r,i)=>{
      if(filter(r,i))group.append(new Option(time(i)+' – '+time(i+1)+'　窗口 '+(i+1),String(i)));
    });
    events.append(group);
  }
  function x(n){return n/total*width}
  function y(level){return (height-17)*(1-(level-30)/40)+2}
  function svg(tag,params,parent=chart){
    const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for(const k of Object.keys(params))node.setAttribute(k,params[k]);
    parent.append(node);
    return node;
  }
  let cursor,dot,future;
  function draw(){
    width=rail.clientWidth;height=rail.clientHeight;
    if(!width||!height)return;
    chart.replaceChildren();
    chart.setAttribute('viewBox','0 0 '+width+' '+height);
    const fill=svg('linearGradient',{id:'fade',x2:0,y2:1},svg('defs',{}));
    for(const [offset,alpha] of [[0,.28],[1,.02]])svg('stop',{offset,'stop-color':'#4ce7d9','stop-opacity':alpha},fill);
    for(let s=30;s<=70;s+=10)svg('path',{d:'M0 '+y(s)+'h'+width,stroke:'#284957'});
    let line='M0 '+y(entries[0].begin_pct);
    entries.forEach((r,i)=>line+='L'+x(i+1)+' '+y(r.end_pct));
    svg('path',{d:line+'V'+(height-10)+' H0Z',fill:'url(#fade)'});
    svg('path',{d:line,stroke:'#60f1de','stroke-width':1.8,'stroke-linejoin':'round',fill:'none'});
    entries.forEach((r,i)=>{
      svg('rect',{x:x(i),y:height-7,width:Math.max(.9,x(1)*.76),height:7,fill:r.result==='FAILED'?'#ffab70':'#51cabc'});
    });
    future=svg('rect',{y:0,height,fill:'#081621',opacity:.42});
    entries.forEach((r,i)=>{
      if(r.interrupted_ms)svg('circle',{cx:x(i+1),cy:y(r.end_pct),r:width<440?3:4,fill:'#ffad70'});
    });
    cursor=svg('line',{y1:0,y2:height,stroke:'#f4fffc','stroke-width':2});
    dot=svg('circle',{r:5,fill:'#06151c',stroke:'#f4fffc','stroke-width':2});
    caret();
  }
  function caret(){
    if(!cursor)return;
    const left=x(at+1);
    future.setAttribute('x',left);future.setAttribute('width',width-left);
    cursor.setAttribute('x1',left);cursor.setAttribute('x2',left);
    dot.setAttribute('cx',left);dot.setAttribute('cy',y(entries[at].end_pct));
  }
  const resize=new ResizeObserver(draw);resize.observe(rail);
  function feedback(){
    const r=entries[at];
    return '第 '+(at+1)+' 个窗口，结束于 '+time(at+1)+'，'+
      [stories[current][1],stories[current][2]].join('，')+'，末电量 '+r.end_pct.toFixed(1)+'%';
  }
  function report(){$('#announce').textContent=feedback()}
  function paint(index){
    at=Math.max(0,Math.min(total-1,index));
    const r=entries[at],c=cumulative[at],n=at+1,kind=pick(r,at,total);
    if(kind!==current){
      if(current)panels[current].setAttribute('aria-hidden','true');
      panels[kind].setAttribute('aria-hidden','false');
      current=kind;
    }
    $('#label').textContent='WINDOW '+String(n).padStart(3,'0')+' / '+total+'　·　'+stories[kind][0];
    $('#power').textContent=r.end_pct.toFixed(1);
    const sub=document.createElement('em');
    sub.textContent=' / '+n;
    $('#done').replaceChildren(String(c.success),sub);
    $('#meters').textContent=c.distance.toFixed(1);
    $('#status').textContent=status(r)+'　·　补能 '+c.charges+' 次　·　对账 '+c.confirmed+' 次';
    $('#time').textContent=time(n);
    $('#prev').disabled=at===0;
    $('#next').disabled=at===total-1;
    slider.value=String(n);
    slider.setAttribute('aria-valuetext',feedback());
    root.querySelectorAll('[data-index]').forEach(b=>b.setAttribute('aria-current',String(+b.dataset.index===at)));
    caret();
    changed(r);
    if(!playing)report();
  }
  function stop(){
    if(!playing)return;
    playing=false;clearTimeout(timer);timer=0;
    play.querySelector('span').textContent='播放';
    play.querySelector('path').setAttribute('d','M4 2L17 10 4 18Z');
    report();
  }
  function step(){
    clearTimeout(timer);
    if(!playing||document.hidden||at===total-1)return stop();
    const gap={fault:1250,train:2600,promote:1900,interrupt:1450,reconcile:980,both:980}[current]||450;
    timer=setTimeout(()=>{paint(at+1);step()},gap/Number($('#speed').value));
  }
  function seek(index){stop();paint(index)}
  function route(){
    const match=location.hash.match(/^#window-(\d{1,3})$/);
    const number=match?Number(match[1]):4;
    if(sheet.open)sheet.close();
    seek(number>=1&&number<=total?number-1:3);
  }
  function pointer(e){
    const rect=slider.getBoundingClientRect();
    const u=Math.min(1,Math.max(0,(e.clientX-rect.left)/rect.width));
    const i=Math.max(0,Math.ceil(u*total)-1);
    tip.hidden=false;
    tip.textContent='第 '+(i+1)+' 次 · '+time(i+1)+' · '+entries[i].end_pct.toFixed(1)+'%';
    tip.style.left=Math.min(rect.width-tip.offsetWidth/2,Math.max(tip.offsetWidth/2,u*rect.width))+'px';
    return i;
  }
  let drag=null;
  slider.addEventListener('pointerdown',e=>{
    if(!e.isPrimary||e.button!==0)return;
    e.preventDefault();slider.focus({preventScroll:true});
    drag=e.pointerId;slider.setPointerCapture(drag);seek(pointer(e));
  });
  slider.addEventListener('pointermove',e=>{
    if(e.pointerId===drag){seek(pointer(e));return}
    if(e.pointerType==='mouse'&&drag===null)pointer(e);
  });
  for(const name of ['pointercancel','pointerup','lostpointercapture','pointerleave']){
    slider.addEventListener(name,e=>{
      if(drag===e.pointerId&&name!=='pointerleave')drag=null;
      if(drag===null)tip.hidden=true;
    });
  }
  slider.addEventListener('input',()=>seek(Number(slider.value)-1));
  play.onclick=()=>{
    if(playing)return stop();
    if(at===total-1)paint(0);
    playing=true;
    play.querySelector('span').textContent='暂停';
    play.querySelector('path').setAttribute('d','M4 2h4v16H4zm8 0h4v16h-4z');
    step();
  };
  $('#prev').onclick=()=>seek(at-1);
  $('#next').onclick=()=>seek(at+1);
  $('#speed').onchange=()=>{if(playing)step()};
  events.onchange=()=>{if(events.value!=='')seek(+events.value);events.selectedIndex=0};
  root.querySelectorAll('[data-index]').forEach(b=>b.onclick=()=>seek(+b.dataset.index));
  $('#inspect').onclick=()=>{
    stop();
    const r=entries[at],c=cumulative[at],facts=$('#facts');
    $('#sheet-title').textContent='第 '+(at+1)+' 个窗口';
    facts.replaceChildren();
    const wait=1200000-r.active_ms-r.charge_ms-r.learning_ms-r.interrupted_ms;
    for(const [k,v] of [
      ['调度时段',time(at)+' – '+time(at+1)],['策略',status(r)],['抓放结果',r.result==='FAILED'?'抓持丢失':'独立核验通过'],
      ['动作回执',r.reconciled?'丢失后按原号对账':'正常'],['往返距离',r.distance_m.toFixed(3)+' m'],
      ['模拟电量',r.begin_pct.toFixed(2)+'% → '+r.end_pct.toFixed(2)+'%'],
      ['作业 / 练习',r.active_ms/1000+' s / '+r.learning_ms/1000+' s'],
      ['充电 / 中断',r.charge_ms/1000+' s / '+r.interrupted_ms/1000+' s'],
      ['其他等待',wait/1000+' s'],['累计补能 / 中断',c.charges+' 次 / '+c.breaks+' 次'],['累计对账',c.confirmed+' 次']]){
      const key=document.createElement('dt'),value=document.createElement('dd');
      key.textContent=k;value.textContent=v;facts.append(key,value);
    }
    sheet.showModal();
  };
  $('#dismiss').onclick=()=>sheet.close();
  window.addEventListener('hashchange',route);
  document.addEventListener('keydown',e=>{
    if(e.defaultPrevented||sheet.open||document.body.classList.contains('focus')||
       e.altKey||e.ctrlKey||e.metaKey||e.target.matches('input,select,canvas'))return;
    if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();seek(at+(e.key==='ArrowLeft'?-1:1))}
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()});
  window.addEventListener('pagehide',stop);
  route();
  return {stop};
}
