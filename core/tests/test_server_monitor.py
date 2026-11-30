"""Platform › Server (core/views_server.py, core/server_monitor.py), the Celery task telemetry
(core/task_telemetry.py) and the lighter live-queue reads (core/voucher_archive.py, core/expiry.py)."""
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import server_monitor as sm
from core import task_telemetry as tt
from core.models import Business, Router, Voucher
from core.models_team import PlatformAudit


OVERVIEW = {'ok': True, 't': 1.0, 'static': {'hostname': 'vps'}, 'host': {}, 'containers': [], 'alerts': []}


class Pages(TestCase):
    def setUp(self):
        cache.clear()
        p = mock.patch('core.server_backup.alerts', return_value=[])
        p.start()
        self.addCleanup(p.stop)
        self.admin = User.objects.create_superuser('root', 'root@example.com', 'x-Pass-12345')
        self.user = User.objects.create_user('owner', 'owner@example.com', 'x-Pass-12345')

    def test_superusers_only(self):
        self.client.force_login(self.user)
        r = self.client.get('/platform/server/')
        self.assertNotEqual(r.status_code, 200)
        r = self.client.get('/platform/server/api/overview/')
        self.assertNotEqual(r.status_code, 200)
        self.client.force_login(self.admin)
        r = self.client.get('/platform/server/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="srv"')
        self.assertContains(r, 'server-monitor.js')

    def test_platform_menu_links_the_server_page(self):
        self.client.force_login(self.admin)
        r = self.client.get('/platform/')
        self.assertContains(r, '/platform/server/')
        self.assertContains(r, 'id="ttSrvBanner"')

    def test_overview_is_relayed_and_cached(self):
        self.client.force_login(self.admin)
        with mock.patch.object(sm, 'fetch', wraps=lambda *a, **k: OVERVIEW) as f:
            r = self.client.get('/platform/server/api/overview/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['static']['hostname'], 'vps')
        self.assertEqual(f.call_args[0][0], '/v1/overview')
        self.assertEqual(f.call_args[1]['cache_seconds'], 2)

    def test_agent_down_is_a_503_with_the_reason(self):
        self.client.force_login(self.admin)
        with mock.patch.object(sm, 'fetch', side_effect=sm.MonitorUnavailable('No answer from the monitor agent')):
            r = self.client.get('/platform/server/api/overview/')
        self.assertEqual(r.status_code, 503)
        self.assertTrue(r.json()['unavailable'])
        self.assertIn('No answer', r.json()['error'])

    def test_unknown_kind(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get('/platform/server/api/nope/').status_code, 404)

    def test_opening_logs_is_audited_but_following_is_not(self):
        self.client.force_login(self.admin)
        data = {'container': 'taptap-live-1', 'id': 'abc', 'lines': [{'t': '', 'stream': 'stdout', 'line': 'hello'}]}
        with mock.patch.object(sm, 'fetch', return_value=data) as f:
            r = self.client.get('/platform/server/api/logs/', {'container': 'live', 'tail': '99999'})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(f.call_args[0][1]['tail'], 2000)            # capped
            self.client.get('/platform/server/api/logs/', {'container': 'live', 'follow': '1'})
        self.assertEqual(PlatformAudit.objects.filter(action='Server: viewed container logs').count(), 1)

    def test_history_csv(self):
        self.client.force_login(self.admin)
        hist = {'range': '1h', 't': [1796000000, 1796000060], 'host': {'cpu': [10.5, None], 'mem': [1e9, 1.1e9]},
                'containers': {'live': {'mem': [2e8, None], 'cpu': [1.0, 2.0]}}}
        with mock.patch.object(sm, 'fetch', return_value=hist):
            r = self.client.get('/platform/server/api/history/', {'range': '1h', 'format': 'csv'})
        self.assertEqual(r['Content-Type'], 'text/csv')
        lines = r.content.decode().strip().splitlines()
        self.assertEqual(lines[0], 'time_utc,host_cpu,host_mem,live_mem_bytes,live_cpu_pct')
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[2].endswith(',,2.0'))

    def test_tasks_and_reset(self):
        tt.record('core.tasks.live_watch_all', 1200, 100_000, 140_000)
        tt.record('core.tasks.router_pulse_task', 50, 100_000, 100_000)
        self.client.force_login(self.admin)
        d = self.client.get('/platform/server/api/tasks/').json()
        self.assertEqual(d['tasks'][0]['task'], 'live_watch_all')       # biggest memory growth first
        self.assertEqual(d['tasks'][0]['grew_mb_total'], 39.1)
        self.assertEqual(len(d['recent']), 2)
        self.assertEqual(self.client.post('/platform/server/api/tasks/reset/').status_code, 200)
        self.assertEqual(self.client.get('/platform/server/api/tasks/').json()['tasks'], [])


