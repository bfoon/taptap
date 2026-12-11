"""EHS Social relay: EasyHotSpot boxes behind NAT reach each other through TapTap with their TapTap token."""
import json
import time
from datetime import timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core import agent as link
from core.models import Business, Router, SocialRelayBlock, SocialRelayNode, SocialRelayTx
from core.social_relay import sha


class Key:
    def __init__(self):
        self.sk = Ed25519PrivateKey.generate()
        self.pub = self.sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    def sign(self, hexhash):
        return self.sk.sign(bytes.fromhex(hexhash)).hex()


def block(key, height, prev, txs=(), difficulty=2):
    txs = list(txs)
    hdr = {'height': height, 'prev': prev, 'ts': int(time.time()), 'proposer': key.pub, 'difficulty': difficulty,
           'txroot': sha(''.join(t['hash'] for t in txs).encode())}
    b = {**hdr, 'hash': sha(hdr), 'txs': txs}
    b['sig'] = key.sign(b['hash'])
    return b


def tx(key, nonce, body):
    t = {'type': 'transfer', 'from': key.pub, 'nonce': nonce, 'ts': int(time.time()), 'body': body}
    t['hash'] = sha({k: t[k] for k in ('type', 'from', 'nonce', 'ts', 'body')})
    t['sig'] = key.sign(t['hash'])
    return t


