/* Console theme switch: light by default, remembered per browser, no flash of the wrong theme. */
(function () {
  var KEY = 'edge-theme';
  var root = document.documentElement;
  var stored = null;
  try { stored = localStorage.getItem(KEY); } catch (e) {}
  var theme = stored === 'dark' || stored === 'light' ? stored : 'light';
  root.setAttribute('data-theme', theme);

  function label(t) { return t === 'dark' ? '浅色' : '深色'; }

  function paint(buttons) {
    var current = root.getAttribute('data-theme');
    for (var i = 0; i < buttons.length; i++) {
      var b = buttons[i];
      b.setAttribute('aria-pressed', current === 'dark' ? 'true' : 'false');
      b.setAttribute('title', '切换到' + label(current) + '主题');
      var text = b.querySelector('.theme-toggle-text');
      if (text) text.textContent = label(current);
    }
  }

  var buttons = [];
  function set(t) {
    root.setAttribute('data-theme', t);
    try { localStorage.setItem(KEY, t); } catch (e) {}
    paint(buttons);
    window.dispatchEvent(new CustomEvent('edge-theme', { detail: { theme: t } }));
  }

  function mount() {
    var host = null;
    var candidates = ['.topbar .connection', 'header .top-inner', '.top-inner', 'header .top',
      '.topbar', 'header .connection', 'header .wrap', 'header', 'body'];
    for (var i = 0; i < candidates.length && !host; i++) {
      host = document.querySelector(candidates[i]);
    }
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'theme-toggle';
    button.setAttribute('aria-label', '切换深浅主题');
    button.innerHTML = '<span class="theme-toggle-icon" aria-hidden="true"></span>' +
      '<span class="theme-toggle-text"></span>';
    button.addEventListener('click', function () {
      set(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
    });
    if (host) host.appendChild(button);
    else { button.classList.add('theme-toggle-floating'); document.body.appendChild(button); }
    buttons.push(button);
    paint(buttons);
  }

  window.addEventListener('storage', function (ev) {
    if (ev.key === KEY && (ev.newValue === 'dark' || ev.newValue === 'light')) {
      root.setAttribute('data-theme', ev.newValue);
      paint(buttons);
    }
  });

  window.edgeTheme = { get: function () { return root.getAttribute('data-theme'); }, set: set };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
})();
