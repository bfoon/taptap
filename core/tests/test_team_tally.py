"""Team tally sheets (core/team_tally.py, core/pdf_lite.py): Team › Performance as a PDF to count the cash and tick
the sales off."""
import re
import zlib
from unittest import mock

from core import pdf_lite, team_tally
from core.models import CashCollection, Expense, VoucherBatch
from core.tests.test_team_performance import Base


def pdf_text(data: bytes) -> str:
    """Every string the PDF draws, page by page (no PDF library needed)."""
    out = []
    for m in re.finditer(rb'stream\n(.*?)\nendstream', data, re.S):
        try:
            raw = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        for s in re.finditer(rb'\(((?:\\.|[^\\)])*)\) Tj', raw):
            t = re.sub(rb'\\(.)', rb'\1', s.group(1)).decode('cp1252')
            out.append(t)
        out.append('\f')
    return '\n'.join(out)


def pages(data: bytes) -> int:
    return int(re.search(rb'/Type /Pages /Kids \[[^\]]*\] /Count (\d+)', data).group(1))


class Sheets(Base):
    def setUp(self):
        super().setUp()
        v1, v2, v3 = self.voucher(self.awa), self.voucher(self.awa), self.voucher(self.owner, price=100)
        VoucherBatch.objects.create(business=self.biz, name='Morning batch', quantity=20, created_by=self.awa)
        self.sale(v1, by=self.awa, amount=50, method='cash')
        self.sale(v2, by=None, amount=50, method='auto', days_ago=1)
        self.sale(v3, by=self.owner, amount=100, method='wave')
        CashCollection.objects.create(business=self.biz, agent=self.agent, amount=80, payment_method='cash',
                                      recorded_by=self.awa, reference='Shop handover')
        Expense.objects.create(business=self.biz, description='Generator fuel', amount=10, payment_method='cash',
                               recorded_by=self.awa)

    def get(self, url, user=None, **q):
        self.client.force_login(user or self.owner)
        r = self.client.get(url, {'range': '30d', **q})
        return r

    def test_one_persons_tally_sheet(self):
        r = self.get(f'/team/performance/{self.awa.pk}/pdf/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertIn('Tally Awa Ceesay', r['Content-Disposition'])
        data = r.content
        self.assertTrue(data.startswith(b'%PDF-1.4') and data.rstrip().endswith(b'%%EOF'))
        t = pdf_text(data)
        for want in ('TALLY SHEET', 'Awa Ceesay', 'Cash to hand in', 'D120',      # 50 cash + 80 collected − 10 fuel
                     'Count the cash', 'D200', 'Coins, D25', 'Every sale', 'TP0001', 'TP0002', 'Auto (router activation)',
                     'Morning batch', 'Money collected from agents', 'Shop handover', 'Expenses paid', 'Generator fuel',
                     'Signed off', 'TEAM MEMBER', 'CHECKED BY', 'Rank #', 'Page 1 of', f'TT-{self.biz.pk}-{self.awa.pk}-'):
            self.assertIn(want, t, want)
        self.assertNotIn('TP0003', t)                       # the owner's sale is not hers
        self.assertIn(f'/team/performance/{self.awa.pk}/?range=30d'.encode(), data)    # the link back online

    def test_the_whole_team_with_a_hand_over_sheet_first(self):
        r = self.get('/team/performance/pdf/')
        self.assertEqual(r.status_code, 200)
        t = pdf_text(r.content)
        cover = t.split('\f')[0]
        for want in ('HAND-OVER SHEET', 'Who holds what', 'Musa Jallow', 'Awa Ceesay', 'Lamin Sowe', 'HANDED IN',
                     'SIGNATURE', 'Total', 'Total handed in'):
            self.assertIn(want, cover, want)
        self.assertIn('Tally sheet - Awa Ceesay', t)          # her own sheet follows (the running head of its pages)
        self.assertEqual(t.count('TALLY SHEET'), 2)           # Musa and Awa sold; Lamin did nothing: no sheet
        self.assertIn('Team tally', r['Content-Disposition'])

    def test_without_finance_or_team_rights_only_your_own(self):
        page = self.get('/team/performance/', user=self.awa)
        mine = self.get('/team/performance/pdf/', user=self.awa)
        self.assertEqual(mine.status_code, page.status_code)        # the same rights as the page
        if mine.status_code == 200:
            t = pdf_text(mine.content)
            self.assertIn('Awa Ceesay', t)
            self.assertNotIn('HAND-OVER SHEET', t)
            self.assertNotIn('Musa Jallow', t)
        self.assertEqual(self.get(f'/team/performance/{self.lamin.pk}/pdf/', user=self.lamin).status_code, 200)
        self.assertEqual(self.get(f'/team/performance/{self.owner.pk}/pdf/', user=self.awa).status_code, 404)
        self.assertEqual(self.get(f'/team/performance/{self.awa.pk}/pdf/', user=self.awa).status_code, 200)

    def test_a_long_month_runs_over_pages_and_says_when_it_stops_listing(self):
        for i in range(60):
            self.sale(self.voucher(self.awa), by=self.awa, amount=25, method='cash', days_ago=i % 20)
        with mock.patch.object(team_tally, 'MAX_SALES', 40):
            data = self.get(f'/team/performance/{self.awa.pk}/pdf/').content
        t = pdf_text(data)
        self.assertGreaterEqual(pages(data), 3)
        self.assertIn('the first 40 of 62', t)
        self.assertIn('All 62 sales', t)
        self.assertGreater(t.count('VOUCHER'), 1)             # the table head again on the next page

    def test_the_buttons(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get('/team/performance/?range=7d'), '/team/performance/pdf/?range=7d')
        self.assertContains(self.client.get(f'/team/performance/{self.awa.pk}/?range=7d'),
                            f'/team/performance/{self.awa.pk}/pdf/?range=7d')


class Writer(Base):
    def test_text_outside_winansi_and_long_text(self):
        d = pdf_lite.Doc(title='Ŧest – “quotes”')
        p = d.page()
        p.text(40, 800, 'Fatou ✓ − D1,200 · Ŋ', size=10)
        p.text(40, 780, 'x' * 500, size=10, maxw=100)
        p.link(40, 700, 50, 10, 'https://example.com/a(b)')
        data = d.output()
        t = pdf_text(data)
        self.assertIn('Fatou v - D1,200 · ?', t)
        self.assertLessEqual(pdf_lite.width(t.split('\n')[1], 10), 100)
        self.assertIn(b'/URI (https://example.com/a\\(b\\))', data)
        self.assertEqual(pages(data), 1)
        xref = int(re.search(rb'startxref\n(\d+)', data).group(1))
        self.assertEqual(data[xref:xref + 4], b'xref')

    def test_widths_are_helveticas(self):
        self.assertAlmostEqual(pdf_lite.width('Hello', 10), 22.78, places=2)
        self.assertAlmostEqual(pdf_lite.width('Hello', 10, 'F2'), 24.45, places=2)
        cut = pdf_lite.fit('Abcdefghij', 10, 30)
        self.assertTrue(cut.endswith('\u2026') and len(cut) < 10 and pdf_lite.width(cut, 10) <= 30, cut)
        self.assertEqual(pdf_lite.fit('Abc', 10, 30), 'Abc')
