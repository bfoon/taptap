"""Wave for every business (core/wave_pay.py), ready vouchers for online sales (core/online_pool.py), the one-tap checkout
(core/online_buy.py) and hotspot leases on the Market (core/market_lease.py)."""
import hashlib
import hmac
import io
import json
import time
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import market as mk, market_lease as ml, online_buy as ob, online_pool as op, wave_pay as wp
from core.models import AgentCommand, Business, Expense, Router, RouterHotspotUser, Voucher, VoucherBatch, VoucherPlan, VoucherSale
from core.models_collaboration_buy import OnlineStorefront, OnlineVoucherPurchase
from core.models_market import MarketPayout, MarketSeller, MarketWallet
from core.models_wave_pay import HotspotLease, LeaseListing, PayoutNumber, PlatformWave, PoolTicket

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'wavepay'}}
ENV = {'TAPTAP_WAVE_API_KEY': 'wave_sn_env', 'TAPTAP_WAVE_WEBHOOK_SECRET': 'env_whsec', 'TAPTAP_WAVE_CURRENCY': 'GMD'}


def sign(raw, secret):
    ts = str(int(time.time()))
    return f't={ts},v1=' + hmac.new(secret.encode(), ts.encode() + raw, hashlib.sha256).hexdigest()


def event(ref, amount, tx='T_1'):
    return {'type': 'checkout.session.completed', 'data': {'client_reference': ref, 'amount': str(amount), 'currency': 'GMD',
                                                            'transaction_id': tx, 'payment_status': 'succeeded', 'checkout_status': 'complete'}}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def wave_ok(*a, **k):
    return FakeResponse(json.dumps({'id': 'cos-1', 'wave_launch_url': 'https://pay.wave.com/c/cos-1'}).encode())


@override_settings(CACHES=CACHE, AUTH_EMAIL_OTP=False)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        wp.reset()
        self.addCleanup(wp.reset)
        env = mock.patch.dict('os.environ', ENV)
        env.start()
        self.addCleanup(env.stop)
        self.now = timezone.now()
        self.user = User.objects.create_user('owner@x.gm', 'owner@x.gm', 'pw-123456')
        self.biz = Business.objects.create(user=self.user, business_name='Kotu Wi-Fi', owner_name='O', phone='7000001',
                                           trial_ends_at=self.now + timedelta(days=30), feature_tier='pro')
        self.router = Router.objects.create(business=self.biz, name='Kotu', ip_address='10.0.0.1', username='u', password='p',
                                            status='Online', connection_mode='agent')
        self.day = VoucherPlan.objects.create(business=self.biz, name='Day', price=25, duration_minutes=1440)
        self.week = VoucherPlan.objects.create(business=self.biz, name='Week', price=100, duration_minutes=10080)
        self.store = OnlineStorefront.objects.create(business=self.biz, enabled=True, router=self.router, pool_size=20)

    def platform(self, **kw):
        kw.setdefault('currency', 'GMD')
        kw.setdefault('payouts_on', True)
        PlatformWave.objects.create(pk=1, **kw)
        wp.reset()

    def purchase(self, plan=None, router=None, **kw):
        plan = plan or self.day
        return OnlineVoucherPurchase.objects.create(business=self.biz, storefront=self.store, plan=plan, router=router or self.router,
                                                    provider='wave', amount=plan.price, currency='GMD', customer_phone='+2207123456', **kw)

    def pay(self, ref, amount, secret='env_whsec'):
        raw = json.dumps(event(ref, amount)).encode()
        n = []

        def paid(*a, **k):
            n.append(1)
            return FakeResponse(json.dumps({'id': f'pt-{len(n)}', 'status': 'succeeded'}).encode())
        with mock.patch('core.market_wave.urlopen', side_effect=paid) as up, self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse('online_buy_webhook', args=['wave']), raw, content_type='application/json',
                                 HTTP_WAVE_SIGNATURE=sign(raw, secret))
        self.assertEqual(r.status_code, 200, r.content)
        return up


