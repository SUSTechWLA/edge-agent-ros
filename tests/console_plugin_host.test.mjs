// SDD-084. Contract and boundary tests for the Console UI plugin host.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { mkdtemp, writeFile, unlink, rmdir } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createHost, boot, parseManifest, plan, bindingOf } from '../console/web/plugin-host.js';

function element(tag) {
  return {
    tagName: tag.toUpperCase(),
    attributes: {},
    children: [],
    parentElement: null,
    hidden: false,
    className: '',
    textContent: '',
    listeners: {},
    addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); },
    dispatch(type) { for (const handler of this.listeners[type] || []) handler(); },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; },
    removeAttribute(name) { delete this.attributes[name]; },
    append(child) { child.parentElement = this; this.children.push(child); return child; },
    appendChild(child) { return this.append(child); },
    remove() {
      if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(child => child !== this);
      this.parentElement = null;
    },
  };
}

function fakeDocument(slotNames = ['map', 'sensor']) {
  const head = element('head');
  const slots = new Map(slotNames.map(name => [name, element('div')]));
  return {
    hidden: false,
    head,
    slots,
    createElement: element,
    querySelector(selector) {
      const match = /^\[data-slot="([a-z0-9-]+)"\]$/.exec(selector);
      return match ? (slots.get(match[1]) ?? null) : null;
    },
  };
}

