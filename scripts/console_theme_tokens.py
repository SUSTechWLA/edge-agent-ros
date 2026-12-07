"""Map console/web colours to the semantic tokens of console/web/theme.css.

Modes (run from the repository root):
    python scripts/console_theme_tokens.py report   # every colour slot with its target
    python scripts/console_theme_tokens.py apply    # rewrite console/web/*.css
    python scripts/console_theme_tokens.py check    # fail on legacy tokens or undefined references

Every colour slot — a hex value, a named colour, a page-local alias or an existing semantic
token — is re-derived from the colour family, the CSS role and the selector context of that
single declaration, so one colour can legitimately resolve to different tokens in different
places. Canvas, legend and data-swatch colours stay raw so both themes render them the same.
"""
import argparse
import colorsys
import re
import sys
from pathlib import Path

WEB = Path("console/web")
THEME = WEB / "theme.css"
COMMENT = re.compile(r"/\*.*?\*/", re.S)
SLOT = re.compile(r"var\((--[a-z0-9-]+)\)|#[0-9a-fA-F]{3,8}\b|\bwhite\b|\bblack\b")
LEGACY = re.compile(r"^--[a-z]+-(?:bg|fg|bd|sh)-\d+$")

BG_PROPS = {"background", "background-color", "background-image", "border-left-color",
            "border-right-color", "border-top-color", "border-bottom-color", "outline-color",
            "accent-color", "scrollbar-color"}
FG_PROPS = {"color", "caret-color", "fill", "stroke"}
BD_PROPS = {"border", "border-color", "border-top", "border-bottom", "border-left",
            "border-right", "outline", "column-rule", "text-decoration-color"}
SH_PROPS = {"box-shadow", "text-shadow", "filter", "drop-shadow"}

STAGE = "".join((r"map-stage|canvas|viewport|\.frame\b|cloud3d|polar|pc3d|",
                r"map3d-camera-bar|map-inspect|map-tools|\.scale\b|grid-key|map-view-key|",
                r"local-hud|local-hint|map-empty|cell-inspect|sensor-popover|depth-frame|",
                r"camera-note|cal-screen|cal-camera|\bhud\b|drag-grip|z-legend|canvas-stage|",
                r"\.stage\b|empty-img|\.column\b|overlay|\.dark\b"))
NAV = "".join((r"(^|[\s,>])(header|\.top)([\s,>:{.\[]|$)|topbar|\.brand\b|\.tabs\b|",
               r"\.connection\b|wordmark|\.division\b|\.location\b|hil-topbar|breadcrumb|",
               r"\.status\b|\.mark\b|\.top-inner\b|\.pip\b"))
LEGEND = "".join((r"^--legend|\.sym\b|\.legend|z-bar|cloud-source-key|base-fill|base-target|",
                  r"base-zero|mini-rgb-grid|rgb-cell|sensor-pin|pin-dot"))

CONTEXT_RULES = (
    ("page", r"(^|[\s,>])(html|body|main)([\s,>:{.\[]|$)"),
    ("backdrop", r"::backdrop"),
    ("focus", r"focus-visible|:focus"),
    ("hover", r":hover"),
    ("selected", r"aria-pressed=(\"|')?true|aria-selected=(\"|')?true|aria-current|:active|\[data-state|\.active\b"),
    ("onaccent", r"\.brand span|\.mark\b|wordmark span|\.primary\b"),
    ("onbrand", r"urgency|live-state|step-badge|btn-primary"),
    ("solid", r"(^|[\s,>.])(dot|pip|mark|fill|bar|indicator|idx|swatch)([\s,>:{.\[]|$)|::before|::after"),
    ("soft", r"badge|chip|pill|\btag\b|notice|toast|banner|alert|feedback|state\b|row|item|entry|cell|step\b|summary|highlight|empty"),
    ("panel", r"panel|card|dialog|modal|drawer|sheet|popover|\bbox\b|widget|tile|section|article|aside|figure|table|list|instrument"),
    ("inset", r"metrics|fusion|inspect|subcard|well|meter|code|\bpre\b|field|segment|switch|tabs\b|track"),
    ("control", r"button|select|input|textarea|\.btn"),
    ("heading", r"h1|h2|h3|h4|strong|\bb\b|title|heading|summary|legend|label|goal|headline"),
    ("muted", r"small|muted|meta|note|hint|caption|\bsub\b|span|\bdt\b|time|\bkey\b|count|unit|arrow|desc|help|detail|provider"),
    ("faint", r"placeholder|disabled|unknown"),
)

