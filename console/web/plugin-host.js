// Console UI plugin host (SDD-084, extended by SDD-087).
//
// A small, stable registry for the Console page: it reads a declarative manifest,
// resolves named services, mounts plugin modules into named slots, carries typed
// in-page events, and drains or unmounts one plugin without touching its neighbours.
//
// Two kinds of entry share one manifest:
//   * module  - an ES module exporting apply(ctx). It owns a slot root, never shares
//               globals, and can be drained, remounted and version-swapped in place.
//   * legacy  - an existing classic script. The host injects it in declared order and
//               registers the services it announces through window.edgeModules. The host
//               cannot revoke a classic script's global bindings or document listeners,
//               so a legacy entry is loaded once per page and never re-executed.
//
// Plugins never share globals: every value crosses the boundary through ctx or the
// service registry, and every registration is undone when the plugin is drained. The
// host owns slots, service identity and lifecycle; a plugin owns its DOM, its state and
// its styles. This is not a second plugin framework for the backend: it is the page-side
// counterpart of the same Plugin / Service / Consumer split, with no model-facing Tool
// and no persistent ledger.
'use strict';

const MANIFEST_URL = '/plugins/manifest.json';
const MAX_PLUGINS = 32;
const REFRESH_MS = 8000;
const ID = /^[a-z][a-z0-9-]{0,47}$/;
const VERSION = /^\d+\.\d+\.\d+$/;
const NAME = /^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$/;
const MODULE = /^\/[A-Za-z0-9._/-]+\.js$/;
const SCRIPT = /^\/[A-Za-z0-9._/-]+\.js(?:\?[A-Za-z0-9._=&-]+)?$/;
const STYLE = /^\/[A-Za-z0-9._/-]+\.css$/;
const KINDS = ['module', 'legacy'];

function fail(code, message, detail) {
  const error = new Error(message);
  error.code = code;
  if (detail !== undefined) error.detail = detail;
  return error;
}

// FNV-1a: stable, dependency-free, and never a code digest (see binding below).
function digest(text) {
  let hash = 0x811c9dc5;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, '0');
}

function names(value, field, id, max) {
  if (!Array.isArray(value) || value.length > max) throw fail('ui.manifest_invalid', field + ' must be a bounded array', id);
  for (const item of value) if (typeof item !== 'string') throw fail('ui.manifest_invalid', field + ' must hold strings', id);
  return value;
}

function unique(value, field, id) {
  if (new Set(value).size !== value.length) throw fail('ui.manifest_invalid', field + ' must be unique', id);
  return value;
}

function afterOf(entry, id) {
  const after = unique(names(entry.after ?? [], 'after', id, 16), 'after', id);
  for (const other of after) if (!ID.test(other) || other === id) throw fail('ui.manifest_invalid', 'after must hold other plugin ids', id);
  return after;
}

