"""A MikroTik standing by for an EasyHotSpot box (TapTap K for Kerrserign, 22 Dec 2026): amber, copies switched off,
no sync, no data, not offered for vouchers — until the box stops answering; then it carries the customers, and hands
them back a minute after the box answers again. Also: the hotspot's own port is never an internet line."""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.template import Context, Template
from django.utils import timezone

from core import agent
from core import ehs_brain
from core import router_twin as tw
from core import twin_watch as tww
from core.models import AgentCommand, Router, RouterAgent, Voucher
from core.models_router_twin import RouterTwin, RouterTwinEvent

from .test_router_twin import Base


class BoxBase(Base):
    def setUp(self):
        super().setUp()
        RouterAgent.objects.filter(router=self.main).update(board='EasyHotSpot appliance')
        self.main = Router.objects.select_related('agent').get(pk=self.main.pk)
        self.twin = self.pair()

    def reload(self):
        self.twin = RouterTwin.objects.select_related('primary', 'standby', 'primary__agent').get(pk=self.twin.pk)
        return self.twin

    def arms(self):
        return list(AgentCommand.objects.filter(router=self.spare, kind=tww.ARM).order_by('pk'))

    def box_silent(self, seconds):
        RouterAgent.objects.filter(router=self.main).update(last_seen_at=timezone.now() - timedelta(seconds=seconds))
        cache.delete(f'tt:link:heard:{self.main.pk}')
        self.reload()


