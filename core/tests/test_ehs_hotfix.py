"""EasyHotSpot package hotfixes: a box reports what would not install, TapTap suggests and signs fixes, the box gets
them with its check-in and reports back; an install that could not finish does the same over its lifeline."""
import hashlib
import json
import os
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.core.cache import cache

from core import ehs_hotfix as HF
from core.models_fleet import EhsBox, EhsHotfix, EhsInstall
from core.tests.test_ehs_fleet import FleetApiBase

BOOKWORM = {'id': 'debian', 'family': 'debian', 'version': '12', 'codename': 'bookworm', 'name': 'Debian 12',
            'arch': 'amd64'}
REPORT = {'v': 1, 'at': '2026-12-16T18:00:00Z', 'run': 'install.sh:interactive', 'os': BOOKWORM,
          'packages': {'asterisk': {'state': 'failed', 'tier': 'feature', 'reason': 'no_candidate', 'module': 'talk',
                                    'detail': 'E: Package asterisk has no installation candidate', 'tries': 1}},
          'failed': ['asterisk'], 'core_failed': [], 'building': [], 'hotfixes': {},
          'repos': {'changes': [], 'disabled': [], 'errors': []}}


def verify(pub, hf):
    body = {k: v for k, v in hf.items() if k != 'sig'}
    digest = hashlib.sha256(HF.canonical(body)).digest()
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(bytes.fromhex(hf['sig']), digest)
    return True


