// SDD-133. Run after npm ci --prefix docs/site-src with Playwright available.
'use strict';
const fs=require('node:fs');
const {createRequire}=require('node:module');
const source=createRequire(require.resolve('../docs/site-src/package.json'));
const esbuild=source('esbuild');
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
(async()=>{
  const bundle=esbuild.buildSync({
    stdin:{
      resolveDir:process.cwd()+'/docs/site-src/explore',
      contents:`
        import * as T from 'three';
        import {createWalk} from './walk.js';
        window.setup=nav=>{
          const scene=new T.Scene();
          window.active=k=>scene.getObjectByName('station_'+k)?.visible;
          return createWalk(nav,scene);
        };`
    },bundle:true,write:false,platform:'browser'
  }).outputFiles[0].text;
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||undefined,headless:true});
  try{
    const page=await browser.newPage({locale:'zh-CN',timezoneId:'Asia/Shanghai'});
    await page.addScriptTag({content:bundle});
    const nav=fs.readFileSync('docs/site/explore/nav.bin');
    const result=await page.evaluate(async raw=>{
      const blob=new Blob([Uint8Array.from(atob(raw),c=>c.charCodeAt(0))]);
      const nav=await new Response(blob.stream().pipeThrough(new DecompressionStream('gzip'))).json();
      const start=performance.now();
      const walk=window.setup(nav);
      const stats={floors:0,spawn:0,entries:0,exits:0,closed:0,autoClose:0,exhibits:0,interactions:0,steps:0,upperClicks:0,errors:[]};
      const check=(test,reason)=>{if(!test)throw Error(reason)};
      const near=(p,a)=>Math.hypot(p.x-a[0],p.y-a[1])<.0001;
      const to=(p,a)=>{
        const x=p.x,y=p.y;
        const n=Math.ceil(Math.hypot(a[0]-p.x,a[1]-p.y)*6);
        for(let i=1;i<=n;i++) {
          p=walk.move(p,(a[0]-x)/n,(a[1]-y)/n);
          walk.update(.05,p);stats.steps++;
        }
        check(near(p,a),'move '+JSON.stringify([x,y,a,p]));
        return p;
      };
      for(const [k,r] of Object.entries(nav.rooms)){
        for(let n=1;n<=r.levels;n++){
          try{
            const g=n===1?r:nav.floors[k+"_"+n];
            let p=walk.spawn(k,'lobby',n);stats.spawn++;
            check(p.key===k&&p.level===n&&Number.isFinite(p.yaw),'spawn');
            check(Math.abs(p.z-r.heights[n-1][0])<.002,'z');
            check(walk.at(k,n,p.x,p.y)?.key===k,'valid at');
            check(walk.at(k,n,10000,0)===null,'invalid at');
            check(walk.at(k,n,NaN,p.y)===null,'nan');
            if(n===1){
              const d=r.door;
              p=walk.spawn(k,'outside');
              check(p.key===null,'outside');
              walk.show('walk',k,1,p);
              check(window.active(k),'station missing');
              if(['E1','W1'].includes(k)){
                p=walk.move(p,-8*d.outward[0],-8*d.outward[1]);
                check(p.key===null&&walk.action(p)?.kind==='door','door did not block');
                stats.closed++;
                walk.interact(p);
                for(let i=0;i<25;i++)walk.update(.05,p);
                check(walk.action(p)?.active,'no open');
              }
              p=to(p,d.center);
              if(['E1','W1'].includes(k)){
                check(walk.interact(p).disabled,'door may close through visitor');
                walk.update(2,p);
                check(walk.action(p)?.active,'door did not stay open');
              }
              p=to(p,r.start);
              check(p.key===k,'entry');
              stats.entries++;
            }else{
              walk.show('walk',k,n,p);
              check(!window.active(k),'ground-floor station leaked');
              check(walk.at(k,n,...g.line.at(-1))?.key===k,'upper click');
              if(k==='E4'&&n===9){
                const visible=walk.move(p,Math.cos(p.yaw)*1.5,Math.sin(p.yaw)*1.5);
                check(Math.hypot(visible.x-p.x,visible.y-p.y)>1.2,'initial view blocked');
              }
              stats.upperClicks++;
            }
            for(const a of g.line)p=to(p,a);
            stats.floors++;
            if(n===1){
              p=to(p,r.pad);
              check(walk.at(k,1,...r.xy)===null,'occupied booth');
              const exhibit=walk.spawn(k,'exhibit');
              check(walk.action(exhibit)?.kind==='exhibit','booth');
              check(walk.interact(p).active,'light on');
              walk.update(1,p);
              check(!walk.interact(p).active,'light off');
              stats.exhibits++;stats.interactions+=2;
              for(const a of [...g.line].reverse())p=to(p,a);
              if(['E1','W1'].includes(k)){
                check(!walk.action(p)?.active,'auto close');
                stats.autoClose++;
                walk.interact(p);
                for(let i=0;i<25;i++)walk.update(.05,p);
              }
              const d=r.door;
              p=to(p,d.center);
              p=to(p,d.center.map((v,i)=>v+d.outward[i]*1.05));
              check(p.key===null,'exit');stats.exits++;
            }
          }catch(e){stats.errors.push([k,n,e.message])}
        }
      }
      stats.ms=performance.now()-start;
      return stats;
    },nav.toString('base64'));
    console.log(JSON.stringify(result));
    assert.deepEqual(result.errors,[]);
    for(const key of ['spawn','floors'])assert.equal(result[key],112,key);
    for(const key of ['entries','exits','exhibits'])assert.equal(result[key],34,key);
    for(const key of ['closed','autoClose'])assert.equal(result[key],2,key);
    assert.equal(result.upperClicks,78);
    assert.equal(result.interactions,68);
  } finally {await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
