// SDD-133. Procedural fit-out for the simulated interiors. No network fonts or images.
import * as T from 'three';
import {RoundedBoxGeometry} from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
const ink=0x182a31,alloy=0x87949b,ivory=0xf1eee4,brass=0xe6af55;
const color=h=>new T.Color(typeof h==='string'?'#'+h:h);
const tr=key=>{const i=globalThis.EdgeI18N;return i?i.t(key):key};
const dataKey=value=>{let hash=2166136261;for(let i=0;i<value.length;i++){hash^=value.charCodeAt(i);hash=Math.imul(hash,16777619)}return 'explore.data.'+(hash>>>0).toString(36)};
const tData=value=>{const i=globalThis.EdgeI18N;return i?i.t(dataKey(value),null,value):value};
const plates=new Set();
export function refreshPlates(){for(const p of plates){p.draw();p.tex.needsUpdate=true}}
if(typeof document!=='undefined')document.addEventListener('edge:langchange',refreshPlates);
export function plate(text,sub,base,em,wide=512,height=112){
  const c=document.createElement('canvas');c.width=wide;c.height=height;
  const g=c.getContext('2d');
  const draw=()=>{
    const label=typeof text==='function'?text():text,detail=typeof sub==='function'?sub():sub;
    g.clearRect(0,0,wide,height);
    g.fillStyle='#'+base;g.fillRect(0,0,wide,height);
    g.fillStyle='#'+em;g.fillRect(0,0,wide*.013,height);
    g.textBaseline='middle';
    g.font='bold '+Math.floor(height*.4)+'px "Microsoft YaHei",sans-serif';
    g.fillStyle='#fcfaf4';g.fillText(label,height*.28,height*.37,wide-.5*height);
    g.font='600 '+Math.floor(height*.195)+'px Consolas,"Microsoft YaHei",sans-serif';
    g.fillStyle='#'+em;g.fillText(detail,height*.3,height*.78,wide-.5*height);
  };
  draw();
  const tex=new T.CanvasTexture(c);tex.colorSpace=T.SRGBColorSpace;tex.anisotropy=8;
  plates.add({draw,tex});
  return new T.MeshBasicMaterial({map:tex});
}
export function plaque(group,width,height,x,y,z,material){
  const m=new T.Mesh(new T.PlaneGeometry(width,height),material);
  m.position.set(x,y,z);group.add(m);return m;
}

