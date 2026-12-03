"""Deleting vouchers and batches from the app (core/views_mobile_bin.py): the website's bin rules, with a preview."""
from datetime import timedelta
from unittest import mock

from django.utils import timezone

from core.models import AgentCommand, Router, RouterAgent, Voucher, VoucherBatch, VoucherEvent, VoucherSale

from .test_mobile_vouchers import Base


class MobileBinTests(Base):
    def setUp(self):
        super().setUp()
        self.link = Router.objects.create(business=self.biz, name='Shop', ip_address='10.0.0.2', username='a', password='b',
                                          connection_mode='agent')
        RouterAgent.objects.create(router=self.link, token_hash='h' * 64, last_seen_at=timezone.now(), enrolled_at=timezone.now())
        self.batch = VoucherBatch.objects.create(business=self.biz, name='Morning', plan=self.plan, quantity=4)
        now = timezone.now()
        self.a = self.voucher('AAAA1111', batch=self.batch, router=self.link)
        self.b = self.voucher('BBBB2222', batch=self.batch, router=self.link, sold_at=now)
        VoucherSale.objects.create(business=self.biz, voucher=self.b, plan_name='Day', amount=25, sold_at=now)
        self.c = self.voucher('CCCC3333', batch=self.batch, router=self.link, sold_at=now, used_at=now, expires_at=now + timedelta(days=1))
        self.d = self.voucher('DDDD4444', batch=self.batch)                  # on no router

    def ids(self, *vs):
        return ','.join(str(v.pk) for v in vs)

    def test_preview_says_what_will_happen_and_changes_nothing(self):
        code, d = self.get('vouchers/delete/', ids=self.ids(self.a, self.b, self.c, self.d))
        self.assertEqual(code, 200, d)
        p = d['preview']
        self.assertEqual((p['delete'], p['kept_used'], p['sold'], p['no_router']), (3, 1, 1, 1))
        self.assertEqual(p['sales_amount'], 25)
        self.assertEqual(p['routers'], [{'name': 'Shop', 'count': 2, 'via': 'TapTap Link'}])
        text = ' '.join(x['text'] for x in d['lines'])
        self.assertIn('3 vouchers move to the bin', text)
        self.assertIn('used voucher stay', text)
        self.assertIn('taken out of finance', text)
        self.assertIn('queued for its next check-in', text)
        self.assertEqual(Voucher.all_objects.filter(deleted_at__isnull=False).count(), 0)
        self.assertEqual(VoucherSale.objects.count(), 1)

    def test_delete_selected_like_the_website(self):
        code, d = self.post('vouchers/delete/', {'ids': [self.a.pk, self.b.pk, self.c.pk], 'reason': 'Printed twice'})
        self.assertEqual(code, 200, d)
        self.assertEqual(d['deleted'], 2)
        self.assertEqual(sorted(d['ids']), sorted([self.a.pk, self.b.pk]))
        self.assertIn('taken out of finance', d['message'])
        self.assertTrue(any('used voucher(s) kept' in n for n in d['notes']))
        for v, binned in ((self.a, True), (self.b, True), (self.c, False)):
            v = Voucher.all_objects.get(pk=v.pk)
            self.assertEqual(v.deleted_at is not None, binned, v.code)
        self.assertEqual(Voucher.all_objects.get(pk=self.a.pk).delete_reason, 'Printed twice')
        self.assertFalse(VoucherSale.objects.filter(voucher=self.b).exists())
        cmd = AgentCommand.objects.get(router=self.link, kind='hotspot_users_remove')
        self.assertEqual(sorted(cmd.params['names']), ['AAAA1111', 'BBBB2222'])
        self.assertTrue(VoucherEvent.objects.filter(voucher_id=self.a.pk, event='deleted').exists())

    def test_a_reason_is_required(self):
        code, d = self.post('vouchers/delete/', {'ids': [self.a.pk], 'reason': '  '})
        self.assertEqual(code, 400)
        self.assertIn('reason', d['message'])
        self.assertIsNone(Voucher.all_objects.get(pk=self.a.pk).deleted_at)

    def test_only_managers_delete(self):
        self.staff('help@x.gm', 'voucher_support')
        code, _ = self.post('vouchers/delete/', {'ids': [self.a.pk], 'reason': 'x'}, email='help@x.gm')
        self.assertEqual(code, 403)
        code, _ = self.get('vouchers/delete/', email='help@x.gm', ids=self.ids(self.a))
        self.assertEqual(code, 403)
        code, _ = self.post(f'batches/{self.batch.pk}/delete/', {'reason': 'x'}, email='help@x.gm')
        self.assertEqual(code, 403)
        self.assertIsNone(Voucher.all_objects.get(pk=self.a.pk).deleted_at)

    def test_another_business_and_members_are_out_of_reach(self):
        member = self.voucher('member1', login_type='member', password='pw')
        code, d = self.get('vouchers/delete/', ids=str(member.pk))
        self.assertEqual(code, 404)
        code, _ = self.post('vouchers/delete/', {'ids': [member.pk], 'reason': 'x'})
        self.assertEqual(code, 404)
        self.assertIsNone(Voucher.all_objects.get(pk=member.pk).deleted_at)

    def test_batch_preview_and_delete_keep_used_history(self):
        code, d = self.get(f'batches/{self.batch.pk}/delete/')
        self.assertEqual(code, 200, d)
        self.assertTrue(d['can'])
        self.assertIn('stays in your batches', ' '.join(x['text'] for x in d['lines']))
        code, d = self.post(f'batches/{self.batch.pk}/delete/', {'reason': 'Wrong plan'})
        self.assertEqual(code, 200, d)
        self.assertEqual(d['deleted'], 3)
        self.assertFalse(d['batch_binned'])
        self.assertIn('stays in your batches with its 1 used voucher', d['message'])
        self.assertIsNone(VoucherBatch.all_objects.get(pk=self.batch.pk).deleted_at)

    def test_a_batch_with_only_unused_vouchers_goes_to_the_bin(self):
        fresh = VoucherBatch.objects.create(business=self.biz, name='Evening', plan=self.plan, quantity=2)
        self.voucher('EEEE5555', batch=fresh)
        self.voucher('FFFF6666', batch=fresh)
        code, d = self.get(f'batches/{fresh.pk}/delete/')
        self.assertIn('The batch goes to the bin too.', [x['text'] for x in d['lines']])
        code, d = self.post(f'batches/{fresh.pk}/delete/', {'reason': 'Test cards'})
        self.assertTrue(d['batch_binned'])
        self.assertIsNotNone(VoucherBatch.all_objects.get(pk=fresh.pk).deleted_at)
        code, d = self.get(f'batches/{fresh.pk}/delete/')
        self.assertEqual(code, 404)                       # nothing in the bin is deleted again

    def test_used_only_batch_cannot_be_deleted(self):
        old = VoucherBatch.objects.create(business=self.biz, name='Old', plan=self.plan, quantity=1)
        self.voucher('GGGG7777', batch=old, used_at=timezone.now())
        code, d = self.get(f'batches/{old.pk}/delete/')
        self.assertFalse(d['can'])
        self.assertIn('Every voucher in this batch has been used', d['why_not'])
        code, d = self.post(f'batches/{old.pk}/delete/', {'reason': 'x'})
        self.assertEqual(code, 400)

    def test_rows_say_what_can_be_deleted(self):
        code, d = self.get('vouchers/', batch=str(self.batch.pk))
        flags = {r['code']: r['deletable'] for r in d['vouchers']}
        self.assertEqual(flags, {'AAAA1111': True, 'BBBB2222': True, 'CCCC3333': False, 'DDDD4444': True})
        code, d = self.get('batches/')
        self.assertEqual(d['batches'][0]['deletable'], 3)

    def test_the_bin_on_the_phone(self):
        with mock.patch('core.mikrotik.MikroTikService'):
            self.post(f'batches/{self.batch.pk}/delete/', {'reason': 'Wrong plan'})
        code, d = self.get('bin/')
        self.assertEqual(code, 200, d)
        self.assertEqual(d['counts']['vouchers'], 3)
        row = next(r for r in d['rows'] if r['code'] == 'AAAA1111')
        self.assertEqual((row['reason'], row['by'], row['removal'], row['batch']), ('Wrong plan', 'Awa', 'queued', 'Morning'))
        self.assertEqual(next(r for r in d['rows'] if r['code'] == 'BBBB2222')['sale'], '25.00')
        self.assertEqual(d['pending'], 2)
        code, d = self.get('bin/', q='DDDD')
        self.assertEqual([r['code'] for r in d['rows']], ['DDDD4444'])
        self.staff('help@x.gm', 'voucher_support')
        code, _ = self.get('bin/', email='help@x.gm')
        self.assertEqual(code, 200)                       # looking is allowed to everyone who sees vouchers
