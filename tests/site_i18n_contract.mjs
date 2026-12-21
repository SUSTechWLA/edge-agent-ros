// SDD-150. Bilingual site contract: one runtime, one dictionary per page, no Chinese left in page scripts.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { posix } from 'node:path';
import test from 'node:test';
import { createContext, runInContext } from 'node:vm';

const root = new URL('../docs/site/', import.meta.url);
const text = file => readFileSync(new URL(file, root), 'utf8').replace(/\r\n/g, '\n');
const CJK = /[\u3400-\u9fff\uf900-\ufaff]/;
const TICK = String.fromCharCode(96);

const PAGES = [
  { page: 'index.html', dict: 'index.i18n.js', css: 'site.css', runtime: 'i18n.js' },
  { page: 'lab.html', dict: 'lab.i18n.js', css: 'lab.css', runtime: 'i18n.js' },
  { page: 'harness.html', dict: 'harness.i18n.js', css: 'harness.css', runtime: 'i18n.js' },
  { page: 'atlas/index.html', dict: 'atlas/atlas.i18n.js', css: 'atlas/atlas.css', runtime: '../i18n.js' },
  { page: 'explore/index.html', dict: 'explore/explore.i18n.js', css: 'explore/explore.css', runtime: '../i18n.js' },
  { page: 'missions/index.html', dict: 'missions/missions.i18n.js', css: 'missions/mission.css', runtime: '../i18n.js' },
  { page: 'survey/index.html', dict: 'survey/survey.i18n.js', css: 'survey/survey.css', runtime: '../i18n.js' },
  { page: 'survey/raw.html', dict: 'survey/survey.i18n.js', css: 'survey/raw.css', runtime: '../i18n.js' },
];
const DICTIONARIES = [...new Set(PAGES.map(entry => entry.dict))];
// Page scripts only. The frozen data files (lab-data.js, harness-data.js, harness-observer.js) are not scripts:
// they keep their bytes, and the page translates any Chinese value when it renders it.
const SCRIPTS = ['site.js', 'study.js', 'lab.js', 'harness.js', 'harness-world.js', 'atlas/atlas.js', 'survey/raw.js',
  'missions/mission.js', 'survey/survey.js', 'explore/explore.js', 'robot.js', 'harness-scene.js'];
const TEXT_ATTRS = ['aria-label', 'title', 'alt', 'placeholder', 'aria-valuetext'];