SEMANTIC = {
    "--bg": ("chrome", "bg"), "--surface": ("chrome", "bg"), "--surface-2": ("chrome", "bg"),
    "--surface-hover": ("chrome", "bg"), "--surface-selected": ("chrome", "bg"),
    "--text": ("chrome", "fg"), "--text-2": ("chrome", "fg"), "--text-3": ("chrome", "fg"),
    "--border": ("chrome", "bd"), "--border-strong": ("chrome", "bd"),
    "--brand": ("brand", "bg"), "--brand-strong": ("brand", "bg"), "--brand-fg": ("brand", "fg"),
    "--brand-border": ("brand", "bd"), "--accent": ("accent", "bg"), "--accent-fg": ("accent", "fg"),
    "--ok": ("ok", "bg"), "--ok-soft": ("ok", "bg"), "--ok-fg": ("ok", "fg"), "--ok-border": ("ok", "bd"),
    "--warn": ("warn", "bg"), "--warn-soft": ("warn", "bg"), "--warn-fg": ("warn", "fg"),
    "--warn-border": ("warn", "bd"), "--danger": ("danger", "bg"), "--danger-soft": ("danger", "bg"),
    "--danger-fg": ("danger", "fg"), "--danger-border": ("danger", "bd"), "--info": ("info", "bg"),
    "--info-soft": ("info", "bg"), "--info-fg": ("info", "fg"), "--info-border": ("info", "bd"),
    "--nav-bg": ("chrome", "bg"), "--nav-text": ("chrome", "fg"), "--nav-muted": ("chrome", "fg"),
    "--nav-border": ("chrome", "bd"), "--nav-brand": ("brand", "fg"), "--nav-ok": ("ok", "fg"),
    "--nav-warn": ("warn", "fg"), "--nav-danger": ("danger", "fg"), "--nav-info": ("info", "fg"),
}
STICKY = {"--focus", "--shadow-1", "--shadow-2", "--glow", "--backdrop"}


def clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def channels(hexa):
    h = hexa.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def hsl_of(hexa):
    r, g, b = channels(hexa)
    hh, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    return hh * 360, s, l


def chroma_of(hexa):
    r, g, b = channels(hexa)
    return (max(r, g, b) - min(r, g, b)) / 255


def family_of(hexa):
    h, s, l = hsl_of(hexa)
    c = chroma_of(hexa)
    if c < 0.13 and not (l >= 0.85 and c >= 0.06):
        return "chrome"
    if 150 <= h <= 200 and c >= 0.18:
        return "brand"
    if 60 <= h < 150 and l >= 0.55 and c >= 0.20:
        return "accent"
    if 195 < h <= 240 and c >= 0.18:
        return "info"
    if h <= 22 or h >= 338:
        return "danger"
    if 22 < h <= 55:
        return "warn"
    if 240 < h <= 300:
        return "info"
    if 55 < h < 150:
        return "ok"
    return "chrome"


def prop_class(prop):
    if prop in BG_PROPS:
        return "bg"
    if prop in FG_PROPS:
        return "fg"
    if prop in BD_PROPS:
        return "bd"
    if prop in SH_PROPS:
        return "sh"
    return "def" if prop.startswith("--") else "other"


def scan(text):
    """Yield (value_start, value_end, selector, prop) for every declaration."""
    masked = COMMENT.sub(lambda m: " " * len(m.group(0)), text)
    stack, start, decls, i, n = [], 0, [], 0, len(masked)
    while i < n:
        ch = masked[i]
        if ch == "{":
            stack.append(masked[start:i].strip())
            start = i + 1
        elif ch == "}":
            flush(masked, start, i, stack, decls)
            start = i + 1
            if stack:
                stack.pop()
        elif ch == ";":
            flush(masked, start, i, stack, decls)
            start = i + 1
        i += 1
    flush(masked, start, n, stack, decls)
    return decls


def flush(masked, start, end, stack, decls):
    raw = masked[start:end]
    if ":" not in raw:
        return
    colon = raw.index(":")
    prop = raw[:colon].strip().lower()
    if not re.fullmatch(r"--[a-z0-9-]+|[-a-z]+", prop):
        return
    decls.append((start + colon + 1, end, " / ".join(s for s in stack if s), prop))


def contexts(selector):
    low = selector.lower()
    return {name for name, pattern in CONTEXT_RULES if re.search(pattern, low)}