// Shared soft contact shadow, baked in memory once. Transparent decals are
// visual only and cannot influence plan picking or the navigable raster.
const shadeSize=32,shadeBytes=new Uint8Array(shadeSize*shadeSize*4);
for(let i=0;i<shadeSize*shadeSize;i++){
  const x=Math.max(0,Math.abs((i%shadeSize+.5)/shadeSize-.5)-.28);
  const y=Math.max(0,Math.abs((Math.floor(i/shadeSize)+.5)/shadeSize-.5)-.28);
  shadeBytes[i*4+3]=Math.round(72*Math.exp(-98*(x*x+y*y)));
}
const shadeMap=new T.DataTexture(shadeBytes,shadeSize,shadeSize);
shadeMap.minFilter=shadeMap.magFilter=T.LinearFilter;shadeMap.needsUpdate=true;
const geometries={
  shadow:new T.PlaneGeometry(1,1).rotateX(-Math.PI/2),
  cup:new T.CylinderGeometry(.50,.41,1,10),leaf:new T.OctahedronGeometry(.5),
  block:new T.BoxGeometry(1,1,1),soft:new RoundedBoxGeometry(1,1,1,2,.1),
  tube:new T.CylinderGeometry(.5,.5,1,28),ball:new T.SphereGeometry(.5,24,16),
  pot:new T.CylinderGeometry(.50,.39,1,24),ring:new T.TorusGeometry(.44,.06,8,36)
};
const finishes={
  shadow:new T.MeshBasicMaterial({map:shadeMap,transparent:true,depthWrite:false}),
  paint:new T.MeshStandardMaterial({roughness:.6}),
  metal:new T.MeshStandardMaterial({roughness:.32,metalness:.74}),
  lit:new T.MeshBasicMaterial()
};
function batch(root){
  const bins=new Map();
  let frame=null;
  const localTo=m=>{frame=m;};
  function add(kind,x,y,z,w,h,d,c,a=0,b=0,r=0,finish='paint'){
    const id=kind+'/'+finish;
    if(!bins.has(id))bins.set(id,[]);
    const mat=new T.Matrix4().makeRotationFromEuler(new T.Euler(a,b,r));
    mat.scale(new T.Vector3(w,h,d));mat.setPosition(x,y,z);
    if(frame)mat.premultiply(frame);
    bins.get(id).push([mat,color(c)]);
  }
  const flush=()=>{
    for(const [id,instances] of bins){
      const [kind,finish]=id.split('/');
      const m=new T.InstancedMesh(geometries[kind],finishes[finish],instances.length);
      instances.forEach(([mat,c],i)=>{m.setMatrixAt(i,mat);m.setColorAt(i,c)});
      m.castShadow=m.receiveShadow=kind!=='shadow';root.add(m);
    }
    bins.clear();
  };
  const shadow=(x,y,z,w,d)=>add('shadow',x,y,z,w,1,d,0xffffff,0,0,0,'shadow');
  return {localTo,shadow,leaf:add.bind(null,'leaf'),cup:add.bind(null,'cup'),box:add.bind(null,'block'),b:add.bind(null,'soft'),c:add.bind(null,'tube'),
    ring:add.bind(null,'ring'),pot:add.bind(null,'pot'),ball:add.bind(null,'ball'),flush};
}
// Dress only the tops of existing furniture, never the aisle or any walking cell.
// One instance batch per primitive per floor. No per-table materials or textures.
export function dressTables(mesh,tables,style){
  if(!tables.length)return;
  const {box,cup,leaf,shadow,localTo,flush}=batch(mesh);
  const accent=style.accent;
  const journal=(x,z,yaw)=>{
    box(x,.013,z,.206,.026,.283,accent,0,yaw);
    box(x,.033,z,.188,.014,.267,ivory,0,-yaw);
    box(x,.041,z,.147,.003,.119,0x326178,0,-yaw);
  };
  const coffee=(x,z)=>{
    shadow(x,.001,z,.255,.255);
    cup(x,.008,z,.15,.016,.15,ink);
    cup(x,.071,z,.102,.112,.102,ivory);
    cup(x,.127,z,.087,.002,.087,0x562d1b);
  };
  const plant=(x,z)=>{
    shadow(x,.001,z,.33,.33);
    cup(x,.098,z,.182,.196,.182,ivory);
    cup(x,.196,z,.17,.003,.17,0x50382a);
    for(let i=0;i<12;i++){
      const a=i*2.4,tilt=(i%4)*.33;
      const h=.31-(i%4)*.018;
      leaf(x+Math.sin(a)*.081,.19+h*.4,z+Math.cos(a)*.081,.084,h,.069,
        [0x436c4e,0x70a875,0x365d57][i%3],0,a,tilt);
    }
  };
  for(const {x,y,z,yaw,kind,floor} of tables){
    localTo(new T.Matrix4().makeRotationY(yaw).setPosition(x,y,z));
    const ground=floor-y+.008;
    if(kind==='meeting'){
      shadow(0,ground,0,3.71,1.85);
      for(const x of [-.77,0,.77])for(const z of [-.9,.9])shadow(x,ground,z,.8,.79);
      journal(-.68,-.25,-.18);journal(.41,.25,.07);plant(0,0);
      coffee(.95,.19);coffee(-.95,-.1);
      box(-.28,.015,.31,.34,.03,.23,ink);
      box(-.28,.139,.165,.34,.25,.018,alloy,-.23);
    }else if(kind==='studio'){
      shadow(0,ground,0,2.31,1.1);shadow(0,ground,.75,.83,.78);
      box(0,.015,.145,.49,.03,.16,ink);
      for(let i=0;i<4;i++)box(0,.032,.1+i*.03,.45,.006,.022,alloy);
      box(.332,.014,.135,.064,.028,.105,ivory);
      plant(.57,-.175);journal(-.53,.084,.12);coffee(-.63,-.22);
    }else{
      shadow(0,ground,0,1.57,1.04);
      for(const side of [1,-1]){
        shadow(side*1.43,ground,0,1.4,3.79);
        box(side*1.55,.217,.74*side,.143,.394,.392,ivory,0,.08,-side*.25);
      }
      journal(-.245,.118,.23);coffee(.214,.172);plant(.22,-.18);
    }
  }
  flush();
}
function glow(group,x,y,z,size){
  const mat=new T.MeshBasicMaterial({color:0x99e4e5});
  const led=new T.Mesh(new T.BoxGeometry(size,.021,.007),mat);
  led.position.set(x,y,z);group.add(led);return led;
}