class StandingBy(BoxBase):
    def test_a_box_main_makes_the_standby_rest(self):
        self.assertTrue(tww.box_led(self.twin))
        self.assertTrue(tww.resting(self.spare))
        self.assertFalse(tww.resting(self.main))
        self.assertEqual(tww.state(self.twin)['kind'], 'standby')
        # an ordinary main router (not a box): the twin works as before
        RouterAgent.objects.filter(router=self.main).update(board='RB4011')
        self.assertFalse(tww.box_led(self.reload()))
        self.assertFalse(tww.resting(Router.objects.get(pk=self.spare.pk)))

    def test_copies_wait_switched_off_and_the_first_look_switches_them_off(self):
        tw.mirror(self.twin, now_button=True)
        rows = [u for c in self.twin_cmds() for u in c.params['users']]
        self.assertTrue(rows and all(u['dis'] for u in rows))            # the router asks the box first otherwise
        self.assertEqual(tww.evaluate(self.reload()), '')
        arm = self.arms()
        self.assertEqual(len(arm), 1)
        self.assertFalse(arm[0].params['on'])
        self.assertEqual(arm[0].status, 'queued')                        # straight to the router, never handed
        self.assertFalse(self.reload().copies_on)
        reflex = AgentCommand.objects.get(router=self.spare, kind=tww.REFLEX)
        body = agent.command_body(reflex)
        self.assertIn('/system script add name="taptap-standby" policy=read,write,test', body)
        self.assertIn('/system scheduler add name="taptap-standby" interval=10s', body)
        self.assertIn('/radius find where disabled=no and service~', body)
        tww.evaluate(self.reload())
        self.assertEqual(len(self.arms()), 1)                             # said once, not at every look

    def test_the_switch_bodies(self):
        on = tww.arm_body({'on': True, 'off': ['TWIN0009', 'bad name;']}, 'TapTap K')
        self.assertTrue(on.startswith('/ip hotspot user enable [find where comment~"\\\\(twin\\\\)\\$"]'))
        self.assertIn(':foreach n in={"TWIN0009"} do={ /ip hotspot user disable [find where name=$n and comment~"\\\\(twin\\\\)\\$"] }', on)
        self.assertNotIn('bad name', on)
        off = tww.arm_body({'on': False}, 'TapTap K')
        self.assertIn('[:len [/ip hotspot profile find where use-radius=yes]] > 0', off)   # never lock everyone out
        self.assertIn('/ip hotspot user disable [find where comment~"\\\\(twin\\\\)\\$"]', off)
        self.assertIn(':error "This router does not ask a RADIUS server', off)

    def test_a_router_without_radius_keeps_its_copies_on(self):
        tww.evaluate(self.reload())
        cmd = self.arms()[0]
        cmd.status = 'sent'
        cmd.save()
        agent.handle_ack(cmd.pk, agent.nonce(cmd), 'fail', 'This router does not ask a RADIUS server (the box) for logins')
        t = self.reload()
        self.assertTrue(t.copies_on)
        self.assertIn('Copies left on', t.last_error)

    def test_copies_left_on_are_asked_off_again_once_radius_is_on(self):
        """TapTap K, 22 Dec 2026: its RADIUS entry for the box was switched off, so the first "off" was refused — and
        never asked again. Now: the card says why, TapTap asks every 10 minutes, and "off" counts once K says so."""
        from django.urls import reverse
        tww.evaluate(self.reload())
        first = self.arms()[0]
        AgentCommand.objects.filter(pk=first.pk).update(status='sent')
        first.refresh_from_db()
        agent.handle_ack(first.pk, agent.nonce(first), 'fail', 'This router does not ask a RADIUS server (the box) for logins')
        self.client.force_login(self.owner)
        page = self.client.get(reverse('routers'))
        self.assertContains(page, 'Spare logs customers in by itself:')
        self.assertContains(page, 'This router does not ask a RADIUS server')
        tww.evaluate(self.reload())                                       # at once: asked again …
        retry = self.arms()[-1]
        self.assertNotEqual(retry.pk, first.pk)
        self.assertFalse(retry.params['on'])
        self.assertTrue(self.reload().copies_on)                          # … but on until the router says off
        tww.evaluate(self.reload())
        self.assertEqual(self.arms()[-1].pk, retry.pk)                    # not again within the 10 minutes
        AgentCommand.objects.filter(pk=retry.pk).update(status='sent')
        retry.refresh_from_db()
        agent.handle_ack(retry.pk, agent.nonce(retry), 'ok', 'twin copies off')
        t = self.reload()
        self.assertFalse(t.copies_on)
        self.assertEqual(t.last_error, '')
        self.assertNotContains(self.client.get(reverse('routers')), 'logs customers in by itself')

    def test_not_synced_not_offered_not_counted(self):
        from core.sync_control import start_if_due
        from core.tasks import enqueue_router_sync
        with self.assertRaisesRegex(ValueError, 'standing by for Main'):
            enqueue_router_sync(self.spare)
        self.assertFalse(start_if_due(self.spare, first=True))
        out = Template('{% load router_twin_tags %}{% for r in routers|for_vouchers %}{{ r.name }};{% endfor %}').render(
            Context({'routers': [self.main, self.spare]}))
        self.assertEqual(out, 'Main;')
        self.assertEqual(tw.note_for(self.spare), 'standby of Main — takes over when it stops answering')
        cache.set(f'tt:linkactive:{self.spare.pk}', [{'user': 'TWIN0001'}], 600)
        with mock.patch.object(agent, 'build_response', return_value=''):
            agent.handle_poll(RouterAgent.objects.get(router=self.spare),
                              {'id': 'Spare', 'ver': '7.15', 'sv': '9', 'act': ''}, '1.2.3.4', 'https://t.example')
        self.assertIsNone(cache.get(f'tt:linkactive:{self.spare.pk}'))     # its customers are the box's
        self.assertEqual(Router.objects.get(pk=self.spare.pk).status, 'Online')   # but it is heard

    def test_the_card_is_amber(self):
        from django.urls import reverse
        self.client.force_login(self.owner)
        r = self.client.get(reverse('routers'))
        self.assertContains(r, 'is-standby')
        self.assertContains(r, 'Ready to take over from <b>Main</b>')
        page = self.client.get(reverse('router_twin_detail', args=[self.twin.pk]))
        self.assertContains(page, 'Spare is standing by for Main')

    def test_the_lines_page_says_where_changes_go(self):
        from django.urls import reverse
        self.client.force_login(self.owner)
        url = reverse('wan_designer', args=[self.spare.pk])
        self.assertContains(self.client.get(url), 'Main does not manage Spare yet')
        cache.set(ehs_brain.MAP_KEY.format(self.spare.pk), {'box': 999, 'brain': 'x', 'name': 'Spare'}, 600)
        self.assertContains(self.client.get(url), 'is handed to Main')


