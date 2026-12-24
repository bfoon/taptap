"""A small PDF writer with no extra packages: A4 pages, Helvetica, lines, boxes, links (core/team_tally.py).

TapTap has no PDF library on its servers, and a tally sheet needs no more than text, rules and boxes, so this writes
the PDF itself (PDF 1.4, the 14 standard fonts, WinAnsi text, Flate-compressed pages). Every PDF reader shows it.

    doc = Doc(title='Tally sheet')
    pg = doc.page()
    pg.text(40, 800, 'Hello', size=20, bold=True)
    pg.box(40, 700, 200, 60, fill='#f4f1ea', stroke='#d9d4c7', r=6)
    data = doc.output()                       # bytes

y grows upwards from the bottom of the page (PDF's own way); ``top(y)`` helpers live in the caller.
"""
from __future__ import annotations

import zlib
from datetime import datetime

A4 = (595.28, 841.89)

_HELV = (
    '278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,278,278,'
    '584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944'
    ',667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500'
    ',278,556,500,722,500,500,500,334,260,334,584,350,556,350,222,556,333,1000,556,556,333,1000,667,333,1000,350,611,'
    '350,350,222,222,333,333,350,556,1000,333,1000,500,333,944,350,500,667,278,333,556,556,556,556,260,556,333,737,37'
    '0,556,584,333,737,333,400,584,333,333,333,556,537,278,333,333,365,556,834,834,834,611,667,667,667,667,667,667,10'
    '00,722,667,667,667,667,278,278,278,278,722,722,778,778,778,778,778,584,778,722,722,722,722,667,667,611,556,556,5'
    '56,556,556,556,889,500,556,556,556,556,278,278,278,278,556,556,556,556,556,556,556,584,611,556,556,556,556,500,5'
    '56,500'
)
_HELV_B = (
    '278,333,474,556,556,889,722,238,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,333,333,'
    '584,584,584,611,975,722,722,722,722,667,611,778,722,278,556,722,611,833,722,778,667,778,722,667,611,722,667,944,'
    '667,667,611,333,278,333,584,556,333,556,611,556,611,556,333,611,611,278,278,556,278,889,611,611,611,611,389,556,'
    '333,611,556,778,556,556,500,389,280,389,584,350,556,350,278,556,500,1000,556,556,333,1000,667,333,1000,350,611,3'
    '50,350,278,278,500,500,350,556,1000,333,1000,556,333,944,350,500,667,278,333,556,556,556,556,280,556,333,737,370'
    ',556,584,333,737,333,400,584,333,333,333,611,556,278,333,333,365,556,834,834,834,611,722,722,722,722,722,722,100'
    '0,722,667,667,667,667,278,278,278,278,722,722,778,778,778,778,778,584,778,722,722,722,722,667,667,611,556,556,55'
    '6,556,556,556,889,556,556,556,556,556,278,278,278,278,611,611,611,611,611,611,611,584,611,611,611,611,611,556,61'
    '1,556'
)

_W = {'F1': [int(x) for x in ''.join(_HELV).split(',')], 'F2': [int(x) for x in ''.join(_HELV_B).split(',')]}
FONTS = {'F1': 'Helvetica', 'F2': 'Helvetica-Bold', 'F3': 'Courier-Bold'}

# characters WinAnsi doesn't have → their nearest look-alike
_SWAP = {'\u2212': '-', '\u2010': '-', '\u2011': '-', '\u2192': '>', '\u2190': '<', '\u2265': '>=', '\u2264': '<=',
         '\u2713': 'v', '\u2714': 'v', '\u25b2': '+', '\u25bc': '-', '\u2022': '\u2022', '\u00a0': ' ', '\u202f': ' ',
         '\u2009': ' ', '\u2026': '\u2026'}


def clean(s) -> bytes:
    """Text in WinAnsi (cp1252); anything else becomes a look-alike or '?'."""
    s = str(s if s is not None else '')
    out = []
    for ch in s:
        ch = _SWAP.get(ch, ch)
        try:
            out.append(ch.encode('cp1252'))
        except UnicodeEncodeError:
            out.append(b'?')
    return b''.join(out)


def width(s, size, font='F1') -> float:
    b = clean(s)
    if font == 'F3':
        return len(b) * 600 * size / 1000
    w = _W[font]
    return sum(w[c - 32] if 32 <= c <= 255 else 500 for c in b) * size / 1000


