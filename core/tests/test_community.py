"""TapTap Community (core/community.py, core/views_community.py, core/views_mobile_community.py)."""
import io
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import community as cm
from core.models import Business
from core.models_community import (CommunityFollow, CommunityImage, CommunityMember, CommunityNotice, CommunityPost, CommunityReaction,
                                   CommunityReply, CommunityReport, CommunitySpace)

CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'community'}}


def jpeg(w=40, h=30):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (w, h), (200, 30, 30)).save(buf, 'PNG')
    return SimpleUploadedFile('p.png', buf.getvalue(), content_type='image/png')


@override_settings(CACHES=CACHE, AUTH_EMAIL_OTP=False)
class Base(TestCase):
    def setUp(self):
        cache.clear()
        now = timezone.now()

        def owner(email, biz, first=''):
            u = User.objects.create_user(email, email, 'pw-123456', first_name=first)
            b = Business.objects.create(user=u, business_name=biz, owner_name=biz + ' Owner', phone='7', trial_ends_at=now + timedelta(days=30))
            return u, b
        self.awa, self.awa_b = owner('awa@x.gm', 'Awa Wi-Fi', 'Awa')
        self.lamin, self.lamin_b = owner('lamin@x.gm', 'Lamin Net', 'Lamin')
        self.musa, self.musa_b = owner('musa@x.gm', 'Musa Hotspot', '')
        self.root = User.objects.create_superuser('root@x.gm', 'root@x.gm', 'pw-123456', first_name='TapTap', last_name='Support')
        self.general = CommunitySpace.objects.get(slug='general')
        self.news = CommunitySpace.objects.get(slug='news')

    def actor(self, user, business=None, role='Owner', staff=False):
        return cm.Actor(user=user, business=business, role=role, staff=staff)

    def ask(self, user=None, **kw):
        user = user or self.awa
        data = {'space': 'routers', 'kind': 'question', 'title': 'Why does my hAP drop users at night?', 'body': 'Every night at 2am.'}
        data.update(kw)
        return cm.create_post(self.actor(user, Business.objects.get(user=user)), data)


class Posting(Base):
    def test_kinds_rules_and_points(self):
        q = self.ask()
        self.assertEqual((q.kind, q.space.slug, q.role, q.business, q.reply_count), ('question', 'routers', 'Owner', self.awa_b, 0))
        self.assertTrue(CommunityFollow.objects.filter(post=q, user=self.awa).exists())
        self.assertEqual(CommunityMember.objects.get(user=self.awa).points, cm.POINTS['post'])
        with self.assertRaisesMessage(cm.CommunityError, 'question in one line'):
            self.ask(title='Why')
        with self.assertRaisesMessage(cm.CommunityError, 'Only the TapTap team'):
            cm.create_post(self.actor(self.lamin), {'space': 'news', 'title': 'Big news', 'body': 'x'})
        news = cm.create_post(self.actor(self.root, staff=True, role='TapTap team'), {'space': 'news', 'title': 'Wave is here', 'body': 'Hi'})
        self.assertEqual(news.kind, 'announce')
        self.assertTrue(news.pinned_until > timezone.now())
        fake = cm.create_post(self.actor(self.lamin), {'space': 'general', 'kind': 'announce', 'title': 'I am TapTap', 'body': 'x'})
        self.assertEqual(fake.kind, 'post')                          # only staff announce
        with self.assertRaisesMessage(cm.CommunityError, '2 to 6'):
            cm.create_post(self.actor(self.lamin), {'space': 'general', 'kind': 'poll', 'title': 'Best router?', 'options': 'hAP\nhAP'})
        poll = cm.create_post(self.actor(self.lamin), {'space': 'general', 'kind': 'poll', 'title': 'Best router?', 'options': 'hAP ax2\nRB951\nhEX'})
        self.assertEqual(poll.options, ['hAP ax2', 'RB951', 'hEX'])
        with self.assertRaisesMessage(cm.CommunityError, 'exactly this'):
            cm.create_post(self.actor(self.awa), {'space': 'routers', 'kind': 'question', 'title': 'Why does my hAP drop users at night?',
                                                  'body': 'Every night at 2am.'})

    def test_posting_is_rate_limited_and_muting_stops_it(self):
        for i in range(cm.POSTS_PER_HOUR):
            cm.create_post(self.actor(self.lamin), {'space': 'general', 'body': f'post number {i}'})
        with self.assertRaisesMessage(cm.CommunityError, 'a lot of posts'):
            cm.create_post(self.actor(self.lamin), {'space': 'general', 'body': 'one more'})
        q = self.ask()
        cm.moderate(self.actor(self.root, staff=True), 'mute', post=q, value='2')
        with self.assertRaisesMessage(cm.CommunityError, 'paused your posting'):
            cm.reply(self.actor(self.awa), q, {'body': 'hello'})

    def test_photos_are_reencoded(self):
        p = cm.create_post(self.actor(self.awa), {'space': 'wins', 'kind': 'win', 'body': 'New tower!'}, [jpeg(2400, 1200)])
        img = CommunityImage.objects.get(post=p)
        self.assertEqual((img.width, img.height, img.mime), (1600, 800, 'image/jpeg'))
        self.assertEqual(bytes(img.data)[:3], b'\xff\xd8\xff')
        with self.assertRaisesMessage(cm.CommunityError, 'not a photo'):
            cm.create_post(self.actor(self.awa), {'space': 'wins', 'body': 'x'}, [SimpleUploadedFile('a.png', b'not an image')])

    def test_text_is_safe_links_and_mentions(self):
        html = str(cm.render('<b>hi</b> see https://taptapnetwork.com @Lamin', ['Lamin']))
        self.assertIn('&lt;b&gt;hi&lt;/b&gt;', html)
        self.assertIn('href="https://taptapnetwork.com"', html)
        self.assertIn('rel="nofollow noopener"', html)
        self.assertIn('<span class="cm-at">@Lamin</span>', html)
        self.assertEqual(cm.name_of(self.musa), 'Musa Hotspot Owner')         # never the email address


