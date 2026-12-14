// Project the same frozen evidence into the homepage and the GitHub research figure.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {mission, route} = require('./inspect.cjs');

function save(relative, data) {
  const file = path.join(__dirname, relative);
  if (process.argv.includes('--check')) {
    if (fs.readFileSync(file, 'utf8').replaceAll('\r\n', '\n') !== data) {
      throw new Error('Stale mission figure or homepage: ' + relative);
    }
  } else fs.writeFileSync(file, data);
}

function facts({id, metrics: m, run_id}) {
  const outcome = r => r.successes + ' / ' + r.total;
  switch(id) {
    case 'start': return [['检查工位',m.sites.length],['任务阶段',mission.stages.length]];
    case 'route': return [['原路线',m.original_m+' m'],['检查工位',m.station_count]];
    case 'detour': return [['改道后',m.distance_m+' m'],['增加距离','+'+(m.distance_m-m.original_m).toFixed(2)+' m']];
    case 'inspect': return [['停靠检查',m.attempts+' 次'],['最大偏差',m.dock_max_mm+' mm']];
    case 'failure': return [['连续失抓',m.incident_count+' 次'],['首轮预抓净空',mission.records[run_id].pregrasp_mm.toFixed(2)+' mm']];
    case 'practice': return m.probes.map(p => ['净空 '+p.clearance_mm+' mm',outcome(p)]);
    case 'promote': return [['原方案',m.parent+' / '+m.total],['新方案',outcome(m)]];
    case 'resume': return [['回执对账',m.reconciled+' 次'],['重复换版',m.duplicates+' 次']];
    case 'transfer': return [['通过的布局',mission.summary.transfer_successes+' / '+mission.summary.transfer_total],
                             ['仍然失抓',mission.summary.failed_run_ids.length+' 次']];
    case 'report': return [['符合换版条件',m.eligible+' / '+m.groups],['保留原策略',(m.groups-m.eligible)+' 组']];
    default: throw new Error('Unknown mission stage ' + id);
  }
}
const stages = mission.stages.map(s => ({id:s.id,title:s.title,detail:s.detail,status:s.status,facts:facts(s)}));
const shapes = {standard:'标准件',cylinder:'圆柱件',slim:'细件'};
const groups = mission.transfers.map(t => {
  const label = route.stations.find(s=>s.id===t.site).name + ' · ' + shapes[t.shape];
  const trials = Array.from({length:t.total}, (_,i) => mission.records[t.target + '-challenge-' + i]);
  if (trials.filter(r=>r.success).length!==t.successes) throw Error('Bad count for ' + t.target);
  return {label,target:t.target,kept:t.action==='keep_parent',parent:t.parent,trials:trials.map(r=>r.success)};
});
const {grid,stations,original,path:travel,blocked,visits,stop_index} = route;
const projected = {stages,groups,route:{grid,stations,original,path:travel,blocked,visits,stop_index}};
const file = '../site/index.html';
const page = fs.readFileSync(path.join(__dirname,file),'utf8').replaceAll('\r\n','\n');
const marker = /<script id="evidence" type="application\/json">.*?<\/script>/s;
if (!marker.test(page) || !page.includes('<blockquote>'+mission.order+'</blockquote>')) {
  throw Error('Check the homepage evidence slot and original order.');
}
const json = JSON.stringify(projected).replaceAll('<', '\\u003c');
save(file, page.replace(marker, () => '<script id="evidence" type="application/json">'+json+'</script>'));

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