def fit(s, size, maxw, font='F1') -> str:
    """``s`` cut to ``maxw`` points, with an ellipsis when it had to be cut."""
    s = str(s or '')
    if width(s, size, font) <= maxw:
        return s
    while s and width(s + '\u2026', size, font) > maxw:
        s = s[:-1]
    return (s.rstrip() + '\u2026') if s else ''


def wrap(s, size, maxw, font='F1') -> list:
    words, lines, cur = str(s or '').split(), [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if width(t, size, font) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return [fit(x, size, maxw, font) for x in lines]


def rgb(c):
    """'#rrggbb' or (r, g, b) 0–1 → 'r g b'."""
    if isinstance(c, (tuple, list)):
        return ' '.join(f'{float(x):.3f}' for x in c)
    c = c.lstrip('#')
    if len(c) == 3:
        c = ''.join(ch * 2 for ch in c)
    return ' '.join(f'{int(c[i:i + 2], 16) / 255:.3f}' for i in (0, 2, 4))


def _esc(b: bytes) -> bytes:
    return b.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)').replace(b'\r', b'\\r').replace(b'\n', b' ')


def _n(v) -> str:
    return f'{v:.2f}'.rstrip('0').rstrip('.') if isinstance(v, float) else str(v)


class Page:
    def __init__(self, doc, size=A4):
        self.doc, self.w, self.h = doc, size[0], size[1]
        self.ops: list[bytes] = []
        self.links: list[tuple] = []

    def _op(self, s):
        self.ops.append(s if isinstance(s, bytes) else s.encode('latin-1'))

    # ── text ──
    def text(self, x, y, s, size=10, bold=False, color='#1f2328', align='left', mono=False, maxw=None):
        font = 'F3' if mono else ('F2' if bold else 'F1')
        if maxw:
            s = fit(s, size, maxw, font)
        tw = width(s, size, font)
        if align == 'right':
            x -= tw
        elif align == 'center':
            x -= tw / 2
        self._op(f'BT /{font} {_n(size)} Tf {rgb(color)} rg {_n(round(x, 2))} {_n(round(y, 2))} Td ('.encode()
                 + _esc(clean(s)) + b') Tj ET')
        return tw

    # ── shapes ──
    def rect(self, x, y, w, h, fill=None, stroke=None, lw=0.6, r=0):
        path = self._rpath(x, y, w, h, r) if r else f'{_n(round(x, 2))} {_n(round(y, 2))} {_n(round(w, 2))} {_n(round(h, 2))} re'
        paint = 'B' if fill and stroke else ('f' if fill else 'S')
        if not fill and not stroke:
            return
        cmd = ['q']
        if fill:
            cmd.append(f'{rgb(fill)} rg')
        if stroke:
            cmd.append(f'{rgb(stroke)} RG {_n(lw)} w')
        cmd += [path, paint, 'Q']
        self._op(' '.join(cmd))

    box = rect

    def _rpath(self, x, y, w, h, r):
        r = min(r, w / 2, h / 2)
        k = 0.5523 * r
        p = [f'{x + r:.2f} {y:.2f} m', f'{x + w - r:.2f} {y:.2f} l',
             f'{x + w - r + k:.2f} {y:.2f} {x + w:.2f} {y + r - k:.2f} {x + w:.2f} {y + r:.2f} c',
             f'{x + w:.2f} {y + h - r:.2f} l',
             f'{x + w:.2f} {y + h - r + k:.2f} {x + w - r + k:.2f} {y + h:.2f} {x + w - r:.2f} {y + h:.2f} c',
             f'{x + r:.2f} {y + h:.2f} l',
             f'{x + r - k:.2f} {y + h:.2f} {x:.2f} {y + h - r + k:.2f} {x:.2f} {y + h - r:.2f} c',
             f'{x:.2f} {y + r:.2f} l',
             f'{x:.2f} {y + r - k:.2f} {x + r - k:.2f} {y:.2f} {x + r:.2f} {y:.2f} c', 'h']
        return ' '.join(p)

    def line(self, x1, y1, x2, y2, color='#d0d7de', lw=0.6, dash=None):
        d = f'[{" ".join(_n(v) for v in dash)}] 0 d ' if dash else ''
        self._op(f'q {rgb(color)} RG {_n(lw)} w {d}{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q')

    def circle(self, cx, cy, r, fill=None, stroke=None, lw=0.6):
        k = 0.5523 * r
        p = (f'{cx + r:.2f} {cy:.2f} m {cx + r:.2f} {cy + k:.2f} {cx + k:.2f} {cy + r:.2f} {cx:.2f} {cy + r:.2f} c '
             f'{cx - k:.2f} {cy + r:.2f} {cx - r:.2f} {cy + k:.2f} {cx - r:.2f} {cy:.2f} c '
             f'{cx - r:.2f} {cy - k:.2f} {cx - k:.2f} {cy - r:.2f} {cx:.2f} {cy - r:.2f} c '
             f'{cx + k:.2f} {cy - r:.2f} {cx + r:.2f} {cy - k:.2f} {cx + r:.2f} {cy:.2f} c h')
        paint = 'B' if fill and stroke else ('f' if fill else 'S')
        cmd = ['q'] + ([f'{rgb(fill)} rg'] if fill else []) + ([f'{rgb(stroke)} RG {_n(lw)} w'] if stroke else []) + [p, paint, 'Q']
        self._op(' '.join(cmd))

    def tick_box(self, x, y, s=7.5, color='#8c959f'):
        """An empty square to tick by hand."""
        self.rect(x, y, s, s, stroke=color, lw=0.7, r=1.2)

    def link(self, x, y, w, h, url):
        self.links.append((x, y, w, h, url))


