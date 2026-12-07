// In-page contrast probe used by scripts/console_theme_screenshots.mjs.
// Verification only: it is injected by the screenshot harness and is never shipped
// to the console. It reports visible text whose colour/background pair falls below
// the WCAG 2.1 AA threshold, plus elements carrying inline colour styles so that
// colours injected by page scripts can be told apart from stylesheet colours.
// Gradient backgrounds are evaluated per colour stop, and an opaque stop hides
// everything painted behind it, so a decorative sheen or a stage gradient is not
// mistaken for the flat colour underneath.
(function () {
  function parse(color) {
    var m = /rgba?\(([^)]+)\)/.exec(color || '');
    if (!m) return null;
    var parts = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number);
    if (parts.length < 3 || parts.some(isNaN)) return null;
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  }
  function stopsOf(cs) {
    var img = cs.backgroundImage;
    if (!img || img === 'none') return [];
    var out = [], re = /rgba?\(([^)]+)\)/g, m;
    while ((m = re.exec(img)) !== null) {
      var c = parse(m[0]);
      if (c) out.push(c);
    }
    return out;
  }
  function channel(v) {
    v /= 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  }
  function luminance(rgb) {
    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2]);
  }
  function ratio(a, b) {
    var l1 = luminance(a), l2 = luminance(b);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }
  function flatten(fg, bg) {
    var a = fg[3];
    return [0, 1, 2].map(function (i) { return fg[i] * a + bg[i] * (1 - a); });
  }
  function backgroundOf(el) {
    var stack = [], stops = [], covered = false, node = el;
    while (node && node.nodeType === 1) {
      var cs = getComputedStyle(node);
      var c = parse(cs.backgroundColor);
      var found = stopsOf(cs);
      for (var s = 0; s < found.length; s += 1) {
        stops.push(found[s]);
        if (found[s][3] >= 0.99) covered = true;
      }
      if (c && c[3] > 0) {
        stack.push(c);
        if (c[3] >= 1) break;
      }
      if (covered) break;
      node = node.parentElement;
    }
    var base = [255, 255, 255];
    for (var i = stack.length - 1; i >= 0; i -= 1) base = flatten(stack[i], base);
    return { base: base, stops: stops, covered: covered };
  }
  function hex(rgb) {
    return '#' + rgb.slice(0, 3).map(function (v) {
      return Math.round(v).toString(16).padStart(2, '0');
    }).join('');
  }
  function round(v) { return Math.round(v * 100) / 100; }
  function label(el) {
    var parts = [el.tagName.toLowerCase()];
    if (el.id) parts.push('#' + el.id);
    var cls = (el.getAttribute('class') || '').trim().split(/\s+/).filter(Boolean).slice(0, 3);
    if (cls.length) parts.push('.' + cls.join('.'));
    return parts.join('');
  }
  function ownText(el) {
    var out = '';
    for (var i = 0; i < el.childNodes.length; i += 1) {
      if (el.childNodes[i].nodeType === 3) out += el.childNodes[i].nodeValue;
    }
    return out.replace(/\s+/g, ' ').trim();
  }
  function disabled(el) {
    var node = el;
    while (node && node.nodeType === 1) {
      if (node.disabled === true || node.getAttribute('aria-disabled') === 'true') return true;
      node = node.parentElement;
    }
    return false;
  }
  function visible(el, cs) {
    if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    if (parseFloat(cs.opacity) < 0.05) return false;
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  window.__edgeThemeProbe = function () {
    var findings = [], inline = [], checked = 0;
    var nodes = document.querySelectorAll('body *');
    for (var i = 0; i < nodes.length; i += 1) {
      var el = nodes[i];
      var cs = getComputedStyle(el);
      if (!visible(el, cs)) continue;
      var style = el.getAttribute('style') || '';
      if (style && /(?:^|;)\s*(color|background|background-color|border-color|border)\s*:/.test(style)) {
        inline.push({ selector: label(el), style: style.slice(0, 160) });
      }
      var text = ownText(el);
      if (!text) continue;
      var fg = parse(cs.color);
      if (!fg) continue;
      var bg = backgroundOf(el);
      var size = parseFloat(cs.fontSize);
      var weight = parseInt(cs.fontWeight, 10) || 400;
      var required = (size >= 24 || (size >= 18.66 && weight >= 700)) ? 3 : 4.5;
      var candidates = bg.covered ? [] : [bg.base];
      for (var s = 0; s < bg.stops.length; s += 1) candidates.push(flatten(bg.stops[s], bg.base));
      var flat = ratio(flatten(fg, bg.base), bg.base);
      var worst = Infinity, best = -Infinity;
      for (var k = 0; k < candidates.length; k += 1) {
        var value = ratio(flatten(fg, candidates[k]), candidates[k]);
        if (value < worst) worst = value;
        if (value > best) best = value;
      }
      if (!candidates.length) { worst = flat; best = flat; }
      checked += 1;
      if (worst + 0.005 < required) {
        findings.push({
          selector: label(el), text: text.slice(0, 24), color: hex(flatten(fg, bg.base)),
          background: hex(bg.base), ratio: round(flat), worst: round(worst), best: round(best),
          gradient: bg.stops.length > 0, required: required, disabled: disabled(el),
        });
      }
    }
    return { checked: checked, findings: findings, inline: inline };
  };
})();
