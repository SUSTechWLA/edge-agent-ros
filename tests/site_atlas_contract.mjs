// SDD-141. Public evidence checks are independent of the interactive canvas.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {gunzipSync} from 'node:zlib';
import {createContext, runInContext} from 'node:vm';

const base = new URL('../docs/site/atlas/',import.meta.url);
const read = file => readFileSync(new URL(file,base));
const hash = data => createHash('sha256').update(data).digest('hex');
const site = read('atlas.js').toString();
const packages = JSON.parse(site.match(/^const packages=(.*);$/m)[1]);
const sites = JSON.parse(site.match(/^const sites=(.*);$/m)[1]);
const atlasDict = (() => {
  const window = {};
  runInContext(read('atlas.i18n.js').toString(), createContext({window}));
  return window.EDGE_I18N_DICT || {};
})();
const source = read('../explore/nav.bin');
const nav = JSON.parse(gunzipSync(source));
const indoors = Object.fromEntries(Object.entries(nav.rooms).map(([k,v])=>[k+'_1',v.walk]));
for(const [key,v] of Object.entries(nav.floors)) indoors[key] = v.walk;

test('113 map options use the same building names and level counts as Explore',()=>{
  assert.equal(Object.keys(sites).length,34);
  assert.equal(Object.keys(indoors).length,112);
  assert.deepEqual(Object.keys(sites).sort(),Object.keys(nav.rooms).sort());
  for(const [name,levels] of Object.entries(sites)){
    const entry = atlasDict['atlas.site.' + name.toLowerCase()];
    assert.ok(Array.isArray(entry) && entry.length === 2, 'atlas.site.' + name.toLowerCase() + ' missing from atlas.i18n.js');
    assert.equal(entry[0], nav.rooms[name].style.label);
    assert.equal(levels, nav.rooms[name].levels);
    for(let i=1;i<=levels;i++)assert.ok(indoors[name+'_'+i]);
  }
  const html = read('index.html').toString();
  assert.match(html,/Content-Security-Policy.*default-src 'none'.*connect-src 'self'.*script-src 'self'.*style-src 'self'/);
  for(const link of ['../missions/index.html','../explore/index.html','atlas.css','atlas.js']){
    assert.ok(html.includes('"'+link+'"'));
    assert.ok(read(link).length);
  }
  assert.doesNotMatch(html+site+read('atlas.css'),/https?:|unsafe-inline|unsafe-eval|innerHTML|\son\w+=["']/i);
});

function checkSurvey(area,row,first,history,sparse){
  const {w,h,metrics,step} = row;
  assert.deepEqual(area.shape,[h-2,w-2]);
  assert.equal(history.length,metrics.scans);
  assert.equal(sparse.length,history.length);
  const mask = Buffer.from(area.data,'base64');
  const added = new Uint32Array(history.length);
  let total=0,observed=0;
  for(let y=0;y<h;y++)for(let x=0;x<w;x++){
    const i=(y-1)*(w-2)+x-1;
    const free=x>0&&x<w-1&&y>0&&y<h-1&&Boolean((mask[i>>3]>>(i&7))&1);
    if(free)total++;
    const stamp=first[y*w+x];
    if(!stamp)continue;
    if(stamp<2||stamp>history.length*2+1||free===Boolean(stamp&1))throw Error('first observation disagrees with source mask');
    if(free)added[(stamp>>1)-1]++;
  }
  assert.equal(total,metrics.cells);
  let pos=history[0][0],distance=0,returning=false;
  for(const [t,[to,via,walk,back,seen]] of history.entries()){
    assert.equal(via[0],pos);
    assert.equal(via.at(-1),to);
    assert.ok(!returning||back);
    returning=back;
    assert.ok(walk>=distance&&(walk-distance)*step<=2);
    for(const next of via.slice(1)){
      const horizontal=Math.floor(pos/w)===Math.floor(next/w);
      assert.ok(horizontal||pos%w===next%w);
      const delta=Math.sign(next-pos)*(horizontal?1:w);
      for(;pos!==next;){
        pos+=delta;
        distance++;
        const stamp=first[pos];
        if(!stamp||stamp&1||stamp>t*2)throw Error('movement through blocked or not yet seen cell');
      }
    }
    assert.equal(pos,to);
    assert.equal(distance,walk);
    observed+=added[t];
    assert.equal(observed,seen);
    assert.equal(sparse[t].length,120);
    for(const hit of sparse[t]){
      if(hit===null)continue;
      const stamp=first[pos+hit];
      if(!(stamp&1)||stamp>2*t+3)throw Error('range end does not agree with occupancy history');
    }
  }
  assert.equal(pos,history[0][0]);
  assert.equal(observed,metrics.reachable);
}

function checkRoutes({w,step,metrics},first,{paths,obstacle}){
  assert.equal(paths.length,metrics.segments);
  assert.equal(paths.filter(p=>p[1]).length,metrics.reuse);
  assert.equal(obstacle.cut_reason,'navigation.unreachable');
  assert.equal(obstacle.restored,true);
  assert.equal(obstacle.bypass,true);
  assert.ok(obstacle.alternative.length>1);
  let previous=paths[0][0][0],distance=0;
  for(const [points,recalled] of paths){
    assert.equal(typeof recalled,'boolean');
    assert.deepEqual(points[0],previous);
    for(const p of points){
      const stamp=first[Math.round(p[1])*w+Math.round(p[0])];
      assert.ok(stamp&&!(stamp&1));
      distance+=Math.hypot(p[0]-previous[0],p[1]-previous[1])*step;
      previous=p;
    }
  }
  assert.deepEqual(previous,paths[0][0][0]);
  assert.ok(Math.abs(distance-metrics.roamM)<1e-5);
}

for(const [name,areas,expected,mb] of [
  ['indoor',indoors,[63745,19663997,0,3408,1701],11],
  ['outdoor',{outdoor:nav.world},[14569,12259990,78421,158,32],3]
]){
  test(name+' observations, survey, return, ROAM, blockage and recovery',()=>{
    const pack=read(name+'.bin');
    assert.deepEqual(packages[name],{size:pack.length,sha256:hash(pack)});
    assert.ok(pack.length<mb*1024*1024);
    const end=4+pack.readUInt32LE(0);
    const table=JSON.parse(pack.subarray(4,end));
    assert.equal(table.schema,'edge.atlas.web.v1');
    assert.equal(table.nav,hash(source));
    assert.deepEqual(Object.keys(table.rows).sort(),Object.keys(areas).sort());
    let cursor=end;
    function unpack([offset,size,raw]){
      assert.equal(end+offset,cursor);
      cursor+=size;
      const bytes=gunzipSync(pack.subarray(cursor-size,cursor),{maxOutputLength:36*1024*1024});
      assert.equal(bytes.length,raw);
      return bytes;
    }
    const totals=[0,0,0,0,0];
    for(const [key,row] of Object.entries(table.rows)){
      const bytes=unpack(row.first);
      assert.equal(bytes.length,2*row.w*row.h);
      const first=new Uint16Array(bytes.buffer,bytes.byteOffset,bytes.length/2);
      const events=JSON.parse(unpack(row.events));
      assert.deepEqual(Object.keys(events).sort(),['history','obstacle','paths','sparse']);
      assert.equal(row.step,name==='outdoor'?.1:.05);
      checkSurvey(areas[key],row,first,events.history,events.sparse);
      checkRoutes(row,first,events);
      const {scans,reachable,cells,segments,reuse}=row.metrics;
      [scans,reachable,cells-reachable,segments,reuse].forEach((v,i)=>totals[i]+=v);
    }
    assert.equal(cursor,pack.length);
    assert.deepEqual(totals,expected);
  });
}