export function fixture(key,item){
  // Coordinates on the unit are right/up/front. The usable footprint fits the raster envelope.
  const root=new T.Group(),s=item.style;
  root.name='station_'+key;
  const [e,n]=item.xy;
  root.position.set(e,item.base+.004,-n);
  root.rotation.y=Math.atan2(-item.look[0],item.look[1]);root.scale.setScalar(item.scale);
  const {box,b,c,pot,ball,ring,shadow,flush}=batch(root);
  shadow(0,.006,0,3.17,1.34);
  const tone=s.accent,oak=s.timber,wall=s.plaster,unit=s.unit,pi=Math.PI;
  const has=list=>list.split(' ').includes(unit);
  const metal=(...args)=>c(...args,0,0,0,'metal');
  const lamp=(...args)=>box(...args,0,0,0,'lit');
  const skirting=has('parts parcel lockers archive found laundry workshop water print fabric')?ink:oak;
  const keyHue=(i)=>[tone,wall,0xc66e43,0x457d87,brass,0x7d99a6][i%6];
  // Recessed plinth, reveal, three different casework profiles, canopy and task lighting.
  b(0,.059,-.02,2.22,.115,.65,ink);
  box(0,.418,-.02,2.355,.665,.70,skirting);
  if(has('info coffee ticket health bakery volunteer firstaid hotel study')){
    for(let i=-30;i<=30;i++)box(i*.037,.418,.339,.021,.62,.028,oak);
  }else{
    const count=has('parcel parts lockers print workshop')?6:3;
    for(let j=0;j<count;j++){
      const width=2.30/count,x=width*(j+.5)-1.15;
      for(let i=0;i<2;i++){
        b(x,.253+i*.326,.34,width-.014,.313,.035,i?skirting:wall);
        b(x,.363+i*.326,.366,.17,.017,.025,ink);
      }
    }
  }
  box(0,.762,-.01,2.42,.04,.79,ink);
  b(0,.808,-.01,2.45,.065,.82,has('workshop parts cycle')?alloy:wall);
  box(0,1.51,-.353,2.36,1.58,.082,has('art trophy music photo broadcast orbit')?ink:oak);
  for(const side of [-1,1]){
    box(1.185*side,1.54,-.164,.053,1.59,.47,ink);
    lamp(1.154*side,1.442,-.11,.009,1.145,.024,0xffdb9b);
  }
  box(0,2.316,-.117,2.455,.075,.625,ink);
  lamp(0,2.272,.12,2.22,.015,.052,0xffedce);
  plaque(root,2.30,.345,0,2.104,-.29,plate(()=>key+'   '+tData(s.label),()=>unit.toUpperCase()+'   /   '+tData(s.task),'14212a',tone));
  const indicator=glow(root,0,.755,.393,2.25);
  let moving=null;
  function label(t,sub,x,y,z,w,h){
    return plaque(root,w,h,x,y,z,plate(t,sub,'1a3038','7de7d6',384,160));
  }
  function plant(x,y,z,k){
    pot(x,y+.11*k,z,.28*k,.22*k,.28*k,ivory);
    c(x,y+.22*k,z,.235*k,.016,.235*k,0x534235);
    for(let i=0;i<11;i++){
      const a=i*2.4,rad=.12*k*(i%3+1)/3;
      ball(x+Math.sin(a)*rad,y+(.34+.045*(i%3))*k,z+Math.cos(a)*rad,.079*k,.38*k,.142*k,[0x276045,0x548658,0x739c67][i%3],0,a,(i%4-2)*.39);
    }
  }
  function screen(x,y,w=.65){
    b(x,y,-.048,w,.43,.061,ink);c(x,y-.283,-.08,.032,.17,.032,alloy);
    b(x,y-.372,-.08,.234,.018,.174,ink);
    return label(()=>tData(s.task),'XLE   •   '+key,x,y,-.015,w*.94,.38);
  }
  function shelf(y){box(0,y,-.086,2.29,.032,.446,skirting);lamp(0,y-.017,.089,2.19,.012,.019,0xffeac0)}
  function bookRow(x,y,n){
    for(let j=0;j<n;j++){
      const h=.19+.024*((j*5)%6),u=x+j*.057;
      b(u,y+h*.5,-.068,.051,h,.216,keyHue(j));box(u,y+.055,.041,.041,.022,.003,ivory);
    }
  }
  function bottle(x,y,z,col,k=1){
    c(x,y+.112*k,z,.10*k,.225*k,.10*k,col);
    c(x,y+.238*k,z,.05*k,.055*k,.05*k,alloy);
    c(x,y+.265*k,z,.058*k,.026*k,.058*k,ink);
    c(x,y+.116*k,z,.102*k,.069*k,.102*k,ivory);
  }
  function camera(x,y,z,col){
    b(x,y+.095,z,.32,.19,.162,col);
    b(x-.094,y+.125,z+.068,.085,.167,.117,ink);
    c(x+.032,y+.09,z+.12,.155,.18,.155,ink,pi/2);
    c(x+.032,y+.09,z+.211,.13,.018,.13,alloy,pi/2);
    c(x+.032,y+.09,z+.223,.109,.011,.109,0x162732,pi/2);
    b(x-.085,y+.209,z,.056,.045,.042,alloy);
  }
  function caseBox(x,y,z,k,col){
    b(x,y+.133*k,z,.48*k,.26*k,.26*k,col);
    b(x,y+.214*k,z,.49*k,.024*k,.27*k,ink);
    for(const q of [-1,1])box(x+q*.158*k,y+.19*k,z+.138*k,.053*k,.083*k,.016*k,alloy);
    b(x,y+.273*k,z,.13*k,.031*k,.033*k,ink);
  }
  if(key==='E1'||key==='W1'){
    // A5-031 is staged in the east copy room. The receiving desk has a scan
    // tray and a matching reference, not a second copy of the same package.
    if(key==='E1'){
      b(-.608,1.026,-.016,.793,.369,.513,ivory);
      b(-.608,1.223,-.02,.809,.077,.529,ink);
      b(-.608,1.296,-.064,.755,.088,.441,alloy);
      b(-.608,1.361,-.09,.584,.046,.327,ivory);
      box(-.621,1.126,.247,.54,.107,.027,ink);
      box(-.621,1.105,.309,.422,.026,.164,ivory);
      for(let i=0;i<3;i++)box(-.608,.913+.052*i,.246,.68,.011,.016,alloy);
      lamp(-.281,1.137,.248,.038,.021,.018,0x6ee3bd);
      box(.422,.857,.015,.965,.031,.51,ink);
      b(.422,1.036,.021,.83,.319,.419,0xeb732b);
      box(.422,1.195,.019,.872,.037,.44,0xf99831);
      for(const side of [-1,1]){
        box(.422+side*.312,1.036,.233,.042,.32,.009,0x592e24);
        box(.422+side*.312,1.215,.02,.042,.006,.44,0x592e24);
      }
      label('A5-031','E1    ›    W1',.422,1.043,.238,.481,.189);
      label(()=>tr('explore.venue.e1.load'),'A5-031    /    EAST',.43,1.59,-.282,1.03,.319);
    }else{
      b(-.496,1.328,-.114,1.034,.604,.066,ink);
      label('A5-031',()=>tr('explore.venue.w1.receive'),-.496,1.328,-.077,.966,.536);
      b(-.496,.927,-.102,.087,.176,.085,alloy);
      box(-.496,.852,.171,.612,.021,.191,ink);
      for(let j=0;j<4;j++)box(-.496,.865,.104+j*.04,.563,.005,.03,alloy);
      b(.557,.884,.027,.931,.082,.541,alloy);
      box(.557,.925,.028,.797,.007,.446,ink);
      for(const sign of [-1,1])b(.557+sign*.411,1.082,-.128,.074,.407,.132,ink);
      b(.557,1.305,-.128,.894,.088,.14,ink);
      lamp(.557,1.271,-.044,.731,.016,.015,0xf69139);
      label(()=>tr('explore.venue.w1.verify'),'A5-031    /    WEST',.55,1.648,-.282,.887,.283);
    }
  }else if(has('books study fabric')){
    for(const y of [1.179,1.55])shelf(y);
    if(unit==='fabric'){
      for(let i=-5;i<=5;i++)for(let j=0;j<2;j++){
        c(i*.184,1.279+j*.37,-.06,.167,.38,.167,keyHue(i+6+j),pi/2);
        c(i*.184,1.279+j*.37,.135,.047,.01,.047,ivory,pi/2);
      }
    }else{bookRow(-1.07,1.197,37);bookRow(-1.07,1.57,unit==='books'?38:21)}
    bookRow(-1,.844,11);plant(.9,.84,.0,.74);
    for(let j=0;j<4;j++)b(.26,.86+j*.042,.17,.29,.039,.19,keyHue(j),0,.2*j);
  }else if(has('coffee bakery water')){
    if(unit==='coffee'){
      b(-.5,1.091,-.02,.8,.5,.41,ink);b(-.5,1.316,.09,.79,.14,.30,alloy);
      for(let j=-1;j<2;j++){
        c(-.5+j*.238,1.19,.17,.06,.12,.06,brass);
        pot(-.5+j*.238,.936,.18,.13,.16,.13,ivory);
        ring(-.427+j*.238,.948,.18,.082,.08,.083,ivory);
      }
      for(let j=0;j<3;j++)c(j*.22+.19,1.04,-.03,.18,.40,.18,keyHue(j));
    }else if(unit==='water'){
      for(const q of [-1,1]){
        b(q*.572,1.07,.05,.48,.45,.36,ivory);
        c(q*.572,1.57,0,.369,.52,.369,0x447aab);c(q*.572,1.82,0,.334,.04,.334,0x89badd);
        for(let i=0;i<3;i++)c(q*.572,1.4+i*.13,0,.378,.019,.378,0x96c5da);
        b(q*.572,1.11,.234,.13,.1,.08,ink);
      }
    }else{
      for(const y of [.86,1.2,1.54]){
        shelf(y);
        for(let i=-3;i<=3;i++){
          ball(i*.298,y+.095,.02,.25,.164,.23,i%2?0xde9654:0xca742c);
          for(let j=-1;j<=1;j++)b(i*.298+.055*j,y+.17,.024,.023,.008,.097,0xffcd85,0,.19);
        }
      }
    }
    plant(.97,.84,.065,.74);
  }else if(has('cycle sport athletics trophy orbit')){
    if(unit==='trophy'||unit==='athletics'){
      for(let i=-2;i<=2;i++){
        const x=.438*i,h=.61-.08*Math.abs(i),metallic=i%2?alloy:brass;
        b(x,.913,-.046,.254,.14,.252,ink);metal(x,1.035,-.046,.108,.16,.108,metallic);
        pot(x,1.087+h/2,-.046,.30,h,.30,metallic,0,0,0,'metal');
        for(const q of [-1,1])ring(x+q*.14,1.017+h,-.046,.135,.236,.18,metallic,0,0,0,'metal');
        box(x,.93,.084,.14,.06,.008,metallic);
      }
    }else if(unit==='cycle'){
      for(let i=-1;i<=1;i++){
        ring(i*.72,1.35,.028,.71,.71,.71,ink);
        ring(i*.72,1.35,.028,.619,.619,.619,alloy);
        for(let j=0;j<9;j++)box(i*.72,1.35,.028,.54,.006,.008,alloy,0,0,j*pi/9);
        c(i*.72,1.35,.028,.087,.11,.087,tone,pi/2);
      }
    }else if(unit==='orbit'){
      ball(0,1.33,-.04,.43,.43,.43,brass);
      for(let i=-2;i<3;i++){ring(0,1.33,-.026,1.8,.66,.14,ivory,0,0,i*.39);
        ball(.78*Math.cos(i*.39),1.33+.303*Math.sin(i*.39),.024,.106,.106,.106,keyHue(i+3))}
    }else{
      for(let i=-3;i<=3;i++){
        const x=i*.307;
        ring(x,1.55,0,.294,.389,.322,keyHue(i+3));
        for(let j=-3;j<=3;j++)box(x+j*.027,1.55,0,.004,.19,.006,ivory);
        b(x,1.178,0,.032,.439,.035,ink);
      }
    }
  }else if(has('photo broadcast music meeting')){
    if(unit==='photo'){
      shelf(1.38);
      for(let i=-2;i<=2;i++){camera(i*.426,1.4,0,i%2?ink:alloy);c(i*.425,1.008,.02,.19,.32,.19,ink);c(i*.425,1.1,.02,.2,.034,.2,alloy)}
    }else{
      for(const q of [-1,1]){
        b(.925*q,1.253,-.08,.361,.81,.256,ink);
        for(let j=0;j<2;j++){
          c(.925*q,1.078+.337*j,.064,.294,.049,.294,alloy,pi/2);
          c(.925*q,1.078+.337*j,.095,.228,.025,.228,0x1e2329,pi/2);
          c(.925*q,1.078+.337*j,.12,.084,.027,.084,j?tone:brass,pi/2);
        }
      }
      if(unit==='music'){
        for(let j=-9;j<=9;j++){
          b(j*.072,.909,.008,.068,.107,.38,ivory);
          if(Math.abs(j%7)!==3)b(j*.072+.032,.983,-.047,.04,.078,.22,ink);
        }
        for(let j=0;j<16;j++)lamp(j*.078-.59,1.36,-.302,.05,.083+.06*(j%5),.02,keyHue(j));
      }else{
        screen(0,1.326,1.28);
        for(let i=0;i<9;i++)for(let j=0;j<3;j++)b(i*.125-.5,.85,j*.057+.112,.107,.022,.04,keyHue(j));
      }
    }
  }else if(has('botanic firstaid health volunteer')){
    if(unit==='botanic'){
      shelf(1.37);
      for(let i=-3;i<=3;i++){
        plant(i*.319,.84,.14,.76+(i%2)*.07);plant(i*.306,1.386,-.05,.75);
      }
    }else{
      const clr=unit==='firstaid'?0xc83832:tone;
      b(-.56,1.34,-.197,.935,.886,.155,ivory);
      if(unit==='volunteer'){
        for(let i=-1;i<2;i++){b(-.56+i*.252,1.34,-.083,.216,.35,.045,keyHue(i+2));ball(-.56+i*.252,1.616,-.083,.16,.16,.16,ink)}
      }else{
        box(-.56,1.34,-.105,.53,.16,.027,clr);
        box(-.56,1.34,-.098,.16,.53,.027,clr);
      }
      shelf(1.411);
      for(let i=0;i<5;i++)bottle(i*.182+.18,1.426,.009,i%2?clr:alloy);
      caseBox(.373,.849,.02,1.2,clr);plant(.98,.84,.049,.76);
    }
  }else if(has('lockers parcel ticket found laundry')){
    if(unit==='laundry'){
      for(let i=-1;i<=1;i++){
        b(i*.733,1.31,0,.697,.9,.59,ivory);
        c(i*.733,1.23,.302,.48,.04,.48,alloy,pi/2);c(i*.733,1.23,.329,.39,.037,.39,ink,pi/2);
        b(i*.733-.1,1.621,.312,.343,.104,.058,tone);
      }
    }else{
      const n=unit==='ticket'?4:unit==='parcel'?5:7;
      for(let i=0;i<n;i++)for(let j=0;j<3;j++){
        const w=2.23/n,x=(i+.5)*w-1.115,u=.999+.339*j;
        b(x,u,-.035,w-.011,.326,.462,(i+j)%3?ivory:tone);
        b(x+w*.27,u,.207,.039,.088,.016,ink);
        box(x-w*.23,u+.09,.201,.092,.04,.008,alloy);
      }
    }
  }else if(has('parts print workshop design timing')){
    if(unit==='print'||unit==='design'){
      for(const s of [-1,1]){
        b(s*.51,.91,.01,.873,.13,.52,ink);
        for(const u of [-1,1])box(s*.51+.37*u,1.35,0,.04,.806,.384,ink);
        box(s*.51,1.705,0,.77,.085,.406,tone);
        box(s*.51,1.553,0,.752,.033,.055,alloy);
        b(s*.51,1.479,0,.19,.142,.129,ink);
        if(unit==='print'){
          for(let j=0;j<10;j++)box(s*.51,.996+j*.039,0,.332-j*.012,.038,.279,
            j%3?tone:brass,0,s*j*.105);
        }
        else for(let j=-2;j<=2;j++)b(s*.51+.116*j,1.141,0,.103,.2+j*.05,.235,keyHue(3+j));
      }
    }else if(unit==='timing'){
      for(let i=-1;i<=1;i++)caseBox(i*.681,.846,.047,1.21,i?ink:0xf6802d);
      label('00 : 00 . 00','TIMING    /    READY',0,1.597,-.289,1.56,.409);
    }else{
      for(let i=-6;i<7;i++){
        const x=.161*i;metal(x,1.433,-.221,.03,.44,.03,alloy);
        ring(x,1.666,-.221,.101,.093,.158,alloy);
        b(x,1.188,-.221,.069,.21,.052,keyHue(i+7));
      }
      for(let i=-2;i<=2;i++)b(i*.43,.945,.09,.397,.189,.29,keyHue(i+4));
    }
  }else if(unit==='art'){
    for(let i=-2;i<3;i++){
      const u=i*.413;
      box(u,1.36,-.23,.39,.94,.142,ivory);
      ball(u,1.45,-.127,.34,.41,.06,keyHue(i+2));
      box(u,1.23,-.107,.104,.445,.044,keyHue(i+3),0,0,.27*i);
    }
  }else{
    screen(0,1.237,.761);plant(-.868,.842,0,1.45);
    if(unit==='hotel'||unit==='business'){
      c(.702,.894,.131,.219,.09,.219,ink);
      ball(.702,.974,.131,.207,.161,.207,brass);metal(.702,1.054,.131,.044,.076,.044,brass);
      for(let j=0;j<4;j++)b(-.366,.857+j*.028,.195,.19,.024,.157,ivory);
    }else{
      for(let i=0;i<4;i++)b(.689+i*.088,1.078,.037,.067,.449,.20,keyHue(i));
      if(unit==='directory')for(let i=-3;i<4;i++)box(i*.172,1.676,-.275,.142,.21,.043,keyHue(i+5));
    }
  }
  flush();
  // A visible acknowledgement changes the illuminated status and the physical access hatch.
  moving=new T.Mesh(new RoundedBoxGeometry(.445,.123,.057,2,.01),new T.MeshStandardMaterial({color:ink}));
  moving.position.set(-.112,.575,.362);moving.castShadow=true;root.add(moving);
  const tab=plaque(moving,.392,.093,0,0,.03,plate('ID  /  '+key,'EXHIBIT','152731',tone,256,72));
  const strip=new T.Mesh(new T.BoxGeometry(2.22,.04,.035),new T.MeshBasicMaterial({color:0x65ffd8}));
  strip.position.set(0,2.258,.136);root.add(strip);
  let state=false;
  function toggle(on){
    strip.visible=state=on;indicator.material.color.set(on?0x69ffb1:0xffbd59);
    tab.material.color.set(on?0xaaffbb:0xffffff);
  }
  toggle(false);
  return {root,toggle,update(dt){moving.position.z+=((state ? .421 : .362)-moving.position.z)*(1-Math.exp(-12*dt))}};
}