class TakingOver(BoxBase):
    def test_silence_hands_the_customers_to_the_standby_and_back(self):
        tww.evaluate(self.reload())                                       # copies off first
        self.box_silent(25)
        self.assertEqual(tww.evaluate(self.twin), '')                    # one late check-in: not yet
        self.box_silent(45)
        Voucher.objects.filter(pk=self.v1.pk).update(status='disabled')
        self.assertEqual(tww.evaluate(self.twin), 'took over')
        t = self.reload()
        self.assertIsNotNone(t.failover_since)
        self.assertTrue(t.copies_on)
        on = self.arms()[-1]
        self.assertTrue(on.params['on'])
        self.assertEqual(on.params['off'], ['TWIN0001'])                 # TapTap does not allow it online
        self.assertTrue(RouterTwinEvent.objects.filter(twin=t, kind='failover', ended_at__isnull=True).exists())
        self.assertFalse(tww.resting(Router.objects.get(pk=self.spare.pk)))
        self.assertEqual(tw.note_for(self.spare), "carrying Main's customers")
        # the brain is down: a change for the standby goes to it directly
        cache.set(ehs_brain.MAP_KEY.format(self.spare.pk), {'box': 999, 'brain': 'x'}, 600)
        cmd = agent.queue(self.spare, 'hotspot_users', {'users': []}, label='x')
        self.assertFalse(ehs_brain.maybe_hand(cmd))
        # the box answers again: handed back only after a minute of answers
        self.box_silent(2)
        self.assertEqual(tww.evaluate(self.twin), '')
        self.assertIsNotNone(self.reload().back_since)
        RouterTwin.objects.filter(pk=t.pk).update(back_since=timezone.now() - timedelta(seconds=61))
        self.box_silent(2)
        self.assertEqual(tww.evaluate(self.twin), 'handed back')
        t = self.reload()
        self.assertIsNone(t.failover_since)
        self.assertFalse(t.copies_on)
        self.assertFalse(self.arms()[-1].params['on'])
        self.assertFalse(RouterTwinEvent.objects.filter(twin=t, kind='failover', ended_at__isnull=True).exists())
        self.assertTrue(tww.resting(Router.objects.get(pk=self.spare.pk)))

    def spare_heard(self, at):
        RouterAgent.objects.filter(router=self.spare).update(last_seen_at=at)
        cache.delete(f'tt:link:heard:{self.spare.pk}')
        return self.reload()

    def test_a_blink_of_the_sites_internet_is_not_the_box_going_away(self):
        # TapTap K, 23 Dec 2026: TapTap heard neither router for a moment; TapTap K checked in first when the line came
        # back, the box looked silent for 40 s and TapTap K's copies went on — "router" sessions for hours.
        t0 = timezone.now()
        down = t0 - timedelta(seconds=50)                                 # both last heard when the line went down
        RouterAgent.objects.filter(router=self.main).update(last_seen_at=down)
        cache.delete(f'tt:link:heard:{self.main.pk}')
        self.spare_heard(down)
        tww.evaluate(self.twin, down)                                     # copies off first, all is well
        self.assertEqual(tww.evaluate(self.twin, t0), '')                # 50 s later: TapTap hears neither
        self.assertEqual(tww.box_silence(self.twin, t0), 0)
        self.spare_heard(t0)                                              # the line is back: TapTap K checks in first
        self.assertEqual(tww.evaluate(self.twin, t0), '')
        self.assertIsNone(self.reload().failover_since)
        self.assertFalse(self.reload().copies_on)
        # … but a box that stays silent while TapTap K is heard is gone: counted from TapTap K's return
        after, done, t = tww.handover_after(self.twin), '', t0
        while not done and (t - t0).total_seconds() < after + 30:
            t += timedelta(seconds=10)
            self.spare_heard(t)
            done = tww.evaluate(self.twin, t)
            if not done:
                self.assertLess((t - t0).total_seconds(), after)
        self.assertEqual(done, 'took over')
        self.assertTrue(self.reload().copies_on)

    def test_the_box_silent_while_the_standby_is_heard_still_hands_over(self):
        t0 = timezone.now()
        tww.evaluate(self.reload(), t0)
        RouterAgent.objects.filter(router=self.main).update(last_seen_at=t0 - timedelta(seconds=45))
        cache.delete(f'tt:link:heard:{self.main.pk}')
        self.spare_heard(t0 - timedelta(seconds=3))
        self.assertEqual(tww.evaluate(self.twin, t0), 'took over')

    def test_the_box_coming_back_is_not_handed_back_at_once(self):
        tww.evaluate(self.reload())
        self.box_silent(50)
        tww.evaluate(self.twin)
        Router.objects.filter(pk=self.main.pk).update(status='Offline')
        tw.on_back(Router.objects.get(pk=self.main.pk))                  # uptime_guard's "back online"
        t = self.reload()
        self.assertIsNotNone(t.failover_since)                           # still carrying: the minute decides
        self.assertIsNotNone(t.back_since)

    def test_quiet_again_before_the_minute_starts_over(self):
        tww.evaluate(self.reload())
        self.box_silent(50)
        tww.evaluate(self.twin)
        self.box_silent(2)
        tww.evaluate(self.twin)
        self.assertIsNotNone(self.reload().back_since)
        self.box_silent(40)
        tww.evaluate(self.twin)
        self.assertIsNone(self.reload().back_since)

    def test_the_switch_never_waits_for_the_box(self):
        cache.set(ehs_brain.MAP_KEY.format(self.spare.pk), {'box': 1, 'brain': 'x'}, 600)
        tww.arm(self.reload(), True)
        self.assertEqual(self.arms()[-1].status, 'queued')
        reflex = agent.queue(self.spare, tww.REFLEX, {'twin_id': self.twin.pk}, label='watch')
        self.assertTrue(ehs_brain.maybe_hand(reflex))                    # the watch script goes through the box


