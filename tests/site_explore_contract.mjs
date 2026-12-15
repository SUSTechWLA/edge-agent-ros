/** SDD-133 AC-1–3. Offline checks of the published derivatives, independent of Three.js. */
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {gunzipSync} from 'node:zlib';

const root = new URL('../docs/site/explore/', import.meta.url);
const read = name => readFileSync(new URL(name, root));
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const manifest = JSON.parse(read('manifest.json'));
const only = (obj, fields) => assert.deepEqual(Object.keys(obj).sort(), fields.split(' ').sort());
const rawMiB = {'core.bin':36, 'rooms.bin':10, 'trees.bin':56, 'nav.bin':22};

function unpack(name, bytes = read(name)) {
  const meta = manifest.files[name];
  only(meta, 'sha256 bytes rawBytes');
  assert.equal(bytes.length, meta.bytes, name);
  assert.equal(digest(bytes), meta.sha256, 'Changed package: '+name);
  // Gzip headers carry no export time, original filename or comments.
  assert.equal(bytes.subarray(0,8).toString('hex'), '1f8b080000000000');
  const raw = gunzipSync(bytes, {maxOutputLength:rawMiB[name]*1024*1024});
  assert.equal(raw.length, meta.rawBytes);
  return raw;
}

test('SDD-133 version, same-origin loader, static fallback and corruption rejection', () => {
  const page = read('index.html').toString(), script = read('explore.js').toString();
  assert.match(page, /<script\b[^>]*src="explore\.js"/i);
  assert.match(page, /<img\b[^>]*src="poster\.webp"/i);
  assert.match(page, /<a\b[^>]*href="\.\.\/index\.html"/i);
  assert.match(page, /室内.{0,12}(?:补建|模拟)/);
  const csp = page.match(/http-equiv="Content-Security-Policy" content="([^"]+)"/i)[1].split(';').map(s=>s.trim());
  for (const directive of ["default-src 'self'", "connect-src 'self'", "script-src 'self'", "object-src 'none'", "base-uri 'none'"])
    assert(csp.includes(directive), directive);
  assert.equal(manifest.schema,'edge.explore.v1');
  assert.equal(manifest.source,'SDD-130');
  assert.equal(manifest.buildings,34);
  assert.equal(manifest.floors,112);
  only(manifest,'schema source buildings floors files');
  assert.deepEqual(Object.keys(manifest.files).sort(),Object.keys(rawMiB).sort());
  assert(script.includes(digest(read('manifest.json'))), 'Rebuild after changing the map');
  assert(script.includes('manifest.json'));
  for(const name of Object.keys(rawMiB)) assert(script.includes(name),name);
  checkImage(read('poster.webp'));
  const corrupt=read('rooms.bin');
  corrupt[corrupt.length-1]^=1;
  assert.throws(()=>unpack('rooms.bin',corrupt), /Changed package/);
  assert.throws(()=>unpack('rooms.bin',corrupt.subarray(1)), /rooms\.bin/);
});

// Exclude extra texture payloads such as EXIF, XMP or embedded profiles.
function checkImage(buf) {
  assert.equal(buf.toString('ascii',0,4),'RIFF');
  assert.equal(buf.toString('ascii',8,12),'WEBP');
  assert.equal(buf.readUInt32LE(4)+8,buf.length);
  const parts=[];
  let i=12;
  while (i<buf.length) {
    parts.push(buf.toString('ascii',i,i+4));
    const len=buf.readUInt32LE(i+4);
    i+=8+len+(len&1);
  }
  assert.equal(i,buf.length);
  assert.match(parts.join(''), /^(?:VP8X(?:ALPH)?)?VP8[ L]$/);
}

function meshes(name, triangles, slots) {
  const raw=unpack(name);
  const end=4+raw.readUInt32LE(0);
  const info=JSON.parse(raw.subarray(4,end));
  only(info,'meshes images');
  assert.deepEqual(info.images.flatMap(img=>img.slots),slots);
  const payload=raw.subarray(end);
  let next=0, count=0;
  for(const m of info.meshes){
    const colored=m.material===0||m.material>=7;
    only(m,'name n count material factor position indices'+(colored?' color':'')+(m.material?' uv':''));
    assert(m.material===0||slots.includes(m.material));
    assert.equal(m.factor,name==='trees.bin'?250:4000);
    assert(Number.isInteger(m.n)&&m.n>0&&Number.isInteger(m.count)&&m.count>0&&m.count%3===0);
    assert.equal(m.position,next);
    next+=9*m.n;
    assert.equal(m.indices,next);
    next+=3*m.count;
    if(colored){assert.equal(m.color,next);next+=6*m.n}
    if(m.material){assert.equal(m.uv,next);next+=4*m.n}
    assert(next<=payload.length);
    count+=m.count/3;
    // Accumulate signed 24-bit index deltas before any GPU integer narrowing.
    let vertex=0;
    for(let i=0;i<m.count;i++){
      const j=m.indices+i;
      vertex+=(payload[j]|payload[j+m.count]<<8|payload[j+2*m.count]<<16)<<8>>8;
      if(vertex<0||vertex>=m.n)assert.fail('Bad triangle in '+m.name);
    }
  }
  assert.equal(count,triangles);
  for(const im of info.images){
    only(im,'slots offset bytes');
    assert.equal(im.offset,next);
    checkImage(payload.subarray(next,next+im.bytes));
    next+=im.bytes;
  }
  assert.equal(next,payload.length,'Unaccounted bytes: '+name);
  const names=new Set(info.meshes.map(m=>m.name));
  assert.equal(names.size,info.meshes.length);
  return names;
}