function makeHost(modules, options = {}) {
  const document = fakeDocument(options.slots);
  const host = createHost({
    document,
    loadModule: async path => {
      const module = modules[path.split('?')[0]];
      if (!module) throw new Error('unknown module ' + path);
      return module;
    },
    readJson: async () => { throw new Error('not used'); },
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  return { host, document };
}

const entry = (id, extra = {}) => ({
  id, version: '1.0.0', module: '/' + id + '.js', slots: ['map'], provides: [], requires: [], ...extra,
});

test('same page imports new ESM code when the manifest changes version and original code on rollback', async () => {
  const dir = await mkdtemp(join(tmpdir(),'edge-console-esm-'));
  const file = join(dir,'provider.mjs');
  const declared = version => parseManifest({schema_version:1,plugins:[entry('provider',{version,provides:['svc.code']})]});
  const host = createHost({document:fakeDocument(),loadModule: url => {
    const target=pathToFileURL(file);
    target.search=new URL(url,'http://console.test').search;
    return import(target.href);
  }});
  const write = value => writeFile(file,`export function apply(ctx){ctx.provide('svc.code', '${value}');}`);
  try {
    await write('first');
    await host.apply(declared('1.0.0'));
    assert.equal(host.service('svc.code'),'first');
    await write('second');
    await host.apply(declared('1.1.0'));
    assert.equal(host.service('svc.code'),'second');
    await host.apply(declared('1.0.0'));
    assert.equal(host.service('svc.code'),'first');
  } finally {
    await unlink(file);
    await rmdir(dir);
  }
});

test('parseManifest rejects malformed entries', () => {
  const bad = [
    { schema_version: 2, plugins: [] },
    { schema_version: 1, plugins: 'nope' },
    { schema_version: 1, plugins: [{ id: 'Bad', version: '1.0.0', module: '/a.js', slots: ['map'] }] },
    { schema_version: 1, plugins: [{ id: 'ok', version: '1.0', module: '/a.js', slots: ['map'] }] },
    { schema_version: 1, plugins: [{ id: 'ok', version: '1.0.0', module: 'a.js', slots: ['map'] }] },
    { schema_version: 1, plugins: [{ id: 'ok', version: '1.0.0', module: '/a.js', slots: [] }] },
    { schema_version: 1, plugins: [{ id: 'ok', version: '1.0.0', module: '/a.js', slots: ['map'], requires: ['ui.self'], provides: ['ui.self'] }] },
    { schema_version: 1, plugins: [entry('dup'), entry('dup')] },
  ];
  for (const manifest of bad) {
    assert.throws(() => parseManifest(manifest), error => error.code === 'ui.manifest_invalid', JSON.stringify(manifest));
  }
  assert.equal(parseManifest({ schema_version: 1, plugins: [entry('ok')] }).length, 1);
});

test('plan rejects conflicts, missing providers and cycles', () => {
  const conflict = plan(parseManifest({ schema_version: 1, plugins: [
    entry('one', { provides: ['svc.a'] }), entry('two', { provides: ['svc.a'] }),
  ] }));
  assert.deepEqual([...conflict.rejected.keys()].sort(), ['one', 'two']);
  assert.equal(conflict.rejected.get('one').code, 'ui.service_conflict');

  const missing = plan(parseManifest({ schema_version: 1, plugins: [entry('needs', { requires: ['svc.a'] })] }));
  assert.equal(missing.rejected.get('needs').code, 'ui.service_missing');

  const cycle = plan(parseManifest({ schema_version: 1, plugins: [
    entry('a', { provides: ['svc.a'], requires: ['svc.b'] }),
    entry('b', { provides: ['svc.b'], requires: ['svc.a'] }),
  ] }));
  assert.ok(cycle.rejected.size >= 1);
  assert.ok([...cycle.rejected.values()].some(why => why.code === 'ui.dependency_cycle'));

  const ordered = plan(parseManifest({ schema_version: 1, plugins: [
    entry('consumer', { requires: ['svc.a'] }), entry('provider', { provides: ['svc.a'] }),
  ] }));
  assert.deepEqual(ordered.order.map(item => item.id), ['provider', 'consumer']);
});

test('binding covers the entry and its dependency versions, not the source', () => {
  const first = parseManifest({ schema_version: 1, plugins: [
    entry('provider', { provides: ['svc.a'] }), entry('consumer', { requires: ['svc.a'] }),
  ] });
  const second = parseManifest({ schema_version: 1, plugins: [
    entry('provider', { version: '1.1.0', provides: ['svc.a'] }), entry('consumer', { requires: ['svc.a'] }),
  ] });
  const binding = list => {
    const planned = plan(list);
    return bindingOf(planned.byId.get('consumer'), planned.providers, planned.byId);
  };
  assert.notEqual(binding(first), binding(second), 'a provider version bump must change the consumer binding');
  const same = parseManifest({ schema_version: 1, plugins: [
    entry('provider', { provides: ['svc.a'] }), entry('consumer', { requires: ['svc.a'] }),
  ] });
  assert.equal(binding(first), binding(same));
});

test('mounts into declared slots and resolves a required service', async () => {
  let seen = null;
  const { host, document } = makeHost({
    '/provider.js': { apply(ctx) { ctx.provide('svc.a', 42); ctx.slot('map').append(element('b')); } },
    '/consumer.js': { apply(ctx) { seen = ctx.service('svc.a'); ctx.slot('sensor').append(element('i')); } },
  });
  const result = await host.apply(parseManifest({ schema_version: 1, plugins: [
    entry('consumer', { slots: ['sensor'], requires: ['svc.a'] }),
    entry('provider', { provides: ['svc.a'] }),
  ] }));
  assert.deepEqual(result.mounted.sort(), ['consumer', 'provider']);
  assert.equal(seen, 42);
  assert.equal(document.slots.get('map').children[0].getAttribute('data-plugin'), 'provider');
  assert.equal(document.slots.get('sensor').children[0].getAttribute('data-plugin'), 'consumer');
  assert.deepEqual(host.status().services.map(item => item.name), ['svc.a']);
});

test('a missing slot or a throwing plugin never affects its neighbours', async () => {
  const { host, document } = makeHost({
    '/good.js': { apply(ctx) { ctx.slot('map').append(element('b')); } },
    '/noslot.js': { apply() { throw new Error('unreachable'); } },
    '/boom.js': { apply() { throw new Error('plugin exploded'); } },
  });
  await host.apply(parseManifest({ schema_version: 1, plugins: [
    entry('good'), entry('noslot', { slots: ['absent'] }), entry('boom'),
  ] }));
  const status = host.status();
  assert.deepEqual(status.plugins.map(item => item.id), ['good']);
  assert.equal(document.slots.get('map').children.length, 1);
  const codes = status.errors.map(item => item.code).sort();
  assert.ok(codes.includes('ui.slot_missing'));
  assert.ok(status.errors.some(item => item.message.includes('plugin exploded')));
});

test('unmount drains in reverse order, removes DOM, styles and services', async () => {
  const order = [];
  let signal = null;
  const { host, document } = makeHost({
    '/provider.js': {
      apply(ctx) {
        signal = ctx.signal;
        ctx.provide('svc.a', 'value');
        ctx.onDispose(() => order.push('first'));
        ctx.onDispose(() => order.push('second'));
        ctx.slot('map').append(element('b'));
      },
    },
  });
  await host.apply(parseManifest({ schema_version: 1, plugins: [
    entry('provider', { provides: ['svc.a'], styles: ['/plugins/provider/provider.css'] }),
  ] }));
  assert.equal(document.head.children.length, 1);
  assert.equal(signal.aborted, false);
  await host.apply(parseManifest({ schema_version: 1, plugins: [] }));
  assert.deepEqual(order, ['second', 'first']);
  assert.equal(signal.aborted, true, 'draining must abort in-flight work');
  assert.equal(document.slots.get('map').children.length, 0);
  assert.equal(document.head.children.length, 0);
  assert.deepEqual(host.status().services, []);
});

test('a version bump remounts the plugin and every consumer bound to it', async () => {
  const mounts = [];
  const modules = {
    '/provider.js': { apply(ctx) { mounts.push('provider@' + ctx.version); ctx.provide('svc.a', ctx.version); } },
    '/consumer.js': { apply(ctx) { mounts.push('consumer->' + ctx.service('svc.a')); } },
  };
  const { host } = makeHost(modules);
  const first = parseManifest({ schema_version: 1, plugins: [
    entry('provider', { provides: ['svc.a'] }), entry('consumer', { requires: ['svc.a'] }),
  ] });
  await host.apply(first);
  const before = host.status().plugins.find(item => item.id === 'consumer');
  const second = parseManifest({ schema_version: 1, plugins: [
    entry('provider', { version: '1.1.0', provides: ['svc.a'] }), entry('consumer', { requires: ['svc.a'] }),
  ] });
  await host.apply(second);
  assert.deepEqual(mounts, ['provider@1.0.0', 'consumer->1.0.0', 'provider@1.1.0', 'consumer->1.1.0']);
  const after = host.status().plugins;
  assert.deepEqual(after.map(item => item.id).sort(), ['consumer', 'provider']);
  assert.equal(after.find(item => item.id === 'provider').version, '1.1.0');
  assert.equal(after.find(item => item.id === 'consumer').version, '1.0.0', 'the consumer keeps its own declared version');
  assert.notEqual(after.find(item => item.id === 'consumer').binding, before.binding, 'the consumer must be rebound to the new provider');
});

test('an unreadable manifest keeps the mounted plugins', async () => {
  const { host } = makeHost({ '/good.js': { apply() {} } });
  await host.apply(parseManifest({ schema_version: 1, plugins: [entry('good')] }));
  const host2 = createHost({
    document: fakeDocument(),
    loadModule: async () => ({ apply() {} }),
    readJson: async () => { throw new Error('manifest down'); },
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  await host2.reload();
  assert.deepEqual(host2.status().plugins, []);
  assert.ok(host2.errors().some(item => item.message.includes('manifest down')));
  assert.deepEqual(host.status().plugins.map(item => item.id), ['good']);
});

test('a plugin that vanishes from the manifest is unmounted', async () => {
  let disposed = false;
  const { host } = makeHost({ '/good.js': { apply(ctx) { ctx.onDispose(() => { disposed = true; }); } } });
  await host.apply(parseManifest({ schema_version: 1, plugins: [entry('good')] }));
  await host.apply(parseManifest({ schema_version: 1, plugins: [] }));
  assert.equal(disposed, true);
  assert.deepEqual(host.status().plugins, []);
});

test('boot starts discovery and mounts what the manifest declares', async () => {
  const document = fakeDocument();
  let scheduled = 0;
  const host = boot({
    document,
    loadModule: async () => ({ apply(ctx) { ctx.slot('map').append(element('b')); } }),
    readJson: async () => ({ schema_version: 1, plugins: [entry('good')] }),
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => { scheduled += 1; return 0; }, clearTimeout: () => {} },
    refreshMs: 10,
  });
  await host.started;
  assert.deepEqual(host.status().plugins.map(item => item.id), ['good']);
  assert.equal(scheduled, 1, 'the host must keep polling after the first discovery');
});

test('a failing manifest still schedules the next poll', async () => {
  let scheduled = 0;
  const host = createHost({
    document: fakeDocument(),
    loadModule: async () => ({ apply() {} }),
    readJson: async () => { throw new Error('manifest down'); },
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => { scheduled += 1; return 0; }, clearTimeout: () => {} },
  });
  await host.reload();
  assert.equal(scheduled, 1, 'a failed read must not leave the host idle');
  assert.ok(host.errors().some(item => item.message.includes('manifest down')));
});

test('discovery does not stop in a hidden tab', async () => {
  const document = fakeDocument();
  document.hidden = true;
  const host = createHost({
    document,
    loadModule: async () => ({ apply() {} }),
    readJson: async () => ({ schema_version: 1, plugins: [entry('good')] }),
    fetchImpl: async () => ({ ok: true, json: async () => ({}) }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  await host.reload();
  assert.deepEqual(host.status().plugins.map(item => item.id), ['good']);
});

test('shipped plugins keep the host boundary', () => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const manifest = parseManifest(JSON.parse(readFileSync(root + 'console/web/plugins/manifest.json', 'utf8')));
  const index = readFileSync(root + 'console/web/index.html', 'utf8');
  for (const item of manifest) {
    if (item.kind === 'legacy') {
      const file = item.script.split('?')[0];
      const source = readFileSync(root + 'console/web' + file, 'utf8');
      assert.doesNotMatch(source, /^\s*import\s/m, item.id + ' must not import another module');
      assert.match(source, /window\.edgeModules\?\.register\(/, item.id + ' must announce its services');
      for (const name of item.provides) assert.ok(source.includes("register('" + name + "'"), item.id + ' must register ' + name);
      assert.ok(!index.includes(file), item.id + ' must not be loaded by index.html');
      continue;
    }
    const source = readFileSync(root + 'console/web' + item.module, 'utf8');
    assert.doesNotMatch(source, /window\.[A-Za-z_$][\w$]*\s*=/, item.id + ' must not write globals');
    assert.doesNotMatch(source, /document\.getElementById/, item.id + ' must query inside its own slot root');
    assert.doesNotMatch(source, /^\s*import\s/m, item.id + ' must not import another module');
    assert.match(source, /export\s+function\s+apply\(/, item.id + ' must export apply(ctx)');
    for (const href of item.styles) {
      const css = readFileSync(root + 'console/web' + href, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
      assert.doesNotMatch(css, /@import/, item.id + ' must not import styles');
      const scope = '[data-plugin="' + item.id + '"]';
      let buffer = '';
      for (const character of css) {
        if (character === '{') {
          const prelude = buffer.trim();
          buffer = '';
          if (!prelude.startsWith('@')) {
            for (const selector of prelude.split(',')) {
              assert.ok(selector.trim().startsWith(scope), item.id + ' selector must start with ' + scope + ': ' + selector.trim());
            }
          }
        } else if (character === '}') {
          buffer = '';
        } else {
          buffer += character;
        }
      }
    }
  }
  for (const slot of new Set(manifest.flatMap(item => item.slots))) {
    assert.ok(index.includes('data-slot="' + slot + '"'), 'index.html must declare slot ' + slot);
  }
  assert.match(index, /<script type="module" src="\/plugin-host\.js/, 'index.html must load the host as a module');
  assert.match(index, /<script src="\/theme\.js/, 'the theme must stay a blocking head script');
  assert.match(index, /<script src="\/app\.js/, 'the page shell must stay a deferred classic script');
  for (const item of manifest) {
    const file = item.kind === 'legacy' ? item.script.split('?')[0] : item.module;
    assert.ok(existsSync(root + 'console/web' + file), 'source ' + file + ' must exist');
  }
});

const legacy = (id, extra = {}) => ({ id, version: '1.0.0', kind: 'legacy', script: '/' + id + '.js', provides: [], after: [], ...extra });

// behaviour[id] is either a function that registers services on window.edgeModules,
// or the string 'error' for a script that fails to load.
function makeLegacyHost(behaviour, options = {}) {
  const document = fakeDocument(options.slots);
  const global = {};
  const loaded = [];
  const disposed = [];
  const host = createHost({
    document,
    global,
    loadModule: async () => ({ apply() {} }),
    loadScript: async entry => {
      loaded.push(entry.id);
      const outcome = behaviour[entry.id];
      if (outcome === undefined || outcome === 'error') {
        const error = new Error('the script failed to load: ' + entry.script);
        error.code = 'ui.script_unavailable';
        throw error;
      }
      outcome(global.edgeModules);
      return () => disposed.push(entry.id);
    },
    readJson: async () => { throw new Error('not used'); },
    fetchImpl: async () => ({ ok: true }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  return { host, document, global, loaded, disposed };
}

test('parseManifest rejects malformed legacy entries', () => {
  const bad = [
    { id: 'ok', version: '1.0.0', kind: 'plugin', module: '/a.js', slots: ['map'] },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', module: '/b.js' },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: 'a.js' },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', slots: ['map'] },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', requires: ['ui.other'] },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', root: 'span' },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', styles: ['/a.css'] },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', after: ['ok'] },
    { id: 'ok', version: '1.0.0', kind: 'legacy', script: '/a.js', after: ['Bad'] },
    { id: 'ok', version: '1.0.0', module: '/a.js', slots: ['map'], script: '/b.js' },
  ];
  for (const entry of bad) {
    assert.throws(() => parseManifest({ schema_version: 1, plugins: [entry] }), error => error.code === 'ui.manifest_invalid', JSON.stringify(entry));
  }
  const tooMany = { schema_version: 1, plugins: Array.from({ length: 33 }, (_, index) => legacy('p' + index)) };
  assert.throws(() => parseManifest(tooMany), error => error.code === 'ui.manifest_invalid');
  const parsed = parseManifest({ schema_version: 1, plugins: [legacy('ok', { provides: ['ui.ok'], after: ['other'] })] })[0];
  assert.deepEqual({ kind: parsed.kind, slots: parsed.slots, requires: parsed.requires, styles: parsed.styles }, { kind: 'legacy', slots: [], requires: [], styles: [] });
});

test('after orders loading, tolerates cycles and ignores unknown ids', () => {
  const ordered = plan(parseManifest({ schema_version: 1, plugins: [
    legacy('consumer', { after: ['provider'] }), legacy('provider'),
  ] }));
  assert.deepEqual(ordered.order.map(item => item.id), ['provider', 'consumer']);

  const cyclic = plan(parseManifest({ schema_version: 1, plugins: [
    legacy('a', { after: ['b'] }), legacy('b', { after: ['a'] }), legacy('free'),
  ] }));
  assert.equal(cyclic.rejected.size, 0, 'a cycle in after must not reject anything');
  assert.deepEqual(cyclic.order.map(item => item.id), ['free', 'a', 'b']);

  const unknown = plan(parseManifest({ schema_version: 1, plugins: [legacy('only', { after: ['absent'] })] }));
  assert.deepEqual(unknown.order.map(item => item.id), ['only']);
});

test('a legacy script registers its declared services', async () => {
  const { host, global, loaded } = makeLegacyHost({ one: modules => modules.register('ui.one', { ok: true }) });
  await host.apply(parseManifest({ schema_version: 1, plugins: [legacy('one', { provides: ['ui.one'] })] }));
  assert.deepEqual(loaded, ['one']);
  assert.equal(host.service('ui.one').ok, true);
  assert.equal(host.service('ui.missing'), undefined);
  const status = host.status();
  assert.deepEqual(status.plugins.map(item => ({ id: item.id, kind: item.kind, source: item.source })), [{ id: 'one', kind: 'legacy', source: '/one.js' }]);
  assert.deepEqual(status.services.map(item => item.name), ['ui.one']);
  assert.equal(typeof global.edgeModules.register, 'function');
});

test('a legacy script that fails or forgets a service never affects its neighbours', async () => {
  const { host } = makeLegacyHost({
    good: modules => modules.register('ui.good', 1),
    broken: 'error',
    forgetful: modules => modules.register('ui.other', 2),
  });
  const result = await host.apply(parseManifest({ schema_version: 1, plugins: [
    legacy('broken', { provides: ['ui.broken'] }),
    legacy('forgetful', { provides: ['ui.forgetful'] }),
    legacy('good', { provides: ['ui.good'] }),
  ] }));
  assert.deepEqual(result.mounted, ['good']);
  assert.equal(host.service('ui.good'), 1);
  assert.deepEqual(host.errors().map(item => item.code).sort(), ['ui.script_unavailable', 'ui.service_unregistered']);
});

test('a legacy entry is never re-executed, and unmounting removes its script', async () => {
  const { host, loaded, disposed } = makeLegacyHost({ one: modules => modules.register('ui.one', 1) });
  await host.apply(parseManifest({ schema_version: 1, plugins: [legacy('one', { provides: ['ui.one'] })] }));
  await host.apply(parseManifest({ schema_version: 1, plugins: [legacy('one', { version: '1.1.0', provides: ['ui.one'] })] }));
  assert.deepEqual(loaded, ['one'], 'a classic script must not be executed twice');
  assert.equal(host.status().plugins[0].version, '1.1.0');
  assert.ok(host.errors().some(item => item.code === 'ui.legacy_reload'));
  await host.apply(parseManifest({ schema_version: 1, plugins: [] }));
  assert.deepEqual(disposed, ['one']);
  assert.equal(host.service('ui.one'), undefined);
  assert.deepEqual(host.status().plugins, []);
});

test('the default loader tags its script and reports a failed load', async () => {
  const document = fakeDocument();
  const global = {};
  const host = createHost({
    document, global,
    loadModule: async () => ({ apply() {} }),
    readJson: async () => { throw new Error('not used'); },
    fetchImpl: async () => ({ ok: true }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  const applied = host.apply(parseManifest({ schema_version: 1, plugins: [
    legacy('one', { provides: ['ui.one'] }), legacy('two', { provides: ['ui.two'] }),
  ] }));
  const first = document.head.children.at(-1);
  assert.equal(first.tagName, 'SCRIPT');
  assert.equal(first.getAttribute('src'), '/one.js');
  assert.equal(first.getAttribute('data-plugin-script'), 'one');
  global.edgeModules.register('ui.one', 'first');
  first.dispatch('load');
  await new Promise(resolve => setImmediate(resolve));
  const second = document.head.children.at(-1);
  assert.equal(second.getAttribute('data-plugin-script'), 'two');
  second.dispatch('error');
  const result = await applied;
  assert.deepEqual(result.mounted, ['one']);
  assert.ok(host.errors().some(item => item.code === 'ui.script_unavailable'));
});

test('the page shell resolves modules through services', () => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const app = readFileSync(root + 'console/web/app.js', 'utf8');
  for (const name of ['SessionView', 'RunReview', 'InteractionCenter', 'CalibrationGuide', 'EdgeMap', 'EdgeCockpit', 'EdgeScanMap', 'calibrationMotion', 'calibrationResultRows']) {
    assert.doesNotMatch(app, new RegExp('\\b' + name + '\\b'), 'app.js must not reference ' + name);
  }
  assert.match(app, /window\.edgePlugins/, 'app.js must read the host handle');
});