class Conversation(Base):
    def test_reply_answer_reactions_notices_and_points(self):
        q = self.ask()
        r1 = cm.reply(self.actor(self.lamin, self.lamin_b), q, {'body': 'Check the lease time, @Awa', 'mentions': [self.awa.pk]})
        n = CommunityNotice.objects.get(user=self.awa, kind='reply')
        self.assertIn('Lamin answered your question', n.text)
        self.assertFalse(CommunityNotice.objects.filter(user=self.awa, kind='mention').exists())   # told once
        self.assertEqual(cm.unread(self.awa), 1)
        r2 = cm.reply(self.actor(self.musa, self.musa_b), q, {'body': 'Same here', 'parent': str(r1.pk)})
        self.assertTrue(CommunityNotice.objects.filter(user=self.lamin, kind='reply', reply=r2).exists())   # an answer to Lamin's reply
        q.refresh_from_db()
        self.assertEqual(q.reply_count, 2)
        counts, mine = cm.react(self.actor(self.awa), '🙏', reply=r1)
        self.assertEqual((counts, mine), ({'🙏': 1}, '🙏'))
        counts, mine = cm.react(self.actor(self.awa), '❤️', reply=r1)                 # another emoji replaces it
        self.assertEqual((counts, mine), ({'❤️': 1}, '❤️'))
        counts, mine = cm.react(self.actor(self.awa), '❤️', reply=r1)                 # same again: gone
        self.assertEqual((counts, mine), ({}, ''))
        cm.react(self.actor(self.awa), '👍', reply=r1)
        self.assertEqual(CommunityReaction.objects.filter(reply=r1).count(), 1)
        lamin = CommunityMember.objects.get(user=self.lamin)
        self.assertEqual(lamin.points, cm.POINTS['reply'] + cm.POINTS['reaction'])
        with self.assertRaisesMessage(cm.CommunityError, 'Only the person who asked'):
            cm.accept(self.actor(self.musa), q, r1)
        cm.accept(self.actor(self.awa), q, r1)
        q.refresh_from_db()
        self.assertEqual(q.answer, r1)
        lamin.refresh_from_db()
        self.assertEqual((lamin.solved, lamin.points), (1, cm.POINTS['reply'] + cm.POINTS['reaction'] + cm.POINTS['answer']))
        self.assertTrue(CommunityNotice.objects.filter(user=self.lamin, kind='answer').exists())
        cm.accept(self.actor(self.awa), q, r1)                                         # again: undone
        lamin.refresh_from_db()
        self.assertEqual(lamin.solved, 0)
        top = cm.top_helpers()
        self.assertEqual(top[0]['name'], 'Lamin')

    def test_poll_and_idea(self):
        poll = cm.create_post(self.actor(self.lamin), {'space': 'general', 'kind': 'poll', 'title': 'Best router?', 'options': ['hAP', 'hEX']})
        res = cm.vote(self.actor(self.awa), poll, 1)
        self.assertEqual([(r['n'], r['mine']) for r in res['rows']], [(0, False), (1, True)])
        res = cm.vote(self.actor(self.awa), poll, 0)                                  # change of mind
        self.assertEqual(res['total'], 1)
        idea = cm.create_post(self.actor(self.awa), {'space': 'ideas', 'kind': 'idea', 'title': 'Print vouchers from the phone'})
        self.assertEqual(idea.idea_status, 'review')
        cm.react(self.actor(self.lamin), '👍', post=idea)
        cm.set_idea(self.actor(self.root, staff=True), idea, 'planned')
        self.assertTrue(CommunityNotice.objects.filter(user=self.lamin, kind='idea').exists())
        self.assertEqual(CommunityMember.objects.get(user=self.awa).points, cm.POINTS['post'] + cm.POINTS['reaction'] + cm.POINTS['idea'])
        with self.assertRaisesMessage(cm.CommunityError, 'TapTap sets'):
            cm.set_idea(self.actor(self.awa), idea, 'done')

    def test_three_reports_hide_until_staff_looks(self):
        p = cm.create_post(self.actor(self.musa), {'space': 'general', 'body': 'Buy cheap followers here'})
        for u in (self.awa, self.lamin):
            cm.report(self.actor(u), 'spam', post=p)
        p.refresh_from_db()
        self.assertFalse(p.hidden)
        cm.report(self.actor(self.root), 'spam', post=p)
        p.refresh_from_db()
        self.assertTrue(p.hidden)
        rows, _, _ = cm.feed(self.lamin, 'new')
        self.assertNotIn(p, rows)
        rows, _, _ = cm.feed(self.musa, 'new')
        self.assertIn(p, rows)                                     # the author still sees it (marked hidden)
        cm.moderate(self.actor(self.root, staff=True), 'keep', post=p)
        p.refresh_from_db()
        self.assertFalse(p.hidden)
        self.assertFalse(CommunityReport.objects.filter(resolved_at__isnull=True).exists())

    def test_feed_tabs(self):
        q = self.ask()
        talk = cm.create_post(self.actor(self.lamin), {'space': 'general', 'body': 'Good morning owners'})
        for u in (self.awa, self.musa):
            cm.reply(self.actor(u), talk, {'body': 'Morning!'})
        rows, more, pinned = cm.feed(self.musa, 'hot')
        self.assertEqual(rows[0], talk)
        self.assertEqual(cm.feed(self.musa, 'unanswered')[0], [q])
        self.assertEqual(set(cm.feed(self.musa, 'following')[0]), {talk})
        self.assertEqual(cm.feed(self.musa, 'new', q='hAP')[0], [q])
        self.assertEqual(cm.feed(self.musa, 'new', space=self.general)[0], [talk])
        cards = cm.cards([q, talk], self.musa)
        self.assertEqual(cards[0]['author']['name'], 'Awa')
        self.assertEqual(cards[0]['business'], 'Awa Wi-Fi')


