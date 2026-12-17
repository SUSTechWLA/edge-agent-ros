// SDD-133. A static, read-only projection of the field. No private scene parser.
import * as T from 'three';

const VERSION='f65a51e04a8e4a5403e73adb1c5b20d21c47ce61125e1113b5623cc33a016a89';
const tr=(key,vars,fallback)=>{const i=globalThis.EdgeI18N;return i?i.t(key,vars,fallback):(fallback===undefined?key:fallback)};
const i18nError=(key,vars)=>Object.assign(new Error(tr(key,vars)),{i18nKey:key,i18nVars:vars});
const labels={'nav.bin':'explore.phase.nav','core.bin':'explore.phase.core','rooms.bin':'explore.phase.rooms','trees.bin':'explore.phase.trees'};
const text=new TextDecoder('utf-8',{fatal:true});
const requireData=valid=>{if(!valid)throw i18nError('explore.error.data')};

async function fetchBytes(name,limit,digest,update){
  const r=await fetch('./'+name,{credentials:'omit',redirect:'error'});
  if(!r.ok)throw i18nError('explore.error.fetch',{name});
  const buffer=new Uint8Array(limit),reader=r.body.getReader();
  let size=0;
  while(true){
    const {done,value}=await reader.read();
    if(done)break;
    requireData(value.length<=limit-size);
    buffer.set(value,size);
    size+=value.length;
    update?.(value.length);
  }
  requireData(size===limit||name==='manifest.json');
  const raw=buffer.subarray(0,size);
  const hash=new Uint8Array(await crypto.subtle.digest('SHA-256',raw));
  requireData(Array.from(hash,n=>n.toString(16).padStart(2,'0')).join('')===digest);
  return raw;
}

async function decompress(bytes,length){
  const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  const reader=stream.getReader(),raw=new Uint8Array(length);
  let n=0;
  for(;;){
    const {done,value}=await reader.read();
    if(done)break;
    requireData(n+value.length<=length);
    raw.set(value,n);
    n+=value.length;
  }
  requireData(n===length);
  return raw;
}

// Plane-wise signed 24-bit deltas preserve the original triangle ordering.
function decode(a,start,count,stride,out,factor=1){
  const n=count*stride,scale=1/factor;
  requireData(start>=0 && start+3*n<=a.length);
  for(let j=0;j<stride;j++){
    let v=0;
    for(let i=j;i<n;i+=stride){
      const k=start+i;
      v+=(a[k]|a[k+n]<<8|a[k+n*2]<<16)<<8>>8;
      out[i]=v*scale;
    }
  }
  return new T.BufferAttribute(out,stride);
}

function normalized(a,start,count,stride){
  const n=count*stride,b=new Uint16Array(n);
  requireData(start>=0 && start+2*n<=a.length);
  for(let i=0;i<n;i++)b[i]=a[start+i]|a[start+n+i]<<8;
  return new T.BufferAttribute(b,stride,true);
}

async function texture(bytes){
  const url=URL.createObjectURL(new Blob([bytes],{type:'image/webp'}));
  try{
    const image=new Image();
    image.src=url;
    await image.decode();
    const map=new T.Texture(image);
    map.colorSpace=T.SRGBColorSpace;
    map.flipY=false;
    map.needsUpdate=true;
    return map;
  }finally{URL.revokeObjectURL(url)}
}

async function models(raw,root){
  const end=4+new DataView(raw.buffer).getUint32(0,true);
  const info=JSON.parse(text.decode(raw.subarray(4,end))),data=raw.subarray(end);
  const maps=[],materials=new Map();
  for(const {slots,offset,bytes} of info.images){
    const map=await texture(data.subarray(offset,offset+bytes));
    for(const slot of slots)maps[slot]=map;
  }
  for(const m of info.meshes){
    const g=new T.BufferGeometry(),key=m.material;
    g.setAttribute('position',decode(data,m.position,m.n,3,new Float32Array(m.n*3),m.factor));
    g.setIndex(decode(data,m.indices,m.count,1,m.n<65536?new Uint16Array(m.count):new Uint32Array(m.count)));
    if(m.color!==undefined)g.setAttribute('color',normalized(data,m.color,m.n,3));
    if(m.uv!==undefined)g.setAttribute('uv',normalized(data,m.uv,m.n,2));
    if(!materials.has(key)){
      requireData(key===0 || maps[key]);
      materials.set(key,new T.MeshBasicMaterial({
        side:T.DoubleSide,vertexColors:g.hasAttribute('color'),map:maps[key]||null,
        alphaTest:key>=7?.46:0
      }));
    }
    const mesh=new T.Mesh(g,materials.get(key));
    mesh.name=m.name;
    root.add(mesh);
  }
}

export async function loadExplore(onProgress=()=>{}){
  if(!globalThis.DecompressionStream||!globalThis.crypto?.subtle)
    throw i18nError('explore.error.browser');
  onProgress(0,'explore.phase.verify');
  const manifest=JSON.parse(text.decode(await fetchBytes('manifest.json',4096,VERSION)));
  requireData(manifest.schema==='edge.explore.v1');
  const files=manifest.files,root=new T.Group();
  let bytes=0,done=0;
  const total=Object.values(files).reduce((n,f)=>n+f.bytes,0);
  // Download independently. Only one uncompressed geometry buffer is held at a time.
  const tasks=Object.keys(labels).map(async name=>{
    const f=files[name];
    try{
      const compressed=await fetchBytes(name,f.bytes,f.sha256,n=>{
        bytes+=n;
        onProgress(.8*bytes/total+.05*done,labels[name]);
      });
      return {name,compressed};
    }catch(error){return {name,error}}
  });
  let nav;
  for(const task of tasks){
    const {name,error,compressed}=await task;
    if(error)throw error;
    const raw=await decompress(compressed,files[name].rawBytes);
    if(name==='nav.bin')nav=JSON.parse(text.decode(raw));
    else await models(raw,root);
    done++;
    onProgress(.8*bytes/total+.05*done,labels[name]);
  }
  requireData(root.children.length===344 && Object.keys(nav.rooms).length===34 &&
    Object.keys(nav.floors).length===78);
  return {root,nav,manifest};
}


// Reuse the same integrity checks for the independent SDD-137 observer.
export {VERSION,fetchBytes,decompress,models};