# ═══════════════════════════ Platform › Wave and the business's numbers ═══════════════════════════

class PlatformSettings(Base):
    def test_environment_until_saved_then_the_page_wins(self):
        c = wp.conf()
        self.assertEqual((c['api_key'], c['currency'], c['payouts_on'], c['saved']), ('wave_sn_env', 'GMD', False, False))
        self.assertTrue(wp.checkout_ready())
        from core.tunnel import encrypt_secret
        self.platform(api_key=encrypt_secret('wave_sn_saved'), webhook_secret=encrypt_secret('saved_whsec'), currency='XOF')
        c = wp.conf()
        self.assertEqual((c['api_key'], c['webhook_secret'], c['currency'], c['payouts_on']), ('wave_sn_saved', 'saved_whsec', 'XOF', True))
        self.assertEqual(ob.WaveProvider().api_key, 'wave_sn_saved')
        self.assertEqual(c['payout_key'], 'wave_sn_saved')        # no payout key: the checkout key pays out

    def test_superuser_page_saves_encrypted_keys(self):
        admin = User.objects.create_superuser('root@x.gm', 'root@x.gm', 'pw-123456')
        self.client.force_login(admin)
        self.assertEqual(self.client.get('/platform/wave/').status_code, 200)
        r = self.client.post('/platform/wave/', {'api_key': 'wave_sn_new', 'webhook_secret': 'new_whsec', 'currency': 'gmd',
                                                 'fee_percent': '2.5', 'payouts_on': '1', 'house_business': str(self.biz.pk)})
        self.assertEqual(r.status_code, 302)
        row = PlatformWave.objects.get(pk=1)
        self.assertNotIn('wave_sn_new', row.api_key)                              # stored encrypted
        c = wp.conf()
        self.assertEqual((c['api_key'], c['currency'], c['fee'], c['payouts_on'], c['house_id']),
                         ('wave_sn_new', 'GMD', Decimal('2.5'), True, self.biz.pk))
        page = self.client.get('/platform/wave/').content.decode()
        self.assertNotIn('wave_sn_new', page)                                    # never shown again
        self.assertIn('saved', page)
        self.client.post('/platform/wave/', {'currency': 'GMD', 'fee_percent': '0'})          # empty boxes keep the keys
        self.assertEqual(wp.conf()['api_key'], 'wave_sn_new')
        self.assertFalse(wp.conf()['payouts_on'])

    def test_not_for_business_owners(self):
        self.client.force_login(self.user)
        r = self.client.get('/platform/wave/')
        self.assertNotEqual(r.status_code, 200)


