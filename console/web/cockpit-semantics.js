/* Read-only semantic observations and authored map labels in the displayed pose frame. */
(function (global) {
  'use strict';
  const finite = Number.isFinite;
  const text = (value, limit) => typeof value === 'string' && value.length > 0 &&
    value.length <= limit && value.trim() === value && !/[\u0000-\u001f\u007f]/u.test(value);
  const point = xy => Array.isArray(xy) && xy.length === 2 && xy.every(finite);
  const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
  function binding(id,label,mapId,revision){
    const token=v=>typeof v==='string' && /^[A-Za-z0-9_.:-]{1,128}$/.test(v);
    return token(id) && id.length>=3 && id.length<=80 && text(label,128) && token(mapId) && token(revision)
      ?{entity_id:id,label,map_id:mapId,map_revision:revision}:null;
  }

  function markers(snapshot, frame, publication=null) {
    if (!text(frame, 128)) return [];
    const sources = snapshot?.sources || {};
    const pose = [sources.pose, sources.odom].find(s => s?.fresh === true && s.data?.frame === frame &&
      finite(s.data.x) && finite(s.data.y) && finite(s.stamp_s) && s.stamp_s > 0);
    if (!pose) return [];
    const result = [];
    const claims=[];
    const observations = snapshot.cockpit?.semantic_observations;
    const evidence = new Set();
    if (Array.isArray(observations)) {
      for (const row of observations.slice(0, 32)) {
        if (row?.frame !== frame || !point(row.point) || !text(row.label, 64) ||
            !text(row.source_id, 200) || !text(row.source_kind, 64) || !text(row.topic, 256) ||
            !digest(row.evidence_ref) || evidence.has(row.evidence_ref) || !finite(row.confidence) ||
            row.confidence < 0 || row.confidence > 1 || !finite(row.stamp_s) ||
            row.stamp_s <= 0 || pose.stamp_s < row.stamp_s || pose.stamp_s - row.stamp_s > 3) continue;
        evidence.add(row.evidence_ref);
        const marker={label: row.label, kind: 'observation', x: row.point[0], y: row.point[1],
          frame, source: row.source_id, sourceKind: row.source_kind, topic: row.topic,
          stamp: row.stamp_s, timeBasis: 'ros', evidenceRef: row.evidence_ref, confidence: row.confidence};
        result.push(marker);
        const b=binding(row.entity_id,row.label,row.map_id,row.map_revision);
        if(b)claims.push({marker,b});
      }
    }
    const source = sources.semantics, scene = source?.data;
    if (source?.fresh === true && finite(source.received_at) && source.received_at > 0 &&
        finite(snapshot.now) && snapshot.now >= source.received_at && snapshot.now - source.received_at <= 3 &&
        text(source.topic, 256) && scene?.schema_version === 1 && scene.frame === frame &&
        text(scene.source, 256) && text(scene.id, 128) && text(scene.revision, 128) && digest(scene.digest)) {
      const places = Array.isArray(scene.nodes) ? scene.nodes.slice(0, 128) : [];
      const features = Array.isArray(scene.features) ? scene.features.slice(0, 128) : [];
      for (const row of [...places, ...features.filter(f => ['landmark','furniture','barrier'].includes(f?.kind))]) {
        if (!point(row?.xy) || !text(row.label, 64) || !text(row.id, 128)) continue;
        const status=row.status || row.state;
        const b=status && status!=='confirmed'?null:binding(row.entity_id || row.id,row.label,scene.id,scene.revision);
        result.push({label: row.label, kind: 'prior', x: row.xy[0], y: row.xy[1], frame,
          source: scene.source, topic: source.topic, stamp: source.received_at, timeBasis: 'receipt',
          mapId: scene.id, mapRevision: scene.revision, evidenceRef: scene.digest,...(b||{})});
      }
    }
    for(const {marker,b} of claims){
      const prior=result.some(p=>p.kind==='prior' && p.entity_id===b.entity_id && p.label===b.label &&
        p.map_id===b.map_id && p.map_revision===b.map_revision);
      const ref=publication?.map_ref;
      const registered=ref?.id===b.map_id && ref.revision===b.map_revision &&
        publication.map_atlas?.landmarks?.some(p=>p.status==='confirmed' && p.id===b.entity_id && p.name===b.label);
      if(prior || registered)Object.assign(marker,b);
    }
    return result.sort((a, b) => (a.kind === 'prior') - (b.kind === 'prior') ||
      Math.hypot(a.x - pose.data.x, a.y - pose.data.y) - Math.hypot(b.x - pose.data.x, b.y - pose.data.y));
  }

  function draw(ctx, rows, project, width, height, onDraw) {
    const occupied = [];
    const anchors = [];
    ctx.save();
    ctx.font = '600 12px system-ui, sans-serif';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    for (const row of rows) {
      const p = project(row.x, row.y, 0);
      if (!p || !finite(p.sx) || !finite(p.sy) || p.sx < 5 || p.sy < 5 ||
          p.sx > width - 5 || p.sy > height - 5) continue;
      if (anchors.some(a => Math.hypot(p.sx - a.sx, p.sy - a.sy) < 6)) continue;
      const observed = row.kind === 'observation';
      const status = observed ? (row.sourceKind === 'gazebo_campus_rgbd_lidar_sign' ? '仿真候选' : '观测候选') : '先验';
      const label = status + ' · ' + row.label;
      const w = Math.ceil(ctx.measureText(label).width) + 10;
      const dxChoices = p.sx + w + 8 <= width ? [7, -w - 7] : [-w - 7, 7];
      const dyChoices = [-9, -29, 11, -49, 31];
      let placed = null;
      for (const dy of dyChoices) {
        const y = Math.max(2, Math.min(height - 19, p.sy + dy));
        for (const dx of dxChoices) {
          const x = p.sx + dx;
          if (x < 1 || x + w > width - 1) continue;
          if (occupied.some(r => x < r.x + r.w + 3 && x + w + 3 > r.x && y < r.y + 20 && y + 20 > r.y)) continue;
          placed = {x, y};
          break;
        }
        if (placed) break;
      }
      if (!placed) continue;
      const {x, y} = placed;
      const color = observed ? '#ffe5a1' : '#bddad2';
      if (Math.abs((y + 9) - p.sy) > 12 && typeof ctx.moveTo === 'function' && typeof ctx.lineTo === 'function' && typeof ctx.stroke === 'function') {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(p.sx, p.sy);
        ctx.lineTo(x < p.sx ? x + w : x, y + 9);
        ctx.stroke();
      }
      ctx.fillStyle = '#133138';
      ctx.fillRect(x, y, w, 18);
      ctx.fillStyle = color;
      if (observed) {
        ctx.beginPath(); ctx.arc(p.sx, p.sy, 3, 0, 2 * Math.PI); ctx.fill();
      } else {
        ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.strokeRect(p.sx - 2.5, p.sy - 2.5, 5, 5);
      }
      ctx.fillText(label, x + 5, y + 9);
      const bounds = {x, y, w, h: 18};
      occupied.push(bounds);
      anchors.push({sx: p.sx, sy: p.sy});
      if (onDraw) onDraw(row, bounds);
      if (occupied.length === 12) break;
    }
    ctx.restore();
    return occupied.length;
  }

  global.EdgeCockpitSemantics = {markers, draw};
})(globalThis);
if (typeof window !== 'undefined') window.edgeModules?.register('ui.cockpit-semantics', window.EdgeCockpitSemantics);