test('SDD-133 full exterior, foliage and paired room and ceiling mesh on every floor',()=>{
  const core=meshes('core.bin',1691497,[1,2,3,4,5,6]);
  const inside=meshes('rooms.bin',506681,[]);
  assert.deepEqual(meshes('trees.bin',1936885,[7,8]),new Set(['trees','bushes','sprouts','foliage']));
  const {rooms}=JSON.parse(unpack('nav.bin'));
  const expected=new Set(['ground_00','ground_01','ground_02','ground_10','ground_11','ground_12',
    'plinth','border','sports','gate','streets','buildings','arcade','pavingArcade']);
  const floors=new Set();
  for(const [key,room] of Object.entries(rooms)){
    for(const part of ['shell','trim','paving'])expected.add(part+key);
    for(let i=1;i<=room.levels;i++){
      floors.add('rooms'+key+'_'+i);
      floors.add('lid'+key+'_'+i+'Cap');
    }
  }
  assert.deepEqual(core,expected);
  assert.deepEqual(inside,floors);
  assert.equal(inside.size,2*manifest.floors);
});

// Each floor has a local walk mask. These are viewing routes, not navigation guarantees.
function checkWalk(id,{origin,walk,start,line}) {
  only(walk,'shape data');
  const [h,w]=walk.shape, bits=Buffer.from(walk.data,'base64');
  assert(walk.shape.length===2 && [h,w].every(v=>Number.isInteger(v)&&v>0) && h*w<=2_000_000,id);
  assert.equal(bits.length,Math.ceil(w*h/8));
  assert(line.length>=2,id);
  assert.deepEqual(start,line[0],id);
  for(let i=1;i<line.length;i++){
    const [a,b]=line[i-1], [x,y]=line[i];
    const n=Math.max(1,Math.ceil(Math.hypot(x-a,y-b)/.025));
    assert(Number.isFinite(n)&&n<=20000,id);
    for(let j=0;j<=n;j++){
      const col=Math.round((a+(x-a)*j/n-origin[0])/.05);
      const row=Math.round((b+(y-b)*j/n-origin[1])/.05);
      const k=row*w+col;
      if(col<0||col>=w||row<0||row>=h||!(bits[k>>3]&(1<<(k&7))))assert.fail('Blocked visit: '+id);
    }
  }
  // Independently flood the entire mask, removing reachable cells on enqueue.
  // No disconnected island may be advertised as available to a visitor.
  const queue=new Uint32Array(h*w);
  let end=0;
  function enqueue(i) {
    const bit=1<<(i&7);
    if(!(bits[i>>3]&bit))return;
    bits[i>>3]&=~bit;
    queue[end++]=i;
  }
  const [x,y]=start.map((v,i)=>Math.round((v-origin[i])/.05));
  enqueue(y*w+x);
  for(let head=0;head<end;head++){
    const i=queue[head];
    if(i%w>0)enqueue(i-1);
    if(i%w<w-1)enqueue(i+1);
    if(i>=w)enqueue(i-w);
    if(i<w*(h-1))enqueue(i+w);
  }
  assert(end>0 && bits.every(byte=>byte===0),'Disconnected grid: '+id);
  return end;
}

test('SDD-133 all 34 ground entrances and 78 upper visits have matching masks and heights',()=>{
  const nav=JSON.parse(unpack('nav.bin'));
  only(nav,'world rooms floors');
  const {world,rooms,floors}=nav;
  only(world,'shape data height origin step');
  assert.deepEqual(world.shape,[4261,3841]);
  assert.equal(world.step,.1);
  assert.equal(Buffer.from(world.data,'base64').length,Math.ceil(4261*3841/8));
  assert.equal(Buffer.from(world.height,'base64').length,2131*1921*2);
  assert.equal(Object.keys(rooms).length,manifest.buildings);
  assert.equal(Object.keys(floors).length,manifest.floors-manifest.buildings);
  for(const attr of ['label','style'])assert.equal(new Set(Object.values(rooms).map(r=>r.style[attr])).size,34);
  let reachable=0;
  for(const [key,r] of Object.entries(rooms)){
    only(r,'xy look pad scale origin start line length walk base door style levels ring heights link component');
    only(r.door,'key center outward base width height apron clear');
    only(r.style,'label task style timber accent plaster finish unit');
    assert.equal(r.door.key,key);
    assert(r.door.clear&&r.link,key);
    assert.equal(r.heights.length,r.levels,key);
    for(let level=1;level<=r.levels;level++){
      const id=key+'_'+level, visit=level===1?r:floors[id];
      assert(visit,id);
      if(level>1)only(visit,'origin start line base walk');
      assert.equal(visit.base,r.heights[level-1][0],id);
      reachable+=checkWalk(id,visit);
    }
  }
  assert.equal(reachable,19_663_997);
});


test('SDD-133 geometry and contact summary describes the published manifest',()=>{
  const report=JSON.parse(readFileSync(new URL('../../evidence/sdd133/coverage.json',root)));
  const {geometry:g,probe:p}=report;
  assert.equal(report.sha256.manifest,digest(read('manifest.json')));
  assert.equal(manifest.buildings,g.entries);
  assert.equal(manifest.floors,g.floors);
  assert.equal(p.blocked_routes,manifest.floors);
  assert.equal(p.reference_contacts,0);
  assert.equal(g.eligible_by_radius.tilt,g.floors+g.entries);
  const required=g.radius_m.tilt+g.pitch_m.sample_max/2;
  assert(g.min_static_clearance_m>required);
  assert.deepEqual(Object.keys(g.original_rejections),Object.keys(g.revised));
  for(const key of Object.keys(g.revised)){
    assert(g.original_rejections[key]<required);
    assert(g.revised[key]>=g.min_static_clearance_m);
  }
  assert.equal(report.physics.overlay.collidable,false);
  assert.equal(report.physics.door.unrelated_gate_closed,true);
});
