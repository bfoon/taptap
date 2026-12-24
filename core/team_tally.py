"""Team tally sheets — Team › Performance as a PDF, to count the cash and tick the sales off (core/pdf_lite.py).

    /team/performance/pdf/                one PDF: the hand-over sheet for the whole team, then a tally sheet per person
    /team/performance/<user id>/pdf/      one person's tally sheet

A tally sheet holds:
* what the person sold and how customers paid, with their rank in the team;
* the cash drawer worked out: cash sales + cash collected from agents − cash expenses = cash to hand in;
* a grid to count the notes into, and lines for what was counted and the difference;
* every sale of the period, grouped by day with day totals, each with a box to tick;
* the batches they made, the money they collected from agents and the expenses they paid;
* lines for both people to sign.

The period is the same choice as on the pages (?range=…&start=…&end=…&group=…), and so are the rights: people with
Finance or Team rights get anybody's sheet, everyone else only their own.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils import timezone

from . import team_performance as tp
from .pdf_lite import A4, Doc, width, wrap

ZERO = Decimal('0')
MAX_SALES = 2500                    # sales listed on one person's sheet (the totals always count them all)

# colours (static/css/app.css, team-performance.css)
INK, MUTED, LINE, SOFT = '#102033', '#6c7c90', '#dfe6ee', '#f4f7fb'
NAVY, BLUE, GREEN, ORANGE, PURPLE, RED = '#0b2237', '#1769e0', '#18a66a', '#f59e0b', '#7c3aed', '#c0392b'
MIX_COLOURS = {'cash': GREEN, 'mobile': ORANGE, 'auto': BLUE, 'other': PURPLE}

PW, PH = A4
M = 36                              # margin
CW = PW - 2 * M                     # content width
TOP, BOTTOM = PH - M, M + 26        # writing area (the footer sits below BOTTOM)

# The Gambia: the notes in use (CBG); the older D25 notes and the coins go on the last line
DALASI_NOTES = (200, 100, 50, 20, 10, 5)


def money(v, c='D'):
    v = Decimal(str(v or 0))
    sign = '-' if v < 0 else ''
    v = abs(v)
    body = f'{v:,.0f}' if v == v.to_integral_value() else f'{v:,.2f}'
    return f'{sign}{c or "D"}{body}'


def _dalasi(c):
    return (c or 'D').strip().upper() in ('D', 'GMD', 'D.')


# ─────────────────────────────── the figures ───────────────────────────────

def _person_sales(business, period, uid):
    return (business.sales.filter(sold_at__gte=period.start, sold_at__lt=period.end, agent__isnull=True)
            .filter(Q(recorded_by_id=uid) | Q(recorded_by__isnull=True, voucher__created_by_id=uid)))


def sheet_data(business, period, group, uid, everyone=None):
    """One person's sheet: the page's figures plus every sale, batch, collection and expense of the period."""
    from .models import VoucherBatch
    data = tp.report(business, period, group, only=uid)
    if not data['team']:
        return None
    me = data['team'][0]
    if everyone is not None:
        mine = next((x for x in everyone['team'] if x['user_id'] == uid), None)
        if mine is not None:
            me['badges'], me['rank'] = mine['badges'], mine['rank']
        me['team_size'], me['team_total'] = len(everyone['team']), everyone['total']
    qs = _person_sales(business, period, uid)
    total_n = qs.count()
    sales = list(qs.select_related('voucher').order_by('sold_at', 'pk')[:MAX_SALES])
    trunc = TruncMonth if data['bucket'] == 'month' else TruncDate
    per = {}
    for x in (qs.annotate(who=Coalesce('recorded_by', 'voucher__created_by'))
              .annotate(b=trunc('sold_at', tzinfo=timezone.get_current_timezone()))
              .values('b', 'payment_method').annotate(v=Sum('amount'))):
        k = tp._key(x['b'], data['bucket'])
        per.setdefault(k, {g: ZERO for g, _ in tp.METHOD_GROUPS})[tp._group(x['payment_method'])] += tp._d(x['v'])
    for b in me['series']:
        b['methods'] = per.get(b['key'], {g: ZERO for g, _ in tp.METHOD_GROUPS})
    batches = list(VoucherBatch.all_objects.filter(business=business, created_by_id=uid, created_at__gte=period.start,
                                                   created_at__lt=period.end).select_related('plan').order_by('created_at'))
    collections = list(business.collections.filter(collected_at__gte=period.start, collected_at__lt=period.end,
                                                   recorded_by_id=uid).select_related('agent').order_by('collected_at'))
    expenses = list(business.expenses.filter(paid_at__gte=period.start, paid_at__lt=period.end, recorded_by_id=uid)
                    .order_by('paid_at'))
    return {'r': data, 'me': me, 'sales': sales, 'sales_total': total_n, 'batches': batches,
            'collections': collections, 'expenses': expenses}


def busy(row):
    return bool(row['sales'] or row['vouchers'] or row['members'] or row['batches'] or row['collected'] or row['expenses'])


# ─────────────────────────────── drawing ───────────────────────────────

class Sheet:
    """A cursor over the pages: ``need(h)`` starts a new page when ``h`` points don't fit any more."""

    def __init__(self, doc, ctx):
        self.doc, self.ctx = doc, ctx
        self.pg, self.y, self.title = None, TOP, ''
        self.pages = []                     # (page, footer reference)

    def new_page(self, title=None):
        if title is not None:
            self.title = title
        self.pg = self.doc.page()
        self.pages.append((self.pg, self.ctx['ref']))
        self.y = TOP
        if self.title:                      # the running head
            self.pg.text(M, self.y - 8, self.ctx['business'], size=8, bold=True, color=MUTED, maxw=CW / 2)
            self.pg.text(PW - M, self.y - 8, self.title, size=8, color=MUTED, align='right', maxw=CW / 2)
            self.pg.line(M, self.y - 14, PW - M, self.y - 14, color=LINE)
            self.y -= 26
        return self.pg

    def need(self, h):
        if self.pg is None or self.y - h < BOTTOM:
            self.new_page()
            return True
        return False

    def gap(self, h=10):
        self.y -= h

    def heading(self, text, note=''):
        self.need(40)
        p = self.pg
        p.text(M, self.y - 12, text, size=12, bold=True, color=INK)
        if note:
            p.text(M + width(text, 12, 'F2') + 8, self.y - 12, note, size=8, color=MUTED, maxw=CW - width(text, 12, 'F2') - 8)
        self.y -= 20