class Pages(Base):
    def test_feed_post_reply_and_actions_over_the_web(self):
        self.client.force_login(self.awa)
        r = self.client.get(reverse('community'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Welcome to the TapTap Community')
        self.assertContains(r, 'MikroTik &amp; routers')
        r = self.client.post(reverse('community'), {'space': 'routers', 'kind': 'question', 'title': 'Which channel width for 2.4 GHz?',
                                                    'body': 'Crowded area'})
        q = CommunityPost.objects.get()
        self.assertRedirects(r, reverse('community_post', args=[q.pk]))
        self.client.force_login(self.lamin)
        r = self.client.post(reverse('community_post', args=[q.pk]), {'body': '20 MHz, channel 1, 6 or 11'})
        rep = CommunityReply.objects.get()
        self.assertRedirects(r, reverse('community_post', args=[q.pk]) + f'#r{rep.pk}', fetch_redirect_response=False)
        page = self.client.get(reverse('community_post', args=[q.pk]))
        self.assertContains(page, '20 MHz, channel 1, 6 or 11')
        d = self.client.post(reverse('community_act'), {'action': 'react', 'emoji': '🎉', 'post': q.pk}).json()
        self.assertEqual(d['counts'], {'🎉': 1})
        self.assertEqual(self.client.post(reverse('community_act'), {'action': 'answer', 'post': q.pk, 'reply': rep.pk}).status_code, 400)
        self.client.force_login(self.awa)
        self.assertEqual(cm.unread(self.awa), 2)                                       # the reply and the 🎉
        notices = self.client.get(reverse('community_notices'))
        self.assertContains(notices, 'Lamin answered your question')
        self.client.get(reverse('community_post', args=[q.pk]))                      # opening the post reads its notices
        self.assertEqual(cm.unread(self.awa), 0)
        self.assertTrue(self.client.post(reverse('community_act'), {'action': 'answer', 'post': q.pk, 'reply': rep.pk}).json()['ok'])
        self.assertContains(self.client.get(reverse('community_post', args=[q.pk])), 'The answer')
        self.assertEqual(self.client.get(reverse('community_people') + f'?post={q.pk}&q=lam').json()['people'][0]['name'], 'Lamin')
        self.assertEqual(self.client.get(reverse('community_similar') + '?q=channel width').json()['rows'][0]['id'], q.pk)
        self.assertEqual(self.client.get(reverse('community_member', args=[self.lamin.pk])).status_code, 200)
        dash = self.client.get(reverse('dashboard'))
        self.assertContains(dash, 'TapTap Community')
        self.assertContains(dash, '/community/')

    def test_photo_post_and_image(self):
        self.client.force_login(self.awa)
        self.client.post(reverse('community'), {'space': 'wins', 'kind': 'win', 'body': 'Look!', 'photos': [jpeg(), jpeg()]})
        img = CommunityImage.objects.first()
        r = self.client.get(reverse('community_image', args=[img.pk]))
        self.assertEqual((r.status_code, r['Content-Type']), (200, 'image/jpeg'))
        self.assertEqual(self.client.get(reverse('community_image', args=[img.pk]), HTTP_IF_NONE_MATCH=r['ETag']).status_code, 304)

    def test_staff_without_business_and_reports_tab(self):
        p = cm.create_post(self.actor(self.musa), {'space': 'general', 'body': 'spam spam'})
        cm.report(self.actor(self.awa), 'spam', post=p)
        self.client.force_login(self.root)
        r = self.client.get(reverse('community') + '?tab=reports')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'spam spam')
        d = self.client.post(reverse('community_act'), {'action': 'hide', 'post': p.pk, 'value': 'Selling'}).json()
        self.assertTrue(d['ok'])
        self.assertTrue(CommunityNotice.objects.filter(user=self.musa, kind='mod').exists())
        self.client.force_login(self.lamin)
        self.assertEqual(self.client.post(reverse('community_act'), {'action': 'hide', 'post': p.pk}).status_code, 400)

    def test_partner_accounts_and_team_members_can_join(self):
        from core.models_team import TeamMember
        u = User.objects.create_user('agent@x.gm', 'agent@x.gm', 'pw-123456', first_name='Ebou')
        Business.objects.create(user=u, business_name='Ebou Agent', owner_name='Ebou', phone='7', account_kind='agent',
                                trial_ends_at=timezone.now() + timedelta(days=30))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse('community')).status_code, 200)
        self.client.post(reverse('community'), {'space': 'market', 'body': 'Looking for an owner in Brikama'})
        self.assertEqual(CommunityPost.objects.get().role, 'Agent')
        staff = User.objects.create_user('seller@x.gm', 'seller@x.gm', 'pw-123456', first_name='Isatou')
        TeamMember.objects.create(business=self.awa_b, user=staff, role='voucher_creator', is_active=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse('community')).status_code, 200)


