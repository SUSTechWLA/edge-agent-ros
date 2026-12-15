// SDD-133. No DOM, GL renderer or robot fixtures required for a visitor's route.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {gunzipSync} from 'node:zlib';
import {planRoute} from '../docs/site-src/explore/route.js';

function grid(...rows) {
  const w=rows[0].length;
  const bits=Buffer.alloc(Math.ceil(w*rows.length/8));
  [...rows.join('')].forEach((cell,i)=>{if(cell==='.')bits[i>>3]|=1<<(i&7)});
  return {start:[0,0],origin:[0,0],walk:{shape:[rows.length,w],data:bits.toString('base64')}};
}

test('SDD-133 click snaps to a cell, respects walls and retains only useful turns',()=>{
  const floor=grid('.#..','.#..','....');
  // The centre wall requires four extra vertical steps.
  assert.deepEqual(planRoute(floor,.143,.005),{
    line:[[0,0],[0,.1],[.15,.1],[.15,0]],distance:.35
  });
  assert.deepEqual(planRoute(floor,0,0),{line:[[0,0]],distance:0});
  assert.deepEqual(planRoute(floor,0,.091),{line:[[0,0],[0,.1]],distance:.1});
});

test('SDD-133 no corner cutting, row wrapping, invalid target or malformed mask',()=>{
  assert.equal(planRoute(grid('.#','#.'),.05,.05),null);
  const boundary=grid('..','.#','.#');
  boundary.start=[.05,0];
  assert.equal(planRoute(boundary,0,.05).distance,.1);
  const floor=grid('.#.','.#.','.#.');
  for(const target of [[.1,0],[.05,0],[-.1,0],[.15,0],[0,-1],[0,.2],
      [NaN,0],[0,Infinity],['0',0],[null,0],[.1],[]])
    assert.equal(planRoute(floor,...target),null);
  for(const r of [null,{}, {...floor,start:[.05,0]},
      {...floor,walk:{...floor.walk,data:'!!!!'}}, {...floor,walk:{...floor.walk,data:'AA=='}},
      {...floor,walk:{...floor.walk,shape:[5000,5000]}}])
    assert.equal(planRoute(r,0,.1),null);
});

test('SDD-133 every 3 × 3 mask agrees with an independent shortest-distance oracle',()=>{
  for(let mask=0; mask<512; mask++){
    const open=i=>Boolean(mask&(1<<i));
    const point=i=>[i%3, Math.floor(i/3)];
    const text=Array.from({length:9},(_,i)=>open(i)?'.':'#').join('');
    const room=grid(...text.match(/.../g));
    const dist=Array.from({length:9},(_,i)=>Array.from({length:9},(_,j)=>{
      const [a,b]=point(i), [x,y]=point(j), d=Math.abs(a-x)+Math.abs(b-y);
      return open(i) && open(j) && d<=1 ? d : Infinity;
    }));
    // Floyd–Warshall uses no route planner helpers or tie-breaking logic.
    for(let k=0;k<9;k++)for(let i=0;i<9;i++)for(let j=0;j<9;j++)
      dist[i][j]=Math.min(dist[i][j],dist[i][k]+dist[k][j]);
    for(let i=0;i<9;i++){
      room.start=point(i).map(c=>c/20);
      for(let j=0;j<9;j++){
        const r=planRoute(room,...point(j).map(c=>c/20));
        const expected=Number.isFinite(dist[i][j])?dist[i][j]/20:null;
        assert.equal(r?.distance??null,expected,text+' '+i+' → '+j);
      }
    }
  }
});

test('SDD-133 every floor reaches its default visit and a second point without leaving the mask',()=>{
  const src=new URL('../docs/site/explore/nav.bin',import.meta.url);
  const {rooms,floors}=JSON.parse(gunzipSync(readFileSync(src)));
  const all=Object.entries({...rooms,...floors});
  assert.equal(all.length,112);
  for(const [id,r] of all){
    const [rows,cols]=r.walk.shape, data=Buffer.from(r.walk.data,'base64');
    const cell=point=>point.map((v,i)=>Math.round((v-r.origin[i])*20));
    const check=(col,row)=>{
      const k=row*cols+col;
      assert(col>=0&&col<cols&&row>=0&&row<rows&&(data[k>>3]&(1<<(k&7))),id);
    };
    for(const target of [undefined,r.line[1]]){
      const result=target?planRoute(r,...target):planRoute(r);
      assert.ok(result,id);
      const points=result.line.map(cell);
      assert.deepEqual(points[0],cell(r.start),id);
      assert.deepEqual(points.at(-1),cell(target||r.line.at(-1)),id);
      let steps=0;
      check(...points[0]);
      for(let j=1;j<points.length;j++){
        let [x,y]=points[j-1];
        const [u,v]=points[j];
        assert((x===u)!==(y===v),id);
        while(x!==u||y!==v){
          x+=Math.sign(u-x); y+=Math.sign(v-y);
          check(x,y);
          steps++;
        }
      }
      assert.equal(result.distance,steps/20,id);
    }
  }
});


import {corrections,sills} from '../docs/site-src/explore/reference.js';

test('SDD-133 approved routes and 32 threshold caps remain registered to the walk grids',()=>{
  const src=new URL('../docs/site/explore/nav.bin',import.meta.url);
  const {rooms,floors}=JSON.parse(gunzipSync(readFileSync(src)));
  assert.deepEqual(Object.keys(corrections).sort(),['East_2','East_3','G5_1','NE1_1']);
  assert.equal(sills.length,128);
  const doors=Object.values(rooms).map(r=>r.door.center);
  const covered=new Set();
  for(let i=0;i<sills.length;i+=4){
    const corners=sills.slice(i,i+4);
    const mean=j=>corners.reduce((s,v)=>s+v[j]/4,0);
    const index=doors.findIndex(([x,y])=>Math.hypot(x-mean(0),y-mean(1))<.002);
    assert.notEqual(index,-1);
    covered.add(index);
    assert(Math.abs(mean(2)-Object.values(rooms)[index].base-.002)<.0001);
  }
  assert.equal(covered.size,32);
  let distance=0;
  for(const [name,r] of Object.entries({...rooms,...floors})){
    const id=name.includes('_')?name:name+'_1', line=corrections[id]||r.line;
    const [rows,cols]=r.walk.shape,data=Buffer.from(r.walk.data,'base64');
    const [x0,y0]=r.origin;
    assert(Math.hypot(line[0][0]-r.start[0],line[0][1]-r.start[1])<.04,id);
    for(let j=1;j<line.length;j++){
      const [x,y]=line[j-1],[dx,dy]=[line[j][0]-x,line[j][1]-y];
      const d=Math.hypot(dx,dy),steps=Math.ceil(d/.025);
      distance+=d;
      for(let i=0;i<=steps;i++){
        const col=Math.round((x+dx*i/steps-x0)*20),row=Math.round((y+dy*i/steps-y0)*20);
        const k=row*cols+col;
        assert(col>=0&&col<cols&&row>=0&&row<rows&&(data[k>>3]&(1<<(k&7))),id);
      }
    }
  }
  assert.equal(distance.toFixed(1),'3772.6');
});