def is_nav(selector):
    return bool(re.search(NAV, selector.lower()))


STATUS_WORDS = (
    ("ok", r"\bok\b|good|success|succeeded|done|covered|calibrated|verified|arrived|guard|ready|healthy"),
    ("warn", r"warn|stale|pending|attention|due|caution|degraded|retry"),
    ("danger", r"err\b|error|danger|fail|blocked|\bbad\b|safety|critical|invalid|missing|rejected"),
    ("info", r"\binfo\b|paused|running"),
)


def status_from_selector(selector):
    low = selector.lower()
    for name, pattern in STATUS_WORDS:
        if re.search(pattern, low):
            return name
    return None


def keep_raw(selector, prop, role, hexa):
    low = selector.lower()
    if prop.startswith("--legend") or re.search(LEGEND, low):
        return True
    if hexa is None:
        return False
    l = hsl_of(hexa)[2]
    if re.search(STAGE, low):
        return (role == "bg" and l < 0.42) or (role in ("fg", "bd") and (l > 0.55 or l < 0.42))
    if is_nav(selector):
        return (role == "bg" and l < 0.42) or (role in ("fg", "bd") and l > 0.50)
    return False


def target(family, role, ctx, selector, current):
    status = family in ("ok", "warn", "danger", "info")
    nav = is_nav(selector)
    if role == "fg":
        if "onaccent" in ctx:
            return "--on-accent"
        if "onbrand" in ctx:
            return "--on-brand"
    if re.search(STAGE, selector.lower()):
        if role == "fg":
            return "--stage-muted" if "muted" in ctx else "--stage-text"
        if role == "bd":
            return "--stage-border"
        return None
    if current in STICKY:
        return current
    if "backdrop" in ctx:
        return "--backdrop"
    if role == "sh":
        return "--glow" if ctx & {"selected", "hover", "focus"} else "--shadow-1"
    if nav:
        if family == "accent":
            return "--accent" if role != "fg" else "--accent-fg"
        if family == "brand":
            return "--nav-brand"
        if status:
            return f"--nav-{family}"
        if role == "bg":
            return "--nav-muted" if "solid" in ctx else "--nav-bg"
        if role == "fg":
            return "--nav-muted" if "muted" in ctx else "--nav-text"
        return "--nav-border"
    if role == "bg":
        if family == "accent":
            return "--accent"
        if family == "brand":
            return "--brand-strong" if ctx & {"hover", "selected"} else "--brand"
        if status:
            return f"--{family}-soft" if "soft" in ctx else f"--{family}"
        if re.search(r"input|select|textarea", selector.lower()):
            return "--surface"
        if "page" in ctx:
            return "--bg"
        if "selected" in ctx:
            return "--surface-selected"
        if "hover" in ctx:
            return "--surface-hover"
        if "panel" in ctx:
            return "--surface"
        if "inset" in ctx or "soft" in ctx:
            return "--surface-2"
        if "control" in ctx:
            return "--surface"
        return "--surface-2"
    if role == "fg":
        if "onaccent" in ctx:
            return "--on-accent"
        if family == "accent":
            return "--accent-fg"
        if family == "brand":
            return "--brand-fg"
        if status:
            return f"--{family}-fg"
        if "heading" in ctx:
            return "--text"
        if current == "--text":
            return "--text"
        if "faint" in ctx:
            return "--text-3"
        if "muted" in ctx:
            return "--text-2"
        return "--text"
    if role == "bd":
        if "focus" in ctx:
            return "--focus"
        if family == "accent":
            return "--accent"
        if family == "brand":
            return "--brand-border"
        if status:
            return f"--{family}-border"
        if ctx & {"hover", "selected"}:
            return "--border-strong"
        return "--border"
    return "--text"


