// Read the frozen research run. No model, network, controller or ROS process.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');

const csv = fs.readFileSync(path.join(__dirname, '../site/mission-windows.csv'), 'utf8').replace(/\r\n/g, '\n');
if (createHash('sha256').update(csv).digest('hex') !== 'ab0d99140dd436dfdc9a737eea42d18a25c312dddd0c7f7340dd27503a347b50') {
  throw Error('Unexpected mission CSV. Check the version before comparing results.');
}
// This specific, checksum-pinned export contains no quoted fields.
const [line, ...data] = csv.trimEnd().split('\n');
const fields = line.split(',');
const rows = data.map(line => {
  const values = line.split(',');
  return Object.fromEntries(fields.map((key, i) => [key, values[i]]));
});
const total = key => rows.reduce((sum, r) => sum + Number(r[key]), 0);
const count = test => rows.filter(test).length;

if (require.main === module) {
  const windowId = process.argv[2] ?? '4';
  if (process.argv.length > 3 || !/^[1-9]\d*$/.test(windowId) || !rows[Number(windowId)-1]) {
    console.error('Usage: node docs/site-src/inspect.cjs [1..' + rows.length + ']');
    process.exitCode = 2;
  } else {
    const r = rows[Number(windowId)-1];
    console.log('SIMULATION   '+rows.at(-1).end_h+' h scheduled  /  '+total('active_ms')/1000+' s physics');
    console.log('DELIVERIES   '+count(x=>x.result==='SUCCEEDED')+'/'+rows.length+' verified  /  '+count(x=>x.result==='FAILED')+' failed');
    console.log('CHARGING     '+count(x=>+x.charge_ms>0)+' stops  /  '+count(x=>+x.interrupted_ms>0)+' interruptions');
    console.log('WINDOW '+windowId+'     '+r.result+'  /  '+r.reason+'  /  '+r.learning);
    console.log('Receipt reconciled: '+(+r.reconciled?'yes':'no')+'   Practice: '+r.learning_ms/1000+' s   Charge interruption: '+r.interrupted_ms/1000+' s');
  }
}
module.exports = {rows};
