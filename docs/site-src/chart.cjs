// Regenerate with node docs/site-src/chart.cjs. No third party runtime.
const {rows} = require('./inspect.cjs');
const fs = require('node:fs');
const path = require('node:path');
const file = path.join(__dirname,'../assets/showcase/mission.svg');
const x = n => 40+n*920/rows.length;
const y = pct => 180-(pct-30)*2.65;
const trace = [rows[0].begin_pct,...rows.map(r=>r.end_pct)]
  .map((pct,n)=>x(n).toFixed(2)+','+y(+pct).toFixed(2)).join(' ');
const count = key => rows.filter(r=>+r[key]>0).length;
const lost = rows.filter(r=>r.result==='FAILED').length;
const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="264" viewBox="0 0 1000 264" role="img" aria-labelledby="title">
<title id="title">Simulated charge level over 72 scheduled hours. ${rows.length-lost} of ${rows.length} deliveries, ${count('charge_ms')} charging stops and ${count('interrupted_ms')} interruptions.</title>
<defs><linearGradient id="fill" x2="0" y2="1"><stop stop-color="#47ecd1" stop-opacity=".36"/><stop offset="1" stop-color="#47ecd1" stop-opacity="0"/></linearGradient></defs>
<rect width="1000" height="264" fill="#081822" rx="16"/>
<g fill="#dcf4fa" font-family="Arial, sans-serif" font-size="18">
<text x="40" y="39" font-weight="bold">SIMULATION</text>
<text x="177" y="39" fill="#87adbb">/</text>
<text x="198" y="39">72 h</text>
<path d="M445 33h23" stroke="#66f2d3" stroke-width="3"/><text x="478" y="39">Battery</text>
<circle cx="588" cy="33" r="5" fill="#ffaf71"/><text x="603" y="39">Charge interrupted</text>
<text x="960" y="39" text-anchor="end" fill="#80f5dc">${rows.length-lost} / ${rows.length} verified</text>
<g font-size="16" fill="#9cbaca">
${[35,50,65].map(p=>`<path stroke="#254453" stroke-dasharray="4 5" d="M40 ${y(p)}h920"/><text x="40" y="${y(p)-7}">${p}%</text>`).join('\n')}
${[0,12,24,36,48,60,72].map(h=>`<text text-anchor="${h===0?'start':h===72?'end':'middle'}" x="${x(3*h)}" y="237">${h} h</text>`).join('\n')}
</g>
<polygon fill="url(#fill)" points="${trace} 960,187 40,187"/>
<polyline fill="none" stroke="#66f2d3" stroke-width="2.2" stroke-linejoin="round" points="${trace}"/>
${rows.map((r,i)=>+r.interrupted_ms?`<circle cx="${x(i+1).toFixed(2)}" cy="${y(+r.end_pct).toFixed(2)}" r="5.4" fill="#ffaf71" stroke="#081822" stroke-width="1.8"/>`:'').filter(Boolean).join('\n')}
${rows.map((r,i)=>`<path stroke="${r.result==='FAILED'?'#ff9562':'#4bbcae'}" stroke-width="3" d="M${x(i+.5).toFixed(2)} 193v10"/>`).join('\n')}
</g></svg>\n`;
if(process.argv.includes('--check')) {
  if(fs.readFileSync(file,'utf8').replace(/\r\n/g,'\n')!==svg) throw Error('Stale public chart');
} else fs.writeFileSync(file, svg);