class Weekly(Base):
    def test_monday_nudge_once(self):
        from core.models_mobile import MobileDevice
        for i in range(3):
            cm.create_post(self.actor(self.lamin), {'space': 'general', 'body': f'post {i}'})
        MobileDevice.objects.create(user=self.awa, token_hash='h1', session_key='s1', push_token='tok', name='Phone')
        CommunityMember.objects.create(user=self.awa, last_seen_at=timezone.now() - timedelta(days=5))
        from datetime import datetime
        monday = timezone.make_aware(datetime(2026, 12, 7, 10, 30))
        with mock.patch('core.community._push') as push:
            self.assertEqual(cm.tick(monday), 1)
            self.assertEqual(cm.tick(monday), 0)
        self.assertIn('3 new posts this week', push.call_args[0][1])


class Phone(Base):
    def test_feed_post_reply_react_over_the_phone_api(self):
        self.client.force_login(self.lamin)
        r = self.client.post('/api/mobile/v1/community/', json.dumps({'space': 'routers', 'kind': 'question', 'title': 'Link keeps going offline',
                                                                     'body': 'hAP ac2 on ROS 7.15'}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        pid = r.json()['id']
        d = self.client.get('/api/mobile/v1/community/?tab=new').json()
        self.assertEqual(d['posts'][0]['title'], 'Link keeps going offline')
        self.assertEqual(d['posts'][0]['author']['name'], 'Lamin')
        self.assertTrue(any(s['slug'] == 'routers' for s in d['spaces']))
        self.client.force_login(self.awa)
        r = self.client.post(f'/api/mobile/v1/community/{pid}/', {'action': 'reply', 'body': 'Update to 7.16', 'photo': jpeg()})
        self.assertEqual(r.status_code, 200, r.content)
        rid = r.json()['id']
        self.assertTrue(CommunityImage.objects.filter(reply_id=rid).exists())
        d = self.client.post(f'/api/mobile/v1/community/{pid}/', json.dumps({'action': 'react', 'emoji': '👍'}), content_type='application/json').json()
        self.assertEqual(d['reactions'], {'👍': 1})
        self.client.force_login(self.lamin)
        n = self.client.get('/api/mobile/v1/community/notices/').json()
        self.assertEqual(n['unread'], 2)
        detail = self.client.get(f'/api/mobile/v1/community/{pid}/').json()
        self.assertEqual(detail['replies'][0]['body'], 'Update to 7.16')
        self.assertTrue(detail['can']['answer'])
        self.assertEqual(self.client.get('/api/mobile/v1/community/notices/').json()['unread'], 0)   # opening read them
        d = self.client.post(f'/api/mobile/v1/community/{pid}/', json.dumps({'action': 'answer', 'reply': rid}), content_type='application/json').json()
        self.assertEqual(d['answer'], rid)
        self.assertEqual(self.client.post('/api/mobile/v1/community/', json.dumps({'space': 'news', 'title': 'x', 'body': 'y'}),
                                          content_type='application/json').status_code, 400)


class PhoneMore(Base):
    def test_home_block_similar_and_profile(self):
        cm.create_post(self.actor(self.root, staff=True, role='TapTap team'), {'space': 'news', 'title': 'TapTap 1.12 is out', 'body': 'x'})
        q = self.ask()
        cm.reply(self.actor(self.lamin), q, {'body': 'Lease time'})
        cache.delete('tt:cm:teaser')
        self.client.force_login(self.awa)
        home = self.client.get('/api/mobile/v1/home/').json()
        self.assertEqual(home['community']['news']['title'], 'TapTap 1.12 is out')
        self.assertEqual(home['community']['unread'], 1)
        self.assertEqual(home['community']['hot'][0]['id'], q.pk)
        rows = self.client.get('/api/mobile/v1/community/similar/?q=drop users night').json()['rows']
        self.assertEqual(rows[0]['id'], q.pk)
        me = self.client.get(f'/api/mobile/v1/community/u/{self.awa.pk}/').json()
        self.assertEqual((me['me'], me['name'], me['recent'][0]['id']), (True, 'Awa', q.pk))
        self.assertTrue(me['settings']['notify_replies'])
        r = self.client.post(f'/api/mobile/v1/community/u/{self.awa.pk}/', json.dumps({'bio': 'Kotu, 3 hotspots', 'notify_replies': False}),
                             content_type='application/json').json()
        self.assertEqual((r['bio'], r['settings']['notify_replies']), ('Kotu, 3 hotspots', False))
        other = self.client.get(f'/api/mobile/v1/community/u/{self.lamin.pk}/').json()
        self.assertNotIn('settings', other)
        self.assertEqual(self.client.post(f'/api/mobile/v1/community/u/{self.lamin.pk}/', json.dumps({'bio': 'x'}),
                                          content_type='application/json').status_code, 403)
        feed = self.client.get('/api/mobile/v1/community/').json()
        self.assertEqual(feed['me']['id'], self.awa.pk)

    def test_several_photos_from_the_phone(self):
        self.client.force_login(self.awa)
        r = self.client.post('/api/mobile/v1/community/', {'space': 'wins', 'kind': 'win', 'body': 'New mast', 'photos': [jpeg(), jpeg(), jpeg()]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(CommunityImage.objects.filter(post_id=r.json()['id']).count(), 3)