class HotfixTests(FleetApiBase):
    def test_report_suggestion_signed_hotfix_and_result(self):
        r = self.checkin(self.box.body(pkg=REPORT))
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertRegex(d['hotfix_pub'], r'^[0-9a-f]{64}$')
        self.assertEqual(d['hotfixes'], [])
        box = EhsBox.objects.get()
        self.assertEqual(box.packages['failed'], ['asterisk'])
        sug = HF.suggest(box.packages)
        self.assertEqual(sug[0]['ops'], [{'op': 'recipe', 'package': 'asterisk', 'recipe': 'asterisk-source'}])
        # support presses Send on the first suggestion
        self.client.force_login(self.agent_user)
        resp = self.client.post(f'/platform/boxes/{box.pk}/', {'action': 'hotfix_suggest', 'i': '0'})
        self.assertEqual(resp.status_code, 302)
        hf = EhsHotfix.objects.get()
        self.assertEqual((hf.state, hf.packages), ('pending', ['asterisk']))
        # the next check-in carries it, signed and naming this box
        d = self.checkin(self.box.body(pkg=REPORT)).json()
        self.assertEqual(len(d['hotfixes']), 1)
        got = d['hotfixes'][0]
        self.assertEqual((got['id'], got['aid'], got['ops'][0]['op']), (hf.ref, box.appliance_id, 'recipe'))
        self.assertTrue(verify(d['hotfix_pub'], got))
        self.assertEqual(d['next'], 60)                       # a fix waits: the box checks in every minute
        # the box applied it: TapTap records the result and acknowledges exactly that state
        done = dict(REPORT, packages={}, failed=[], hotfixes={hf.ref: {'state': 'applied', 'detail': 'all good',
                                                                        'steps': ['asterisk: recipe started'],
                                                                        'still_failed': []}})
        d = self.checkin(self.box.body(pkg=done)).json()
        self.assertEqual(d['acked']['hotfix'], [f'{hf.ref}:applied'])
        self.assertEqual(d['hotfixes'], [])
        hf.refresh_from_db()
        self.assertEqual((hf.state, hf.steps), ('applied', ['asterisk: recipe started']))
        # and when the box reports nothing any more, its page says all installed
        self.checkin()
        self.assertEqual(EhsBox.objects.get().packages, {})

    def test_operations_are_checked_before_signing(self):
        self.checkin()
        box = EhsBox.objects.get()
        bad = [
            [{'op': 'shell', 'cmd': 'rm -rf /'}],
            [{'op': 'deb', 'package': 'x', 'url': 'http://plain/x.deb', 'sha256': 'a' * 64}],
            [{'op': 'apt_source', 'name': 'v', 'uri': 'https://r.example/debian', 'suites': 'bookworm',
              'key_url': 'https://r.example/key.gpg', 'key_fpr': 'nothex'}],
            [{'op': 'pin', 'package': 'x', 'release': 'o=X', 'priority': 1001}],
            [{'op': 'recipe', 'package': 'x', 'recipe': 'evil'}],
            [{'op': 'debconf', 'lines': ['x; rm -rf /']}],
        ]
        for ops in bad:
            with self.assertRaises(HF.HotfixError, msg=ops):
                HF.create(box, ops)
        ok = HF.create(box, [{'op': 'apt_source', 'name': 'vendor', 'uri': 'https://r.example/debian',
                              'suites': 'bookworm', 'components': 'main', 'key_url': 'https://r.example/key.gpg',
                              'key_fpr': 'abcd ' * 10}, {'op': 'retry', 'packages': ['asterisk']}])
        self.assertEqual(ok.ops[0]['key_fpr'], 'ABCD' * 10)
        self.assertTrue(verify(HF.public_key(), ok.payload))

    def test_env_key_wins(self):
        key = 'ab' * 32
        with mock.patch.dict(os.environ, {'EHS_HOTFIX_SIGNING_KEY': key}):
            cache.delete('tt:hotfix:pub')
            pub = HF.public_key()
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.assertEqual(pub, Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key)).public_key()
                         .public_bytes_raw().hex())
        cache.delete('tt:hotfix:pub')

    def test_lifeline_of_a_stuck_install(self):
        token = 'c' * 64
        report = dict(REPORT, packages={'postgresql': {'state': 'failed', 'tier': 'core', 'reason': 'offline'}},
                      failed=['postgresql'], core_failed=['postgresql'])
        body = {'v': 1, 'token': token, 'mid': 'd' * 32, 'host': 'old-laptop', 'os': BOOKWORM, 'report': report,
                'stage': 'packages'}
        r = self.client.post('/api/fleet/v1/lifeline', json.dumps(body), content_type='application/json',
                             REMOTE_ADDR='197.255.192.10')
        self.assertEqual(r.status_code, 200, r.content)
        inst = EhsInstall.objects.get()
        self.assertEqual((inst.install_id, inst.hostname, inst.stage),
                         (hashlib.sha256(token.encode()).hexdigest()[:32], 'old-laptop', 'packages'))
        sug = HF.suggest(inst.report)
        self.assertEqual(sug[0]['ops'][0], {'op': 'mirror', 'uri': 'https://deb.debian.org/debian'})
        self.assertEqual(sug[-1]['ops'][-1], {'op': 'rerun_install'})
        hf = HF.create(inst, sug[0]['ops'], title=sug[0]['title'])
        d = self.client.post('/api/fleet/v1/lifeline', json.dumps(body), content_type='application/json').json()
        self.assertEqual(d['hotfixes'][0]['install'], inst.install_id)
        self.assertNotIn('aid', d['hotfixes'][0])
        self.assertTrue(verify(d['hotfix_pub'], d['hotfixes'][0]))
        self.client.force_login(self.agent_user)
        self.assertEqual(self.client.get('/platform/boxes/installs/').status_code, 200)
        page = self.client.get(f'/platform/boxes/installs/{inst.pk}/')
        self.assertContains(page, hf.ref)
        self.assertContains(page, 'postgresql')

    def test_box_page_shows_packages(self):
        self.checkin(self.box.body(pkg=REPORT))
        self.client.force_login(self.agent_user)
        page = self.client.get(f'/platform/boxes/{EhsBox.objects.get().pk}/')
        self.assertContains(page, 'Packages &amp; hotfixes')
        self.assertContains(page, 'Build asterisk from Asterisk')
        r = self.client.post(f'/platform/boxes/{EhsBox.objects.get().pk}/',
                             {'action': 'hotfix_build', 'op': 'backports', 'packages': 'asterisk', 'and_retry': 'on',
                              'package': 'asterisk'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EhsHotfix.objects.get().ops,
                         [{'op': 'backports', 'packages': ['asterisk']}, {'op': 'retry', 'packages': ['asterisk']}])