def _hero(s, title, line2, right_top='', right_bottom='', initials=''):
    p, y = s.pg, s.y
    h = 74
    p.rect(M, y - h, CW, h, fill=NAVY, r=10)
    x = M + 20
    if initials:
        p.circle(x + 20, y - h / 2, 20, fill=BLUE)
        p.text(x + 20, y - h / 2 - 5, initials, size=13, bold=True, color='#ffffff', align='center')
        x += 52
    right_w = 190
    p.text(x, y - 32, title, size=19, bold=True, color='#ffffff', maxw=CW - (x - M) - right_w - 10)
    p.text(x, y - 49, line2, size=8.5, color='#b9cde3', maxw=CW - (x - M) - right_w - 10)
    if right_top:
        p.text(PW - M - 16, y - 26, right_top, size=7.5, bold=True, color='#7fb3ff', align='right', maxw=right_w)
    if right_bottom:
        for i, ln in enumerate(right_bottom.split('\n')[:3]):
            p.text(PW - M - 16, y - 41 - i * 12, ln, size=9 if i == 0 else 8, bold=i == 0,
                   color='#ffffff' if i == 0 else '#b9cde3', align='right', maxw=right_w)
    s.y -= h + 10


def _badges(s, labels):
    if not labels:
        return
    p, x = s.pg, M
    for label in labels:
        w = width(label, 7.5, 'F2') + 14
        if x + w > PW - M:
            break
        p.rect(x, s.y - 15, w, 15, fill='#eaf3ff', r=7)
        p.text(x + 7, s.y - 10.5, label, size=7.5, bold=True, color='#1558b8')
        x += w + 6
    s.y -= 23


def _tiles(s, tiles):
    """[(label, value, note, style)] side by side; style 'cash' is the green one."""
    p = s.pg
    n, gap, h = len(tiles), 8, 60
    w = (CW - gap * (n - 1)) / n
    for i, (label, value, note, style) in enumerate(tiles):
        x = M + i * (w + gap)
        if style == 'cash':
            p.rect(x, s.y - h, w, h, fill='#0f6b45', r=8)
            fg, sub = '#ffffff', '#d3f5e4'
        else:
            p.rect(x, s.y - h, w, h, fill='#ffffff', stroke=LINE, r=8)
            fg, sub = INK, MUTED
        p.text(x + 10, s.y - 15, label.upper(), size=6.8, bold=True, color=sub, maxw=w - 20)
        p.text(x + 10, s.y - 35, value, size=15, bold=True, color=fg, maxw=w - 20)
        p.text(x + 10, s.y - 50, note, size=7, color=sub, maxw=w - 20)
    s.y -= h + 12


