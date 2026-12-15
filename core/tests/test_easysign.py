"""EasySign sentinel network: boxes give TapTap their signing ledger's blocks, witness each other's, and anybody can
check a signed PDF here — even when its box is off."""
import datetime
import hashlib
import io
import json
import time
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from core import easysign as E
from core.models_easysign import (EasySignAlarm, EasySignBlock, EasySignDoc, EasySignServer, EasySignSettings,
                                  EasySignWitness, Locked)
from core.models_fleet import EhsBox

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'easysign'}}
A_ID, B_ID, C_ID = 'EHS-AAAA-BBBB-CCCC-DDDD', 'EHS-EEEE-FFFF-GGGG-HHHH', 'EHS-JJJJ-KKKK-MMMM-NNNN'


def _leaf(h):
    return hashlib.sha256(b'\x00' + bytes.fromhex(h)).digest()


def _node(a, b):
    return hashlib.sha256(b'\x01' + a + b).digest()


def merkle(hashes):
    level = [_leaf(h) for h in hashes]
    while len(level) > 1:
        level = [_node(level[i], level[i + 1]) if i + 1 < len(level) else level[i] for i in range(0, len(level), 2)]
    return level[0].hex()


def merkle_proof(hashes, index):
    level, proof = [_leaf(h) for h in hashes], []
    while len(level) > 1:
        sib = index ^ 1
        if sib < len(level):
            proof.append(['L' if sib < index else 'R', level[sib].hex()])
        level = [_node(level[i], level[i + 1]) if i + 1 < len(level) else level[i] for i in range(0, len(level), 2)]
        index //= 2
    return proof


class Ledger:
    """A box's side: its EasySign ledger (as apps/easysign/ledger.py does it) and its signed syncs."""

    def __init__(self, aid, name='Kololi box'):
        self.aid, self.name, self.key = aid, name, Ed25519PrivateKey.generate()
        self.entries, self.blocks, self.cursor, self.pending, self.alarms = [], [], 0, [], []
        self.t = datetime.datetime(2026, 12, 15, 9, 0, tzinfo=datetime.timezone.utc)

    @property
    def pub(self):
        return self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    def box(self):
        return EhsBox.objects.create(appliance_id=self.aid, pub=self.pub, name=self.name, last_seen=timezone.now())

    def now(self):
        self.t += datetime.timedelta(seconds=7)
        return E.iso(self.t)

    def append(self, kind, ref, data):
        seq = len(self.entries) + 1
        prev = self.entries[-1]['hash'] if self.entries else E.GENESIS
        at = self.now()
        e = {'seq': seq, 'at': at, 'kind': kind, 'ref': ref, 'data': data, 'prev': prev,
             'hash': E.entry_hash(seq, at, kind, ref, data, prev)}
        self.entries.append(e)
        return e

    def seal(self):
        first = self.blocks[-1]['last'] + 1 if self.blocks else 1
        rows = self.entries[first - 1:]
        hdr = {'v': 1, 'aid': self.aid, 'height': len(self.blocks) + 1, 'at': self.now(), 'first': first,
               'last': rows[-1]['seq'], 'root': merkle([e['hash'] for e in rows]),
               'prev': self.blocks[-1]['hash'] if self.blocks else E.GENESIS}
        h = E.sha(E.canonical(hdr))
        b = dict(hdr, hash=h, sig=self.key.sign(bytes.fromhex(h)).hex(), pub=self.pub)
        self.blocks.append(b)
        return b

    def document(self, ref, final, original):
        self.append('sent', ref, {'title': 'Lease', 'original': original})
        self.append('signed', ref, {'n': 1, 'name': 'Awa'})
        blk = self.seal()
        done = self.append('completed', ref, {'final': final, 'original': original, 'block': blk['hash'],
                                              'height': blk['height'], 'signers': 1})
        b2 = self.seal()
        hashes = [e['hash'] for e in self.entries[b2['first'] - 1:b2['last']]]
        return {'ref': ref, 'final': final, 'original': original, 'height': b2['height'], 'entry': done['hash'],
                'path': merkle_proof(hashes, done['seq'] - b2['first']), 'signers': 1, 'pages': 2, 'at': done['at'],
                'seq': done['seq'], 'data': done['data'], 'prev': done['prev'], 'kind': 'completed',
                'ent_at': done['at']}

    def body(self, since=0, docs=(), **kw):
        b = {'v': 1, 'aid': self.aid, 'pub': self.pub, 'ts': int(time.time()), 'name': self.name, 'version': '1.0',
             'sentinel': True, 'blocks': self.blocks[since:],
             'head': {'height': len(self.blocks), 'hash': self.blocks[-1]['hash'] if self.blocks else E.GENESIS},
             'witness': self.pending, 'alarms': self.alarms, 'docs': list(docs), 'cursor': self.cursor}
        b.update(kw)
        return b

    def witness(self, task):
        st = E.witness_statement(task['aid'], task['height'], task['hash'])
        return {'aid': task['aid'], 'height': task['height'], 'hash': task['hash'], 'sig': self.key.sign(st).hex()}


