"""TapTap → an EasyHotSpot box: members, plan prices and batches travel with the hotspot users (core/ehs_sync.py)."""
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta

from core import ehs_sync
from core.models import Business, Router, Voucher, VoucherBatch, VoucherPlan


class AlignLinesTests(TestCase):
    def setUp(self):
        u = User.objects.create_user('o', 'o@x.gm', 'pw')
        self.biz = Business.objects.create(user=u, business_name='Shop', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30))
        self.router = Router.objects.create(business=self.biz, name='TapTap K', ip_address='', connection_mode='agent')
        self.plan = VoucherPlan.objects.create(business=self.biz, name='1 Day', price=500, mikrotik_profile_name='1Day')
        self.batch = VoucherBatch.objects.create(business=self.biz, name='Shop A', plan=self.plan, quantity=100)
        Voucher.objects.create(business=self.biz, code='V1', plan_name='1 Day', price=500, batch=self.batch)
        Voucher.objects.create(business=self.biz, code='anna', plan_name='Gold', login_type='member',
                               customer_name='Anna Bah', customer_phone='7001122')

    def cmd(self):
        return SimpleNamespace(router=self.router, kind='hotspot_users',
                               params={'profiles': [{'name': '1Day'}], 'users': [{'n': 'V1'}, {'n': 'anna'}]})

    def test_only_boxes_get_them(self):
        with mock.patch('core.ehs_designs.is_box', return_value=False):
            self.assertEqual(ehs_sync.align_lines(self.cmd()), [])

    def test_box_gets_members_prices_and_batches(self):
        with mock.patch('core.ehs_designs.is_box', return_value=True):
            lines = ehs_sync.align_lines(self.cmd())
        text = '\n'.join(lines)
        self.assertIn('/ip hotspot user profile set [find name="1Day"] ehs-kind="voucher" ehs-label="1 Day" ehs-price="500.00"', text)
        self.assertIn(f'ehs-batch="{self.batch.pk}" ehs-batch-name="Shop A" ehs-batch-size="100"', text)
        self.assertIn('[find name="anna"] ehs-kind="member"', text)
        self.assertIn('ehs-customer="Anna Bah" ehs-phone="7001122"', text)
        self.assertTrue(all(l.startswith(':do {') and l.endswith('on-error={}') for l in lines))