class Client(TestCase):
    def test_fetch_sends_the_token_and_reads_json(self):
        class Resp:
            status = 200
            def read(self): return json.dumps({'ok': True}).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with override_settings(MONITOR_URL='http://mon:9100/', MONITOR_TOKEN='s3cret'), \
                mock.patch('urllib.request.urlopen', return_value=Resp()) as u:
            self.assertEqual(sm.fetch('/v1/alerts', {'days': 7, 'kind': ''}), {'ok': True})
        req = u.call_args[0][0]
        self.assertEqual(req.full_url, 'http://mon:9100/v1/alerts?days=7')
        self.assertEqual(req.headers['Authorization'], 'Bearer s3cret')

    def test_unreachable_agent(self):
        with mock.patch('urllib.request.urlopen', side_effect=OSError('refused')):
            with self.assertRaises(sm.MonitorUnavailable):
                sm.fetch('/v1/overview')


@override_settings(MONITOR_ALERT_EMAILS=['ops@example.com'], MONITOR_ALERT_AFTER_SECONDS=120, MONITOR_ALERT_EMAIL=True)
class AlertEmails(TestCase):
    def setUp(self):
        cache.clear()
        p = mock.patch('core.server_backup.alerts', return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def run_with(self, alerts, now):
        with mock.patch.object(sm, 'fetch', return_value={'alerts': alerts, 'hostname': 'vps'}):
            return sm.check_alerts(now=now)

    def test_new_alert_waits_two_minutes_then_one_email_then_resolved(self):
        t0 = 1_800_000_000
        mem = {'key': 'mem', 'severity': 'warning', 'title': 'Memory at 91%', 'detail': '200 MB available', 'since': t0}
        self.run_with([mem], t0 + 30)
        self.assertEqual(len(mail.outbox), 0, 'a brief spike does not wake anyone')
        self.run_with([mem], t0 + 150)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Memory at 91%', mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ['ops@example.com'])
        self.run_with([mem], t0 + 210)
        self.assertEqual(len(mail.outbox), 1, 'no repeat every minute')
        self.run_with([], t0 + 270)
        self.run_with([], t0 + 600)
        self.assertEqual(len(mail.outbox), 1, 'resolved only after 10 minutes gone')
        self.run_with([], t0 + 900)
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('Resolved', mail.outbox[1].subject)

    def test_oom_is_emailed_at_once(self):
        t0 = 1_800_000_000
        self.run_with([{'key': 'oom', 'severity': 'critical', 'title': '2 OOM kills in the last 30 min', 'since': t0}], t0 + 5)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('CRITICAL', mail.outbox[0].subject)

    def test_agent_silent_for_ten_minutes(self):
        with mock.patch.object(sm, 'fetch', side_effect=sm.MonitorUnavailable('down')):
            sm.check_alerts(now=1000)
            sm.check_alerts(now=1500)
            self.assertEqual(len(mail.outbox), 0)
            sm.check_alerts(now=1700)
            sm.check_alerts(now=1800)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('not answering', mail.outbox[0].subject)


class ArchiveIsLight(TestCase):
    """Expired-voucher archiving ran on every 15-second live pass and read thousands of vouchers with their router
    and business (logo included) just to skip them. Now it is gated and reads only what it acts on."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('o', password='x')
        self.biz = Business.objects.create(user=self.user, business_name='B', owner_name='O', phone='1',
                                           trial_ends_at=timezone.now() + timedelta(days=30), logo_data='data:image/png;base64,' + 'A' * 50000)
        self.router = Router.objects.create(business=self.biz, name='R', ip_address='10.9.9.9')
        old = timezone.now() - timedelta(days=30)
        for i in range(5):
            Voucher.objects.create(business=self.biz, router=self.router, code=f'OLD{i}', status='expired', expires_at=old)
        Voucher.objects.create(business=self.biz, code='NOROUTER', status='expired', expires_at=old)

    def test_vouchers_waiting_for_a_router_are_read_once_per_retry_window(self):
        from core import voucher_archive as va
        with mock.patch.object(va, '_remove_group', return_value=False) as rm:
            s1 = va.cleanup()
            s2 = va.cleanup()
        self.assertEqual(s1['archived'], 1, 'the voucher without a router is archived at once')
        self.assertEqual(rm.call_count, 1, 'the unreachable router is retried after RETRY_SECONDS, not every pass')
        sent = rm.call_args[0][1]
        self.assertEqual(sorted(v.code for v in sent), [f'OLD{i}' for i in range(5)])
        self.assertIn('delete_info', sent[0].get_deferred_fields(), 'only the columns removal needs are read')
        self.assertEqual(s2['eligible'], 5)

    def test_expiry_sweep_gates_the_archive_pass(self):
        from core import expiry
        with mock.patch('core.voucher_archive.cleanup', return_value={}) as cl:
            expiry.sweep()
            expiry.sweep()
            expiry.sweep(recheck=True)
        self.assertEqual(cl.call_count, 2, 'once per ARCHIVE_SWEEP_SECONDS, plus explicit rechecks')


class Telemetry(TestCase):
    def setUp(self):
        cache.clear()

    def test_signals_record_duration_and_growth(self):
        task = mock.Mock(); task.name = 'core.tasks.chat_email_missed'
        with mock.patch.object(tt, 'rss_kb', side_effect=[100_000, 151_200]):
            tt.started('id-1', task)
            time.sleep(0.01)
            tt.finished('id-1', task, 'SUCCESS')
        row = tt.snapshot()['tasks'][0]
        self.assertEqual((row['task'], row['runs'], row['grew_mb_total']), ('chat_email_missed', 1, 50.0))
        self.assertGreater(row['avg_ms'], 5)
        tt.finished('unknown-id', task)            # a task that was not seen starting is ignored
        self.assertEqual(tt.snapshot()['tasks'][0]['runs'], 1)

    def test_rss_is_read(self):
        self.assertGreater(tt.rss_kb(), 1000)


class BackupViews(TestCase):
    """Platform › Server › Backups relays to the backup helper (core/server_backup.py)."""

    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser('root', 'root@example.com', 'x-Pass-12345')
        self.client.force_login(self.admin)

    def test_status_and_helper_away(self):
        from core import server_backup as sb
        with mock.patch.object(sb, 'call', return_value=(200, {'ok': True, 'backups': []})) as c:
            self.assertEqual(self.client.get('/platform/server/backups/status/').json(), {'ok': True, 'backups': []})
        self.assertEqual(c.call_args[0][:2], ('GET', '/v1/status'))
        with mock.patch.object(sb, 'call', side_effect=sb.BackupUnavailable('No answer from the backup helper')):
            r = self.client.get('/platform/server/backups/status/')
        self.assertEqual(r.status_code, 503)
        self.assertTrue(r.json()['unavailable'])

    def test_only_superusers(self):
        self.client.force_login(User.objects.create_user('u', 'u@example.com', 'x-Pass-12345'))
        self.assertNotEqual(self.client.get('/platform/server/backups/status/').status_code, 200)
        self.assertNotEqual(self.client.post('/platform/server/backups/create/', '{}', content_type='application/json').status_code, 202)

    def test_create_and_restore_are_audited_and_cleaned(self):
        from core import server_backup as sb
        with mock.patch.object(sb, 'call', return_value=(202, {'ok': True, 'job': {'id': 'j1'}})) as c:
            r = self.client.post('/platform/server/backups/create/', json.dumps({'kind': 'rm -rf', 'include_env': False}),
                                 content_type='application/json')
            self.assertEqual(r.status_code, 202)
            self.assertEqual(c.call_args[0][2], {'kind': 'full', 'include_env': False, 'label': ''})
            r = self.client.post('/platform/server/backups/file/taptap-vps-20261130_143756-full.tar/restore/',
                                 json.dumps({'database': True, 'setup': ['.env'], 'confirm': 'taptap', 'extra': 'x'}),
                                 content_type='application/json')
            self.assertEqual(r.status_code, 202)
            self.assertEqual(c.call_args[0][1], '/v1/backups/taptap-vps-20261130_143756-full.tar/restore')
            self.assertEqual(c.call_args[0][2], {'database': True, 'setup': ['.env'], 'routers': False, 'safety': True, 'confirm': 'taptap'})
        actions = list(PlatformAudit.objects.values_list('action', flat=True))
        self.assertIn('Server: backup started', actions)
        self.assertIn('Server: RESTORE started', actions)

    def test_bad_names_never_reach_the_helper(self):
        from core import server_backup as sb
        with mock.patch.object(sb, 'call') as c:
            self.assertEqual(self.client.get('/platform/server/backups/file/evil.sh/analyze/').status_code, 400)
            self.assertEqual(self.client.post('/platform/server/backups/db/taptap;drop/switch/').status_code, 404)
            self.assertEqual(self.client.post('/platform/server/backups/upload/NOTHEX/').status_code, 400)
        c.assert_not_called()

    def test_download_streams_the_file(self):
        from core import server_backup as sb

        class Upstream:
            status = 200
            def __init__(self): self.parts = [b'a' * 10, b'b' * 5, b'']
            def read(self, n=-1): return self.parts.pop(0)
            def getheader(self, k): return '15' if k == 'Content-Length' else None
            def close(self): pass
        with mock.patch.object(sb, 'open_request', return_value=Upstream()):
            r = self.client.get('/platform/server/backups/file/taptap-x.tar/download/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b''.join(r.streaming_content), b'a' * 10 + b'b' * 5)
        self.assertEqual(r['Content-Disposition'], 'attachment; filename="taptap-x.tar"')
        self.assertEqual(r['Content-Length'], '15')
        self.assertTrue(PlatformAudit.objects.filter(action='Server: downloaded a backup').exists())

    def test_upload_piece_is_relayed_raw(self):
        from core import server_backup as sb
        seen = {}

        class Resp:
            status = 200
            def read(self): return b'{"ok": true, "size": 6}'
            def close(self): pass

        def fake(method, path, body=None, headers=None, timeout=30):
            seen.update(method=method, path=path, data=body.read(100) + body.read(100), length=headers['Content-Length'])
            return Resp()
        with mock.patch.object(sb, 'open_request', side_effect=fake):
            r = self.client.post('/platform/server/backups/upload/0123456789abcdef0123/?offset=0', data=b'\x00\x01tar!',
                                 content_type='application/octet-stream')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen, {'method': 'PUT', 'path': '/v1/uploads/0123456789abcdef0123?offset=0', 'data': b'\x00\x01tar!', 'length': '6'})

    def test_no_recent_backup_is_an_alert(self):
        from core import server_backup as sb
        now = time.time()
        st = {'schedule': {'hour': 3, 'tz': 'UTC'}, 'backups': [{'kind': 'full', 'created': now - 50 * 3600}],
              'jobs': [{'title': 'Nightly backup', 'state': 'failed', 'finished': now - 3600, 'error': 'disk full'}]}
        with mock.patch.object(sb, 'status', return_value=st):
            keys = [a['key'] for a in sb.alerts(now)]
        self.assertEqual(keys, ['backup:stale', 'backup:failed'])
        st['backups'][0]['created'] = now - 3600
        st['jobs'] = []
        with mock.patch.object(sb, 'status', return_value=st):
            self.assertEqual(sb.alerts(now), [])
        with mock.patch.object(sb, 'status', side_effect=sb.BackupUnavailable('x')):
            self.assertEqual(sb.alerts(now), [], 'not set up yet: no alert')
