// SDD-157. One frame clock per run. No robot or telemetry connection.
(() => {
  'use strict';
  const el = id => document.getElementById('study-' + id);
  const tabs = [...document.querySelectorAll('.study-switch [data-scene]')];
  const runs = window.TREK_RUNS;
  const movies = window.TREK_MEDIA;
  const i18n = window.EdgeI18N;
  if (!i18n || !window.EDGE_I18N_DICT?.['home.study.start.title'] ||
      runs?.schema !== 'trek.building_replays.v1' || !tabs.length || !tabs.every(tab => {
        const key = tab.dataset.scene, run = runs.scenes?.[key], movie = movies?.[key];
        return run?.events?.length && movie?.fps && movie.steps?.[0] === 0 &&
          movie.steps.at(-1) === run.steps && run.events.every(e => movie.steps.includes(e.step));
      })) return;

  const player = el('player'), video = el('video'), play = el('play'), seek = el('seek');
  const full = el('full'), log = el('events'), reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const tr = (key, vars) => i18n.t('home.study.' + key, vars);
  const clock = seconds => Math.floor(seconds / 60) + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
  const distance = step => (step * runs.cell_m).toFixed(1) + ' m';
  let run, movie, chapters, current, frame, visible = false;
  let wanted = !reduced.matches && !navigator.connection?.saveData;
  let animation;

  function playbackLabel() {
    play.classList.toggle('playing', !video.paused);
    i18n.attr(play, 'aria-label', video.ended ? 'home.cases.again' :
      video.paused ? 'home.cases.play' : 'home.cases.pause');
  }

  function display(n, force = false) {
    if (n === frame && !force) return;
    frame = n;
    const step = movie.steps[n];
    seek.value = n;
    seek.style.setProperty('--played', 100 * n / Number(seek.max) + '%');
    const time = clock(n / movie.fps);
    el('time').textContent = time;
    el('distance').textContent = distance(step);
    seek.setAttribute('aria-valuetext', time + ' · ' + distance(step));
    const chapter = chapters.findLast(entry => entry.step <= step);
    if (current === chapter && !force) return;
    current = chapter;
    for (const entry of chapters) {
      if (entry === chapter) entry.button.setAttribute('aria-current', 'step');
      else entry.button.removeAttribute('aria-current');
    }
    const speaker = {start:'request', query:'question', revise:'change', ready:'change',
      front:'observation', workshop:'observation', lab:'summary'}[chapter.kind] || 'action';
    el('speaker').textContent = tr(speaker);
    el('heading').textContent = tr(chapter.kind + '.title');
    const reply = chapter.kind === 'query' || chapter.kind === 'revise';
    el('detail').textContent = (reply ? 'Trek  ' : '') + tr(chapter.kind + '.detail');
    el('subtitles').textContent = el('heading').textContent + ' ' + el('detail').textContent;
  }

  function translate() {
    el('meta').textContent = tr('label', {building:run.building});
    for (const {button, kind} of chapters) button.children[1].textContent = tr(kind);
    display(frame, true);
    playbackLabel();
  }

  function sample() {
    if (video.seeking || video.error || video.readyState < 1) return;
    const index = Math.floor(video.currentTime * movie.fps + 1e-5);
    display(Math.min(movie.steps.length - 1, index));
  }

  function tick() {
    sample();
    if (!video.paused) animation = requestAnimationFrame(tick);
  }

  function start() {
    wanted = true;
    if (video.ended) jump(0);
    video.play().catch(err => {
      // Switching scenes or leaving the viewport may cancel a pending play().
      if (err.name !== 'AbortError') playbackLabel();
    });
  }
  function pause() {
    wanted = false;
    video.pause();
  }
  function jump(index) {
    display(index);
    if (video.error) return;
    if (!video.readyState) video.preload = 'auto';
    video.currentTime = index / movie.fps;
  }
  function toggle() {
    if (play.disabled) return;
    if (video.paused) start();
    else pause();
  }
  function select(tab, autoplay) {
    const id = tab.dataset.scene;
    video.pause();
    wanted = autoplay;
    run = runs.scenes[id];
    movie = movies[id];
    current = null;
    frame = 0;
    play.disabled = seek.disabled = false;
    el('error').hidden = true;
    video.preload = 'none';
    video.poster = 'buildings/' + id + '.webp';
    video.src = 'buildings/' + id + '.mp4';
    video.load();
    seek.max = movie.steps.length - 1;
    el('duration').textContent = clock(movie.steps.length / movie.fps);
    el('total').textContent = run.building + ' / ' + distance(run.steps);
    for (const item of tabs) item.setAttribute('aria-pressed', String(item === tab));

    // Combine events at one position. Hall and W2 were revised before the first step.
    const moments = new Map();
    for (const {step, kind} of run.events) moments.set(step, !step && kind === 'retry' ? 'ready' : kind);
    chapters = Array.from(moments, ([step, kind]) => {
      const index = movie.steps.indexOf(step);
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.event = kind;
      button.setAttribute('aria-controls', 'study-video');
      for (const value of [clock(index / movie.fps), '', distance(step)]) {
        const span = document.createElement('span');
        span.textContent = value;
        button.append(span);
      }
      button.addEventListener('click', () => {
        pause();
        jump(index);
        if (player.getBoundingClientRect().top < 60) {
          player.scrollIntoView({block:'start', behavior:reduced.matches ? 'instant' : 'smooth'});
        }
      });
      return {step, kind, button};
    });
    log.replaceChildren(...chapters.map(e => e.button));
    translate();
    if (wanted && visible) start();
  }

  video.addEventListener('playing', () => {
    cancelAnimationFrame(animation);
    tick();
  });
  video.addEventListener('pause', () => {
    cancelAnimationFrame(animation);
    sample();
    playbackLabel();
  });
  video.addEventListener('play', playbackLabel);
  video.addEventListener('seeked', sample);
  video.addEventListener('ended', () => {
    wanted = false;
    display(movie.steps.length - 1);
    playbackLabel();
  });
  video.addEventListener('error', () => {
    if (!video.error) return;
    pause();
    play.disabled = seek.disabled = true;
    el('error').hidden = false;
  });
  play.addEventListener('click', toggle);
  video.addEventListener('click', toggle);
  seek.addEventListener('input', () => jump(Number(seek.value)));

  full.hidden = !document.fullscreenEnabled;
  full.addEventListener('click', async () => {
    try {
      if (document.fullscreenElement === player) await document.exitFullscreen();
      else await player.requestFullscreen();
    } catch { full.hidden = true; }
  });
  document.addEventListener('fullscreenchange', () => {
    i18n.attr(full, 'aria-label', document.fullscreenElement === player ? 'home.cases.exit' : 'home.cases.full');
  });

  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener('click', () => select(tab, !reduced.matches));
    tab.addEventListener('keydown', event => {
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault();
      const adjacent = index + (event.key === 'ArrowLeft' ? -1 : 1);
      const target = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1)
        : tabs[(adjacent + tabs.length) % tabs.length];
      target.focus();
      select(target, !reduced.matches);
    });
  }
  for (const link of document.querySelectorAll('[data-case]')) {
    const match = tabs.find(tab => tab.dataset.scene === link.dataset.case);
    if (match) link.addEventListener('click', () => select(match, !reduced.matches));
  }
  document.querySelector('[data-start-replay]').addEventListener('click', start);
  document.addEventListener('edge:langchange', translate);
  reduced.addEventListener('change', () => { if (reduced.matches) pause(); });
  select(tabs[0], wanted);
  document.querySelector('.field-study').hidden = false;
  document.querySelector('.study-switch').hidden = false;
  el('fallback').hidden = true;
  const watch = new IntersectionObserver(entries => {
    visible = entries.at(-1).intersectionRatio >= .35;
    if (!visible) video.pause();
    else if (wanted) start();
  }, {threshold:[0, .35]});
  watch.observe(video);
})();
