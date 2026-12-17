/* SDD-150. Shared language runtime for the public site.
   Loaded synchronously in <head> so the reading language is resolved before the
   body paints: an English visitor never sees the Chinese markup first.
   Dictionaries are plain data files that fill window.EDGE_I18N_DICT. */
(function () {
  'use strict';
  var KEY = 'edge-agent-lang';
  var CHINA = { 'Asia/Shanghai': 1, 'Asia/Chongqing': 1, 'Asia/Harbin': 1, 'Asia/Urumqi': 1, 'Asia/Kashgar': 1,
    'Asia/Hong_Kong': 1, 'Asia/Macau': 1, 'Asia/Taipei': 1 };
  var SELECTOR = '[data-i18n],[data-i18n-html],[data-i18n-attr]';
  var root = document.documentElement;
  var dict = window.EDGE_I18N_DICT = window.EDGE_I18N_DICT || {};
  dict['chrome.lang.switch'] = ['EN', '中文'];
  dict['chrome.lang.aria'] = ['切换为英文', 'Switch to Chinese'];

  function read(store) {
    try { return window[store].getItem(KEY); } catch (error) { return null; }
  }
  function write(store, value) {
    try { window[store].setItem(KEY, value); } catch (error) { /* storage unavailable */ }
  }

  // Pure resolution, also driven by the contract test with synthetic environments.
  // URL parameter, then the saved choice, then the browser language, then the time zone.
  function resolve(env) {
    var asked = (new URLSearchParams(env.search || '').get('lang') || '').toLowerCase();
    if (asked === 'zh' || asked === 'en') return asked;
    var saved = env.session || env.local;
    if (saved === 'zh' || saved === 'en') return saved;
    var primary = (env.languages || []).filter(Boolean)[0] || '';
    if (/^zh\b/i.test(primary)) return 'zh';
    if (env.timeZone in CHINA) return 'zh';
    return primary ? 'en' : 'zh';
  }

  function detect() {
    var search = window.location.search;
    var asked = (new URLSearchParams(search).get('lang') || '').toLowerCase();
    if (asked === 'zh' || asked === 'en') write('sessionStorage', asked);
    var languages = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language];
    var timeZone = '';
    try { timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (error) { timeZone = ''; }
    return resolve({ search: search, session: read('sessionStorage'), local: read('localStorage'),
      languages: Array.prototype.slice.call(languages || []), timeZone: timeZone });
  }

  var lang = detect();
  root.lang = lang === 'en' ? 'en' : 'zh-CN';
  if (lang !== 'zh') {
    // The markup is Chinese. Keep it out of sight until the dictionary has been applied.
    root.classList.add('i18n-pending');
    setTimeout(function () { root.classList.remove('i18n-pending'); }, 1500);
  }

  // entry = [Chinese, English]; a missing English falls back to the Chinese source.
  function t(key, vars, fallback) {
    var entry = dict[key];
    var value = entry ? entry[lang === 'en' ? 1 : 0] : undefined;
    if (value === undefined) value = entry ? entry[0] : (fallback === undefined ? key : fallback);
    if (!vars) return String(value);
    return String(value).replace(/\{(\w+)\}/g, function (match, name) {
      return name in vars ? vars[name] : match;
    });
  }

  function varsOf(el, name) {
    var raw = el.getAttribute('data-i18n-' + name);
    if (!raw) return undefined;
    try { return JSON.parse(raw); } catch (error) { return undefined; }
  }

  function has(key) { return Object.prototype.hasOwnProperty.call(dict, key); }

  // A missing entry (failed or stale dictionary) keeps what the markup already shows
  // instead of printing the key.
  function paint(el) {
    if (el.hasAttribute('data-i18n')) {
      var key = el.getAttribute('data-i18n');
      if (has(key)) el.textContent = t(key, varsOf(el, 'vars'));
    }
    if (el.hasAttribute('data-i18n-html')) {
      var htmlKey = el.getAttribute('data-i18n-html');
      if (has(htmlKey)) el.innerHTML = t(htmlKey);
    }
    if (el.hasAttribute('data-i18n-attr')) {
      var attrVars = varsOf(el, 'attr-vars') || {};
      el.getAttribute('data-i18n-attr').split(';').forEach(function (pair) {
        var cut = pair.indexOf(':');
        if (cut > 0) {
          var name = pair.slice(0, cut).trim();
          var attrKey = pair.slice(cut + 1).trim();
          if (has(attrKey)) el.setAttribute(name, t(attrKey, attrVars[name]));
        }
      });
    }
  }

  function apply(scope) {
    var host = scope || document;
    if (host.nodeType === 1 && host.matches(SELECTOR)) paint(host);
    var list = host.querySelectorAll(SELECTOR);
    for (var i = 0; i < list.length; i++) paint(list[i]);
  }

  // Dynamic text: mark the element so a later language switch repaints it in place.
  function put(el, key, vars, fallback) {
    if (!el || !has(key) && fallback === undefined) return el;
    el.setAttribute('data-i18n', key);
    if (vars) el.setAttribute('data-i18n-vars', JSON.stringify(vars)); else el.removeAttribute('data-i18n-vars');
    el.textContent = t(key, vars, fallback);
    return el;
  }

  function attr(el, name, key, vars, fallback) {
    if (!el || !has(key) && fallback === undefined) return el;
    var kept = (el.getAttribute('data-i18n-attr') || '').split(';').filter(function (pair) {
      return pair && pair.split(':')[0].trim() !== name;
    });
    kept.push(name + ':' + key);
    el.setAttribute('data-i18n-attr', kept.join(';'));
    if (vars) {
      var all = varsOf(el, 'attr-vars') || {};
      all[name] = vars;
      el.setAttribute('data-i18n-attr-vars', JSON.stringify(all));
    }
    el.setAttribute(name, t(key, vars, fallback));
    return el;
  }

  function use(next) {
    if (next !== 'zh' && next !== 'en' || next === lang) return;
    lang = next;
    write('localStorage', next);
    write('sessionStorage', next);
    root.lang = next === 'en' ? 'en' : 'zh-CN';
    apply();
    document.dispatchEvent(new CustomEvent('edge:langchange', { detail: { lang: next } }));
  }

  function toggle() { use(lang === 'zh' ? 'en' : 'zh'); }

  function ready() {
    apply();
    root.classList.remove('i18n-pending');
    var toggles = document.querySelectorAll('[data-lang-toggle]');
    for (var i = 0; i < toggles.length; i++) toggles[i].addEventListener('click', toggle);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();

  var api = { t: t, put: put, attr: attr, apply: apply, use: use, toggle: toggle, resolve: resolve };
  Object.defineProperty(api, 'lang', { enumerable: true, get: function () { return lang; } });
  window.EdgeI18N = api;
})();