def _drawer_and_mix(s, me, c):
    p, y = s.pg, s.y
    h, gap = 128, 10
    w = (CW - gap) / 2
    # the cash drawer
    p.rect(M, y - h, w, h, fill='#ffffff', stroke=LINE, r=8)
    p.text(M + 12, y - 18, 'The cash drawer', size=10.5, bold=True, color=INK)
    p.text(M + 12, y - 30, 'Only cash passes through a drawer.', size=7.5, color=MUTED)
    rows = [('', 'Cash sales', me['methods']['cash']), ('+', 'Cash collected from agents', me['collected_cash']),
            ('-', 'Cash expenses paid', me['expenses_cash'])]
    yy = y - 48
    for op, label, v in rows:
        p.text(M + 14, yy, op, size=9, bold=True, color=MUTED)
        p.text(M + 26, yy, label, size=8.5, color=INK)
        p.text(M + w - 12, yy, money(-v if op == '-' else v, c), size=9, bold=True, color=INK, align='right')
        yy -= 14
    p.line(M + 12, yy + 8, M + w - 12, yy + 8, color=INK, lw=0.8)
    p.rect(M + 8, yy - 12, w - 16, 18, fill='#e6f7ef', r=4)
    p.text(M + 14, yy - 6, '=', size=9.5, bold=True, color='#0f6b45')
    p.text(M + 26, yy - 6, 'Cash to hand in', size=9.5, bold=True, color='#0f6b45')
    p.text(M + w - 12, yy - 6, money(me['cash_drawer'], c), size=11, bold=True, color='#0f6b45', align='right')
    # how customers paid
    x2 = M + w + gap
    p.rect(x2, y - h, w, h, fill='#ffffff', stroke=LINE, r=8)
    p.text(x2 + 12, y - 18, 'How customers paid', size=10.5, bold=True, color=INK)
    note = f'{money(me["amount"], c)} in {me["sales"]} sale{"s" if me["sales"] != 1 else ""}'
    if me['commission']:
        note += f' - {money(me["commission"], c)} agent commission'
    p.text(x2 + 12, y - 30, note, size=7.5, color=MUTED, maxw=w - 24)
    bx, bw, by = x2 + 12, w - 24, y - 50
    p.rect(bx, by, bw, 10, fill=SOFT, r=3)
    if me['amount']:
        cur = bx
        for m in me['mix']:
            seg = bw * m['pct'] / 100
            if seg > 0.4:
                p.rect(cur, by, seg, 10, fill=MIX_COLOURS[m['key']])
                cur += seg
    yy = by - 16
    for m in me['mix']:
        p.rect(x2 + 12, yy - 1, 7, 7, fill=MIX_COLOURS[m['key']], r=1.5)
        p.text(x2 + 24, yy, m['label'], size=8.5, color=INK)
        p.text(x2 + w - 52, yy, money(m['amount'], c), size=8.5, bold=True, color=INK, align='right')
        p.text(x2 + w - 12, yy, f'{m["pct"]:g}%', size=7.5, color=MUTED, align='right')
        yy -= 14
    p.text(x2 + 12, y - h + 9, '"On first use": the voucher started on the router - no cash changed hands then.',
           size=6.5, color=MUTED, maxw=w - 24)
    s.y -= h + 12


def _count_box(s, me, c):
    """Where the cash is counted: notes × how many = amount, then counted / difference."""
    s.need(132)
    p, y = s.pg, s.y
    h = 120
    p.rect(M, y - h, CW, h, fill='#ffffff', stroke=LINE, r=8)
    p.text(M + 12, y - 18, 'Count the cash', size=10.5, bold=True, color=INK)
    p.text(M + 12 + width('Count the cash', 10.5, 'F2') + 8, y - 18,
           f'Expected: {money(me["cash_drawer"], c)}', size=8.5, bold=True, color='#0f6b45')
    if _dalasi(c):
        notes = [f'D{n}' for n in DALASI_NOTES] + ['Coins, D25']
    else:
        notes = ['Notes', 'Notes', 'Notes', 'Notes', 'Notes', 'Notes', 'Coins']
    colw = (CW - 24 - 180) / 2
    for i, label in enumerate(notes):
        col, row = divmod(i, 4)
        x = M + 12 + col * (colw + 8)
        yy = y - 40 - row * 19
        p.text(x, yy, label, size=8.5, bold=True, color=INK)
        p.text(x + 52, yy, 'x', size=8, color=MUTED)
        p.line(x + 62, yy - 2, x + 100, yy - 2, color='#9aa7b5', lw=0.6)
        p.text(x + 106, yy, '=', size=8, color=MUTED)
        p.line(x + 116, yy - 2, x + colw - 4, yy - 2, color='#9aa7b5', lw=0.6)
    # counted, difference
    rx = PW - M - 180
    p.rect(rx, y - h + 10, 168, h - 32, fill=SOFT, r=6)
    for i, label in enumerate(('Counted', 'Difference', 'Handed in')):
        yy = y - 40 - i * 24
        p.text(rx + 10, yy, label, size=8.5, bold=True, color=INK)
        p.line(rx + 70, yy - 2, rx + 158, yy - 2, color='#9aa7b5', lw=0.7)
    p.text(rx + 10, y - h + 16, 'Difference = counted - expected', size=6.5, color=MUTED)
    s.y -= h + 12


