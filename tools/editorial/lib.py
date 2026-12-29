#!/usr/bin/env python3
"""Font subsetting and SVG text layout for the megait004 profile cards.

Every card is a self-contained SVG: the fonts it uses are cut down to the glyphs it actually draws and inlined as
base64 woff2, because GitHub serves README images through a proxy that loads no external resources. Glyphs are
resolved across the @fontsource subsets (latin, latin-ext, vietnamese), which is what carries the Vietnamese
diacritics in "Nguyễn Nguyên Giáp".
"""
import base64, collections, glob, hashlib, html, io, math, os, re
from fontTools.ttLib import TTFont
from fontTools import subset as ftsubset
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(os.path.dirname(HERE))
FONTSOURCE = os.environ.get('FONTSOURCE', os.path.expanduser('~/Desktop/_fonts/node_modules/@fontsource'))
SUBSETS = ('latin', 'latin-ext', 'vietnamese')

# key -> (family, weight, style); the key doubles as the CSS family name inside the SVG.
FACES = {
    'ser': ('newsreader', '400', 'normal'),
    'ser5': ('newsreader', '500', 'normal'),
    'ser6': ('newsreader', '600', 'normal'),
    'seri': ('newsreader', '400', 'italic'),
    'ser5i': ('newsreader', '500', 'italic'),
    'mono': ('ibm-plex-mono', '400', 'normal'),
    'mono5': ('ibm-plex-mono', '500', 'normal'),
}


class Face:
    """One family/weight/style, followed across the subsets: char -> which file has it, and under which glyph name."""

    def __init__(self, key):
        fam, weight, style = FACES[key]
        self.key, self.files, self.at, self.glyph = key, [], {}, {}
        for sub in SUBSETS:
            path = f'{FONTSOURCE}/{fam}/files/{fam}-{sub}-{weight}-{style}.woff2'
            if not os.path.exists(path):
                continue
            font = TTFont(path, recalcTimestamp=False)
            self.files.append((path, font))
            for code, name in font.getBestCmap().items():
                ch = chr(code)
                if ch not in self.at:
                    self.at[ch] = len(self.files) - 1
                    self.glyph[ch] = name
        if not self.files:
            raise SystemExit(f'{key}: no woff2 under {FONTSOURCE}/{fam}/files (set FONTSOURCE)')

    def touch(self, ch):
        if ch not in self.at:
            raise KeyError(f'{self.key}: {ch!r} (U+{ord(ch):04X}) is not in any subset')
        i = self.at[ch]
        return self.files[i][1], self.glyph[ch]

    def advance(self, text, size, ls=0):
        total = 0.0
        for ch in text:
            font, name = self.touch(ch)
            total += font['hmtx'].metrics[name][0] * size / font['head'].unitsPerEm + ls
        return total


_faces = {}


def face(key):
    if key not in _faces:
        _faces[key] = Face(key)
    return _faces[key]


def width(text, key, size, ls=0):
    return face(key).advance(text, size, ls)


def outline(key, text, size, ls=0):
    """The text as filled paths plus its width, baseline at y = 0: the wordmark keeps its shape without a font."""
    f, out, x = face(key), [], 0.0
    for ch in text:
        font, name = f.touch(ch)
        glyphs = font.getGlyphSet()
        k = size / font['head'].unitsPerEm
        pen = SVGPathPen(glyphs, ntos=lambda v: f'{v:.1f}'.rstrip('0').rstrip('.'))
        glyphs[name].draw(TransformPen(pen, (k, 0, 0, -k, x, 0)))
        out.append(pen.getCommands())
        x += glyphs[name].width * k + ls
    return out, x - ls


def bounds(key, text, size):
    """(top, bottom) of the drawn glyphs around the baseline: the tallest point above it, the deepest below."""
    f, top, bottom = face(key), 0.0, 0.0
    for ch in text:
        font, name = f.touch(ch)
        glyphs = font.getGlyphSet()
        pen = BoundsPen(glyphs)
        glyphs[name].draw(TransformPen(pen, (size / font['head'].unitsPerEm, 0, 0, -size / font['head'].unitsPerEm, 0, 0)))
        if pen.bounds:
            top, bottom = min(top, pen.bounds[1]), max(bottom, pen.bounds[3])
    return top, bottom


_subset_cache = {}


def urange(chars):
    codes, i = sorted({ord(c) for c in chars}), 0
    parts = []
    while i < len(codes):
        j = i
        while j + 1 < len(codes) and codes[j + 1] == codes[j] + 1:
            j += 1
        parts.append(f'U+{codes[i]:X}' if i == j else f'U+{codes[i]:X}-{codes[j]:X}')
        i = j + 1
    return ','.join(parts)


