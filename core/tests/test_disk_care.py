"""Platform › Server › Disk (core/disk_care.py, the views in core/views_server.py). The disk helper itself has its own
tests: tools/janitor/test_janitor.py."""
import json
import os
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.test import TestCase, override_settings
from django.utils import timezone

from core import disk_care as dc
from core import server_backup as sb
from core.models_cdn import CdnObject
from core.models_team import PlatformAudit

DAY = 86400
CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'disk'}}


def put(root, rel, size=100, age_days=0):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b'x' * size)
    t = time.time() - age_days * DAY
    os.utime(p, (t, t))
    return p


HELPER = {'ok': True, 'filesystems': [{'mount': '/', 'total': 100 * 2 ** 30, 'used': 88 * 2 ** 30, 'free': 12 * 2 ** 30, 'used_pct': 88.0}],
          'categories': [{'key': 'images', 'title': 'Docker images', 'size': 9 * 2 ** 30}],
          'volumes': [{'name': 'taptap_postgres_data', 'size': 3 * 2 ** 30, 'used_by': 1}], 'docker_error': '',
          'recipes': [{'id': 'build-cache', 'title': 'Docker build cache', 'what': '…', 'safe': True, 'source': 'janitor',
                       'size': 4 * 2 ** 30, 'count': 3, 'error': '', 'needs_docker': True}],
          'auto': {'enabled': True, 'at': 85, 'to': 75, 'recipes': ['build-cache'], 'last_run': 0, 'note': ''},
          'history': [{'t': 1000.0, 'recipe': 'build-cache', 'title': 'Docker build cache', 'by': 'auto', 'auto': True, 'freed': 5}]}


