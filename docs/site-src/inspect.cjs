// Inspect a released XLeRobot mission offline. No controller, model or network.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');

function read(name, expected) {
  const raw = fs.readFileSync(path.join(__dirname, '../evidence/sdd122', name), 'utf8').replaceAll('\r\n', '\n');
  if (createHash('sha256').update(raw).digest('hex') !== expected) {
    throw new Error('Unexpected ' + name + '. Check the released evidence before rebuilding.');
  }
  return JSON.parse(raw);
}
const mission = read('mission.json', 'e9cae9534de2f123914f920a8b2c2e0538511bd4ab02e63740fe62f1beafec9f');
const route = read('route.json', '0c1c4ecf597f461eae99f5e90fa59cc9a2932a58a1031e0c54713bac221d1d0a');

if (require.main === module) {
  const stage = mission.stages.find(s => s.id === (process.argv[2] ?? 'failure'));
  if (process.argv.length > 3 || !stage) {
    console.error('Usage: node docs/site-src/inspect.cjs [' + mission.stages.map(s => s.id).join('|') + ']');
    process.exitCode = 2;
  } else {
    console.log('XLeRobot  /  Simulation evidence  /  ' + mission.task_id);
    console.log(mission.order);
    console.log(stage.operation_id + '  ·  ' + stage.status + '  /  ' + stage.source);
    console.log(stage.title + '  ·  ' + stage.detail);
    if (stage.run_id) {
      const row = mission.records[stage.run_id];
      console.log(row.run_id + '  /  ' + row.reason + '  /  ' + row.receipts + ' receipts');
      console.log('Pregrasp ' + row.pregrasp_mm.toFixed(2) + ' mm  /  Gripping contacts ' + row.grip_contacts);
    }
    if (['report','transfer'].includes(stage.id)) {
      for (const t of mission.transfers) {
        console.log(t.target, t.successes + '/' + t.total, t.action, ...t.failed_run_ids);
      }
    }
    console.log('Receipt SHA-256  ' + stage.receipt_sha256);
  }
}
module.exports = {mission, route};