class Doc:
    def __init__(self, title='', author='TapTap', subject=''):
        self.title, self.author, self.subject = title, author, subject
        self.pages: list[Page] = []

    def page(self, size=A4) -> Page:
        p = Page(self, size)
        self.pages.append(p)
        return p

    def output(self) -> bytes:
        objs: list[bytes] = []

        def add(b) -> int:
            objs.append(b if isinstance(b, bytes) else b.encode('latin-1'))
            return len(objs)

        catalog = add('')                         # 1, filled in below
        pages_id = add('')                        # 2
        font_ids = {k: add(f'<< /Type /Font /Subtype /Type1 /BaseFont /{v} /Encoding /WinAnsiEncoding >>')
                    for k, v in FONTS.items()}
        fonts = ' '.join(f'/{k} {i} 0 R' for k, i in font_ids.items())
        kids = []
        for p in self.pages or [self.page()]:
            raw = b'\n'.join(p.ops)
            data = zlib.compress(raw, 6)
            cid = add(b'<< /Length ' + str(len(data)).encode() + b' /Filter /FlateDecode >>\nstream\n' + data + b'\nendstream')
            annots = []
            for (x, y, w, h, url) in p.links:
                annots.append(add(b'<< /Type /Annot /Subtype /Link /Border [0 0 0] /Rect [' +
                                  f'{x:.2f} {y:.2f} {x + w:.2f} {y + h:.2f}'.encode() + b'] /A << /S /URI /URI (' +
                                  _esc(clean(url)) + b') >> >>'))
            a = (' /Annots [' + ' '.join(f'{i} 0 R' for i in annots) + ']') if annots else ''
            kids.append(add(f'<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {p.w:.2f} {p.h:.2f}] '
                            f'/Resources << /Font << {fonts} >> >> /Contents {cid} 0 R{a} >>'))
        objs[pages_id - 1] = f'<< /Type /Pages /Kids [{" ".join(f"{k} 0 R" for k in kids)}] /Count {len(kids)} >>'.encode()
        objs[catalog - 1] = f'<< /Type /Catalog /Pages {pages_id} 0 R >>'.encode()
        now = datetime.utcnow().strftime('D:%Y%m%d%H%M%SZ')
        info = add(b'<< /Title (' + _esc(clean(self.title)) + b') /Author (' + _esc(clean(self.author)) + b') /Subject (' +
                   _esc(clean(self.subject)) + b') /Creator (TapTap) /Producer (TapTap) /CreationDate (' + now.encode() + b') >>')
        out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
        offsets = []
        for i, b in enumerate(objs, 1):
            offsets.append(len(out))
            out += f'{i} 0 obj\n'.encode() + b + b'\nendobj\n'
        xref = len(out)
        out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
        for off in offsets:
            out += f'{off:010d} 00000 n \n'.encode()
        out += f'trailer\n<< /Size {len(objs) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
        return bytes(out)