class SocialRelayTests(TestCase):
    def setUp(self):
        u = User.objects.create_user('awa@example.com', 'awa@example.com', 'S3cure-pass!')
        biz = Business.objects.create(user=u, business_name='Kunda Net', owner_name='Awa', phone='1',
                                      trial_ends_at=timezone.now() + timedelta(days=30))
        self.ra = Router.objects.create(business=biz, name='Box A', ip_address='0.0.0.0')
        self.rb = Router.objects.create(business=biz, name='Box B', ip_address='0.0.0.0')
        self.ta, _ = link.new_token(self.ra)
        self.tb, _ = link.new_token(self.rb)
        self.ka, self.kb, self.wallet = Key(), Key(), Key()
        self.g = block(self.ka, 0, '0' * 64, [tx(self.ka, 0, {'genesis': True})])
        self.chain = self.g['hash']

    def call(self, path, data, token):
        r = self.client.post('/api/appliance/v1/social-relay/' + path, json.dumps(data), content_type='application/json',
                             HTTP_AUTHORIZATION=f'Bearer {token}')
        return r

    def hello(self, key, token, chain_blocks, push=(), txs=(), after=-1, ts=None):
        ts = ts or int(time.time())
        head = chain_blocks[-1]
        loc = [[b['height'], b['hash']] for b in reversed(chain_blocks)]
        return self.call('hello', {'node': key.pub, 'chain': self.chain, 'name': key.pub[:6], 'network': 'EHS Social',
                                   'height': head['height'], 'td': 2 * (head['height'] + 1), 'head': head['hash'],
                                   'ts': ts, 'sig': key.sign(sha({'node': key.pub, 'chain': self.chain, 'ts': ts})),
                                   'locator': loc, 'blocks': list(push), 'txs': list(txs), 'after': after}, token)

    def test_needs_token_and_key(self):
        self.assertEqual(self.call('networks', {}, 'ttl_wrong').status_code, 401)
        r = self.hello(self.ka, self.ta, [self.g], ts=int(time.time()) - 3600)
        self.assertEqual(r.json()['code'], 'clock')
        body = {'node': self.ka.pub, 'chain': self.chain, 'ts': int(time.time()), 'sig': self.kb.sign(self.chain)}
        self.assertEqual(self.call('hello', body, self.ta).json()['code'], 'bad_sig')
        self.assertEqual(self.hello(self.ka, self.ta, [self.g]).status_code, 200)
        # the same ledger key from another appliance is refused
        self.assertEqual(self.hello(self.ka, self.tb, [self.g]).json()['code'], 'node_taken')

    def test_box_a_hands_in_its_chain_box_b_downloads_it(self):
        chain = [self.g]
        for h in range(1, 6):
            chain.append(block(self.ka, h, chain[-1]['hash']))
        r = self.hello(self.ka, self.ta, chain).json()
        self.assertEqual(r['send_from'], 0)                       # TapTap has nothing yet
        r = self.hello(self.ka, self.ta, chain, push=chain).json()
        self.assertEqual((r['stored'], r['send_from']), (6, 6))   # now it has everything
        self.assertEqual(self.hello(self.ka, self.ta, chain, push=chain).json()['stored'], 0)   # never twice

        r = self.hello(self.kb, self.tb, [self.g]).json()
        self.assertEqual([n['pub'] for n in r['nodes']], [self.ka.pub])
        self.assertEqual(r['nodes'][0]['head'], chain[-1]['hash'])
        got = self.call('blocks', {'chain': self.chain, 'head': chain[-1]['hash'], 'from': 1}, self.tb).json()
        self.assertEqual([b['hash'] for b in got['blocks']], [b['hash'] for b in chain[1:]])
        self.assertEqual(got['height'], 5)
        # joining: block 0 without knowing any head
        g = self.call('blocks', {'chain': self.chain, 'from': 0, 'limit': 1}, self.tb).json()['blocks']
        self.assertEqual(g[0]['hash'], self.chain)

        nets = self.call('networks', {}, self.tb).json()['networks']
        self.assertEqual((nets[0]['chain'], nets[0]['nodes'], nets[0]['height'], nets[0]['genesis']),
                         (self.chain, 2, 5, True))

    def test_follows_the_branch_of_the_head(self):
        a = [self.g, block(self.ka, 1, self.chain)]
        a.append(block(self.ka, 2, a[1]['hash']))
        side = block(self.kb, 2, a[1]['hash'], difficulty=1)
        side3 = block(self.kb, 3, side['hash'], difficulty=1)
        self.hello(self.ka, self.ta, a, push=a)
        self.hello(self.kb, self.tb, a[:2] + [side, side3], push=[side, side3])
        got = self.call('blocks', {'chain': self.chain, 'head': a[-1]['hash'], 'from': 1}, self.tb).json()['blocks']
        self.assertEqual([b['hash'] for b in got], [a[1]['hash'], a[2]['hash']])
        got = self.call('blocks', {'chain': self.chain, 'head': side3['hash'], 'from': 1}, self.ta).json()['blocks']
        self.assertEqual([b['hash'] for b in got], [a[1]['hash'], side['hash'], side3['hash']])
        # locator: after the side branch TapTap only misses what is above it
        self.assertEqual(self.hello(self.kb, self.tb, a[:2] + [side, side3]).json()['send_from'], 4)

    def test_altered_blocks_and_transactions_are_refused(self):
        b1 = block(self.ka, 1, self.chain)
        bad = dict(b1, ts=b1['ts'] + 1)                          # changed after signing
        forged = dict(block(self.kb, 0, '0' * 64), hash=self.chain)
        t = tx(self.wallet, 1, {'to': 'x', 'amount': 5})
        t_bad = dict(t, body={'to': 'x', 'amount': 5000})
        r = self.hello(self.ka, self.ta, [self.g], push=[self.g, bad, forged], txs=[t_bad]).json()
        self.assertEqual(r['stored'], 1)
        self.assertEqual({x['error'] for x in r['refused']},
                         {'hash does not match the block', 'hash or signature does not match'})
        self.assertEqual(SocialRelayBlock.objects.count(), 1)
        self.assertEqual(SocialRelayTx.objects.count(), 0)

    def test_transactions_reach_the_other_boxes_once(self):
        ra = self.hello(self.ka, self.ta, [self.g], push=[self.g]).json()
        rb = self.hello(self.kb, self.tb, [self.g]).json()
        t = tx(self.wallet, 1, {'to': 'x', 'amount': 5})
        self.hello(self.ka, self.ta, [self.g], txs=[t, t], after=ra['last'])
        rb2 = self.hello(self.kb, self.tb, [self.g], after=rb['last']).json()
        self.assertEqual([x['hash'] for x in rb2['txs']], [t['hash']])
        self.assertEqual(self.hello(self.kb, self.tb, [self.g], after=rb2['last']).json()['txs'], [])
        ra2 = self.hello(self.ka, self.ta, [self.g], after=ra['last']).json()   # not echoed back to the sender
        self.assertEqual(ra2['txs'], [])
        self.assertEqual(SocialRelayNode.objects.count(), 2)