export function parseManifest(raw) {
  if (!raw || typeof raw !== 'object' || raw.schema_version !== 1) throw fail('ui.manifest_invalid', 'unsupported manifest schema');
  if (!Array.isArray(raw.plugins) || raw.plugins.length > MAX_PLUGINS) throw fail('ui.manifest_invalid', 'plugins must be a bounded array');
  const seen = new Set();
  return raw.plugins.map(entry => {
    if (!entry || typeof entry !== 'object') throw fail('ui.manifest_invalid', 'a plugin entry must be an object');
    const id = entry.id;
    if (typeof id !== 'string' || !ID.test(id) || seen.has(id)) throw fail('ui.manifest_invalid', 'plugin id must be unique and lowercase', id);
    seen.add(id);
    if (typeof entry.version !== 'string' || !VERSION.test(entry.version)) throw fail('ui.manifest_invalid', 'version must be MAJOR.MINOR.PATCH', id);
    const kind = entry.kind === undefined ? 'module' : entry.kind;
    if (!KINDS.includes(kind)) throw fail('ui.manifest_invalid', 'kind must be module or legacy', id);
    const provides = unique(names(entry.provides ?? [], 'provides', id, 16), 'provides', id);
    const requires = unique(names(entry.requires ?? [], 'requires', id, 16), 'requires', id);
    for (const name of [...provides, ...requires]) if (!NAME.test(name)) throw fail('ui.manifest_invalid', 'service names must be lowercase', id);
    if (provides.some(name => requires.includes(name))) throw fail('ui.manifest_invalid', 'a plugin cannot require a service it provides', id);
    const after = afterOf(entry, id);

    if (kind === 'legacy') {
      // A legacy entry borrows discovery, order and the service registry. It owns no
      // slot root, so it declares neither slots nor styles, and it orders with `after`
      // because existing modules reference each other in both directions.
      if (entry.module !== undefined) throw fail('ui.manifest_invalid', 'a legacy entry declares script, not module', id);
      if (typeof entry.script !== 'string' || !SCRIPT.test(entry.script)) throw fail('ui.manifest_invalid', 'script must be a root-relative .js path', id);
      if (names(entry.slots ?? [], 'slots', id, 8).length) throw fail('ui.manifest_invalid', 'a legacy entry owns no slots', id);
      if (requires.length) throw fail('ui.manifest_invalid', 'a legacy entry orders with after, not requires', id);
      if (entry.root !== undefined) throw fail('ui.manifest_invalid', 'a legacy entry declares no root', id);
      if (names(entry.styles ?? [], 'styles', id, 8).length) throw fail('ui.manifest_invalid', 'a legacy entry declares no styles', id);
      return { id, version: entry.version, kind, script: entry.script, root: 'div', slots: [], provides, requires: [], after, styles: [] };
    }

    if (entry.script !== undefined) throw fail('ui.manifest_invalid', 'a module entry declares module, not script', id);
    if (typeof entry.module !== 'string' || !MODULE.test(entry.module)) throw fail('ui.manifest_invalid', 'module must be a root-relative .js path', id);
    const slots = names(entry.slots, 'slots', id, 8);
    if (!slots.length || slots.some(slot => !ID.test(slot)) || new Set(slots).size !== slots.length) {
      throw fail('ui.manifest_invalid', 'slots must be unique lowercase names', id);
    }
    const styles = names(entry.styles ?? [], 'styles', id, 8);
    for (const href of styles) if (!STYLE.test(href)) throw fail('ui.manifest_invalid', 'styles must be root-relative .css paths', id);
    const root = entry.root === undefined ? 'div' : entry.root;
    if (root !== 'div' && root !== 'span') throw fail('ui.manifest_invalid', 'root must be div or span', id);
    return { id, version: entry.version, kind, module: entry.module, root, slots, provides, requires, after, styles };
  });
}

// `after` only orders loading. Existing modules reference each other in both
// directions, so a cycle is tolerated: whatever still cannot be placed keeps its
// declaration order instead of being rejected.
function orderAfter(entries) {
  const present = new Set(entries.map(entry => entry.id));
  const placed = [];
  const done = new Set();
  let remaining = entries.slice();
  for (let progress = true; progress && remaining.length;) {
    progress = false;
    const deferred = [];
    for (const entry of remaining) {
      const ready = entry.after.every(id => !present.has(id) || done.has(id));
      if (ready) { placed.push(entry); done.add(entry.id); progress = true; } else deferred.push(entry);
    }
    remaining = deferred;
  }
  return placed.concat(remaining);
}

// Resolve providers, reject conflicts and cycles, and order survivors dependencies-first.
export function plan(entries) {
  const rejected = new Map();
  const byId = new Map(entries.map(entry => [entry.id, entry]));
  const providers = new Map();
  for (const entry of entries) {
    for (const name of entry.provides) {
      if (!providers.has(name)) providers.set(name, []);
      providers.get(name).push(entry.id);
    }
  }
  for (const [name, ids] of providers) {
    if (ids.length > 1) for (const id of ids) rejected.set(id, { code: 'ui.service_conflict', message: 'service ' + name + ' has ' + ids.length + ' providers' });
  }
  for (const entry of entries) {
    if (rejected.has(entry.id)) continue;
    for (const name of entry.requires) if (!providers.has(name)) rejected.set(entry.id, { code: 'ui.service_missing', message: 'no provider declares ' + name });
  }
  const state = new Map();
  const visit = (id, trail) => {
    if (rejected.has(id) || state.get(id) === 'done') return;
    if (state.get(id) === 'open') {
      rejected.set(id, { code: 'ui.dependency_cycle', message: 'dependency cycle ' + trail.concat(id).join(' -> ') });
      return;
    }
    state.set(id, 'open');
    for (const name of byId.get(id).requires) for (const providerId of providers.get(name) || []) if (providerId !== id) visit(providerId, trail.concat(id));
    state.set(id, 'done');
  };
  for (const entry of entries) visit(entry.id, []);
  for (let changed = true; changed;) {
    changed = false;
    for (const entry of entries) {
      if (rejected.has(entry.id)) continue;
      for (const name of entry.requires) {
        const ids = providers.get(name) || [];
        if (!ids.length || ids.some(id => rejected.has(id))) {
          rejected.set(entry.id, { code: 'ui.service_missing', message: 'the provider of ' + name + ' is unavailable' });
          changed = true;
          break;
        }
      }
    }
  }
  const order = [];
  const placed = new Set();
  const emit = id => {
    if (placed.has(id) || rejected.has(id)) return;
    placed.add(id);
    for (const name of byId.get(id).requires) for (const providerId of providers.get(name) || []) if (providerId !== id) emit(providerId);
    order.push(byId.get(id));
  };
  for (const entry of entries) emit(entry.id);
  return { order: orderAfter(order), rejected, providers, byId };
}