def _chart(s, me, bucket, c):
    series = me['series']
    if not series:
        return
    s.need(118)
    p, y = s.pg, s.y
    h = 104
    p.rect(M, y - h, CW, h, fill='#ffffff', stroke=LINE, r=8)
    title = 'Sales per month' if bucket == 'month' else 'Sales per day'
    p.text(M + 12, y - 17, title, size=10.5, bold=True, color=INK)
    best = me.get('best')
    if best:
        p.text(PW - M - 12, y - 17, f'Best {"month" if bucket == "month" else "day"}: {best["label"]} - '
               f'{money(best["amount"], c)}', size=7.5, color=MUTED, align='right')
    ax, aw, ab, ah = M + 12, CW - 24, y - h + 18, 56
    n = len(series)
    step = aw / max(n, 1)
    bw = max(1.5, min(18, step * 0.62))
    peak = max([b['amount'] for b in series] or [ZERO]) or Decimal('1')
    p.line(ax, ab, ax + aw, ab, color=LINE)
    every = 1 if n <= 16 else (2 if n <= 32 else max(1, n // 12))
    for i, b in enumerate(series):
        cx = ax + step * i + step / 2
        bh = float(b['amount'] / peak) * ah if b['amount'] else 0
        if bh:
            p.rect(cx - bw / 2, ab, bw, max(bh, 1.2), fill=BLUE, r=min(2, bw / 2))
        if b['vouchers']:
            p.circle(cx, ab + bh + 4, 1.8, fill=ORANGE)
        if i % every == 0:
            lab = b['label'][:3] if bucket == 'month' else b['key'][8:]
            p.text(cx, ab - 10, lab, size=6.2, color=MUTED, align='center')
    p.text(M + 12, y - 29, 'Bars: sales. Orange dot: vouchers made that ' + ('month.' if bucket == 'month' else 'day.'),
           size=6.8, color=MUTED)
    s.y -= h + 12


class Table:
    """Columns: [(title, width, align)]; draws a header (again on each new page) and rows."""

    def __init__(self, sheet, cols, size=7.8, row_h=14, base=4.2):
        self.s, self.cols, self.size, self.row_h, self.base = sheet, cols, size, row_h, base
        total = sum(w for _, w, _ in cols)
        k = CW / total
        self.cols = [(t, w * k, a) for t, w, a in cols]

    def header(self):
        s = self.s
        p = s.pg
        p.rect(M, s.y - 15, CW, 15, fill=SOFT, r=3)
        x = M
        for t, w, a in self.cols:
            self._cell(p, x, s.y - 10.5, w, t.upper(), a, size=6.5, bold=True, color=MUTED)
            x += w
        s.y -= 17

    def _cell(self, p, x, y, w, text, align, size=None, bold=False, color=INK, mono=False):
        size = size or self.size
        pad = 4
        if align == 'right':
            p.text(x + w - pad, y, text, size=size, bold=bold, color=color, align='right', maxw=w - 2 * pad, mono=mono)
        elif align == 'center':
            p.text(x + w / 2, y, text, size=size, bold=bold, color=color, align='center', maxw=w - 2 * pad, mono=mono)
        else:
            p.text(x + pad, y, text, size=size, bold=bold, color=color, maxw=w - 2 * pad, mono=mono)

    def start(self, keep=0):
        """The header, on a new page if it and ``keep`` more points don't fit."""
        self.s.need(17 + self.row_h + keep)
        self.header()

    def band(self, left, middle, right):
        """A shaded line across the table: a day and its total."""
        s = self.s
        if s.need(self.row_h):
            self.header()
        p = s.pg
        p.rect(M, s.y - self.row_h + 1, CW, self.row_h - 1, fill='#eef3f9', r=2)
        base = s.y - self.row_h + self.base
        p.text(M + 6, base, left, size=self.size, bold=True, color=INK, maxw=CW / 2)
        p.text(PW - M - 4 - self.cols[-1][1], base, middle, size=self.size - 0.5, color=MUTED, align='right')
        p.text(PW - M - 4, base, right, size=self.size, bold=True, color=INK, align='right')
        s.y -= self.row_h

    def row(self, cells, fill=None, bold=False, tick=False, line=True, colors=None, mono=()):
        s = self.s
        if s.need(self.row_h):
            self.header()
        p = s.pg
        if fill:
            p.rect(M, s.y - self.row_h + 1, CW, self.row_h - 1, fill=fill, r=2)
        x = M
        base = s.y - self.row_h + self.base
        for i, ((t, w, a), v) in enumerate(zip(self.cols, cells)):
            if v == '[ ]':
                p.tick_box(x + w / 2 - 3.8, base - 1.2)
            elif v is not None and v != '':
                self._cell(p, x, base, w, v, a, bold=bold, color=(colors or {}).get(i, INK), mono=i in mono)
            x += w
        if line:
            p.line(M, s.y - self.row_h, PW - M, s.y - self.row_h, color='#edf1f5', lw=0.5)
        s.y -= self.row_h


def _daily_table(s, me, bucket, c):
    rows = [b for b in me['series'] if b['sales'] or b['vouchers']]
    if not rows:
        return
    s.heading('Month by month' if bucket == 'month' else 'Day by day', 'tick each line once it matches')
    t = Table(s, [('Month' if bucket == 'month' else 'Day', 90, 'left'), ('Sales', 40, 'right'), ('Amount', 70, 'right'),
                  ('Cash', 64, 'right'), ('Mobile', 64, 'right'), ('First use', 64, 'right'), ('Other', 56, 'right'),
                  ('Made', 46, 'right'), ('OK', 26, 'center')])
    t.start()
    for b in rows:
        m = b['methods']
        t.row([b['label'], str(b['sales']), money(b['amount'], c), money(m['cash'], c) if m['cash'] else '-',
               money(m['mobile'], c) if m['mobile'] else '-', money(m['auto'], c) if m['auto'] else '-',
               money(m['other'], c) if m['other'] else '-', str(b['vouchers']) if b['vouchers'] else '-', '[ ]'],
              colors={3: '#0f6b45'})
    t.row(['Total', str(me['sales']), money(me['amount'], c), money(me['methods']['cash'], c),
           money(me['methods']['mobile'], c), money(me['methods']['auto'], c), money(me['methods']['other'], c),
           str(me['vouchers']), ''], fill='#eef5ff', bold=True, line=False)
    s.gap(12)


def _sales_table(s, d, c):
    sales, total_n = d['sales'], d['sales_total']
    me = d['me']
    note = 'tick each sale once you have checked it'
    if total_n > len(sales):
        note = f'the first {len(sales)} of {total_n} - the totals count them all'
    s.heading('Every sale', note)
    if not sales:
        s.need(20)
        s.pg.text(M + 4, s.y - 10, 'No sales in this period.', size=8.5, color=MUTED)
        s.y -= 22
        return
    t = Table(s, [('OK', 22, 'center'), ('Time', 38, 'left'), ('Voucher', 64, 'left'), ('Plan', 118, 'left'),
                  ('Paid by', 92, 'left'), ('Customer / reference', 100, 'left'), ('Amount', 62, 'right')])
    t.start(keep=14)
    day = None
    by_day = OrderedDict()
    for x in sales:
        k = timezone.localtime(x.sold_at).date()
        g = by_day.setdefault(k, [0, ZERO])
        g[0] += 1
        g[1] += x.amount
    for x in sales:
        when = timezone.localtime(x.sold_at)
        if when.date() != day:
            day = when.date()
            n, v = by_day[day]
            if s.need(t.row_h * 2):
                t.header()
            t.band(when.strftime('%A %d %B %Y'), f'{n} sale{"s" if n != 1 else ""}', money(v, c))
        who = ' - '.join(v for v in (x.customer_name, x.customer_phone, x.reference) if v)
        paid = x.get_payment_method_display()
        if not x.recorded_by_id and x.payment_method != 'auto':
            paid += ' (automatic)'
        code = x.voucher_code or (x.voucher.code if x.voucher_id and x.voucher else '')
        t.row(['[ ]', when.strftime('%H:%M'), code or '-', x.plan_name, paid, who, money(x.amount, c)],
              colors={4: '#0f6b45' if x.payment_method == 'cash' else INK}, mono=(2,))
    s.gap(4)
    # totals by how they were paid
    s.need(16 * 5 + 8)
    for k, label in tp.METHOD_GROUPS:
        v = me['methods'][k]
        if not v:
            continue
        s.pg.rect(PW - M - 200, s.y - 13, 7, 7, fill=MIX_COLOURS[k], r=1.5)
        s.pg.text(PW - M - 188, s.y - 12, label, size=8.5, color=INK)
        s.pg.text(PW - M - 4, s.y - 12, money(v, c), size=8.5, bold=True, color=INK, align='right')
        s.y -= 14
    s.pg.line(PW - M - 200, s.y - 2, PW - M, s.y - 2, color=INK, lw=0.8)
    s.pg.text(PW - M - 188, s.y - 14, f'All {total_n} sales', size=9, bold=True, color=INK)
    s.pg.text(PW - M - 4, s.y - 14, money(me['amount'], c), size=9.5, bold=True, color=INK, align='right')
    s.y -= 26


def _small_tables(s, d, c):
    if d['batches']:
        s.heading('Batches made', f'{len(d["batches"])} batch{"es" if len(d["batches"]) != 1 else ""}')
        t = Table(s, [('When', 70, 'left'), ('Batch', 170, 'left'), ('Plan', 120, 'left'), ('Vouchers', 60, 'right'),
                      ('Face value', 76, 'right')])
        t.start()
        for b in d['batches']:
            price = getattr(b.plan, 'price', None) if b.plan_id else None
            face = money(price * (b.quantity or 0), c) if price is not None else '-'
            name = b.name + (' (deleted)' if getattr(b, 'deleted_at', None) else '')
            t.row([timezone.localtime(b.created_at).strftime('%d %b %H:%M'), name, b.plan.name if b.plan_id else '-',
                   str(b.quantity or 0), face])
        s.gap(12)
    if d['collections']:
        s.heading('Money collected from agents')
        t = Table(s, [('When', 70, 'left'), ('Agent', 150, 'left'), ('Paid by', 90, 'left'), ('Reference', 110, 'left'),
                      ('Amount', 76, 'right'), ('OK', 24, 'center')])
        t.start()
        for x in d['collections']:
            t.row([timezone.localtime(x.collected_at).strftime('%d %b %H:%M'), getattr(x.agent, 'name', '') or '-',
                   x.get_payment_method_display(), x.reference or x.note or '', money(x.amount, c), '[ ]'])
        s.gap(12)
    if d['expenses']:
        s.heading('Expenses paid')
        t = Table(s, [('When', 70, 'left'), ('What', 170, 'left'), ('Category', 100, 'left'), ('Paid by', 80, 'left'),
                      ('Amount', 76, 'right'), ('OK', 24, 'center')])
        t.start()
        for x in d['expenses']:
            t.row([timezone.localtime(x.paid_at).strftime('%d %b %H:%M'), x.description, x.get_category_display(),
                   x.get_payment_method_display(), money(x.amount, c), '[ ]'])
        s.gap(12)


def _sign_off(s, me, c, checker=''):
    s.need(112)
    p, y = s.pg, s.y
    h = 100
    p.rect(M, y - h, CW, h, fill='#ffffff', stroke=INK, lw=0.8, r=8)
    p.text(M + 12, y - 18, 'Signed off', size=10.5, bold=True, color=INK)
    p.text(M + 12 + width('Signed off', 10.5, 'F2') + 8, y - 18,
           f'Cash to hand in: {money(me["cash_drawer"], c)}', size=8.5, bold=True, color='#0f6b45')
    w = (CW - 36) / 2
    for i, (who, name) in enumerate((('Team member', me['name']), ('Checked by', checker))):
        x = M + 12 + i * (w + 12)
        p.text(x, y - 38, who.upper(), size=6.8, bold=True, color=MUTED)
        p.text(x, y - 50, name or ' ', size=9, bold=True, color=INK, maxw=w)
        if not name:
            p.line(x, y - 52, x + w, y - 52, color='#9aa7b5')
        p.line(x, y - 76, x + w * 0.62, y - 76, color='#9aa7b5')
        p.line(x + w * 0.68, y - 76, x + w, y - 76, color='#9aa7b5')
        p.text(x, y - 86, 'Signature', size=6.8, color=MUTED)
        p.text(x + w * 0.68, y - 86, 'Date', size=6.8, color=MUTED)
    s.y -= h + 10


def person_sheet(s, d, c, ctx):
    me, r = d['me'], d['r']
    s.title = ''                                    # no running head above the hero
    s.new_page()
    s.title = f'Tally sheet - {me["name"]} - {r["period"].label}'
    ctx_line = me['role'] + (f' - {me["email"]}' if me.get('email') else '') + ('' if me.get('active', True) else ' - switched off')
    right = r['period'].label
    if me.get('rank') and me.get('team_size'):
        share = round(float(me['amount'] / me['team_total'] * 100)) if me.get('team_total') else 0
        right += f'\nRank #{me["rank"]} of {me["team_size"]} - {share}% of all sales'
    right += f'\n{ctx["business"]}'
    _hero(s, me['name'], ctx_line, 'TALLY SHEET', right, initials=_initials(me['name']))
    labels = [b[1] for b in me.get('badges') or []]
    if me.get('best'):
        labels.append(f'Best {"month" if r["bucket"] == "month" else "day"}: {me["best"]["label"]}')
    _badges(s, labels)
    if me['change'] is None:
        change, cnote = '-', 'nothing to compare'
    elif not me['prev_amount']:
        change, cnote = 'New', 'nothing sold the period before'
    else:
        change = f'{"+" if me["change"] > 0 else ""}{me["change"]:g}%'
        cnote = f'previous period: {money(me["prev_amount"], c)}'
    made = f'{me["vouchers"]}' + (f' + {me["members"]} member{"s" if me["members"] != 1 else ""}' if me['members'] else '')
    _tiles(s, [('Sales', money(me['amount'], c), f'{me["sales"]} sale{"s" if me["sales"] != 1 else ""} - average '
                f'{money(me["avg_sale"], c)}', ''),
               ('Cash to hand in', money(me['cash_drawer'], c), 'cash only - see the drawer', 'cash'),
               ('Vouchers made', made, f'face value {money(me["stock_value"], c)}', ''),
               ('Against the period before', change, cnote, '')])
    _drawer_and_mix(s, me, c)
    _count_box(s, me, c)
    _chart(s, me, r['bucket'], c)
    _daily_table(s, me, r['bucket'], c)
    _sales_table(s, d, c)
    _small_tables(s, d, c)
    _sign_off(s, me, c, ctx.get('checker', ''))
    if ctx.get('online'):
        s.need(16)
        url = ctx['online'](me['user_id'])
        s.pg.text(M, s.y - 9, 'Online: ', size=7, color=MUTED)
        w0 = width('Online: ', 7)
        s.pg.text(M + w0, s.y - 9, url, size=7, color=BLUE, maxw=CW - w0)
        s.pg.link(M + w0, s.y - 12, min(CW - w0, width(url, 7)), 10, url)
        s.y -= 14


def _initials(name):
    parts = [x for x in re.split(r'\s+', name or '') if x[:1].isalnum()]
    return ''.join(x[0] for x in parts[:2]).upper() or '?'


def team_sheet(s, everyone, c, ctx):
    """The cover: the whole team side by side, with room to write down what each person handed in."""
    s.title = ''
    s.new_page()
    s.title = f'Team tally - {everyone["period"].label}'
    rows = everyone['rows']
    team = everyone['team']
    drawers = sum((r['cash_drawer'] for r in team), ZERO)
    mobile = sum((r['methods']['mobile'] for r in rows), ZERO)
    auto = sum((r['methods']['auto'] for r in rows), ZERO)
    _hero(s, 'Team tally', f'{ctx["business"]} - {len(team)} people', 'HAND-OVER SHEET',
          f'{everyone["period"].label}\nGenerated {ctx["generated"]}\nby {ctx["by"]}')
    _tiles(s, [('All sales', money(everyone['total'], c), f'{sum(r["sales"] for r in rows)} sales', ''),
               ('Cash to hand in', money(drawers, c), 'all the drawers together', 'cash'),
               ('Mobile money', money(mobile, c), 'straight to the business', ''),
               ('On first use', money(auto, c), 'started on the router', '')])
    s.heading('Who holds what', 'write down what each person hands in and let them sign')
    t = Table(s, [('#', 18, 'center'), ('Person', 120, 'left'), ('Sales', 34, 'right'), ('Amount', 62, 'right'),
                  ('Cash', 58, 'right'), ('Mobile', 58, 'right'), ('Cash to hand in', 70, 'right'),
                  ('Handed in', 66, 'left'), ('Signature', 66, 'left')], row_h=25, base=12)
    t.start()
    for r in rows:
        pseudo = r.get('pseudo')
        name = r['name'] + ('' if r.get('active', True) else ' (off)')
        cells = [str(r['rank']) if r.get('rank') else '', name, str(r['sales']), money(r['amount'], c),
                 money(r['methods']['cash'], c), money(r['methods']['mobile'], c),
                 '-' if pseudo else money(r['cash_drawer'], c), '', '']
        t.row(cells, fill='#fafbfd' if pseudo else None, colors={6: '#0f6b45'}, bold=False)
        if not pseudo:                                   # the writing lines
            yb = s.y + 6
            x = M + sum(w for _, w, _ in t.cols[:7])
            for _, w, _ in t.cols[7:]:
                s.pg.line(x + 4, yb, x + w - 6, yb, color='#9aa7b5', lw=0.6)
                x += w
        s.pg.text(M + t.cols[0][1] + 4, s.y + 4, r['role'] or '', size=6.3, color=MUTED, maxw=t.cols[1][1] - 8)
    t.row_h, t.base = 16, 5
    t.row(['', 'Total', str(sum(r['sales'] for r in rows)), money(everyone['total'], c), money(everyone['total_cash'], c),
           money(mobile, c), money(drawers, c), '', ''], fill='#eef5ff', bold=True, line=False)
    s.gap(10)
    s.need(40)
    for ln in wrap('Cash to hand in = cash sales + cash collected from agents - cash expenses, each recorded by that '
                   'person. A sale goes to whoever recorded it; a voucher that started on the router by itself goes '
                   'to whoever made the voucher. "Agents" and "Unassigned" have no drawer here.', 7.5, CW):
        s.pg.text(M, s.y - 9, ln, size=7.5, color=MUTED)
        s.y -= 11
    s.gap(8)
    _sign_off_team(s, c, drawers)


def _sign_off_team(s, c, drawers):
    s.need(70)
    p, y = s.pg, s.y
    h = 58
    p.rect(M, y - h, CW, h, fill='#ffffff', stroke=INK, lw=0.8, r=8)
    p.text(M + 12, y - 17, f'All the cash counted: {money(drawers, c)} expected', size=9.5, bold=True, color=INK)
    w = (CW - 48) / 3
    for i, label in enumerate(('Total handed in', 'Checked by (name, signature)', 'Date')):
        x = M + 12 + i * (w + 12)
        p.line(x, y - 38, x + w, y - 38, color='#9aa7b5')
        p.text(x, y - 48, label, size=6.8, color=MUTED)
    s.y -= h + 8


def _footers(s, ctx):
    n = len(s.pages)
    for i, (p, ref) in enumerate(s.pages, 1):
        p.line(M, M + 14, PW - M, M + 14, color=LINE)
        p.text(M, M + 3, f'TapTap - {ref} - generated {ctx["generated"]} by {ctx["by"]}', size=6.8, color=MUTED,
               maxw=CW - 80)
        p.text(PW - M, M + 3, f'Page {i} of {n}', size=6.8, color=MUTED, align='right')


def _ref(business, period, uid=None):
    a = timezone.localtime(period.start).strftime('%Y%m%d')
    b = timezone.localtime(period.end - timezone.timedelta(seconds=1)).strftime('%Y%m%d')
    return f'TT-{business.pk}-{uid if uid else "TEAM"}-{a}-{b}'


def _filename(*parts):
    s = ' '.join(str(x) for x in parts if x)
    s = re.sub(r'[^\w .-]+', '', s, flags=re.UNICODE)
    return re.sub(r'\s+', ' ', s).strip()[:120] or 'Tally'


def _ctx(request, business):
    who = request.user.get_full_name()
    if not who and request.user.pk == business.user_id:
        who = business.owner_name
    who = who or request.user.email or request.user.username
    q = request.GET.urlencode()

    def online(uid):
        return request.build_absolute_uri(reverse('team_performance_person', args=[uid])) + (f'?{q}' if q else '')
    return {'business': business.business_name, 'by': who, 'generated': timezone.localtime().strftime('%d %b %Y %H:%M'),
            'online': online, 'checker': ''}


def _pdf(data, name):
    resp = HttpResponse(data, content_type='application/pdf')
    resp['Content-Disposition'] = f'inline; filename="{name}.pdf"'
    resp['Cache-Control'] = 'private, no-store'
    return resp


def build_person(business, period, group, uid, ctx, everyone=None):
    d = sheet_data(business, period, group, uid, everyone)
    if d is None:
        return None
    c = business.currency or 'D'
    doc = Doc(title=f'Tally sheet - {d["me"]["name"]} - {period.label}', author=ctx['business'],
              subject='Team performance')
    s = Sheet(doc, {**ctx, 'ref': _ref(business, period, uid)})
    person_sheet(s, d, c, ctx)
    _footers(s, ctx)
    return doc.output(), d['me']['name']


def build_team(business, period, group, ctx):
    everyone = tp.report(business, period, group)
    c = business.currency or 'D'
    doc = Doc(title=f'Team tally - {period.label}', author=ctx['business'], subject='Team performance')
    s = Sheet(doc, {**ctx, 'ref': _ref(business, period)})
    team_sheet(s, everyone, c, ctx)
    for r in everyone['team']:
        if not busy(r):
            continue
        d = sheet_data(business, period, group, r['user_id'], everyone)
        if d is None:
            continue
        s.ctx = {**ctx, 'ref': _ref(business, period, r['user_id'])}
        person_sheet(s, d, c, ctx)
    _footers(s, ctx)
    return doc.output()


# ─────────────────────────────── pages ───────────────────────────────

@login_required
def team_pdf(request):
    business = tp._b(request)
    perms = getattr(request, 'tt_perms', frozenset())
    period = tp.period_for(request.GET)
    group = request.GET.get('group', '')
    ctx = _ctx(request, business)
    if not tp.sees_all(perms):                       # only yourself
        out = build_person(business, period, group, request.user.pk, ctx)
        if out is None:
            raise Http404
        data, name = out
        return _pdf(data, _filename('Tally', name, period.label))
    return _pdf(build_team(business, period, group, ctx), _filename('Team tally', period.label))


@login_required
def person_pdf(request, user_id):
    business = tp._b(request)
    perms = getattr(request, 'tt_perms', frozenset())
    uid = int(user_id)
    if uid != request.user.pk and not tp.sees_all(perms):
        raise Http404
    if uid not in tp.people(business):
        raise Http404
    period = tp.period_for(request.GET)
    group = request.GET.get('group', '')
    everyone = tp.report(business, period, group) if tp.sees_all(perms) else None
    out = build_person(business, period, group, uid, _ctx(request, business), everyone)
    if out is None:
        raise Http404
    data, name = out
    return _pdf(data, _filename('Tally', name, period.label))


URLS = [
    ('team/performance/pdf/', team_pdf, 'team_performance_pdf', tp.SEE_ALL + ('sales.daily', 'vouchers.create')),
    ('team/performance/<int:user_id>/pdf/', person_pdf, 'team_performance_person_pdf', None),
]


def install():
    from django.urls import path
    from . import permissions, urls
    names = {getattr(x, 'name', None) for x in urls.urlpatterns}
    for route, view, name, perm in URLS:
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))
        if perm:
            permissions.URL_PERMS[name] = perm
        else:
            permissions.MEMBER_ALLOWED.add(name)