def faces_css(key, chars):
    """@font-face per subset file that owns some of chars, each limited by unicode-range so the browser never has to
    guess which of the two files to use for a letter."""
    ck = (key, chars)
    if ck in _subset_cache:
        return _subset_cache[ck]
    f, groups = face(key), collections.defaultdict(set)
    for ch in chars:
        groups[f.at[ch]].add(ch)
    rules = []
    for i, group in sorted(groups.items()):
        font = TTFont(f.files[i][0], recalcTimestamp=False)
        opts = ftsubset.Options()
        opts.flavor = 'woff2'
        opts.layout_features = ['kern', 'liga', 'tnum']
        sub = ftsubset.Subsetter(opts)
        sub.populate(text=''.join(sorted(group)))
        sub.subset(font)
        buf = io.BytesIO()
        font.flavor = 'woff2'
        font.save(buf)
        b64 = base64.b64encode(buf.getvalue()).decode()
        rules.append(f"@font-face{{font-family:'{key}';src:url(data:font/woff2;base64,{b64}) format('woff2');"
                     f'unicode-range:{urange(group)}}}')
    _subset_cache[ck] = ''.join(rules)
    return _subset_cache[ck]


def esc(text):
    return html.escape(text, quote=True)


class Svg:
    """A card: w is the content width, px/py pad it inside the viewBox, p is the palette (fill, hairline, radius) and
    mx is transparent space after the card — the gap between cards that sit side by side in one README paragraph."""

    def __init__(self, w, h, title, p=None, px=0, py=0, mx=0):
        self.w, self.h, self.title, self.p, self.px, self.py, self.mx = w, h, title, p, px, py, mx
        self.body, self.css, self.used = [], [], collections.defaultdict(set)

    def add(self, *parts):
        self.body.extend(parts)

    def text(self, x, y, lines, size, lh=None, anchor='start', ls=0, cls=''):
        """lines: list of lines, each a list of (text, face key, colour) pieces."""
        lh = lh or size * 1.3
        for i, line in enumerate(lines):
            spans = []
            for t, f, c in line:
                self.used[f].update(t)
                spans.append(f'<tspan font-family="{f}" fill="{c}">{esc(t)}</tspan>')
            extra = f' letter-spacing="{ls}"' if ls else ''
            extra += f' class="{cls}"' if cls else ''
            self.add(f'<text x="{x:.1f}" y="{y + i * lh:.1f}" font-size="{size}" text-anchor="{anchor}"{extra}>'
                     f'{"".join(spans)}</text>')
        return y + (len(lines) - 1) * lh

    def path_text(self, x, y, key, text, size, fill, ls=0):
        """The text as outlined paths, so it keeps its exact shape (the wordmark). Returns its width."""
        glyphs, w = outline(key, text, size, ls)
        self.add(f'<g transform="translate({x:.1f} {y:.1f})" fill="{fill}">'
                 + ''.join(f'<path d="{d}"/>' for d in glyphs) + '</g>')
        return w

    def render(self):
        cw, H = self.w + 2 * self.px, int(round(self.h)) + 2 * self.py
        W = cw + self.mx
        faces = ''.join(faces_css(k, ''.join(sorted(v))) for k, v in sorted(self.used.items()))
        card = ''
        if self.p:
            p, r = self.p, 14
            card = (f'<rect x=".5" y=".5" width="{cw - 1}" height="{H - 1}" rx="{r}" fill="{p["card"]}"/>'
                    f'<rect x=".5" y=".5" width="{cw - 1}" height="{H - 1}" rx="{r}" fill="none" stroke="{p["rule"]}"/>')
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img">'
                f'<title>{esc(self.title)}</title><style>{faces}text{{white-space:pre}}{"".join(self.css)}</style>'
                f'{card}<g transform="translate({self.px} {self.py})">{"".join(self.body)}</g></svg>')