export function entrance(root,id,info){
  const {door:d,style:s}=info;
  const group=new T.Group();
  group.name='entry_'+id;
  group.position.set(d.center[0],d.base,-d.center[1]);
  group.rotation.y=Math.atan2(d.outward[0],-d.outward[1]);root.add(group);
  for(const q of [-1,1]){
    const sign=plaque(group,d.width*.79,.296,0,d.height+.15,.48*q,
      plate(()=>id+'   '+tData(s.label),(q===1?'ENTRANCE  /  ':'EXIT  /  ')+s.unit.toUpperCase(),'112732',s.accent));
    sign.rotation.y=q===1?0:Math.PI;
  }
  const {b,box,flush}=batch(group);
  for(const q of [-1,1]){
    b(0,d.height+.15,.446*q,d.width*.81,.318,.049,ink);
    box(q*(d.width*.5+.055),d.height*.5,.033,.078,d.height,.17,s.accent);
  }
  flush();
  return group;
}

// Visitor-operated sliding doors. Opening is a normalized animation parameter.
export function slidingDoor(gate,info){
  const {width,height}=info.door,half=width/2;
  const lamp=new T.MeshBasicMaterial({color:0xfdae55});
  const glass=new T.MeshStandardMaterial({
    color:0x82bac5,transparent:true,opacity:.27,roughness:.17,
    metalness:.15,depthWrite:false,side:T.DoubleSide
  });
  const wings=[-1,1].map(q=>{
    const leaf=new T.Group();gate.add(leaf);
    const pane=new T.Mesh(new T.PlaneGeometry(half-.08,height-.13),glass);
    pane.position.y=height/2;leaf.add(pane);
    const {box,flush}=batch(leaf);
    for(const edge of [-1,1])box(edge*(half-.046)/2,height/2,0,.046,height,.064,ink);
    for(const y of [.044,.965,height-.044])box(0,y,0,half,.088,.072,ink);
    for(const y of [1.302,1.234])box(0,y,0,half-.048,.028,.032,info.style.accent);
    for(let j=-7;j<=7;j++)box(j*half/16,1.37,0,.047,.016,.033,ink);
    flush();
    const led=new T.Mesh(new T.BoxGeometry(.31,.061,.079),lamp);
    led.position.set(-q*(half/2-.244),.965,0);leaf.add(led);
    const sign=plate('AUTO   /   '+info.door.key,'SLIDING DOOR','152b35','b2dfce',256,96);
    for(const face of [-1,1]){
      const tag=plaque(leaf,.55,.19,0,1.108,.022*face,sign);
      tag.rotation.y=face===1?0:Math.PI;
    }
    return {leaf,q};
  });
  const draw=value=>{
    for(const {leaf,q} of wings)leaf.position.x=q*(half/2+value*(half-.05));
    lamp.color.set(value===1?0x47fed1:value>0?0x72defe:0xffad38);
  };
  draw(0);
  return draw;
}
