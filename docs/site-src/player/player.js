import {createRover} from './rover.js';
import {timeline} from './timeline.js';
import empty from './empty.webp';
import carry from './loaded.webp';
const $=s=>document.querySelector(s);
const stage=$('#stage'),canvas=$('canvas'),poster=$('#poster');
const reduced=matchMedia('(prefers-reduced-motion:reduce)');
const lite=matchMedia('(max-width:860px)').matches||navigator.connection?.saveData||
    navigator.hardwareConcurrency<=4||navigator.deviceMemory<=4;
let loaded=false,rover=null,spinning=false,expanded=false,wire=false,focused=false;
let inView=true,exited=false,initial=true;
function setSpin(value){
  spinning=value;
  $('#spin').setAttribute('aria-pressed',String(spinning));
  $('#spin').title=spinning?'暂停自动旋转':'开始自动旋转';
  rover?.spin(spinning);
}
function sync(){
  rover?.suspend(document.hidden||exited||!inView||$('dialog').open);
}
function updatePayload(record){
  const next=record.result==='SUCCEEDED';
  if(next===loaded&&!initial)return;
  loaded=next;initial=false;
  poster.src=loaded?carry:empty;
  if(rover)rover.payload(loaded);
}
function fallback(){
  setSpin(false);
  if(rover){rover.dispose();rover=null}
  document.body.dataset.mode='still';
  canvas.hidden=true;poster.hidden=false;
  $('#hints').textContent='静态示意 · 时间轴可独立回放';
}
const player=timeline($('main'),JSON.parse($('#records').textContent),updatePayload);
function init(){
  try {
    rover=createRover(canvas,{lite,onInteract:()=>setSpin(false),onError:fallback});
    if(!rover)return fallback();
    rover.payload(loaded);
    canvas.hidden=false;poster.hidden=true;
    document.body.dataset.mode='interactive';
    $('#hints').textContent='拖动旋转 · 滚轮或双指缩放\n轮臂与点阵为示意';
    if(!lite&&!reduced.matches&&!document.hidden)setSpin(true);
    sync();
  } catch {fallback()}
}
function large(value){
  if(focused===value)return;
  focused=value;
  if(focused)player.stop();
  for(const other of document.querySelectorAll('header,.panel,.tape,footer,.skip'))other.inert=value;
  document.body.classList.toggle('focus',value);
  $('#focus').textContent=focused?'退出':'放大';
  $('#focus').setAttribute('aria-label',focused?'退出模型全屏':'放大模型至全屏');
  $('#focus').setAttribute('aria-pressed',String(value));
  $('#focus').focus({preventScroll:true});
}
$('#focus').setAttribute('aria-label','放大模型至全屏');
$('#focus').onclick=()=>large(!focused);
$('#wire').onclick=()=>{
  wire=!wire;
  $('#wire').setAttribute('aria-pressed',String(wire));
  rover?.wire(wire);
};
$('#expand').onclick=()=>{
  expanded=!expanded;
  $('#expand').setAttribute('aria-pressed',String(expanded));
  rover?.expand(expanded,reduced.matches);
};
$('#top').onclick=()=>rover?.top();
$('#spin').onclick=()=>setSpin(!spinning);
$('#home').onclick=()=>{
  setSpin(false);expanded=wire=false;
  for(const button of [$('#wire'),$('#expand')])button.setAttribute('aria-pressed','false');
  rover?.reset();
};
canvas.addEventListener('keydown',e=>{
  if(!rover||e.altKey||e.ctrlKey||e.metaKey)return;
  const key={
    ArrowLeft:()=>rover.rotate(-.16,0),ArrowRight:()=>rover.rotate(.16,0),
    ArrowDown:()=>rover.rotate(0,-.12),ArrowUp:()=>rover.rotate(0,.12),
    '+':()=>rover.zoom(1.12),'=':()=>rover.zoom(1.12),'-':()=>rover.zoom(.89),
    Home:()=>$('#home').click()
  }[e.key];
  if(key){e.preventDefault();key()}
});
document.addEventListener('keydown',e=>{if(focused&&e.key==='Escape')large(false)});
document.addEventListener('visibilitychange',sync);
window.addEventListener('pagehide',e=>{
  exited=true;sync();
  if(!e.persisted)rover?.dispose();
});
window.addEventListener('pageshow',()=>{exited=false;sync()});
reduced.addEventListener('change',e=>{if(e.matches)setSpin(false)});
$('dialog').addEventListener('close',sync);
$('#inspect').addEventListener('click',sync);
canvas.addEventListener('webglcontextlost',fallback);
if('IntersectionObserver' in window)new IntersectionObserver(([entry])=>{
  inView=entry.isIntersecting;sync();
}).observe(stage);
init();