class FakeElement {
  constructor(attrs = {}) { this.attrs = { ...attrs }; this.nodeType = 1; this.textContent = ''; this.innerHTML = ''; }
  hasAttribute(name) { return Object.hasOwn(this.attrs, name); }
  getAttribute(name) { return this.hasAttribute(name) ? this.attrs[name] : null; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  matches(selector) { return selector.split(',').some(part => this.hasAttribute(part.trim().slice(1, -1))); }
}

// The runtime is a classic script for a browser; this sandbox is the smallest environment it needs.
function boot({ search = '', languages = ['zh-CN'], timeZone = 'Asia/Shanghai', saved = {}, elements = [], broken = false } = {}) {
  const calls = { classes: [], events: [], stored: {} };
  const element = {
    lang: '',
    classList: { add: name => calls.classes.push('+' + name), remove: name => calls.classes.push('-' + name) },
  };
  const document = {
    documentElement: element,
    readyState: 'complete',
    querySelectorAll: selector => elements.filter(el => el.matches(selector)),
    addEventListener() {},
    dispatchEvent: event => calls.events.push(event),
  };
  const storage = name => broken
    ? { getItem() { throw new Error('storage unavailable'); }, setItem() { throw new Error('storage unavailable'); } }
    : { getItem: () => saved[name] || null, setItem: (key, value) => { calls.stored[name] = value; } };
  const window = { location: { search }, localStorage: storage('localStorage'), sessionStorage: storage('sessionStorage') };
  const context = createContext({
    window, document, navigator: { languages, language: languages[0] || '' },
    Intl: { DateTimeFormat: () => ({ resolvedOptions: () => ({ timeZone }) }) },
    URLSearchParams, setTimeout: () => 0,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  });
  runInContext(text('i18n.js'), context, { filename: 'i18n.js' });
  return { api: window.EdgeI18N, dict: window.EDGE_I18N_DICT, element, calls };
}

function loadDictionary(file) {
  const window = {};
  runInContext(text(file), createContext({ window }), { filename: file });
  return window.EDGE_I18N_DICT || {};
}

const ENTITIES = { nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", '#39': "'", '#160': ' ' };
const norm = value => String(value).replace(/&(nbsp|amp|lt|gt|quot|apos|#39|#160);/g, (all, name) => ENTITIES[name])
  .replace(/\s+/g, ' ').trim();

const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);

// A tolerant tree for the hand-written pages: enough to read text, attributes and inner markup.
function parse(html) {
  const cleaned = html.replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '')
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, '');
  const tree = { tag: '#root', attrs: {}, children: [] };
  const stack = [tree];
  const tag = /<\/?([a-zA-Z][\w:-]*)((?:"[^"]*"|'[^']*'|[^>"'])*?)(\/?)>/g;
  let cursor = 0, match;
  while ((match = tag.exec(cleaned))) {
    if (match.index > cursor) stack.at(-1).children.push({ text: cleaned.slice(cursor, match.index) });
    cursor = tag.lastIndex;
    const lower = match[1].toLowerCase();
    if (match[0][1] === '/') {
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tag === lower) { stack[i].inner = cleaned.slice(stack[i].innerStart, match.index); stack.length = i; break; }
      }
      continue;
    }
    const attrs = {};
    for (const [, name, dq, sq, bare] of match[2].matchAll(/([^\s=/]+)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      attrs[name.toLowerCase()] = dq ?? sq ?? bare ?? '';
    }
    const node = { tag: lower, attrs, children: [], innerStart: cursor, inner: '' };
    stack.at(-1).children.push(node);
    if (!VOID.has(lower) && !match[3]) stack.push(node);
  }
  if (cursor < cleaned.length) stack.at(-1).children.push({ text: cleaned.slice(cursor) });
  for (const node of stack) node.inner = cleaned.slice(node.innerStart);
  return tree;
}

const textOf = node => node.children.map(child => (child.text === undefined ? textOf(child) : child.text)).join('');

function walk(node, visit, chain = []) {
  for (const child of node.children) {
    if (child.text !== undefined) { visit(child, chain); continue; }
    visit(child, [...chain, child]);
    walk(child, visit, [...chain, child]);
  }
}

// Balanced call arguments, so nested expressions such as toFixed(2) do not hide a key.
function callArguments(source, method) {
  const head = 'EdgeI18N.' + method + '(';
  const found = [];
  let at = source.indexOf(head);
  while (at >= 0) {
    let depth = 1, quote = null, i = at + head.length;
    for (; i < source.length && depth > 0; i++) {
      const ch = source[i];
      if (quote) { if (ch === '\\') i++; else if (ch === quote) quote = null; continue; }
      if (ch === '"' || ch === "'" || ch === TICK) quote = ch;
      else if (ch === '(') depth++;
      else if (ch === ')') depth--;
    }
    found.push(source.slice(at + head.length, i - 1));
    at = source.indexOf(head, i);
  }
  return found;
}

const literals = args => [...args.matchAll(/'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"/g)].map(m => m[1] ?? m[2]);

const runtime = boot();
const dictionary = { ...runtime.dict };
for (const file of DICTIONARIES) {
  for (const [key, entry] of Object.entries(loadDictionary(file))) {
    assert.ok(!Object.hasOwn(dictionary, key), file + ' redefines ' + key);
    dictionary[key] = entry;
  }
}

test('the runtime resolves the reading language from the URL, the saved choice, the browser and the time zone', () => {
  const { resolve } = runtime.api;
  const auto = { search: '', session: null, local: null };
  assert.equal(resolve({ ...auto, search: '?lang=en&at=blocked', languages: ['zh-CN'], timeZone: 'Asia/Shanghai' }), 'en');
  assert.equal(resolve({ ...auto, search: '?lang=zh', languages: ['en-US'], timeZone: 'Europe/Berlin' }), 'zh');
  assert.equal(resolve({ ...auto, session: 'en', local: 'zh', languages: ['zh-CN'], timeZone: 'Asia/Shanghai' }), 'en');
  assert.equal(resolve({ ...auto, local: 'zh', languages: ['en-US'], timeZone: 'Europe/Berlin' }), 'zh');
  assert.equal(resolve({ ...auto, languages: ['zh-CN'], timeZone: 'Europe/Berlin' }), 'zh');
  assert.equal(resolve({ ...auto, languages: ['zh-TW', 'en-US'], timeZone: 'Europe/Berlin' }), 'zh');
  assert.equal(resolve({ ...auto, languages: ['en-US', 'zh-CN'], timeZone: 'Europe/Berlin' }), 'en');
  assert.equal(resolve({ ...auto, languages: ['en-US'], timeZone: 'Asia/Shanghai' }), 'zh');
  assert.equal(resolve({ ...auto, languages: ['ja-JP'], timeZone: 'Asia/Tokyo' }), 'en');
  assert.equal(resolve({ ...auto, languages: [], timeZone: '' }), 'zh');
  assert.equal(resolve({ ...auto, search: '?at=blocked', languages: ['en-GB'], timeZone: 'Europe/London' }), 'en');

  const chinese = boot({ languages: ['zh-CN'], timeZone: 'Asia/Shanghai' });
  assert.equal(chinese.api.lang, 'zh');
  assert.equal(chinese.element.lang, 'zh-CN');
  assert.ok(!chinese.calls.classes.includes('+i18n-pending'), 'Chinese markup is never hidden');

  const english = boot({ languages: ['en-US'], timeZone: 'Europe/Berlin' });
  assert.equal(english.api.lang, 'en');
  assert.equal(english.element.lang, 'en');
  assert.ok(english.calls.classes.includes('+i18n-pending'), 'English markup must stay hidden until the dictionary applies');
  assert.ok(english.calls.classes.includes('-i18n-pending'));

  const asked = boot({ search: '?lang=en', languages: ['zh-CN'], timeZone: 'Asia/Shanghai', saved: { localStorage: 'zh' } });
  assert.equal(asked.api.lang, 'en');
  assert.equal(asked.calls.stored.sessionStorage, 'en', 'a shared link keeps its language while the tab stays open');
});

test('the runtime repaints marked text and attributes in place and remembers the choice', () => {
  const label = new FakeElement();
  const button = new FakeElement();
  const orphan = new FakeElement({ 'data-i18n': 'demo.orphan' });
  orphan.textContent = '保持中文';
  const { api, dict, element, calls } = boot({ languages: ['en-US'], timeZone: 'Europe/Berlin', elements: [label, button, orphan] });
  dict['demo.text'] = ['累计 {n} 点', '{n} points in total'];
  dict['demo.aria'] = ['播放', 'Play'];
  api.put(label, 'demo.text', { n: 12 });
  api.attr(button, 'aria-label', 'demo.aria');
  assert.equal(label.textContent, '12 points in total');
  assert.equal(button.getAttribute('aria-label'), 'Play');
  assert.equal(api.t('demo.text', { n: 3 }), '3 points in total');
  assert.equal(api.t('demo.missing'), 'demo.missing');
  assert.equal(api.t('demo.missing', null, 'fallback'), 'fallback');
  assert.equal(orphan.textContent, '保持中文', 'a missing key keeps the Chinese markup');
  api.put(orphan, 'demo.orphan');
  assert.equal(orphan.textContent, '保持中文', 'put() with a missing key keeps the current text');
  api.attr(button, 'title', 'demo.orphan');
  assert.equal(button.getAttribute('title'), null, 'attr() with a missing key keeps the current attribute');
  api.put(orphan, 'demo.orphan', null, '备用文本');
  assert.equal(orphan.textContent, '备用文本', 'put() falls back to the given text');

  api.use('zh');
  assert.equal(api.lang, 'zh');
  assert.equal(element.lang, 'zh-CN');
  assert.equal(label.textContent, '累计 12 点');
  assert.equal(button.getAttribute('aria-label'), '播放');
  assert.deepEqual(calls.stored, { localStorage: 'zh', sessionStorage: 'zh' });
  assert.equal(calls.events.at(-1).type, 'edge:langchange');
  assert.equal(calls.events.at(-1).detail.lang, 'zh');

  api.toggle();
  assert.equal(api.lang, 'en');
  assert.equal(label.textContent, '12 points in total');
  api.use('fr');
  assert.equal(api.lang, 'en', 'unknown languages are ignored');
});

test('the runtime still shows and switches the language when storage is unavailable', () => {
  const label = new FakeElement();
  const { api, dict, element, calls } = boot({ search: '?lang=en', languages: ['zh-CN'], timeZone: 'Asia/Shanghai', elements: [label], broken: true });
  dict['demo.text'] = ['累计 {n} 点', '{n} points in total'];
  assert.equal(api.lang, 'en', 'a shared link still wins without storage');
  assert.equal(element.lang, 'en');
  api.put(label, 'demo.text', { n: 4 });
  assert.equal(label.textContent, '4 points in total');
  api.toggle();
  assert.equal(api.lang, 'zh');
  assert.equal(element.lang, 'zh-CN');
  assert.equal(label.textContent, '累计 4 点');
  assert.deepEqual(calls.stored, {}, 'nothing is remembered');
  assert.equal(calls.events.at(-1).type, 'edge:langchange');
});

test('every dictionary entry is a Chinese and an English string', () => {
  // The dictionary is built inside the vm realm, so compare copies made in this one.
  assert.deepEqual([...runtime.dict['chrome.lang.switch']], ['EN', '中文']);
  assert.deepEqual([...runtime.dict['chrome.lang.aria']], ['切换为英文', 'Switch to Chinese']);
  for (const file of DICTIONARIES) {
    const entries = Object.entries(loadDictionary(file));
    assert.ok(entries.length > 0, file + ' is empty');
    for (const [key, entry] of entries) {
      assert.match(key, /^[a-z][\w.]*$/, file + ' key ' + key);
      assert.ok(Array.isArray(entry) && entry.length === 2, file + ' ' + key + ' needs [Chinese, English]');
      for (const value of entry) assert.equal(typeof value, 'string');
      assert.ok(entry[0].trim() && entry[1].trim(), file + ' ' + key + ' has an empty translation');
      assert.doesNotMatch(entry[1], CJK, file + ' ' + key + ' keeps Chinese in the English text');
    }
  }
});

test('every page loads the runtime first, its dictionary, a header toggle and the pending style', () => {
  for (const { page, dict, css, runtime: runtimeSrc } of PAGES) {
    const html = text(page);
    const headEnd = html.indexOf('</head>');
    const runtimeAt = html.indexOf('<script src="' + runtimeSrc + '?v=i18n-1"></script>');
    // The tag is relative to the page, while dict names the file from the site root.
    const dictSrc = posix.relative(posix.dirname(page), dict);
    const version = page === 'index.html' ? 'adaptive-1' : 'trek-1';
    const dictAt = html.indexOf('<script defer src="' + dictSrc + '?v=' + version + '"></script>');
    assert.ok(runtimeAt > 0 && runtimeAt < headEnd, page + ' must load the runtime synchronously in the head');
    assert.ok(dictAt > runtimeAt && dictAt < headEnd, page + ' must load its dictionary after the runtime');
    for (const script of html.slice(0, headEnd).matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)) {
      if (!script[1].includes('i18n.js')) assert.ok(script.index > dictAt, page + ' loads ' + script[1] + ' before its dictionary');
    }
    const header = html.match(/<header\b[\s\S]*?<\/header>/i);
    assert.ok(header, page + ' has no header');
    assert.match(header[0], /<button\b[^>]*\bdata-lang-toggle\b[^>]*>/, page + ' needs a language toggle in the header');
    assert.match(header[0], /data-i18n="chrome\.lang\.switch"/, page + ' toggle label');
    assert.match(header[0], /data-i18n-attr="aria-label:chrome\.lang\.aria"/, page + ' toggle accessible name');
    assert.match(text(css), /html\.i18n-pending\s+body\s*\{\s*visibility:\s*hidden/, page + ' needs the pending style in ' + css);
    assert.match(html, /<html\b[^>]*\blang="zh-CN"/, page + ' keeps Chinese as the document language');
  }
});

test('every Chinese text and attribute on a page is bound to a translated key', () => {
  for (const { page } of PAGES) {
    const tree = parse(text(page));
    walk(tree, (node, chain) => {
      // Without scripting nothing can be translated, so the content of <noscript> keeps its Chinese text.
      const inside = node.text === undefined ? chain.slice(0, -1) : chain;
      if (inside.some(el => el.tag === 'noscript')) return;
      if (node.text !== undefined) {
        if (CJK.test(node.text) && !chain.some(el => el.attrs['data-i18n'] || el.attrs['data-i18n-html'])) {
          assert.fail(page + ': untranslated text "' + norm(node.text).slice(0, 40) + '"');
        }
        return;
      }
      const where = page + ' <' + node.tag + '>';
      const key = node.attrs['data-i18n'];
      if (key !== undefined) {
        assert.ok(dictionary[key], where + ' uses missing key ' + key);
        assert.ok(node.children.every(child => child.text !== undefined), where + ' data-i18n="' + key + '" must contain text only');
        assert.equal(norm(textOf(node)), norm(dictionary[key][0]), where + ' Chinese text differs from ' + key);
      }
      const htmlKey = node.attrs['data-i18n-html'];
      if (htmlKey !== undefined) {
        assert.ok(dictionary[htmlKey], where + ' uses missing key ' + htmlKey);
        assert.equal(norm(node.inner), norm(dictionary[htmlKey][0]), where + ' Chinese markup differs from ' + htmlKey);
      }
      const bound = (node.attrs['data-i18n-attr'] || '').split(';').filter(Boolean).map(pair => pair.split(':').map(part => part.trim()));
      for (const [name, attrKey] of bound) {
        assert.ok(dictionary[attrKey], where + ' uses missing key ' + attrKey);
        // The runtime writes a bound attribute that the markup leaves out, such as the toggle's accessible name.
        if (node.attrs[name] !== undefined) {
          assert.equal(norm(node.attrs[name]), norm(dictionary[attrKey][0]), where + ' ' + name + ' differs from ' + attrKey);
        }
      }
      const names = node.tag === 'meta' && node.attrs.name === 'description' ? [...TEXT_ATTRS, 'content'] : TEXT_ATTRS;
      for (const name of names) {
        const value = node.attrs[name];
        if (value === undefined || !CJK.test(value)) continue;
        assert.ok(bound.some(([boundName]) => boundName === name), where + ' ' + name + ' is not translated');
      }
    });
  }
});

test('the redirect stub stays script-free and readable in both languages', () => {
  const stub = text('player/index.html');
  assert.doesNotMatch(stub, /<script\b/i, 'the stub must not depend on the runtime');
  assert.match(stub, /0;url=\.\.\/survey\/index\.html/, 'the stub must keep redirecting to the survey page');
  const link = stub.match(/<a\b[^>]*href="\.\.\/survey\/index\.html"[^>]*>([^<]+)<\/a>/);
  assert.ok(link, 'the stub needs a visible link to the survey page');
  assert.match(link[1], CJK, 'the stub link keeps its Chinese text');
  assert.match(link[1], /[A-Za-z]+(?: [A-Za-z-]+){3,}/, 'the stub link needs an English sentence');
  const title = stub.match(/<title>([^<]+)<\/title>/);
  assert.ok(title && CJK.test(title[1]) && /[A-Za-z]{4,}/.test(title[1]), 'the stub title needs both languages');
});

test('page scripts carry no Chinese and only use keys that exist', () => {
  for (const file of SCRIPTS) {
    const source = text(file);
    assert.doesNotMatch(source, CJK, file + ' still contains Chinese');
    for (const method of ['t', 'put', 'attr']) {
      for (const args of callArguments(source, method)) {
        const found = literals(args);
        const key = method === 'attr' ? found[1] : found[0];
        if (key !== undefined) assert.ok(dictionary[key], file + ' uses missing key ' + key);
      }
    }
    for (const [, kind, value] of source.matchAll(/data-i18n(-html|-attr)?="([^"]+)"/g)) {
      for (const key of kind === '-attr' ? value.split(';').map(pair => pair.split(':')[1]) : [value]) {
        assert.ok(dictionary[key.trim()], file + ' markup uses missing key ' + key);
      }
    }
  }
});

test('SDD-179 AC-4: both languages state model tradeoffs, regressions and limits', () => {
  const dict = loadDictionary('index.i18n.js');
  for (const locale of [0, 1]) {
    const copy = key => dict['home.adaptive.' + key][locale];
    assert.match(copy('models'), /Qwen3-1\.7B.*DeepSeek Flash/);
    assert.match(copy('cost'), /54.*73.*23.*1\.53.*9\.56/);
    assert.match(copy('limit'), /8\/10.*5\/10/);
    assert.match(copy('long'), /380.*28/);
    assert.match(copy('long'), locale ? /remain unverified/ : /仍待验证/);
  }
});

test('SDD-179 research headings, paper language and citation agree with Wiki 09', () => {
  const dict = loadDictionary('index.i18n.js');
  const title = 'Language-Driven Embodied Autonomy for Long-Horizon Complex Tasks in Open-World Environments';
  const wiki = 'https://github.com/SUSTechWLA/edge-agent-ros/wiki/';
  assert.equal(dict['home.research.title'][1] + ' ' + dict['home.research.subtitle'][1], title);
  assert.deepEqual([...dict['home.research.formal']], ['面向开放世界环境中长程复杂任务的语言驱动具身自主性', title]);
  assert.deepEqual([...dict['home.research.paperUrl']], [wiki + 'Paper', wiki + 'Paper-English']);
  assert.ok(text('index.html').replace(/<\/?span>/g, '').includes('<p class="paper-title" lang="en">' + title + '</p>'));
  assert.ok(text('index.html').includes('data-i18n-attr="href:home.research.paperUrl;title:home.research.formal"'));
});