def wrap(segs, size, maxw, widths=None, ls=0):
    """Greedy wrap of (text, face, colour) pieces; widths may give a different limit for the first lines."""
    words, cur = [], []
    for t, f, c in segs:
        for tok in re.finditer(r'\S+|\s+', t):
            if tok.group(0).isspace():
                if cur:
                    words.append((cur, (' ', f, c)))
                    cur = []
            else:
                cur.append((tok.group(0), f, c))
    if cur:
        words.append((cur, None))
    lines, line, lw = [], [], 0.0
    for core, sep in words:
        cw = sum(width(t, f, size, ls) for t, f, c in core)
        limit = widths[len(lines)] if widths and len(lines) < len(widths) else maxw
        if line and lw + cw > limit:
            while line and line[-1][0] == ' ':
                line.pop()
            lines.append(line)
            line, lw = [], 0.0
        line.extend(core)
        lw += cw
        if sep:
            line.append(sep)
            lw += width(' ', sep[1], size, ls)
    while line and line[-1][0] == ' ':
        line.pop()
    if line:
        lines.append(line)
    return [merge(pieces) for pieces in lines]


def merge(line):
    out = []
    for piece in line:
        if out and out[-1][1:] == piece[1:]:
            out[-1] = (out[-1][0] + piece[0],) + piece[1:]
        else:
            out.append(piece)
    return out


def find_piece(lines, needle, size, ls=0):
    """(line index, x start, x end) of the piece holding needle."""
    for i, line in enumerate(lines):
        x = 0.0
        for t, f, c in line:
            if needle in t:
                x0 = x + width(t[:t.index(needle)], f, size, ls)
                return i, x0, x0 + width(needle, f, size, ls)
            x += width(t, f, size, ls)
    raise KeyError(needle)


# Warm paper and rust, both themes from the same hue: the light palette is the print, the dark one the same ink at night.
PALETTES = {
    'light': dict(card='#fbf8f2', ink='#1b1917', ink2='#514b43', ink3='#7d7466', rule='#e3dccf', acc='#a04a24',
                  on_acc='#fdfaf4'),
    'dark': dict(card='#15120f', ink='#f4efe7', ink2='#cdc4b8', ink3='#9c9183', rule='#3a322a', acc='#e08a5f',
                 on_acc='#12100f'),
}
COL = {'desk': 846, 'phone': 308}
PAD = {'desk': 32, 'phone': 18}
CARD_PY = {'desk': 14, 'phone': 14}


def inner(v):
    """Content width of a card on variant v: the column minus both paddings."""
    return COL[v] - 2 * PAD[v]


def label_steps(size, W, lo=563, ratio=1.06):
    """In-SVG @media steps that grow the small labels as the image shrinks below W, so they never render tiny.

    An <img> shrinks with its column and a media query inside the SVG sees the rendered width, which no page-level
    <source media> can know."""
    edges = [W]
    while edges[-1] > lo:
        edges.append(max(lo, edges[-1] / ratio))
    return ''.join(f'@media (max-width:{hi - 0.1:g}px){{.lab{{font-size:{math.ceil(size * W / low * 10) / 10:g}px}}}}'
                   for hi, low in zip(edges, edges[1:]))


WRITTEN, NAMES = [], {}


def save(rel, svg, versioned=True):
    """Write the SVG under a name carrying the sha1 of its content, so a changed card is a new URL and no cache
    (browser or GitHub's image proxy) can serve the old one. versioned=False keeps the name: for files uploaded by
    hand, like the avatar."""
    text = svg.render() if isinstance(svg, Svg) else svg
    name = rel.replace('.svg', f'-{hashlib.sha1(text.encode()).hexdigest()[:8]}.svg') if versioned else rel
    path = os.path.join(OUT, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)
    NAMES[rel] = name
    WRITTEN.append(name)


def prune(directory):
    d = os.path.join(OUT, directory)
    for name in sorted(os.listdir(d)):
        if name.endswith('.svg') and f'{directory}/{name}' not in WRITTEN:
            os.remove(os.path.join(d, name))


def themed(rel_base, build, variants):
    for v in variants:
        for theme, pal in PALETTES.items():
            save(f'{rel_base}-{v}-{theme}.svg', build(pal, v))


def pic(base, alt, href=None, kind='both'):
    """GitHub-safe <picture>: phone variants under 600 px wide, dark variants for a dark colour scheme. kind='all'
    is a card drawn once at its own size (the button)."""
    a = esc(alt)
    f = lambda variant: NAMES[f'{base}-{variant}.svg']
    if kind == 'all':
        img = (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{f("all-dark")}">'
               f'<img src="{f("all-light")}" alt="{a}"></picture>')
    else:
        img = (f'<picture><source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="{f("phone-dark")}">'
               f'<source media="(max-width: 600px)" srcset="{f("phone-light")}">'
               f'<source media="(prefers-color-scheme: dark)" srcset="{f("desk-dark")}">'
               f'<img src="{f("desk-light")}" alt="{a}"></picture>')
    return f'<a href="{esc(href)}">{img}</a>' if href else img