def analyse(text):
    decls = scan(text)
    alias, alias_use = {}, {}
    for vstart, vend, selector, prop in decls:
        if prop.startswith("--"):
            refs = [("var", m.group(1)) if m.group(1) else ("raw", m.group(0).lower())
                    for m in SLOT.finditer(text[vstart:vend])]
            if refs:
                alias[prop] = refs
        else:
            for m in SLOT.finditer(text[vstart:vend]):
                if m.group(1):
                    alias_use.setdefault(m.group(1), set()).add((selector, prop))

    def resolve(ref, depth=0):
        kind, value = ref
        if kind == "var" and value in alias and depth < 5:
            return resolve(alias[value][0], depth + 1)
        return ref

    def identity(ref, prop):
        kind, value = ref
        pc = prop_class(prop)
        role = pc if pc in ("bg", "fg", "bd", "sh") else None
        if kind == "var":
            if value in SEMANTIC:
                fam, tok_role = SEMANTIC[value]
                return fam, role or tok_role, None, value
            if LEGACY.match(value):
                m = re.fullmatch(r"--([a-z]+)-(bg|fg|bd|sh)-\d+", value)
                return m.group(1), role or m.group(2), None, value
            return None, None, None, value
        if value in ("white", "black"):
            return "chrome", role or "bg", None, value
        return family_of(value), role or "bg", value, value

    replacements, notes = [], []
    for vstart, vend, selector, prop in decls:
        value = text[vstart:vend]
        for m in SLOT.finditer(value):
            ref = ("var", m.group(1)) if m.group(1) else ("raw", m.group(0).lower())
            kind, raw = ref
            if kind == "var" and raw not in alias and raw not in SEMANTIC and not LEGACY.match(raw):
                continue
            resolved = resolve(ref)
            family, role, hexa, current = identity(resolved, prop)
            if family is None:
                continue
            if prop.startswith("--"):
                uses = alias_use.get(prop, set())
                if role in ("def", "other"):
                    roles = [prop_class(p) for _, p in uses]
                    role = max(set(roles), key=roles.count) if roles else "bg"
                votes = [target(family, role, contexts(sel), sel, None) for sel, _ in uses]
                tgt = max(set(votes), key=votes.count) if votes else target(family, role, set(), selector, None)
                if tgt != current:
                    replacements.append((vstart + m.start(), vstart + m.end(), f"var({tgt})"))
                    notes.append(("map", raw, selector[:48], prop, tgt))
                continue
            ctx = contexts(selector)
            if role in ("def", "other"):
                role = "bg"
            if family == "chrome" and not prop.startswith("--"):
                guess = status_from_selector(selector)
                if guess:
                    family = guess
            if keep_raw(selector, prop, role, hexa):
                notes.append(("raw", raw, selector[:48], prop))
                continue
            if kind == "raw" and raw in ("white", "black") and role == "fg":
                notes.append(("raw", raw, selector[:48], prop))
                continue
            tgt = target(family, role, ctx, selector, current if kind == "var" else None)
            if tgt is None or (tgt == current and kind == "var"):
                continue
            replacements.append((vstart + m.start(), vstart + m.end(), f"var({tgt})"))
            notes.append(("map", raw, selector[:48], prop, tgt))
    return replacements, notes


def stylesheets():
    return [f for f in sorted(WEB.glob("*.css")) if f.name != "theme.css"]


def theme_tokens():
    names = set()
    if THEME.is_file():
        for _, _, _, prop in scan(THEME.read_text(encoding="utf-8")):
            if prop.startswith("--"):
                names.add(prop)
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["report", "apply", "check"])
    args = ap.parse_args()
    if args.mode == "report":
        for path in stylesheets():
            _, notes = analyse(path.read_text(encoding="utf-8"))
            print(f"== {path.name} ({len(notes)} slots)")
            for note in notes:
                print("   ", " ".join(str(x) for x in note))
        return 0
    if args.mode == "check":
        problems, defined = [], theme_tokens()
        for path in stylesheets():
            text = path.read_text(encoding="utf-8")
            for _, _, _, prop in scan(text):
                if prop.startswith("--"):
                    defined.add(prop)
            for m in SLOT.finditer(text):
                if not m.group(1):
                    continue
                name = m.group(1)
                if LEGACY.match(name):
                    problems.append(f"{path.name}: legacy token {name}")
                elif name not in defined and "," not in text[m.end():m.end() + 2]:
                    problems.append(f"{path.name}: undefined token {name}")
        print("\n".join(sorted(set(problems))) if problems else "console theme tokens consistent")
        return 1 if problems else 0
    total = 0
    for path in stylesheets():
        text = path.read_text(encoding="utf-8")
        replacements, _ = analyse(text)
        if not replacements:
            continue
        out, pos = [], 0
        for start, end, value in sorted(replacements):
            out.append(text[pos:start])
            out.append(value)
            pos = end
        out.append(text[pos:])
        path.write_text("".join(out), encoding="utf-8")
        total += len(replacements)
    print(f"rewrote {total} colour slots")
    return 0


if __name__ == "__main__":
    sys.exit(main())