class TheHotspotPortIsNotALine(BoxBase):
    def test_line_list_and_analysis(self):
        from core import line_hub
        from core.models import WanSetup
        from core.routeros_analysis import analyze_wan
        tables = {
            '/interface': [{'name': 'ether1', 'running': 'true'}, {'name': 'ether3', 'running': 'true'},
                           {'name': 'bridge-hotspot', 'running': 'true', 'type': 'bridge'}],
            '/ip/dhcp-client': [{'interface': 'ether1', 'status': 'bound', 'address': '192.168.1.10/24', 'gateway': '192.168.1.1'},
                                {'interface': 'ether3', 'status': 'bound', 'address': '192.168.1.11/24', 'gateway': '192.168.1.1'}],
            '/ip/hotspot': [{'name': 'hs', 'interface': 'bridge-hotspot'}],
            '/ip/address': [{'address': '172.16.0.1/16', 'interface': 'bridge-hotspot'}],
            '/ip/route': [{'dst-address': '0.0.0.0/0', 'gateway': '192.168.1.1%bridge-hotspot', 'disabled': 'true',
                           'comment': 'TT line ~owner-off:bridge-hotspot'}],
        }

        def rows(path):
            return [dict(r) for r in tables.get(path, [])]
        setup = WanSetup.objects.create(router=self.spare, config={'links': [
            {'interface': 'bridge-hotspot', 'type': 'static', 'label': 'customers (hotspot)', 'gateway': '192.168.1.1'}]})
        names = [l['interface'] for l in line_hub.lines(self.spare, rows, setup)]
        self.assertNotIn('bridge-hotspot', names)
        self.assertEqual(sorted(names), ['ether1', 'ether3'])
        lb = analyze_wan(routes=tables['/ip/route'], addresses=tables['/ip/address'], dhcp_clients=tables['/ip/dhcp-client'],
                         interfaces=tables['/interface'], hotspot_servers=tables['/ip/hotspot'],
                         declared_wans=['bridge-hotspot'])
        self.assertNotIn('bridge-hotspot', [l['interface'] for l in lb['wan_links']])
