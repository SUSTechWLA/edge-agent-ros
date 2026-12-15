// Regenerate the archived SDD-122 research figure independently of the live site.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {mission} = require('./inspect.cjs');

function save(relative, data) {
  const file = path.join(__dirname, relative);
  if (process.argv.includes('--check')) {
    if (fs.readFileSync(file, 'utf8').replaceAll('\r\n', '\n') !== data) {
      throw new Error('Stale mission figure: ' + relative);
    }
  } else fs.writeFileSync(file, data);
}

const groups = mission.transfers.map(t => {
  const trials = Array.from({length:t.total}, (_,i) => mission.records[t.target + '-challenge-' + i]);
  if (trials.filter(r=>r.success).length!==t.successes) throw Error('Bad count for ' + t.target);
  return {target:t.target,kept:t.action==='keep_parent',trials:trials.map(r=>r.success)};
});
const cells = groups.map((g,i) => {
  const y = 106+i*43, ink = g.kept ? '#ffae6e' : '#7bf6d7';
  const blocks = g.trials.map((ok,j)=>'<rect x="'+(328+j*48)+'" y="'+(y-16)+'" width="39" height="18" rx="3" fill="'+
    (ok?'#59d6be':'url(#miss)')+'"/>').join('');
  return '<text x="40" y="'+y+'">'+g.target.slice(3)+'</text>'+blocks+
    '<g fill="'+ink+'"><text x="754" y="'+y+'">'+g.trials.filter(Boolean).length+'/8</text>'+
    '<text x="958" y="'+y+'" text-anchor="end">'+(g.kept?'Keep prior':'Eligible')+'</text></g>';
});
save('../assets/showcase/mission.svg', `<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="364" viewBox="0 0 1000 364" role="img" aria-labelledby="title">
<title id="title">XLeRobot simulation. Each row shows eight candidate trials. Orange stripes mark failed trials.</title>
<defs><pattern id="miss" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(28)"><rect width="8" height="8" fill="#b66332"/><rect width="4" height="8" fill="#ffae6e"/></pattern></defs>
<rect width="1000" height="364" fill="#081822" rx="16"/>
<g font-family="Consolas, monospace" font-size="20" fill="#d6eaf3">
<text x="40" y="47" fill="#7bf6d7">XLeRobot / SIMULATION</text><text x="328" y="47">Candidate trials</text>
<text x="958" y="47" text-anchor="end" fill="#a1b9c8">Passed · Decision</text>
<path d="M40 68H960" stroke="#2b4755"/>
${cells.join('\n')}
</g></svg>
`);
