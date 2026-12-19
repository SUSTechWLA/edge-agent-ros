// Optional release artwork. Run from the public checkout with Playwright and sharp available.
const { chromium } = require('playwright');
const sharp = require('sharp');
const path = require('node:path');
const fs = require('node:fs');

const art = path.resolve(__dirname, '../assets/showcase');
const site = path.resolve(__dirname, '../site');
const logo = fs.readFileSync(path.join(site, 'xiaochi.svg')).toString('base64');
const page = `<!doctype html><meta charset="UTF-8">
<style>
*{margin:0;box-sizing:border-box} body{background:#061119;color:#f0faff;overflow:hidden;
  font-family:Arial,sans-serif;width:100vw;height:100vh;
  background-image:radial-gradient(ellipse 50% 130% at 76% 50%,#15444d 0%,#0a222c 57%,#061219 95%)}
body:before{content:'';position:absolute;inset:0;
  background:linear-gradient(#8edee114 1px,transparent 1px),linear-gradient(90deg,#8edee114 1px,transparent 1px);
  background-size:48px 48px;background-position:center;mask-image:linear-gradient(80deg,transparent,#000)}
main{position:absolute;top:50%;left:5.6%;transform:translateY(-50%);z-index:1}
h1{font:bold 100px/1.04 "Microsoft YaHei",sans-serif;letter-spacing:1px;margin:20px 0 22px -5px}
b{color:#79f7d8;font-family:Arial,sans-serif;letter-spacing:-5px}
aside,footer{font:bold 16px/1.4 Consolas,monospace;letter-spacing:2.9px;color:#82f5dc;display:flex;align-items:center;gap:15px}
aside img{width:42px;height:42px}
p{font:500 25px/1.48 "Segoe UI",Arial;color:#cbdee8;letter-spacing:-.28px}
footer{position:absolute;right:3.3%;top:5.6%;font-size:13px;letter-spacing:2px;color:#abccda}
footer:before{content:'';height:8px;width:8px;background:#ffaa65;border-radius:100%}
canvas{position:absolute;right:-4.5%;top:0;height:100%;width:61%}
</style>
<main>
<aside><img src="data:image/svg+xml;base64,${logo}" alt="">EMBODIED AUTONOMY</aside>
<h1>远行<br><b>Trek</b></h1>
<p>Plan with language.<br>Verify every action.</p>
</main>
<canvas></canvas><footer>XLeRobot &nbsp;/&nbsp; MID-360 + RGB &nbsp;/&nbsp; RGB-D GIMBAL</footer>`;

async function generate() {
  const browser = await chromium.launch({
    channel:process.env.BROWSER_CHANNEL || undefined,headless:true,
    args:['--enable-unsafe-swiftshader','--use-angle=swiftshader']
  });
  try {
    fs.mkdirSync(art,{recursive:true});
    const width=1280,height=504, frames=[];
    const tab=await browser.newPage();
    async function setup(h) {
      await tab.setViewportSize({width,height:h});
      await tab.setContent(page);
      await tab.addScriptTag({path:path.join(site,'robot.js')});
      await tab.evaluate(()=>{
        window.model=window.EdgeModel.createRover(document.querySelector('canvas'),{capture:true});
      });
    }
    async function frame(t) {
      await tab.evaluate(t=>{
        const a=2*Math.PI*t;
        model.reset();
        model.rotate(.52*Math.sin(a),.09*(1-Math.cos(a)));
        model.zoom(1.01);
        model.poster();
      },t);
      return tab.screenshot();
    }
    if (!process.argv.includes('--branding-only')) await renderRig();
    async function renderRig() {
      // Render the technical views from exactly the same geometry, one canvas at a time.
      const views=[];
      for(const grasp of [false,true]){
        await setup(740);
        views.push(await tab.evaluate(grasp=>{
          const canvas=document.querySelector('canvas');
          canvas.style.width='720px';
          model.dispose();
          const rig=EdgeModel.createRover(canvas,{capture:true});
          rig.lidar(true,true);
          if(grasp)rig.grasp(true,true);
          rig.zoom(.89);
          const shot=rig.poster();
          rig.dispose();
          return shot;
        },grasp));
      }
      await tab.setViewportSize({width:1440,height:790});
      await tab.setContent(`<!doctype html><meta charset="UTF-8"><style>
        *{box-sizing:border-box;margin:0}
        body{display:flex;background:#07151e;color:#ebfafd;font:23px "Segoe UI","Microsoft Yahei",sans-serif}
        section{width:720px;padding:36px 46px;position:relative;height:790px;overflow:hidden;
          background:radial-gradient(ellipse at 50% 42%,#183e4c,transparent 68%)}
        section+section{border-left:1px solid #305362}
        b{font:600 16px Consolas,monospace;letter-spacing:2px;color:#7ef7dc}
        h2{margin-top:9px;font-size:32px;font-weight:600}
        img{display:block;position:absolute;left:0;top:-10px;mask-image:linear-gradient(#000 86%,transparent 94%),linear-gradient(90deg,transparent 14%,#000 17% 83%,transparent 86%);mask-composite:intersect}
        p{position:absolute;left:46px;bottom:34px;color:#c1d9e0;font-size:21px;line-height:1.62}
        </style>
        <section><b>01 &nbsp; / &nbsp; FAST-LIVO2</b><h2>固定定位模组</h2>
          <img src="${views[0]}"><p>MID-360 与独立 RGB 相机共用刚性支架。<br>两者都固定在立柱上，镜头伸出板沿 5 mm。</p></section>
        <section><b>02 &nbsp; / &nbsp; XLeRobot</b><h2>保留云台抓取视角</h2>
          <img src="${views[1]}"><p>RGB-D 随云台转向工作台，观察抓取目标。<br>上方定位模组保持不动。</p></section>`);
      await sharp(await tab.screenshot()).webp({quality:94}).toFile(path.join(art,'sensor-rig.webp'));
      await setup(720);
      const preview=await tab.evaluate(()=>{
        const node=document.querySelector('canvas');
        node.style.width='1152px';
        node.style.height='720px';
        model.dispose();
        const still=EdgeModel.createRover(node,{capture:true});
        const data=still.poster();
        still.dispose();
        return data;
      });
      fs.writeFileSync(path.join(site,'robot.webp'),Buffer.from(preview.split(',')[1],'base64'));
    }
    await setup(640);
    await sharp(await frame(0)).png().toFile(path.join(site,'cover.png'));
    await tab.evaluate(()=>model.dispose());
    await setup(height);
    const count=48, outWidth=1024, outHeight=404;
    for(let i=0;i<count;i++) {
      const shot=await frame(i/count);
      if(i===0)await sharp(shot).png().toFile(path.join(art,'poster.png'));
      if(process.argv.includes('--poster'))return;
      frames.push(await sharp(shot).resize(outWidth,outHeight).removeAlpha().raw().toBuffer());
    }
    const raw={width:outWidth,height:count*outHeight,channels:3,pageHeight:outHeight};
    const file=path.join(art,'orbit.webp');
    await sharp(Buffer.concat(frames),{raw}).webp({quality:75,loop:0,delay:115,effort:4}).toFile(file);
    if((await sharp(file).metadata()).pages!==count)throw Error('Missing frames');
  } finally {await browser.close()}
}
generate().catch(error=>{console.error(error);process.exitCode=1});
