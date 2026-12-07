import test from 'node:test';
import assert from 'node:assert/strict';
import scan from '../console/web/scan-map.js';

const m={scan_id:'test',frame:'explore',epoch_ns:'1796300000000000123',origin:[4,-3,.3],resolution:.05,
  bounds_cells:[-128,-128,128,128],tile_size:64,map_source:'grid-gid',pose_source:'pose-gid',source_node:'/owner',clock_domain:'ros'};
test('scan map compares exact source identities, including nanoseconds beyond Number precision',()=>{
  assert.equal(scan.belongs(m,m,true),true);
  for(const e of [{epoch_ns:'1796300000000000124'},{epoch_ns:Number(m.epoch_ns)},{frame:'odom'},{scan_id:'old'},
    {source_node:'/other'},{pose_source:'old-gid'},{map_source:'replacement'},{clock_domain:'other'}]){
    assert.equal(scan.belongs(m,{...m,...e},true),false);
  }
});
test('rotated signed grid coordinates round trip and large global extents request only an overview',()=>{
  const p=scan.world(m,-65,31), q=scan.cell(m,...p);
  assert.ok(Math.abs(q[0]+65)<1e-9 && Math.abs(q[1]-31)<1e-9);
  assert.equal(scan.tileWindow({...m,bounds_cells:[-50000,-50000,50000,50000]},[-5000,-5000,5000,5000]),null);
  assert.deepEqual(scan.tileWindow({...m,origin:[0,0,0]},[-.08,-.08,-.01,-.01]),[[-1,-1]]);
  assert.equal(scan.tileWindow({...m,origin:[0,0,0]},[-640,-640,640,640]).length,16);
});
test('unobserved and malformed grid values are distinct',()=>{
  const g={width:2,height:1,resolution:1,origin:[0,0,0],cells:[-1,100]};
  assert.equal(scan.validGrid(g),true);
  for(const cells of [[-2,0],[0,101],[0.5,100],[100]]) assert.equal(scan.validGrid({...g,cells}),false);
});
test('paused sections remain disconnected after the Survey downsamples exact timestamps',()=>{
  const a=['1796300000000000120',0,0], b=['1796300000000000124',.2,0], c=['1796300000000000125',.25,0];
  assert.deepEqual(scan.trailSegments([a,b,c],['1796300000000000123']),[[a],[b,c]]);
  assert.deepEqual(scan.trailSegments([a,b,c],[c[0]]),[[a,b],[c]]);
  assert.deepEqual(scan.trailSegments([a,b,c],[]),[[a,b,c]]);
});
