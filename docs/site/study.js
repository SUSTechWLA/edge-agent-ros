// SDD-156. Each vertex is from a 10 cm simulation floor or its recorded operation log.
// The replay reveals complete legs. No timestamps or interpolated positions are inferred.
(() => {
  'use strict';
  const data = window.TREK_MAP?.scenes;
  const byId = id => document.getElementById(id);
  const tabs = Array.from(document.querySelectorAll('[data-scene]'));
  const play = byId('study-play');
  const controls = byId('study-steps');
  const prev = byId('study-prev');
  const next = byId('study-next');
  const overview = byId('study-all');
  const selector = document.querySelector('.study-switch');
  const figure = document.querySelector('.study-fig');
  const valid = scene => scene?.floor && scene.targets && scene.stations?.length === 3 &&
    scene.legs?.length && scene.legs.every(leg => leg.points?.length && Number.isFinite(leg.metres)) &&
    scene.stations.every((station, i) => scene.targets[station.name] &&
      scene.legs.some(leg => leg.stage === i+1 && leg.kind === 'navigate' && leg.place === station.name));

  if (!window.EdgeI18N || !window.EDGE_I18N_DICT?.['home.study.atrium.meta'] ||
      !data || !tabs.length || !tabs.every(tab => valid(data[tab.dataset.scene]))) {
    for (const item of [figure, selector, play, controls]) if (item) item.hidden = true;
    return;
  }

  function t(key, vars) {
    const entry = 'home.study.' + key;
    return window.EdgeI18N.t(entry, vars);
  }
  let selected = tabs[0];
  let step = 0; // Zero is the overview. The recorded navigation stages start at one.

  const svg = (name, props, text) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [k,v] of Object.entries(props)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  // Project floor coordinates and keep all labels horizontal.
  const transform = 'matrix(2.38 .78 1.14 -1.60 24 250)';
  function xy([x, y]) { return [24 + 2.38*x + 1.14*y, 250 + .78*x - 1.60*y]; }
  function route(points, color, width, dash) {
    const line = svg('polyline', {points:points.map(p => xy(p).join(',')).join(' '),
      fill:'none', stroke:color, 'stroke-linejoin':'round', 'stroke-linecap':'round',
      'stroke-width':width});
    if (dash) line.setAttribute('stroke-dasharray', dash);
    return line;
  }
  function artwork(scene, legs, key, step, names) {
    const art = svg('g', {'data-building':scene.building});
    const layer = (d, fill, stroke, width) => svg('path', {d,fill,stroke,'stroke-width':width,
      'fill-rule':'evenodd','stroke-linejoin':'round'});
    const box = 'M-.5 -.5h161v146h-161Z';
    const shape = scene.floor;
    const base = svg('g', {transform});
    base.append(layer('M-58 -55H223V201H-58Z','url(#survey-grid)','none',0));
    base.setAttribute('opacity','.32');
    art.append(base);
    const slab = svg('g', {transform:'translate(0 12) '+transform});
    slab.append(layer(box,'#0b1e2b','#597e91',.4));
    art.append(slab);
    const ground = svg('g', {transform});
    ground.append(layer(box,'#183240','#699aaf',.5),
      layer(shape.outdoor,'#142e3d','none',0),
      layer(shape.indoor,'#254a5c','#7d9eb4',.6),
      layer(shape.restricted,'url(#survey-hatch)','none',0),
      layer(box,'url(#survey-grid)','none',0),
      layer(shape.blocked,'#0e2331','#8097a3',.35));
    art.append(ground);
    // Vertical offsets only illustrate walls. Height is not a measured quantity.
    for (let h=2; h<=12; h+=2) {
      const wall = svg('g',{transform:'translate(0 -'+h+') '+transform});
      wall.append(layer(shape.blocked,h===12?'#8eafbf':'#375c71',h===12?'#c2deea':'none',.45));
      art.append(wall);
    }
    if (scene.barrier && (!step || scene.barrier.stage <= step)) {
      art.append(route(scene.withdrawn.points,'#a1c7c3',2,'3 6'),
        route(scene.barrier.points,'#673f31',7),route(scene.barrier.points,'#ffb780',4,'7 5'));
    }
    for (const leg of legs) {
      if (leg.kind === 'navigate') {
        art.append(route(leg.points,'#0a353a',9),route(leg.points,'#7bf6d7',4.5));
      } else if (leg.kind === 'return' || leg.kind === 'rejoin') {
        // Both trips share a corridor. Keep the dashes and the base visible together.
        const back = leg.kind === 'return';
        art.append(route(leg.points, back ? '#ffaf65' : '#7bf6d7', back ? 6 : 3, back ? '5 7' : ''));
      }
    }
    const label = (x,y,content,color,anchor='start') => svg('text',
      {x,y,fill:color,'font-size':16,'font-weight':600,'text-anchor':anchor,
       stroke:'#0b202d','stroke-width':5,'paint-order':'stroke','stroke-linejoin':'round'},content);
    const offsets = [[20,6],[18,-12],[-19,4]];
    scene.stations.forEach((station, i) => {
      const [x,y] = xy(scene.targets[station.name]);
      const [dx,dy] = offsets[i];
      const pin = svg('g',{transform:'translate('+x+' '+y+')'});
      const reached = !step || i < step;
      if (step === i+1) pin.append(svg('circle',{r:17,fill:'none',stroke:'#ffb780','stroke-width':2}));
      pin.append(svg('circle',{r:13,fill:reached?'#7bf6d7':'#15303e',stroke:reached?'#082831':'#abc5d3','stroke-width':2}),
        svg('text',{class:'waypoint',x:0,y:4.5,fill:reached?'#12372d':'#c4d7e0','font-size':14,
          'font-weight':750,'text-anchor':'middle'},i+1),
        label(dx,dy,names[i],reached?'#fff':'#b8cddb',dx < 0?'end':'start'));
      art.append(pin);
    });
    const start = scene.legs[0].points[0];
    const [x,y] = xy(start);
    art.append(svg('circle',{cx:x,cy:y,r:7,fill:'#133d3a',stroke:'#7bf6d7','stroke-width':3}),
      label(x-14,y+10,t('replay.dock'),'#daf1e5','end'));
    if (key === 'atrium') {
      // The only non-dock target missing from this run's station list was canceled.
      const skipped = Object.entries(scene.targets).find(([name,p]) =>
        !scene.stations.some(s => s.name === name) && (p[0] !== start[0] || p[1] !== start[1]));
      if (skipped) {
        const [a,b] = xy(skipped[1]);
        art.append(svg('circle',{cx:a,cy:b,r:9,fill:'#142f30',stroke:'#ffb780','stroke-width':2,'stroke-dasharray':'3 3'}),
          svg('path',{d:'M'+(a-4)+' '+(b-4)+'l8 8m0 -8 -8 8',stroke:'#ffb780','stroke-width':1.7}),
          label(a+16,b+6,t('replay.warehouse'),'#ffcc9e'));
      }
    }
    return art;
  }

  function stationSummary(stations, names) {
    const review = [];
    const items = stations.map(({result}, i) => {
      if (result !== 'clear') review.push(names[i]);
      const code = ['clear','unknown','occupied','closed'].includes(result) ? result : 'unknown';
      return t('replay.' + code, {place:names[i]});
    });
    return t('replay.summary', {items:items.join(t('replay.separator'))}) +
      (review.length ? t('replay.review', {places:review.join(t('replay.and'))}) : '');
  }

  function render() {
    const key = selected.dataset.scene;
    const scene = data[key];
    const names = ['front','workshop','lab'].map(name => t('replay.' + name));
    const total = scene.stations.length;
    const legs = scene.legs.filter(leg => !step || leg.stage <= step);
    const metres = legs.reduce((sum, leg) => sum + leg.metres, 0).toFixed(1);
    const summary = stationSummary(scene.stations.slice(0, step || total), names);
    const vars = {building:scene.building, n:step, total, place:names[step-1], metres, summary};
    byId('map-art').replaceChildren(artwork(scene, legs, key, step, names));
    byId('map-id').textContent = t('replay.map', vars);
    byId('map-distance').textContent = step ? t('replay.distance', vars) : metres + ' m';
    byId('map-note').textContent = t(step === 1 && key !== 'atrium' ? 'replay.stop' : key + '.note');
    byId('study-map').setAttribute('aria-label', step ? t('replay.aria',vars) : t(key + '.map'));
    byId('study-meta').textContent = step ? t('replay.meta',vars) : t(key + '.meta');
    const heading = byId('study-heading');
    if (step) {
      heading.textContent = t('replay.current',vars);
      const middle = key === 'atrium' ? 'changed' : key;
      byId('study-detail').textContent = t('replay.' + ['start',middle,'finish'][step-1]);
    } else {
      heading.replaceChildren(t(key + '.first'),document.createElement('br'),t(key + '.second'));
      byId('study-detail').textContent = t(key + '.text');
    }
    byId('study-observations').textContent = summary;
    play.hidden = step !== 0;
    controls.hidden = step === 0;
    prev.disabled = step <= 1;
    next.disabled = step >= total;
    for (const item of tabs) item.setAttribute('aria-pressed', String(item === selected));
  }

  function select(tab) {
    selected = tab;
    step = 0;
    render();
  }
  function move(to) {
    step = Math.max(0, Math.min(to, data[selected.dataset.scene].stations.length));
    render();
    const focus = !step ? play : next.disabled ? prev : prev.disabled ? next : null;
    if (focus) focus.focus({preventScroll:true});
  }
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener('click', () => select(tab));
    tab.addEventListener('keydown', event => {
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault();
      const adjacent = index + (event.key === 'ArrowLeft' ? -1 : 1);
      const target = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1)
        : tabs[(adjacent + tabs.length) % tabs.length];
      target.focus();
      select(target);
    });
  }
  for (const link of document.querySelectorAll('[data-case]')) {
    const match = tabs.find(tab => tab.dataset.scene === link.dataset.case);
    if (match) link.addEventListener('click', () => select(match));
  }
  for (const link of document.querySelectorAll('[data-start-replay]')) {
    link.addEventListener('click', () => move(1));
  }
  play.addEventListener('click', () => move(1));
  prev.addEventListener('click', () => move(step-1));
  next.addEventListener('click', () => move(step+1));
  overview.addEventListener('click', () => move(0));
  controls.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft' && step > 1) move(step-1);
    else if (event.key === 'ArrowRight' && !next.disabled) move(step+1);
    else if (event.key === 'Escape') move(0);
    else return;
    event.preventDefault();
  });
  document.addEventListener('edge:langchange', render);
  render();
  figure.hidden = false;
  selector.hidden = false;
})();