class Numbers(Base):
    def test_one_or_two_numbers_with_shares(self):
        self.assertEqual(wp.save_numbers(self.biz, [{'number': '7001234'}])[0], {'number': '+2207001234', 'name': '', 'percent': 100})
        rows = wp.save_numbers(self.biz, [{'number': '+2207001234', 'percent': '70'}, {'number': '3005678', 'percent': '30'}])
        self.assertEqual([(r['number'], r['percent']) for r in rows], [('+2207001234', 70), ('+2203005678', 30)])
        self.assertEqual(PayoutNumber.objects.filter(business=self.biz).count(), 2)
        for bad, msg in (([{'number': '7001234', 'percent': 60}, {'number': '3005678', 'percent': 30}], '100'),
                         ([{'number': '7001234', 'percent': 50}, {'number': '+2207001234', 'percent': 50}], 'same'),
                         ([{'number': '12'}], 'not a full'),
                         ([{'number': '7001234', 'percent': 100}, {'number': '3005678', 'percent': 0}], '100')):
            with self.assertRaisesMessage(wp.WaveSetupError, msg):
                wp.save_numbers(self.biz, bad)
        self.assertEqual(PayoutNumber.objects.filter(business=self.biz).count(), 2)  # a refused change keeps what was there
        self.assertEqual(wp.split(1001, [70, 30]), [701, 300])

    def test_owner_saves_numbers_on_online_sales(self):
        self.client.force_login(self.user)
        r = self.client.post(reverse('online_payout_numbers'), {'number1': '7001234', 'percent1': '60', 'number2': '3005678', 'percent2': '40'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(list(PayoutNumber.objects.filter(business=self.biz).values_list('percent', flat=True)), [60, 40])
        page = self.client.get(reverse('online_buy_admin')).content.decode()
        self.assertIn('Where your money goes', page)
        self.assertIn('+2203005678', page)


class Payouts(Base):
    def test_split_with_fee_and_one_key_per_payout(self):
        self.platform(fee_percent=Decimal('10'))
        wp.save_numbers(self.biz, [{'number': '7001234', 'percent': 70}, {'number': '3005678', 'percent': 30}])
        p = self.purchase(self.week)
        up = self.pay(p.reference, 100)
        p.refresh_from_db()
        self.assertEqual(p.status, 'issued')
        pays = list(MarketPayout.objects.filter(purchase=p).order_by('-share'))
        self.assertEqual([(x.mobile, x.amount, x.share, x.status) for x in pays],
                         [('+2207001234', Decimal('63.00'), 70, 'succeeded'), ('+2203005678', Decimal('27.00'), 30, 'succeeded')])
        bodies = [json.loads(c[0][0].data) for c in up.call_args_list]
        self.assertEqual(sorted(b['receive_amount'] for b in bodies), ['27', '63'])
        self.assertTrue(all(b['payment_reason'] == 'TapTap Wi-Fi sales' for b in bodies))
        self.assertEqual(len({c[0][0].headers.get('Idempotency-key') for c in up.call_args_list}), 2)
        self.assertEqual(VoucherSale.objects.get(business=self.biz, voucher=p.voucher).amount, Decimal('100'))

    def test_nothing_changes_until_payouts_are_switched_on(self):
        p = self.purchase()
        self.pay(p.reference, 25)
        self.assertEqual(MarketPayout.objects.count(), 0)
        self.assertEqual(OnlineVoucherPurchase.objects.get(pk=p.pk).status, 'issued')

    def test_house_business_keeps_its_money(self):
        self.platform(house_business=self.biz)
        p = self.purchase()
        self.pay(p.reference, 25)
        self.assertEqual(MarketPayout.objects.count(), 0)
        self.assertTrue(wp.can_take(self.biz)[0])

    def test_without_a_number_wave_is_off_and_waiting_money_follows_the_number(self):
        self.platform()
        self.assertFalse(wp.can_take(self.biz)[0])
        wave = next(x for x in ob.active_providers(self.biz) if x['code'] == 'wave')
        self.assertFalse(wave['active'])
        self.assertIn('Wave number', wave['reason'])
        stuck = wp.payout(self.biz, Decimal('50'), 'GMD', reason='TapTap Wi-Fi sales')[0]
        self.assertEqual((stuck.status, stuck.mobile), ('stuck', ''))
        wp.save_numbers(self.biz, [{'number': '7001234'}])
        with mock.patch('core.market_wave.send_payout') as send, self.captureOnCommitCallbacks(execute=True):
            n, total = wp.release_waiting(self.biz)
        self.assertEqual((n, total), (1, Decimal('50')))
        self.assertFalse(MarketPayout.objects.filter(pk=stuck.pk).exists())
        fresh = MarketPayout.objects.get(business=self.biz)
        self.assertEqual((fresh.mobile, fresh.amount, fresh.status), ('+2207001234', Decimal('50'), 'queued'))
        send.assert_called_once_with(fresh.pk)

    def test_market_payouts_use_the_numbers_too(self):
        self.platform()
        wp.save_numbers(self.biz, [{'number': '7001234', 'percent': 50}, {'number': '3005678', 'percent': 50}])
        w = MarketWallet.objects.create(business=self.biz, provider='wave', number='+2207999999', holder='Kotu', mode='taptap')
        from core.market_wave import queue_payout
        with mock.patch('core.market_wave.send_payout'):
            first = queue_payout(self.biz, w, Decimal('41'), 'GMD')
        self.assertEqual(first.amount, Decimal('21'))
        self.assertEqual(sorted(MarketPayout.objects.values_list('mobile', flat=True)), ['+2203005678', '+2207001234'])


# ═══════════════════════════ ready vouchers ═══════════════════════════

@mock.patch('core.voucher_history.channel', return_value='TapTap Link')
class Pool(Base):
    def fill(self):
        with mock.patch('core.linkops.send') as send:
            res = op.refill(self.store, self.router, force=True)
        return res, send

    def test_shelf_is_split_by_plan_and_sent_in_one_command(self, _ch):
        res, send = self.fill()
        self.assertEqual(res['made'], 20)
        self.assertEqual(dict(PoolTicket.objects.values_list('plan').annotate(n=__import__('django').db.models.Count('id'))),
                         {self.day.pk: 10, self.week.pk: 10})
        kind, params = send.call_args[0][1], send.call_args[0][2]
        self.assertEqual(kind, 'hotspot_users')
        self.assertEqual(params['ids'], [])
        self.assertEqual(len(params['users']), res['sent'])
        u = params['users'][0]
        self.assertEqual((u['pw'], u['dis'], u['c']), (u['n'], False, f'TapTap voucher {u["n"]}'))
        self.assertEqual(PoolTicket.objects.filter(state='sending').count(), res['sent'])
        self.assertEqual(Voucher.objects.count(), 0)                                  # hidden: nothing on the Vouchers list
        res2, send2 = self.fill()
        self.assertEqual(res2['made'], 0)

    def test_link_ack_marks_ready_and_refused_codes_wait(self, _ch):
        _, send = self.fill()
        params = send.call_args[0][2]
        cmd = AgentCommand.objects.create(router=self.router, kind='hotspot_users', params=params, status='sent', label='pool',
                                          expires_at=timezone.now() + timedelta(hours=1))
        bad = params['users'][0]['n']
        from core.agent import handle_ack, nonce
        self.assertTrue(handle_ack(cmd.pk, nonce(cmd), 'part', bad))
        self.assertEqual(PoolTicket.objects.get(code=bad).state, 'new')
        self.assertEqual(PoolTicket.objects.filter(state='ready').count(), len(params['users']) - 1)

    def ready_all(self):
        PoolTicket.objects.update(state='ready')
        for p in (self.day, self.week):
            row, _ = op._template(self.biz, self.router, p)
            PoolTicket.objects.filter(plan=p).update(profile=row['prof'], limit=row.get('lim') or '')

    def test_payment_hands_out_the_oldest_ready_voucher_at_once(self, _ch):
        self.fill()
        self.ready_all()
        oldest = PoolTicket.objects.filter(plan=self.day).order_by('created_at', 'pk').first()
        PoolTicket.objects.filter(pk=oldest.pk).update(mikrotik_id='*A1')
        p = self.purchase()
        with mock.patch('core.linkops.send') as send:
            self.pay(p.reference, 25)
        p.refresh_from_db()
        v = p.voucher
        self.assertTrue(p.from_pool)
        self.assertEqual((v.code, v.mikrotik_id, v.mikrotik_sync_status, v.sold_at is not None), (oldest.code, '*A1', 'Synced', True))
        self.assertFalse(PoolTicket.objects.filter(code=oldest.code).exists())
        self.assertFalse(any(c[0][1] == 'hotspot_users' and any(u['n'] == v.code for u in c[0][2].get('users', []))
                             for c in send.call_args_list))                       # nothing sent: the router has it
        self.assertEqual(VoucherSale.objects.get(voucher=v).amount, Decimal('25'))

    def test_empty_shelf_makes_a_fresh_voucher(self, _ch):
        p = self.purchase()
        self.pay(p.reference, 25)
        p.refresh_from_db()
        self.assertEqual(p.status, 'issued')
        self.assertFalse(p.from_pool)
        self.assertEqual(Voucher.objects.count(), 1)

    def test_changed_plan_resends_ready_vouchers(self, _ch):
        self.fill()
        self.ready_all()
        VoucherPlan.objects.filter(pk=self.day.pk).update(duration_minutes=720)
        with mock.patch('core.linkops.send') as send:
            op.refill(self.store, self.router, force=True)
        self.assertEqual(PoolTicket.objects.filter(plan=self.day, state='ready').count(), 0)
        sent = {u['n'] for u in send.call_args[0][2]['users']}
        self.assertTrue(sent & set(PoolTicket.objects.filter(plan=self.day).values_list('code', flat=True)))

    def test_deleted_plan_tickets_are_taken_off_the_router(self, _ch):
        self.fill()
        self.ready_all()
        codes = set(PoolTicket.objects.filter(plan=self.week).values_list('code', flat=True))
        self.week.delete()
        with mock.patch('core.linkops.send') as send:
            res = op.refill(self.store, self.router, force=True)
        self.assertEqual(res['retired'], 10)
        removed = next(c for c in send.call_args_list if c[0][1] == 'hotspot_users_remove')
        self.assertEqual(set(removed[0][2]['names']), codes)
        self.assertFalse(PoolTicket.objects.filter(plan__isnull=True).exists())

    def test_router_reads_never_import_ready_vouchers(self, _ch):
        self.fill()
        code = PoolTicket.objects.first().code
        from core.agent_inventory import _users
        _users(self.router, [{'name': code, 'profile': 'Day', 'limit-uptime': '1d', 'comment': f'TapTap voucher {code}'},
                             {'name': 'ROUTER1', 'profile': 'Day', 'limit-uptime': '1d'}], timezone.now())
        self.assertFalse(Voucher.all_objects.filter(code=code).exists())
        self.assertFalse(RouterHotspotUser.objects.filter(username=code).exists())
        self.assertTrue(Voucher.all_objects.filter(code='ROUTER1').exists())

    def test_ready_vouchers_the_router_lost_are_sent_again(self, _ch):
        self.fill()
        self.ready_all()
        PoolTicket.objects.update(ready_at=timezone.now() - timedelta(hours=1))
        keep = set(PoolTicket.objects.values_list('code', flat=True)[:5])
        self.assertEqual(op.reconcile(self.router.pk, {c.upper() for c in keep}), 15)
        self.assertEqual(PoolTicket.objects.filter(state='ready').count(), 5)

    def test_codes_are_never_given_twice(self, _ch):
        self.fill()
        code = PoolTicket.objects.first().code
        from core.utils import _taken_upper
        from core.voucher_codes import code_taken
        self.assertIn(code, _taken_upper([code, 'FREECODE1']))
        self.assertTrue(code_taken(code.lower()))

    def test_customer_vouchers_go_first(self, _ch):
        Voucher.objects.create(business=self.biz, router=self.router, code='WAITING1', plan_name='Day', price=25, duration_minutes=1440,
                               source='taptap', mikrotik_sync_status='Pending')
        Voucher.objects.filter(code='WAITING1').update(mikrotik_sync_status='Pending')
        with mock.patch('core.linkops.send') as send:
            res = op.refill(self.store, self.router, force=True)
        self.assertEqual(res.get('waiting'), 'customer vouchers first')
        self.assertFalse(any(c[0][1] == 'hotspot_users' and c[0][2].get('pool') for c in send.call_args_list))

    def test_api_router_gets_them_directly(self, _ch):
        _ch.return_value = 'Direct API'
        svc = mock.MagicMock()
        svc.connect.return_value = svc
        svc.upsert_voucher.side_effect = lambda code, *a, **k: ('created', f'*{code}')
        with mock.patch('core.mikrotik.MikroTikService', return_value=svc):
            res = op.refill(self.store, self.router, force=True)
        self.assertEqual(res['sent'], op.API_CHUNK if res['made'] > op.API_CHUNK else res['made'])
        t = PoolTicket.objects.filter(state='ready').first()
        self.assertEqual(t.mikrotik_id, f'*{t.code}')


class LimitedBatch(Base):
    def batch(self, n=2):
        b = VoucherBatch.objects.create(business=self.biz, name='Online', plan=self.day, quantity=n)
        for i in range(n):
            Voucher.objects.create(business=self.biz, batch=b, router=self.router, code=f'BATCH{i}', plan_name='Day', price=25,
                                   duration_minutes=1440, source='taptap')
        return b

    def test_takes_the_oldest_unsold_then_sold_out(self):
        b = self.batch(1)
        self.store.stock_mode, self.store.batch_ids = 'batch', [b.pk]
        self.store.save()
        url = reverse('online_buy_store', args=[self.store.public_slug])
        page = self.client.get(url).content.decode()
        self.assertIn('Only 1 left', page)
        p = self.purchase()
        self.pay(p.reference, 25)
        p.refresh_from_db()
        self.assertEqual(p.voucher.code, 'BATCH0')
        self.assertEqual(p.voucher.price, Decimal('25'))
        page = self.client.get(url).content.decode()
        self.assertIn('Sold out', page)
        r = self.client.post(url, {'plan': self.day.pk, 'provider': 'wave', 'phone': '+2207000000'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(OnlineVoucherPurchase.objects.count(), 1)              # no checkout for a sold-out plan

    def test_owner_makes_a_limited_batch_from_online_sales(self):
        self.client.force_login(self.user)
        with mock.patch('core.voucher_push.push_vouchers', return_value={}):
            r = self.client.post(reverse('online_buy_admin'), {'action': 'make_batch', 'batch_plan': self.day.pk,
                                                               'batch_router': self.router.pk, 'batch_qty': '5'})
        self.assertEqual(r.status_code, 302)
        self.store.refresh_from_db()
        self.assertEqual(self.store.stock_mode, 'batch')
        b = VoucherBatch.objects.get(pk=self.store.batch_ids[0])
        self.assertEqual(b.vouchers.count(), 5)
        self.assertEqual(op.batch_stock(self.store, self.router), {'day': 5})


# ═══════════════════════════ one-tap checkout ═══════════════════════════

class Checkout(Base):
    def test_one_button_and_the_hotspot_of_the_login_page(self):
        other = Router.objects.create(business=self.biz, name='Bakau', ip_address='10.0.0.2', username='u', password='p')
        url = reverse('online_buy_store', args=[self.store.public_slug])
        page = self.client.get(url + f'?r={other.pk}').content.decode()
        self.assertIn(f'name="r" value="{other.pk}"', page)
        self.assertIn('Choose a plan', page)
        self.assertIn('tt-buy-phone', page)                                       # the number is remembered on the phone
        with mock.patch('core.online_buy.urlopen', side_effect=wave_ok):
            r = self.client.post(url, {'plan': self.day.pk, 'phone': '+2207000000', 'r': other.pk})
        self.assertEqual(r['Location'], 'https://pay.wave.com/c/cos-1')
        p = OnlineVoucherPurchase.objects.get()
        self.assertEqual((p.router_id, p.provider, p.amount), (other.pk, 'wave', Decimal('25')))

    def test_a_router_of_another_business_is_ignored(self):
        u = User.objects.create_user('x@x.gm', 'x@x.gm', 'pw-123456')
        b = Business.objects.create(user=u, business_name='Other', owner_name='X', phone='1', trial_ends_at=self.now + timedelta(days=3))
        foreign = Router.objects.create(business=b, name='F', ip_address='10.1.1.1', username='u', password='p')
        with mock.patch('core.online_buy.urlopen', side_effect=wave_ok):
            self.client.post(reverse('online_buy_store', args=[self.store.public_slug]), {'plan': self.day.pk, 'phone': '+2207000000',
                                                                                        'r': foreign.pk})
        self.assertEqual(OnlineVoucherPurchase.objects.get().router_id, self.router.pk)

    def test_order_page_shows_the_code_and_connect_now(self):
        p = self.purchase()
        url = reverse('online_buy_order', args=[p.reference, p.access_token])
        self.assertEqual(self.client.get(url + '?format=json').json()['status'], 'pending')
        self.assertIn('Confirming your payment', self.client.get(url).content.decode())
        self.pay(p.reference, 25)
        p.refresh_from_db()
        d = self.client.get(url + '?format=json').json()
        self.assertEqual(d['code'], p.voucher.code)
        self.assertIn(f'username={p.voucher.code}', d['connect'])
        page = self.client.get(url).content.decode()
        self.assertIn('Connect now', page)
        self.assertIn(p.voucher.code, page)
        gave_up = self.purchase()
        self.assertIn('not finished', self.client.get(reverse('online_buy_order', args=[gave_up.reference, gave_up.access_token])
                                                      + '?payment=error').content.decode())


# ═══════════════════════════ hotspot leases ═══════════════════════════

class Leases(Base):
    def setUp(self):
        super().setUp()
        self.platform()
        wp.save_numbers(self.biz, [{'number': '7001234'}])
        MarketSeller.objects.create(business=self.biz, status='approved', level='partner', contact_name='S', contact_phone='7',
                                    town='Kotu', operating_since='2022', how_sell='shop', support_plan='WhatsApp', approved_at=self.now)
        self.l_user = User.objects.create_user('lessee@x.gm', 'lessee@x.gm', 'pw-123456')
        self.lessee = Business.objects.create(user=self.l_user, business_name='Fatou Net', owner_name='F', phone='7000009',
                                              trial_ends_at=self.now + timedelta(days=30))
        wp.save_numbers(self.lessee, [{'number': '3009999'}])

    def listing(self, **kw):
        data = {'router': str(self.router.pk), 'price': '1500', 'days': '30', 'max_periods': '2', 'area': 'Kotu beach'}
        data.update(kw)
        return ml.create_listing(self.biz, self.user, data)

    def leased(self):
        l = self.listing()
        lease = ml.rent(l.pk, self.lessee, 1, self.l_user)
        self.pay(lease.reference, 1500)
        lease.refresh_from_db()
        return l, lease

    def test_rules(self):
        PlatformWave.objects.filter(pk=1).update(payouts_on=False)
        wp.reset()
        with self.assertRaisesMessage(ml.LeaseError, 'not switched on'):
            self.listing()
        PlatformWave.objects.filter(pk=1).update(payouts_on=True)
        wp.reset()
        with self.assertRaisesMessage(ml.LeaseError, 'area'):
            self.listing(area='')
        l = self.listing()
        with self.assertRaisesMessage(ml.LeaseError, 'already listed'):
            self.listing()
        with self.assertRaisesMessage(ml.LeaseError, 'own hotspot'):
            ml.rent(l.pk, self.biz, 1, self.user)
        with self.assertRaisesMessage(ml.LeaseError, 'between 1 and 2'):
            ml.rent(l.pk, self.lessee, 3, self.l_user)
        plan = VoucherPlan.objects.create(business=self.biz, name='Batch', price=10, duration_minutes=60)
        with self.assertRaisesMessage(mk.MarketError, 'listed for lease'):
            mk.create_listing(self.biz, self.user, {'router': str(self.router.pk), 'plan': str(plan.pk), 'quantity': '10',
                                                    'price': '50', 'area': 'Kotu'})

    def test_lessee_pays_with_wave_and_gets_the_online_sales(self):
        l = self.listing()
        self.client.force_login(self.l_user)
        page = self.client.get(reverse('market_hotspot', args=[l.code])).content.decode()
        self.assertIn('Lease &amp; pay with Wave', page)
        with mock.patch('core.online_buy.urlopen', side_effect=wave_ok):
            r = self.client.post(reverse('market_hotspot_rent', args=[l.code]), {'periods': '2'})
        self.assertEqual(r['Location'], 'https://pay.wave.com/c/cos-1')
        lease = HotspotLease.objects.get()
        self.assertEqual((lease.status, lease.amount, lease.days, lease.provider_session_id), ('awaiting_payment', Decimal('3000'), 60, 'cos-1'))
        self.pay(lease.reference, 3000)
        lease.refresh_from_db()
        self.assertEqual(lease.status, 'active')
        self.assertAlmostEqual((lease.ends_at - lease.starts_at).days, 60)
        self.assertEqual(VoucherSale.objects.get(business=self.biz, reference=lease.reference).amount, Decimal('3000'))
        self.assertEqual(Expense.objects.get(business=self.lessee, reference=lease.reference).amount, Decimal('3000'))
        owner_pay = MarketPayout.objects.get(lease=lease, business=self.biz)
        self.assertEqual((owner_pay.mobile, owner_pay.amount, owner_pay.status), ('+2207001234', Decimal('3000'), 'succeeded'))
        self.assertEqual(ml.active_lease(self.router), lease)

        with mock.patch('core.online_buy.urlopen', side_effect=wave_ok):
            self.client.post(reverse('online_buy_store', args=[self.store.public_slug]), {'plan': self.week.pk, 'phone': '+2207000000'})
        p = OnlineVoucherPurchase.objects.get()
        self.assertEqual(p.lease, lease)
        self.pay(p.reference, 100)
        p.refresh_from_db()
        own = VoucherSale.objects.get(business=self.biz, voucher=p.voucher)
        self.assertEqual(own.amount, Decimal('0'))
        self.assertIn('Fatou Net', own.notes)
        self.assertEqual(VoucherSale.objects.get(business=self.lessee, voucher_code=p.voucher.code).amount, Decimal('100'))
        to_lessee = MarketPayout.objects.get(purchase=p)
        self.assertEqual((to_lessee.business, to_lessee.mobile, to_lessee.amount), (self.lessee, '+2203009999', Decimal('100')))
        page = self.client.get(reverse('market_lease', args=[lease.reference])).content.decode()
        self.assertIn('Online sales in the lease', page)

    def test_lease_ends_on_time_and_unpaid_ones_are_released(self):
        l, lease = self.leased()
        HotspotLease.objects.filter(pk=lease.pk).update(ends_at=timezone.now() - timedelta(minutes=1))
        out = ml.tick()
        self.assertEqual(out['ended'], 1)
        self.assertIsNone(ml.active_lease(self.router))
        self.assertEqual(LeaseListing.objects.get(pk=l.pk).status, 'open')
        again = ml.rent(l.pk, self.lessee, 1, self.l_user)
        self.assertEqual(LeaseListing.objects.get(pk=l.pk).status, 'leased')
        HotspotLease.objects.filter(pk=again.pk).update(created_at=timezone.now() - timedelta(hours=ml.PAY_HOURS + 1))
        self.assertEqual(ml.tick()['released'], 1)
        self.assertEqual(LeaseListing.objects.get(pk=l.pk).status, 'open')

    def test_extension_starts_when_the_current_lease_ends(self):
        l, lease = self.leased()
        more = ml.rent(l.pk, self.lessee, 1, self.l_user)
        self.pay(more.reference, 1500)
        more.refresh_from_db()
        self.assertEqual(more.starts_at, lease.ends_at)
        other = User.objects.create_user('o@x.gm', 'o@x.gm', 'pw-123456')
        ob2 = Business.objects.create(user=other, business_name='Other', owner_name='O', phone='5', trial_ends_at=self.now + timedelta(days=3))
        wp.save_numbers(ob2, [{'number': '3001111'}])
        with self.assertRaisesMessage(ml.LeaseError, 'Someone else'):
            ml.rent(l.pk, ob2, 1, other)
