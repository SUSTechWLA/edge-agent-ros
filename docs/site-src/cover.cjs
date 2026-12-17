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
h1{font:bold 113px/.91 Arial;letter-spacing:-7.8px;margin:29px 0 25px -6px}
b{color:#79f7d8}
aside,footer{font:bold 16px/1.4 Consolas,monospace;letter-spacing:2.9px;color:#82f5dc;display:flex;align-items:center;gap:15px}
aside img{width:42px;height:42px}
p{font:500 25px/1.48 "Segoe UI",Arial;color:#cbdee8;letter-spacing:-.28px}
footer{position:absolute;right:3.3%;top:5.6%;font-size:13px;letter-spacing:2px;color:#abccda}
footer:before{content:'';height:8px;width:8px;background:#ffaa65;border-radius:100%}
canvas{position:absolute;right:-4.5%;top:0;height:100%;width:61%}
</style>
<main>
<aside><img src="data:image/svg+xml;base64,${logo}" alt="">EMBODIED AUTONOMY</aside>
<h1>Edge Agent<br><b>ROS</b></h1>
<p>Plan with language.<br>Verify every action.</p>
</main>
<canvas></canvas><footer>XLeRobot &nbsp;/&nbsp; MID-360 LiDAR</footer>`;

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