@override_settings(CACHES=CACHE)
class EasySignTests(TestCase):
    def setUp(self):
        cache.clear()
        self.a, self.b, self.c = Ledger(A_ID, 'Kololi box'), Ledger(B_ID, 'Brikama box'), Ledger(C_ID, 'Bakau box')
        self.box_a, self.box_b, self.box_c = self.a.box(), self.b.box(), self.c.box()

    def sync(self, led, body=None, sig=None, status=200, **kw):
        raw = json.dumps(body if body is not None else led.body(**kw), separators=(',', ':')).encode()
        r = self.client.post('/api/easysign/v1/sync', raw, content_type='application/json',
                             HTTP_X_EHS_SIGNATURE=sig or led.key.sign(hashlib.sha256(raw).digest()).hex())
        self.assertEqual(r.status_code, status, r.content[:400])
        d = r.json()
        if status == 200:
            led.cursor = d['cursor']
            led.pending = []
        return d

    def test_blocks_are_taken_and_anchored(self):
        self.a.append('sent', 'ES-AAAA-BBBB', {'x': 1})
        self.a.seal()
        self.a.append('signed', 'ES-AAAA-BBBB', {'x': 2})
        self.a.seal()
        d = self.sync(self.a)
        self.assertEqual((d['have'], d['took']), (2, 2))
        srv = EasySignServer.objects.get(box=self.box_a)
        self.assertEqual((srv.height, srv.head), (2, self.a.blocks[-1]['hash']))
        # TapTap's own receipt for each block, signed by its key
        rs = [r for r in d['receipts'] if r['aid'] == 'TAPTAP']
        self.assertEqual([r['height'] for r in rs], [1, 2])
        pub = EasySignSettings.get().pub
        self.assertEqual(d['anchor'], pub)
        self.assertTrue(E.ed_ok(pub, E.witness_statement(A_ID, 2, self.a.blocks[1]['hash']), rs[1]['sig']))
        # sent again: nothing new, no receipts twice
        d = self.sync(self.a)
        self.assertEqual((d['took'], d['receipts']), (0, []))

    def test_who_may_sync(self):
        body = self.a.body()
        self.sync(self.a, body=body, sig='0' * 128, status=403)
        self.sync(self.a, body=self.a.body(ts=int(time.time()) - 3600), status=400)
        stranger = Ledger('EHS-ZZZZ-ZZZZ-ZZZZ-ZZZZ')
        self.assertEqual(self.sync(stranger, status=404)['code'], 'unknown_box')
        st = EasySignSettings.get()
        st.on = False
        st.save()
        self.sync(self.a, status=503)

    def test_a_box_that_rewrites_its_history_is_refused(self):
        self.a.append('sent', 'ES-AAAA-BBBB', {'x': 1})
        self.a.seal()
        self.sync(self.a)
        good = self.a.blocks[0]
        # the box rewrites entry 1 and re-seals block 1
        self.a.entries, self.a.blocks = [], []
        self.a.append('sent', 'ES-AAAA-BBBB', {'x': 'forged'})
        self.a.seal()
        d = self.sync(self.a)
        self.assertEqual(d['took'], 0)
        self.assertEqual(EasySignBlock.objects.get(box=self.box_a).hash, good['hash'])
        self.assertTrue(EasySignAlarm.objects.filter(kind='rewrite', about=self.box_a).exists())
        # a block 2 that does not follow the block 1 TapTap holds
        self.a.append('signed', 'ES-AAAA-BBBB', {})
        self.a.seal()
        self.sync(self.a, since=1)
        self.assertEqual(EasySignBlock.objects.filter(box=self.box_a).count(), 1)
        self.assertTrue(EasySignAlarm.objects.filter(kind='rewrite', detail__contains='does not follow').exists())
        # and it says its ledger is shorter than what TapTap holds
        self.sync(self.a, blocks=[], head={'height': 0, 'hash': E.GENESIS})
        self.assertTrue(EasySignAlarm.objects.filter(kind='rollback', about=self.box_a).exists())

    def test_blocks_signed_by_another_key_are_refused(self):
        self.a.append('sent', 'ES-AAAA-BBBB', {'x': 1})
        b = self.a.seal()
        b['sig'] = Ed25519PrivateKey.generate().sign(bytes.fromhex(b['hash'])).hex()
        self.assertEqual(self.sync(self.a)['took'], 0)
        self.assertTrue(EasySignAlarm.objects.filter(kind='key').exists())

    def test_boxes_witness_each_other(self):
        for i in range(3):
            self.a.append('sent', f'ES-AAAA-BBB{i}', {'i': i})
            self.a.seal()
        self.sync(self.a)
        self.c.append('sent', 'ES-CCCC-DDDD', {})
        self.c.seal()
        self.sync(self.c)
        d = self.sync(self.b)
        tasks = d['tasks']
        self.assertEqual({(t['aid'], t['height']) for t in tasks}, {(A_ID, 1), (A_ID, 2), (A_ID, 3), (C_ID, 1)})
        t = next(t for t in tasks if t['aid'] == A_ID and t['height'] == 3)
        self.assertEqual(E.sha(E.canonical(E.header(A_ID, t))), t['hash'])          # what a box checks
        self.assertTrue(E.ed_ok(t['pub'], bytes.fromhex(t['hash']), t['sig']))
        self.assertEqual(t['name'], 'Kololi box')
        self.b.pending = [self.b.witness(x) for x in tasks]
        bad = dict(self.b.witness(tasks[0]), sig='1' * 128)
        self.b.pending.append(bad)
        self.sync(self.b)
        self.assertEqual(EasySignWitness.objects.filter(aid=B_ID).count(), 4)
        self.assertEqual(EasySignServer.objects.get(box=self.box_b).witnessed, 4)
        self.assertEqual(self.sync(self.b)['tasks'], [])                               # nothing left for B
        # A gets B's receipts, and they hold
        rs = [r for r in self.sync(self.a)['receipts'] if r['aid'] == B_ID]
        self.assertEqual(sorted(r['height'] for r in rs), [1, 2, 3])
        self.assertTrue(all(E.ed_ok(r['pub'], E.witness_statement(A_ID, r['height'], r['hash']), r['sig']) for r in rs))
        # once enough boxes witnessed a block, it is not handed out again
        st = EasySignSettings.get()
        st.witnesses = 1
        st.save()
        self.assertEqual([t for t in self.sync(self.c)['tasks'] if t['aid'] == A_ID], [])

    def test_documents_can_be_checked_here(self):
        signed, original = b'%PDF-1.7 signed ES-7K3Q-9XDA ...', b'%PDF-1.7 original'
        doc = self.a.document('ES-7K3Q-9XDA', E.sha(signed), E.sha(original))
        forged = dict(self.a.document('ES-FAKE-0001', E.sha(b'x'), E.sha(b'y')), final=E.sha(b'z'))
        badpath = dict(self.a.document('ES-FAKE-0002', E.sha(b'p'), E.sha(b'q')), path=[['L', '00' * 32]])
        d = self.sync(self.a, docs=[doc, forged, badpath])
        self.assertEqual(d['docs'], ['ES-7K3Q-9XDA'])
        rec = EasySignDoc.objects.get()
        self.assertEqual((rec.box, rec.block.height, rec.signers), (self.box_a, 2, 1))
        self.assertEqual(self.sync(self.a, docs=[doc])['docs'], ['ES-7K3Q-9XDA'])     # once
        self.assertEqual(E.check_copy(signed)['verdict'], 'authentic')
        self.assertEqual(E.check_copy(original)['verdict'], 'original')
        self.assertEqual(E.check_copy(signed.replace(b'...', b'!!!'))['verdict'], 'altered')
        self.assertEqual(E.check_copy(b'%PDF something else')['verdict'], 'unknown')
        page = self.client.post('/easysign/verify/', {'pdf': io.BytesIO(signed)})
        self.assertContains(page, 'Authentic')
        self.assertContains(page, 'Kololi box')
        self.assertContains(self.client.post('/easysign/verify/', {'pdf': io.BytesIO(b'%PDF-1.7 signed ES-7K3Q-9XDA !!')}),
                            'Changed after signing')
        self.assertContains(self.client.get('/easysign/verify/es-7k3q-9xda/'), 'Signed and sealed')
        self.assertEqual(self.client.get('/easysign/verify/ES-NONE-NONE/').status_code, 404)
        # witnessed later by B: the record says so
        tasks = self.sync(self.b)['tasks']
        self.b.pending = [self.b.witness(t) for t in tasks]
        self.sync(self.b)
        self.assertContains(self.client.get('/easysign/verify/ES-7K3Q-9XDA/'), 'Brikama box')

    def test_a_reinstalled_box_starts_a_new_ledger_and_the_old_one_stays(self):
        signed = b'%PDF signed before'
        doc = self.a.document('ES-OLD1-OLD1', E.sha(signed), E.sha(b'o'))
        self.sync(self.a, docs=[doc])
        fresh = Ledger(A_ID, 'Kololi box')                              # new key, empty ledger
        EhsBox.objects.filter(pk=self.box_a.pk).update(pub=fresh.pub, key_changed_at=timezone.now())
        fresh.append('sent', 'ES-NEW1-NEW1', {})
        fresh.seal()
        d = self.sync(fresh)
        self.assertEqual((d['took'], d['epoch'], d['have']), (1, 2, 1))
        self.assertTrue(EasySignAlarm.objects.filter(kind='reset', about=self.box_a).exists())
        self.assertEqual(EasySignBlock.objects.filter(box=self.box_a).count(), 3)
        self.assertEqual(E.check_copy(signed)['verdict'], 'authentic')

    def test_alarms_from_boxes(self):
        self.b.alarms = [{'at': E.iso(timezone.now()), 'kind': 'fork', 'aid': A_ID,
                          'detail': 'Kololi box showed two different blocks 4.'}]
        self.sync(self.b)
        self.sync(self.b)
        a = EasySignAlarm.objects.get(kind='fork')
        self.assertEqual((a.reporter, a.about), (self.box_b, self.box_a))
        self.assertIn('Brikama box reports', a.detail)

    def test_records_are_never_changed(self):
        self.a.append('sent', 'ES-AAAA-BBBB', {})
        self.a.seal()
        self.sync(self.a)
        blk = EasySignBlock.objects.get(box=self.box_a)
        with self.assertRaises(Locked):
            blk.save()
        with self.assertRaises(Locked):
            blk.delete()
        for sql in ('UPDATE core_easysignblock SET root = \'x\'', 'DELETE FROM core_easysignwitness'):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError), transaction.atomic():
                with connection.cursor() as c:
                    c.execute(sql)

    def test_staff_pages(self):
        self.a.append('sent', 'ES-AAAA-BBBB', {})
        self.a.seal()
        self.sync(self.a)
        staff = User.objects.create_superuser('fatou', 'fatou@taptap.test', 'S3cure-pass!')
        self.client.force_login(staff)
        with mock.patch('core.chat.is_agent', return_value=True):
            page = self.client.get('/platform/boxes/easysign/')
            self.assertContains(page, 'Kololi box')
            self.assertContains(page, 'Signing servers')
            r = self.client.post(f'/platform/boxes/{self.box_a.pk}/', {'act': 'forget'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(EhsBox.objects.filter(pk=self.box_a.pk).exists())             # its ledger is kept