@override_settings(CACHES=CACHE)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.tmp = Path(tempfile.mkdtemp(prefix='tt-disk-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cdn, self.rb = self.tmp / 'cdn', self.tmp / 'routers'
        self.cdn.mkdir()
        self.rb.mkdir()
        for name, val in (('cdn_root', self.cdn), ('router_root', self.rb)):
            p = mock.patch.object(dc, name, return_value=val)
            p.start()
            self.addCleanup(p.stop)
        field = CdnObject._meta.get_field('file')
        old = field.storage
        field.storage = FileSystemStorage(location=str(self.cdn))
        self.addCleanup(setattr, field, 'storage', old)
        p = mock.patch.object(sb, 'status', side_effect=sb.BackupUnavailable('no helper'))
        p.start()
        self.addCleanup(p.stop)


class TapTapsOwnFiles(Base):
    def test_stray_files_go_to_the_trash_then_out_and_can_come_back(self):
        o = CdnObject(kind='app', name='app.apk')
        o.file.save('app.apk', ContentFile(b'apk' * 10), save=False)
        o.save()
        os.utime(self.cdn / o.file.name, (time.time() - 9 * DAY,) * 2)
        stray = put(self.cdn, 'cdn/half-upload.bin', 5000, age_days=3)
        fresh = put(self.cdn, 'cdn/uploading-now.bin', 10, age_days=0)
        p = dc.preview('cdn-orphans')
        self.assertEqual([i['name'] for i in p['items']], ['cdn/half-upload.bin'])
        res = dc.clean('cdn-orphans', by='boss')
        self.assertEqual((res['count'], res['freed'], res['moved']), (1, 0, 5000))
        self.assertFalse(stray.exists())
        self.assertTrue(fresh.exists() and (self.cdn / o.file.name).exists())
        batches = dc.trash_batches()
        self.assertEqual((len(batches), batches[0]['size'], batches[0]['kind']), (1, 5000, 'cdn'))
        self.assertEqual(dc.preview('trash')['count'], 0)                       # not a week yet
        self.assertEqual(dc.put_back('cdn', batches[0]['stamp']), {'back': 1, 'kept_in_trash': 0})
        self.assertTrue(stray.exists())
        self.assertEqual(dc.trash_batches(), [])
        dc.clean('cdn-orphans')
        res = dc.clean('trash', t=time.time() + 8 * DAY)                       # a week later
        self.assertEqual(res['freed'], 5000)
        self.assertFalse((self.cdn / dc.TRASH).exists() and any((self.cdn / dc.TRASH).iterdir()))

    def test_router_backup_files_without_a_record(self):
        from core.models import Business, Router, RouterBackup
        from core.models_backup_storage import RouterBackupStorage
        owner = User.objects.create_user('o', 'o@example.com', 'x-Pass-12345')
        biz = Business.objects.create(user=owner, business_name='Shop', owner_name='O', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        r = Router.objects.create(business=biz, name='K', ip_address='10.0.0.1')
        b = RouterBackup.objects.create(router=r, name='nightly')
        RouterBackupStorage.objects.create(backup=b, status='ready', backup_path='1/nightly.backup', export_path='1/nightly.rsc')
        keep = [put(self.rb, '1/nightly.backup', 10, 9), put(self.rb, '1/nightly.rsc', 10, 9)]
        gone = put(self.rb, '1/failed-half.backup', 700, 9)
        res = dc.clean('router-orphans')
        self.assertEqual([i['name'] for i in res['items']], ['1/failed-half.backup'])
        self.assertTrue(all(p.exists() for p in keep))
        self.assertFalse(gone.exists())
        self.assertEqual(dc.trash_batches()[0]['kind'], 'router')

    def test_retired_cdn_files_go_the_record_stays(self):
        old = CdnObject(kind='app', name='talk.apk', version='1', status='retired')
        old.file.save('talk-1.apk', ContentFile(b'1' * 3000), save=False)
        old.save()
        CdnObject.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=30))
        live = CdnObject(kind='app', name='talk.apk', version='2', status='ready')
        live.file.save('talk-2.apk', ContentFile(b'2' * 10), save=False)
        live.save()
        path = self.cdn / old.file.name
        self.assertEqual(dc.preview('cdn-retired')['size'], 3000)
        res = dc.clean('cdn-retired')
        self.assertEqual(res['freed'], 3000)
        self.assertFalse(path.exists())
        old.refresh_from_db()
        self.assertEqual((old.file.name, old.status), ('', 'retired'))
        self.assertTrue((self.cdn / live.file.name).exists())


class ThroughTheBackupHelper(Base):
    def test_kept_databases_and_old_backups_by_hand_only(self):
        t = time.time()
        st = {'kept_databases': [{'name': 'taptap_prev_20261101_000000', 'size': 5 * 2 ** 30, 'kind': 'prev', 'at': t - 40 * DAY},
                                 {'name': 'taptap_prev_20261222_000000', 'size': 5, 'kind': 'prev', 'at': t - 2 * DAY}],
              'backups': [{'name': f'b{i}.tar', 'size': 100, 'kind': 'full', 'auto': False, 'origin': 'created',
                           'created': t - (40 + i) * DAY} for i in range(5)]
                         + [{'name': 'nightly.tar', 'size': 100, 'kind': 'full', 'auto': True, 'created': t - 90 * DAY}],
              'disk': {'used_by_backups': 600}}
        calls = []
        with mock.patch.object(sb, 'status', return_value=st), \
                mock.patch.object(sb, 'call', side_effect=lambda m, p, *a, **k: calls.append((m, p)) or (200, {'ok': True})):
            self.assertEqual([i['name'] for i in dc.preview('kept-databases')['items']], ['taptap_prev_20261101_000000'])
            self.assertEqual(sorted(i['name'] for i in dc.preview('old-backups')['items']), ['b3.tar', 'b4.tar'])
            dc.clean('kept-databases')
            dc.clean('old-backups')
        self.assertEqual(calls, [('DELETE', '/v1/databases/taptap_prev_20261101_000000'), ('DELETE', '/v1/backups/b3.tar'),
                                 ('DELETE', '/v1/backups/b4.tar')])


class ByItself(Base):
    def test_when_the_disk_is_full_the_safe_ones_run_once_an_hour(self):
        put(self.cdn, 'cdn/stray.bin', 100, 5)
        with mock.patch.object(dc, 'worst_pct', return_value=(90.0, {'enabled': True, 'at': 85, 'to': 75})):
            res = dc.auto_tick()
            self.assertEqual([r for r, _f, _n in res['done']], ['cdn-orphans'])
            self.assertIsNone(dc.auto_tick())                                   # once an hour
        self.assertTrue(all(h['auto'] for h in dc.history()))

    def test_low_or_off_does_nothing(self):
        put(self.cdn, 'cdn/stray.bin', 100, 5)
        with mock.patch.object(dc, 'worst_pct', return_value=(60.0, None)):
            self.assertIsNone(dc.auto_tick())
        with mock.patch.object(dc, 'worst_pct', return_value=(99.0, {'enabled': False, 'at': 85, 'to': 75})):
            self.assertIsNone(dc.auto_tick())
        self.assertTrue((self.cdn / 'cdn/stray.bin').exists())

    def test_the_trend_and_its_alert(self):
        t0 = time.time() - 6 * DAY
        hist = {'t': [t0 + i * 3600 for i in range(144)], 'host': {'disk_pct': [70 + i * 0.1 for i in range(144)]}}
        from core import server_monitor as sm
        with mock.patch.object(sm, 'fetch', return_value=hist):
            tr = dc.trend()
        self.assertAlmostEqual(tr['per_day'], 2.4, places=1)
        self.assertLess(tr['days_to_full'], 7)
        self.assertIn('fills in about', dc.alerts()[0]['title'])


class Pages(Base):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser('root', 'root@example.com', 'x-Pass-12345')
        self.client.force_login(self.admin)

    def post(self, url, body):
        return self.client.post(url, json.dumps(body), content_type='application/json')

    def test_the_tab_and_staff_only(self):
        r = self.client.get('/platform/server/')
        self.assertContains(r, 'data-pane="disk"')
        self.assertContains(r, 'js/server-disk.js')
        self.client.force_login(User.objects.create_user('o', 'o@example.com', 'x-Pass-12345'))
        self.assertNotEqual(self.client.get('/platform/server/disk/').status_code, 200)
        self.assertNotEqual(self.post('/platform/server/disk/clean/', {'recipe': 'trash-all', 'dry_run': False}).status_code, 200)

    def test_without_the_helper_taptaps_own_still_works(self):
        with mock.patch.object(dc, 'call', side_effect=dc.JanitorUnavailable('No answer from the disk helper')):
            d = self.client.get('/platform/server/disk/').json()
        self.assertFalse(d['helper'])
        self.assertIn('No answer', d['helper_error'])
        self.assertIn('cdn-orphans', [r['id'] for r in d['recipes']])
        self.assertIn('database', d['taptap'])

    def test_with_the_helper_and_clean_ups_relayed_and_logged(self):
        sent = []

        def fake(method, path, payload=None, timeout=30):
            sent.append((method, path, payload))
            if path.startswith('/v1/disk'):
                return 200, HELPER
            if path == '/v1/clean':
                return 200, {'ok': True, 'recipe': payload['recipe'], 'title': 'Docker build cache', 'freed': 123, 'count': 2,
                             'dry_run': payload['dry_run']}
            if path == '/v1/auto':
                return 200, {'ok': True, 'enabled': False, 'at': 90, 'to': 80, 'recipes': ['journal']}
            return 404, {}
        with mock.patch.object(dc, 'call', side_effect=fake):
            d = self.client.get('/platform/server/disk/').json()
            self.assertTrue(d['helper'])
            self.assertEqual([r['id'] for r in d['recipes']][0], 'build-cache')
            self.assertEqual(d['history'][0]['source'], 'janitor')
            r = self.post('/platform/server/disk/clean/', {'recipe': 'build-cache'})           # a preview by default
            self.assertTrue(r.json()['dry_run'])
            self.assertFalse(PlatformAudit.objects.exists())
            r = self.post('/platform/server/disk/clean/', {'recipe': 'build-cache', 'dry_run': False})
            self.assertEqual(r.json()['freed'], 123)
            self.assertEqual(sent[-1][2]['by'], 'root')
            a = self.post('/platform/server/disk/auto/', {'enabled': False, 'at': 90, 'to': 80, 'recipes': ['trash', 'trash-all'],
                                                          'helper_recipes': ['journal']}).json()
        self.assertEqual((a['enabled'], a['at'], a['recipes'], a['helper_recipes']), (False, 90, ['trash'], ['journal']))
        self.assertEqual(sent[-1][2], {'enabled': False, 'at': 90, 'to': 80, 'recipes': ['journal']})
        self.assertEqual(PlatformAudit.objects.filter(action='Server: disk clean-up').count(), 1)

    def test_local_clean_up_and_put_back_from_the_page(self):
        put(self.cdn, 'cdn/stray.bin', 100, 5)
        with mock.patch.object(dc, 'call', side_effect=dc.JanitorUnavailable('down')):
            r = self.post('/platform/server/disk/clean/', {'recipe': 'cdn-orphans', 'dry_run': False}).json()
            self.assertEqual(r['count'], 1)
            stamp = dc.trash_batches()[0]['stamp']
            r = self.post('/platform/server/disk/trash/', {'kind': 'cdn', 'stamp': stamp}).json()
            self.assertEqual(r['back'], 1)
            self.assertEqual(self.post('/platform/server/disk/trash/', {'kind': 'cdn', 'stamp': '../etc'}).status_code, 404)
            self.assertEqual(self.post('/platform/server/disk/clean/', {'recipe': 'rm', 'dry_run': False}).status_code, 503)
        self.assertTrue((self.cdn / 'cdn/stray.bin').exists())