// The binding covers the manifest entry and the versions it depends on, never the
// provider's source or image: a behaviour change must raise the declared version.
export function bindingOf(entry, providers, byId) {
  const deps = entry.requires.map(name => [name, (providers.get(name) || []).map(id => (byId.get(id) || {}).version || '').join(',')]);
  return digest(JSON.stringify([entry, deps]));
}

export function createHost(env) {
  const document = env.document;
  const loadModule = env.loadModule;
  const readJson = env.readJson;
  const fetchImpl = env.fetchImpl;
  const globalObject = env.global || (typeof window !== 'undefined' ? window : globalThis);
  // Native timer functions must keep their global receiver: detaching them into a
  // plain object makes every call throw "Illegal invocation" in a browser.
  const timers = env.timers || {
    setTimeout: (handler, delay) => setTimeout(handler, delay),
    clearTimeout: handle => clearTimeout(handle),
  };
  const refreshMs = env.refreshMs ?? REFRESH_MS;
  const manifestUrl = env.manifestUrl || MANIFEST_URL;
  const loadScript = env.loadScript || (entry => new Promise((resolve, reject) => {
    const element = document.createElement('script');
    element.setAttribute('src', entry.script);
    element.setAttribute('data-plugin-script', entry.id);
    element.addEventListener('load', () => resolve(() => element.remove()));
    element.addEventListener('error', () => reject(fail('ui.script_unavailable', 'the script failed to load: ' + entry.script, entry.id)));
    (document.head || document.documentElement).append(element);
  }));

  const services = new Map();     // service name -> { name, pluginId, version, value }
  const instances = new Map();    // plugin id -> instance
  const listeners = new Map();    // event type -> Set(handler)
  const errors = [];
  let mountOrder = [];
  let declaredCount = 0;
  let stopped = false;
  let timer = null;
  let registrar = null;

  function report(error) {
    const record = { code: error && error.code || 'ui.error', message: error && error.message || String(error), detail: error && error.detail };
    errors.push(record);
    if (errors.length > 64) errors.shift();
    if (env.onError) env.onError(record);
  }

  // The one global a legacy module may write. It is optional everywhere it is used, so a
  // module loaded outside this host behaves exactly as before.
  function ensureRegistrar() {
    if (registrar) return registrar;
    const existing = globalObject.edgeModules;
    if (existing && typeof existing.register === 'function' && typeof existing.take === 'function') {
      registrar = existing;
      return registrar;
    }
    const pending = new Map();
    registrar = {
      register(name, value) { if (typeof name === 'string') pending.set(name, value); return value; },
      has: name => pending.has(name),
      take(name) { const value = pending.get(name); pending.delete(name); return value; },
      clear: () => pending.clear(),
    };
    globalObject.edgeModules = registrar;
    return registrar;
  }

  function emit(type, payload) {
    if (typeof type !== 'string' || !NAME.test(type)) throw fail('ui.event_invalid', 'event type must be lowercase', type);
    const handlers = listeners.get(type);
    if (!handlers) return 0;
    let delivered = 0;
    for (const handler of [...handlers]) {
      try { handler(payload); delivered += 1; } catch (error) { report(error); }
    }
    return delivered;
  }

  function subscribe(type, handler) {
    if (typeof type !== 'string' || !NAME.test(type)) throw fail('ui.event_invalid', 'event type must be lowercase', type);
    if (typeof handler !== 'function') throw fail('ui.event_invalid', 'an event handler must be a function', type);
    if (!listeners.has(type)) listeners.set(type, new Set());
    const set = listeners.get(type);
    set.add(handler);
    return () => set.delete(handler);
  }

  function unmount(instance) {
    if (instance.state === 'unmounted') return;
    instance.state = 'draining';
    instance.controller.abort();
    for (const dispose of [...instance.disposers].reverse()) {
      try { dispose(); } catch (error) { report(error); }
    }
    instance.disposers.length = 0;
    for (const unsubscribe of instance.subscriptions) unsubscribe();
    instance.subscriptions.length = 0;
    for (const root of instance.roots) root.remove();
    for (const link of instance.styles) link.remove();
    for (const name of instance.provided) if (services.get(name)?.pluginId === instance.entry.id) services.delete(name);
    instance.state = 'unmounted';
    instances.delete(instance.entry.id);
    mountOrder = mountOrder.filter(id => id !== instance.entry.id);
  }

  function blankInstance(entry, binding) {
    return {
      entry, binding,
      roots: [], styles: [], disposers: [], subscriptions: [], provided: [],
      controller: new AbortController(),
      state: 'mounting',
      services: new Map(),
    };
  }

  // A legacy entry: inject the classic script, wait for it, then adopt the services it
  // announced. The script's own globals and listeners stay with the script.
  async function mountLegacy(entry, binding) {
    const instance = blankInstance(entry, binding);
    const registry = ensureRegistrar();
    try {
      registry.clear();
      const dispose = await loadScript(entry);
      if (typeof dispose === 'function') instance.disposers.push(dispose);
      for (const name of entry.provides) {
        if (!registry.has(name)) throw fail('ui.service_unregistered', 'the script did not register ' + name, entry.id);
        services.set(name, { name, pluginId: entry.id, version: entry.version, value: registry.take(name) });
        instance.provided.push(name);
      }
      registry.clear();
      instance.state = 'mounted';
      instances.set(entry.id, instance);
      mountOrder.push(entry.id);
      return instance;
    } catch (error) {
      report(error);
      instance.state = 'mounting';
      unmount(instance);
      throw error;
    }
  }

  async function mount(entry, binding) {
    const instance = blankInstance(entry, binding);
    try {
      for (const name of entry.slots) {
        const slot = document.querySelector('[data-slot="' + name + '"]');
        if (!slot) throw fail('ui.slot_missing', 'this page has no slot named ' + name, entry.id);
        const root = document.createElement(entry.root);
        root.setAttribute('data-plugin', entry.id);
        slot.append(root);
        instance.roots.push(root);
      }
      for (const href of entry.styles) {
        const link = document.createElement('link');
        link.setAttribute('rel', 'stylesheet');
        link.setAttribute('href', href);
        link.setAttribute('data-plugin-style', entry.id);
        document.head.append(link);
        instance.styles.push(link);
      }
      const ctx = {
        id: entry.id,
        version: entry.version,
        binding,
        signal: instance.controller.signal,
        alive: () => instance.state === 'mounting' || instance.state === 'mounted',
        hasSlot: name => entry.slots.includes(name),
        slot: name => {
          const index = entry.slots.indexOf(name);
          if (index < 0) throw fail('ui.slot_missing', 'slot ' + name + ' is not declared by this plugin', entry.id);
          return instance.roots[index];
        },
        provide: (name, value) => {
          if (!entry.provides.includes(name)) throw fail('ui.service_undeclared', 'service ' + name + ' is not declared by this plugin', entry.id);
          if (instance.state !== 'mounting' && instance.state !== 'mounted') throw fail('ui.plugin_stopped', 'the plugin is no longer accepting registrations', entry.id);
          services.set(name, { name, pluginId: entry.id, version: entry.version, value });
          instance.provided.push(name);
        },
        service: name => {
          if (!entry.requires.includes(name)) throw fail('ui.service_undeclared', 'service ' + name + ' is not required by this plugin', entry.id);
          const resolved = instance.services.get(name);
          if (!resolved) throw fail('ui.service_missing', 'service ' + name + ' was not resolved at mount', entry.id);
          return resolved;
        },
        on: (type, handler) => { instance.subscriptions.push(subscribe(type, handler)); },
        emit,
        onDispose: disposer => { if (typeof disposer === 'function') instance.disposers.push(disposer); },
        fetch: (url, options = {}) => {
          const timeout = options.timeout ?? 0;
          const rest = { ...options };
          delete rest.timeout;
          let signal = instance.controller.signal;
          if (timeout > 0 && typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
            signal = typeof AbortSignal.any === 'function' ? AbortSignal.any([instance.controller.signal, AbortSignal.timeout(timeout)]) : instance.controller.signal;
          }
          return fetchImpl(url, { cache: 'no-store', credentials: 'omit', ...rest, signal });
        },
      };
      const module = await loadModule(entry.module + '?v=' + encodeURIComponent(entry.version));
      if (typeof module?.apply !== 'function') throw fail('ui.module_invalid', 'the module must export apply(ctx)', entry.id);
      for (const name of entry.requires) {
        const resolved = services.get(name);
        if (!resolved) throw fail('ui.service_missing', 'service ' + name + ' has no mounted provider', entry.id);
        instance.services.set(name, resolved.value);
      }
      const dispose = await module.apply(ctx);
      if (typeof dispose === 'function') instance.disposers.push(dispose);
      instance.state = 'mounted';
      instances.set(entry.id, instance);
      mountOrder.push(entry.id);
      return instance;
    } catch (error) {
      report(error);
      instance.state = 'mounting';
      unmount(instance);
      throw error;
    }
  }

  async function apply(entries) {
    declaredCount = entries.length;
    const { order, rejected, providers, byId } = plan(entries);
    const wanted = new Map(order.map(entry => [entry.id, bindingOf(entry, providers, byId)]));
    const stale = [];
    for (const instance of instances.values()) {
      const next = wanted.get(instance.entry.id);
      if (next === undefined) { stale.push(instance); continue; }
      if (next === instance.binding) continue;
      if (instance.entry.kind === 'legacy') {
        // Re-executing a classic script would redeclare its top-level const and throw.
        // Record the new declaration; a page refresh is the only way to pick it up.
        instance.entry = byId.get(instance.entry.id);
        instance.binding = next;
        report(fail('ui.legacy_reload', 'a legacy module cannot be reloaded in place; refresh the page', instance.entry.id));
        continue;
      }
      stale.push(instance);
    }
    for (const instance of [...stale].reverse()) unmount(instance);
    for (const entry of order) {
      if (instances.has(entry.id)) continue;
      try {
        if (entry.kind === 'legacy') await mountLegacy(entry, wanted.get(entry.id));
        else await mount(entry, wanted.get(entry.id));
      } catch (error) {
        for (const id of mountOrder.filter(other => byId.get(other)?.requires.some(name => entry.provides.includes(name)))) {
          const dependent = instances.get(id);
          if (dependent) unmount(dependent);
        }
      }
    }
    return { mounted: [...instances.keys()], rejected: [...rejected].map(([id, why]) => ({ id, ...why })) };
  }

  async function refresh() {
    if (stopped) return;
    try {
      // Discovery never stops: a hidden tab, an unreadable manifest or a rejected
      // plugin must not leave the host idle, and a bad manifest never tears down
      // the plugins that are already mounted.
      const entries = parseManifest(await readJson(manifestUrl));
      await apply(entries);
    } catch (error) {
      report(error);
    } finally {
      if (!stopped) timer = timers.setTimeout(refresh, refreshMs);
    }
  }

  return {
    start() { stopped = false; return refresh(); },
    stop() { stopped = true; if (timer) timers.clearTimeout(timer); timer = null; },
    reload: refresh,
    apply,
    emit,
    on: subscribe,
    // Read-only resolution for the page shell. Plugins still go through ctx.service.
    service: name => (services.has(name) ? services.get(name).value : undefined),
    errors: () => errors.slice(),
    status: () => ({
      declared: declaredCount,
      plugins: [...instances.values()].map(instance => ({
        id: instance.entry.id,
        kind: instance.entry.kind,
        version: instance.entry.version,
        binding: instance.binding,
        state: instance.state,
        slots: instance.entry.slots.slice(),
        source: instance.entry.kind === 'legacy' ? instance.entry.script : instance.entry.module,
      })),
      services: [...services.values()].map(service => ({ name: service.name, pluginId: service.pluginId, version: service.version })),
      errors: errors.slice(),
    }),
  };
}

export function boot(env = {}) {
  const host = createHost({
    document: env.document || document,
    loadModule: env.loadModule || (path => import(path)),
    loadScript: env.loadScript,
    global: env.global,
    readJson: env.readJson || (async url => {
      const result = await fetch(url, { cache: 'no-store', credentials: 'omit', signal: AbortSignal.timeout(4000) });
      if (!result.ok) throw fail('ui.manifest_unavailable', 'manifest request failed with HTTP ' + result.status, url);
      return result.json();
    }),
    fetchImpl: env.fetchImpl || ((url, options) => fetch(url, options)),
    timers: env.timers,
    refreshMs: env.refreshMs,
    manifestUrl: env.manifestUrl,
    onError: env.onError,
  });
  host.started = host.start();
  return host;
}

if (typeof document !== 'undefined' && typeof fetch === 'function') {
  // Host-owned handle for operators and acceptance tests; plugins never write globals.
  window.edgePlugins = boot();
}
