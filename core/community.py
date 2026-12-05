"""TapTap Community — where Wi-Fi owners, agents, resellers, their teams and TapTap meet.

Spaces (TapTap news, MikroTik & routers, Selling & growth, Market & partners, Wave & payments, Ideas, Wins…), posts of
a few kinds (post, question, tip, poll, idea, win; announcements by TapTap), replies that can answer a reply, reactions,
@mentions, photos, polls, a chosen answer for questions, idea votes with a status TapTap sets, follows and notices
(also pushed to the phone), points → levels and badges, a monthly "top helpers" board and a weekly nudge for people
who have not been by in a while.

Everyone signed in to TapTap can take part (the person, not the business: one profile even with several businesses).
TapTap staff (superusers and support agents) post news, pin, lock, hide, move, mute and look at reports. Three reports
from different people hide a post or reply until TapTap looks at it.

Light: a feed page is a handful of queries (cards are enriched in bulk); counters are kept on the rows; the unread
count is cached per person; heavy lists (top helpers) are cached for minutes.
"""
from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone
from django.utils.html import escape, urlize
from django.utils.safestring import mark_safe

logger = logging.getLogger('taptap.community')

LEVELS = [(0, 'Newcomer', '🌱'), (25, 'Regular', '⭐'), (100, 'Helper', '🤝'), (300, 'Expert', '🧠'), (800, 'Legend', '🏆')]
EMOJIS = ['👍', '❤️', '🎉', '😂', '🙏', '💡']
POINTS = {'post': 2, 'reply': 1, 'reaction': 2, 'answer': 15, 'idea': 10}
POSTS_PER_HOUR = 6
REPLIES_PER_HOUR = 40
REACTIONS_PER_MINUTE = 40
REPORTS_TO_HIDE = 3
MAX_IMAGES = 4
MAX_UPLOAD = 10 * 1024 * 1024
MAX_SIDE = 1600
MAX_PIXELS = 40_000_000
PER_PAGE = 20
FOUNDING_BEFORE = datetime(2027, 2, 1, tzinfo=dt_timezone.utc)   # joined in the first two months: Founding member
KIND_LABEL = dict([('post', 'Post'), ('question', 'Question'), ('tip', 'Tip'), ('poll', 'Poll'), ('idea', 'Idea'), ('win', 'Win'),
                   ('announce', 'TapTap news')])
KIND_ICON = {'post': 'bi-chat-square-text', 'question': 'bi-question-circle', 'tip': 'bi-lightbulb', 'poll': 'bi-bar-chart',
             'idea': 'bi-stars', 'win': 'bi-trophy', 'announce': 'bi-megaphone'}
NEEDS_TITLE = {'question', 'poll', 'idea', 'tip', 'announce'}
COLORS = ['#1769e0', '#0f766e', '#7c3aed', '#ea580c', '#0891b2', '#db2777', '#4f46e5', '#16a34a', '#b45309', '#be123c']
GONE = {'id': None, 'name': 'Former member', 'initials': '?', 'color': '#94a3b8', 'badges': [], 'staff': False, 'show_business': False,
        'bio': ''}


class CommunityError(ValueError):
    pass


# ═══════════════════════════ who is speaking ═══════════════════════════

@dataclass
class Actor:
    user: User
    business: object = None
    role: str = ''
    staff: bool = False


def is_staff(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    try:
        from .chat import is_agent
        return is_agent(user)
    except Exception:
        return False


def actor_of(request):
    """The person posting, the business they speak for right now and how they are shown (Owner, Agent, Admin…)."""
    user = request.user
    staff = is_staff(user)
    business = getattr(request, 'tt_business', None)
    role = 'TapTap team' if staff else ''
    if not role and business is not None:
        kind = getattr(business, 'account_kind', 'wifi') or 'wifi'
        if kind == 'agent':
            role = 'Agent'
        elif kind == 'reseller':
            role = 'Reseller'
        else:
            from .permissions import ROLES
            r = getattr(request, 'tt_role', None)
            role = 'Owner' if r == 'owner' else (ROLES[r][0] if r in ROLES else 'Team')
    return Actor(user=user, business=business, role=role, staff=staff)


def member(user):
    from .models_community import CommunityMember
    m, _ = CommunityMember.objects.get_or_create(user=user)
    return m


def name_of(user):
    """Never an email address: the full name, else the name of the business they own, else 'TapTap member'."""
    if user is None:
        return 'Someone'
    n = (user.get_full_name() or '').strip()
    if n:
        return n
    try:
        b = user.business                       # the business this person owns
        if b and (b.owner_name or '').strip():
            return b.owner_name.strip()
    except Exception:
        pass
    return 'TapTap member'


def initials(name):
    parts = [p for p in re.split(r'[\s._-]+', name or '') if p]
    return ((parts[0][0] + (parts[1][0] if len(parts) > 1 else '')) if parts else '?').upper()


def level(points):
    cur = LEVELS[0]
    nxt = None
    for i, lv in enumerate(LEVELS):
        if points >= lv[0]:
            cur = lv
            nxt = LEVELS[i + 1] if i + 1 < len(LEVELS) else None
    span = (nxt[0] - cur[0]) if nxt else 1
    pct = 100 if not nxt else max(0, min(100, round((points - cur[0]) * 100 / span)))
    return {'name': cur[1], 'emoji': cur[2], 'points': points, 'next': nxt[1] if nxt else '', 'next_at': nxt[0] if nxt else None,
            'to_next': (nxt[0] - points) if nxt else 0, 'pct': pct}


def _people(user_ids):
    """{user_id: person dict} for cards — names, initials, level, badges — in three queries."""
    from .models_community import CommunityMember
    ids = {i for i in user_ids if i}
    if not ids:
        return {}
    users = {u.pk: u for u in User.objects.filter(pk__in=ids).select_related('business', 'support_agent')}
    members = {m.user_id: m for m in CommunityMember.objects.filter(user_id__in=ids)}
    vetted = set()
    try:
        from .models_market import MarketSeller
        owners = {u.business.pk: u.pk for u in users.values() if getattr(u, 'business', None) is not None}
        vetted = {owners[b] for b in MarketSeller.objects.filter(business_id__in=list(owners), status='approved').values_list('business_id', flat=True)}
    except Exception:
        pass
    top = {p['id'] for p in top_helpers()[:3]}
    out = {}
    for uid, u in users.items():
        m = members.get(uid)
        pts = m.points if m else 0
        staff = u.is_superuser or bool(getattr(getattr(u, 'support_agent', None), 'active', False))
        badges = []
        if staff:
            badges.append(('TapTap team', 'staff'))
        if uid in vetted:
            badges.append(('Vetted seller', 'vetted'))
        if uid in top:
            badges.append(('Top helper', 'top'))
        if m and m.solved:
            badges.append((f'Solved {m.solved}', 'solver'))
        if m and m.joined_at and m.joined_at < FOUNDING_BEFORE:
            badges.append(('Founding member', 'founder'))
        name = name_of(u)
        out[uid] = {'id': uid, 'name': name, 'initials': initials(name), 'level': level(pts), 'badges': badges, 'staff': staff,
                    'color': COLORS[uid % len(COLORS)],
                    'show_business': m.show_business if m else True, 'bio': m.bio if m else ''}
    return out


# ═══════════════════════════ text ═══════════════════════════

def render(text, mention_names=()):
    """Safe HTML: escaped, links clickable (new tab, nofollow), line breaks, @mentions highlighted."""
    html = urlize(escape(text or ''), nofollow=True, autoescape=False)
    html = html.replace('<a ', '<a target="_blank" rel="nofollow noopener" ')
    for n in sorted({x for x in mention_names if x}, key=len, reverse=True):
        e = escape('@' + n)
        html = html.replace(e, f'<span class="cm-at">{e}</span>')
    return mark_safe(html.replace('\r\n', '\n').replace('\n', '<br>'))


def _mentions(text, ids, exclude=None):
    """The people mentioned: ids picked in the composer whose '@Name' is still in the text (at most 10)."""
    out = []
    for i in list(dict.fromkeys(int(x) for x in ids or [] if str(x).isdigit()))[:10]:
        u = User.objects.filter(pk=i, is_active=True).first()
        if u and u.pk != getattr(exclude, 'pk', None) and ('@' + name_of(u)) in (text or ''):
            out.append(u.pk)
    return out


def _clip(s, n):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + '…'


# ═══════════════════════════ limits and photos ═══════════════════════════

def _limit(key, most, seconds, what):
    k = f'tt:cm:lim:{key}'
    if cache.add(k, 1, seconds):
        return
    try:
        n = cache.incr(k)
    except ValueError:
        cache.set(k, 1, seconds)
        return
    if n > most:
        raise CommunityError(f'That is a lot of {what} in a short time — please wait a little and try again.')


def _check_muted(actor):
    m = member(actor.user)
    if m.muted_until and m.muted_until > timezone.now() and not actor.staff:
        raise CommunityError(f'TapTap paused your posting until {timezone.localtime(m.muted_until):%d %b %H:%M}. '
                             'You can still read and react.')
    return m


def photos(files):
    """Uploaded files → [(jpeg bytes, width, height)]: re-encoded, at most 1600 px, metadata gone. Refuses non-images."""
    from PIL import Image, ImageOps
    out = []
    for f in list(files or [])[:MAX_IMAGES]:
        if getattr(f, 'size', 0) > MAX_UPLOAD:
            raise CommunityError('A photo is larger than 10 MB.')
        raw = f.read()
        try:
            im = Image.open(io.BytesIO(raw))
            if im.width * im.height > MAX_PIXELS:
                raise CommunityError('That photo is too large.')
            im = ImageOps.exif_transpose(im)
            if im.mode not in ('RGB', 'L'):
                bg = Image.new('RGB', im.size, (255, 255, 255))
                bg.paste(im.convert('RGBA'), mask=im.convert('RGBA').split()[-1])
                im = bg
            im = im.convert('RGB')
            im.thumbnail((MAX_SIDE, MAX_SIDE))
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=82, optimize=True)
        except CommunityError:
            raise
        except Exception:
            raise CommunityError('One of the files is not a photo TapTap can read (JPEG, PNG, WebP or GIF).')
        out.append((buf.getvalue(), im.width, im.height))
    return out


def _store_photos(pics, user, post=None, reply=None):
    from .models_community import CommunityImage
    for i, (data, w, h) in enumerate(pics):
        CommunityImage.objects.create(post=post, reply=reply, uploader=user, data=data, width=w, height=h, size=len(data), position=i)


# ═══════════════════════════ posting ═══════════════════════════

def spaces(staff=False):
    from .models_community import CommunitySpace
    return list(CommunitySpace.objects.filter(active=True))


def create_post(actor, data, files=()):
    from .models_community import CommunityFollow, CommunityPost, CommunitySpace
    m = _check_muted(actor)
    space = CommunitySpace.objects.filter(slug=str(data.get('space') or ''), active=True).first()
    if space is None:
        raise CommunityError('Choose where to post.')
    kind = str(data.get('kind') or 'post')
    if kind not in KIND_LABEL:
        kind = 'post'
    if kind == 'announce' and not actor.staff:
        kind = 'post'
    if space.staff_only and not actor.staff:
        raise CommunityError(f'Only the TapTap team posts in {space.name} — reply to their posts, or choose another space.')
    if actor.staff and space.staff_only:
        kind = 'announce'
    title = _clip(str(data.get('title') or ''), 140)
    body = str(data.get('body') or '').strip()[:6000]
    if kind in NEEDS_TITLE and len(title) < 4:
        raise CommunityError({'question': 'Write your question in one line (the title).', 'poll': 'Write the poll question.',
                              'idea': 'Give your idea a short title.', 'tip': 'Give your tip a short title.',
                              'announce': 'Give the news a title.'}[kind])
    if not title and len(body) < 2 and not files:
        raise CommunityError('Write something first.')
    options = []
    if kind == 'poll':
        raw = data.get('options')
        raw = raw if isinstance(raw, list) else str(raw or '').splitlines()
        for o in raw:
            o = _clip(str(o), 80)
            if o and o.lower() not in {x.lower() for x in options}:
                options.append(o)
        if not 2 <= len(options) <= 6:
            raise CommunityError('A poll needs 2 to 6 different choices.')
    pics = photos(files)
    try:
        pin_days = max(0, min(30, int(data.get('pin_days', 7))))
    except (TypeError, ValueError):
        pin_days = 7
    if not actor.staff:
        _limit(f'post:{actor.user.pk}', POSTS_PER_HOUR, 3600, 'posts')
    dup = CommunityPost.objects.filter(author=actor.user, body=body, title=title, created_at__gte=timezone.now() - timedelta(minutes=10))
    if body and dup.exists():
        raise CommunityError('You posted exactly this a moment ago.')
    now = timezone.now()
    with transaction.atomic():
        post = CommunityPost.objects.create(
            space=space, author=actor.user, business=actor.business, role=actor.role[:40], kind=kind, title=title, body=body,
            options=options, mentions=_mentions(f'{title}\n{body}', data.get('mentions'), actor.user), last_activity_at=now,
            closes_at=(now + timedelta(days=max(1, min(30, int(data.get('days') or 7))))) if kind == 'poll' and str(data.get('days') or '7').isdigit() else None,
            pinned_until=(now + timedelta(days=pin_days)) if kind == 'announce' and pin_days > 0 else None,
            idea_status='review' if kind == 'idea' else '')
        _store_photos(pics, actor.user, post=post)
        CommunityFollow.objects.get_or_create(post=post, user=actor.user)
        type(m).objects.filter(pk=m.pk).update(posts=F('posts') + 1, points=F('points') + POINTS['post'])
    if post.mentions:
        notify(post.mentions, 'mention', post, actor=actor.user, text=f'{name_of(actor.user)} mentioned you in “{headline(post, 70)}”')
    if kind == 'announce':
        transaction.on_commit(lambda: _announce(post))
    return post


def headline(post, n=90):
    return _clip(post.title or post.body or 'a photo', n)


def edit_post(actor, post, data):
    if post.author_id != actor.user.pk and not actor.staff:
        raise CommunityError('Only the person who wrote it can change it.')
    title = _clip(str(data.get('title') or ''), 140)
    body = str(data.get('body') or '').strip()[:6000]
    if post.kind in NEEDS_TITLE and len(title) < 4:
        raise CommunityError('Keep a short title.')
    if not title and len(body) < 2 and not post.images.exists():
        raise CommunityError('Write something first.')
    post.title, post.body, post.edited_at = title, body, timezone.now()
    post.mentions = sorted(set(post.mentions or []) | set(_mentions(f'{title}\n{body}', data.get('mentions'), post.author)))
    post.save(update_fields=['title', 'body', 'edited_at', 'mentions'])
    return post


def delete_post(actor, post):
    if post.author_id != actor.user.pk and not actor.staff:
        raise CommunityError('Only the person who wrote it can delete it.')
    post.deleted_at = timezone.now()
    post.save(update_fields=['deleted_at'])
    if post.author_id:
        from .models_community import CommunityMember
        CommunityMember.objects.filter(user_id=post.author_id, posts__gt=0).update(posts=F('posts') - 1)


def reply(actor, post, data, files=()):
    from .models_community import CommunityFollow, CommunityReply
    m = _check_muted(actor)
    if post.deleted_at or (post.hidden and not actor.staff):
        raise CommunityError('This post is no longer here.')
    if post.locked and not actor.staff:
        raise CommunityError('This conversation is closed.')
    body = str(data.get('body') or '').strip()[:4000]
    pics = photos(list(files or [])[:1])
    if len(body) < 1 and not pics:
        raise CommunityError('Write your reply first.')
    if not actor.staff:
        _limit(f'reply:{actor.user.pk}', REPLIES_PER_HOUR, 3600, 'replies')
    parent = None
    pid = str(data.get('parent') or '')
    if pid.isdigit():
        parent = post.replies.filter(pk=int(pid), deleted_at__isnull=True).first()
    now = timezone.now()
    with transaction.atomic():
        r = CommunityReply.objects.create(post=post, author=actor.user, business=actor.business, role=actor.role[:40], parent=parent,
                                          body=body, mentions=_mentions(body, data.get('mentions'), actor.user))
        _store_photos(pics, actor.user, reply=r)
        type(post).objects.filter(pk=post.pk).update(reply_count=F('reply_count') + 1, last_activity_at=now)
        CommunityFollow.objects.get_or_create(post=post, user=actor.user)
        if post.author_id != actor.user.pk:
            type(m).objects.filter(pk=m.pk).update(replies=F('replies') + 1, points=F('points') + POINTS['reply'])
        else:
            type(m).objects.filter(pk=m.pk).update(replies=F('replies') + 1)
    who = name_of(actor.user)
    told = {actor.user.pk}
    if parent and parent.author_id and parent.author_id not in told:
        notify([parent.author_id], 'reply', post, r, actor.user, f'{who} answered your reply in “{headline(post, 60)}”')
        told.add(parent.author_id)
    if post.author_id and post.author_id not in told:
        notify([post.author_id], 'reply', post, r, actor.user,
               f'{who} {"answered your question" if post.kind == "question" else "replied to"} “{headline(post, 60)}”')
        told.add(post.author_id)
    mentioned = [u for u in r.mentions if u not in told]
    if mentioned:
        notify(mentioned, 'mention', post, r, actor.user, f'{who} mentioned you in “{headline(post, 60)}”')
        told |= set(mentioned)
    followers = [u for u in post.follows.values_list('user_id', flat=True) if u not in told]
    if followers:
        notify(followers, 'follow', post, r, actor.user, f'New replies in “{headline(post, 60)}”', push=False)
    return r


def edit_reply(actor, r, data):
    if r.author_id != actor.user.pk and not actor.staff:
        raise CommunityError('Only the person who wrote it can change it.')
    body = str(data.get('body') or '').strip()[:4000]
    if not body and not r.images.exists():
        raise CommunityError('Write something first.')
    r.body, r.edited_at = body, timezone.now()
    r.save(update_fields=['body', 'edited_at'])
    return r


def delete_reply(actor, r):
    if r.author_id != actor.user.pk and not actor.staff:
        raise CommunityError('Only the person who wrote it can delete it.')
    with transaction.atomic():
        r.deleted_at, r.body = timezone.now(), ''
        r.save(update_fields=['deleted_at', 'body'])
        type(r.post).objects.filter(pk=r.post_id, reply_count__gt=0).update(reply_count=F('reply_count') - 1)
        if r.post.answer_id == r.pk:
            type(r.post).objects.filter(pk=r.post_id).update(answer=None, answered_at=None)
        r.images.all().delete()


# ═══════════════════════════ reacting, voting, answering ═══════════════════════════

def react(actor, emoji, post=None, reply=None):
    """Toggle a reaction (another emoji replaces the old one). Returns (counts, mine)."""
    from .models_community import CommunityMember, CommunityReaction
    if emoji not in EMOJIS:
        raise CommunityError('Choose one of the reactions.')
    target = reply or post
    if target is None or target.deleted_at:
        raise CommunityError('This is no longer here.')
    _limit(f'react:{actor.user.pk}', REACTIONS_PER_MINUTE, 60, 'reactions')
    Model = type(target)
    filt = {'reply': reply} if reply else {'post': post, 'reply__isnull': True}
    with transaction.atomic():
        row = Model.objects.select_for_update().get(pk=target.pk)
        counts = dict(row.reactions or {})
        old = CommunityReaction.objects.filter(user=actor.user, **filt).first()
        mine = emoji
        gained = 0
        if old is not None:
            counts[old.emoji] = max(0, int(counts.get(old.emoji, 0)) - 1)
            if old.emoji == emoji:
                old.delete()
                mine = ''
                gained = -1
            else:
                old.emoji = emoji
                old.save(update_fields=['emoji'])
                counts[emoji] = int(counts.get(emoji, 0)) + 1
        else:
            try:
                with transaction.atomic():
                    CommunityReaction.objects.create(user=actor.user, post=post if not reply else None, reply=reply, emoji=emoji)
            except IntegrityError:
                raise CommunityError('Tap again in a moment.')
            counts[emoji] = int(counts.get(emoji, 0)) + 1
            gained = 1
        counts = {k: v for k, v in counts.items() if v > 0}
        row.reactions, row.reaction_count = counts, sum(counts.values())
        row.save(update_fields=['reactions', 'reaction_count'])
        author = row.author_id
        if gained and author and author != actor.user.pk:
            CommunityMember.objects.get_or_create(user_id=author)
            CommunityMember.objects.filter(user_id=author).update(points=F('points') + gained * POINTS['reaction'],
                                                                  reactions_got=F('reactions_got') + gained)
    if gained > 0 and author and author != actor.user.pk:
        p = reply.post if reply else post
        notify([author], 'react', p, reply, actor.user,
               f'{name_of(actor.user)} reacted {emoji} to your {"reply" if reply else "post"} “{headline(p, 50)}”', push=False)
    return counts, mine


def vote(actor, post, option):
    from .models_community import CommunityVote
    if post.kind != 'poll' or post.deleted_at:
        raise CommunityError('This is not a poll.')
    if post.closes_at and post.closes_at <= timezone.now():
        raise CommunityError('This poll has closed.')
    try:
        option = int(option)
    except (TypeError, ValueError):
        option = -1
    if not 0 <= option < len(post.options or []):
        raise CommunityError('Choose one of the answers.')
    CommunityVote.objects.update_or_create(post=post, user=actor.user, defaults={'option': option})
    type(post).objects.filter(pk=post.pk).update(last_activity_at=timezone.now())
    return poll_result(post, actor.user)


def poll_result(post, user=None, counts=None, mine=None):
    from .models_community import CommunityVote
    if counts is None:
        counts = dict(CommunityVote.objects.filter(post=post).values_list('option').annotate(n=Count('id')))
    if mine is None and user is not None:
        mine = CommunityVote.objects.filter(post=post, user=user).values_list('option', flat=True).first()
    total = sum(counts.values())
    closed = bool(post.closes_at and post.closes_at <= timezone.now())
    rows = [{'i': i, 'text': t, 'n': counts.get(i, 0), 'pct': round(counts.get(i, 0) * 100 / total) if total else 0, 'mine': mine == i}
            for i, t in enumerate(post.options or [])]
    best = max((r['n'] for r in rows), default=0)
    for r in rows:
        r['lead'] = bool(best and r['n'] == best)
    return {'rows': rows, 'total': total, 'voted': mine is not None, 'closed': closed, 'closes_at': post.closes_at}


def accept(actor, post, r):
    """The person who asked (or TapTap) marks the reply that solved it. Choosing again moves the mark."""
    from .models_community import CommunityMember
    if post.kind != 'question':
        raise CommunityError('Only questions have an answer.')
    if post.author_id != actor.user.pk and not actor.staff:
        raise CommunityError('Only the person who asked can choose the answer.')
    if r is not None and r.post_id != post.pk:
        raise CommunityError('That reply is not in this conversation.')
    old = post.answer
    with transaction.atomic():
        if old is not None and old.author_id and old.author_id != post.author_id:
            CommunityMember.objects.filter(user_id=old.author_id).update(points=F('points') - POINTS['answer'], solved=F('solved') - 1)
        if r is None or (old is not None and old.pk == r.pk):
            post.answer, post.answered_at = None, None
        else:
            post.answer, post.answered_at = r, timezone.now()
            if r.author_id and r.author_id != post.author_id:
                CommunityMember.objects.get_or_create(user_id=r.author_id)
                CommunityMember.objects.filter(user_id=r.author_id).update(points=F('points') + POINTS['answer'], solved=F('solved') + 1)
        post.save(update_fields=['answer', 'answered_at'])
    if post.answer_id and r.author_id and r.author_id != actor.user.pk:
        notify([r.author_id], 'answer', post, r, actor.user, f'✅ Your reply solved “{headline(post, 60)}” — +{POINTS["answer"]} points')
    cache.delete('tt:cm:top')
    return post


def follow(actor, post, on=True):
    from .models_community import CommunityFollow
    if on:
        CommunityFollow.objects.get_or_create(post=post, user=actor.user)
    else:
        CommunityFollow.objects.filter(post=post, user=actor.user).delete()
    return on


def set_idea(actor, post, status):
    from .models_community import CommunityMember, CommunityPost
    if not actor.staff:
        raise CommunityError('TapTap sets the status of ideas.')
    if post.kind != 'idea' or status not in dict(CommunityPost.IDEA):
        raise CommunityError('Not an idea status.')
    first_yes = status in ('planned', 'doing', 'done') and post.idea_status not in ('planned', 'doing', 'done')
    post.idea_status = status
    post.save(update_fields=['idea_status'])
    label = dict(CommunityPost.IDEA)[status]
    if first_yes and post.author_id:
        CommunityMember.objects.get_or_create(user_id=post.author_id)
        CommunityMember.objects.filter(user_id=post.author_id).update(points=F('points') + POINTS['idea'])
    people = set(post.follows.values_list('user_id', flat=True)) | set(post.reaction_rows.values_list('user_id', flat=True))
    if post.author_id:
        people.add(post.author_id)
    notify(people, 'idea', post, actor=actor.user, text=f'💡 “{headline(post, 60)}” is now: {label}')
    return post


# ═══════════════════════════ notices and the phone ═══════════════════════════

def _unread_key(uid):
    return f'tt:cm:unread:{uid}'


def unread(user):
    from .models_community import CommunityNotice
    if not user or not user.is_authenticated:
        return 0
    k = _unread_key(user.pk)
    n = cache.get(k)
    if n is None:
        n = CommunityNotice.objects.filter(user=user, read_at__isnull=True).count()
        cache.set(k, n, 120)
    return n


GROUPED = ('react', 'follow')       # one unread line per post ("… and 3 more"), not one per event
PUSHED = ('reply', 'mention', 'answer', 'idea', 'mod')


def notify(user_ids, kind, post, reply=None, actor=None, text='', push=True):
    from .models_community import CommunityMember, CommunityNotice
    ids = {int(u) for u in user_ids if u} - ({actor.pk} if actor is not None else set())
    if not ids:
        return 0
    now = timezone.now()
    made = []
    for uid in ids:
        if kind in GROUPED:
            n = CommunityNotice.objects.filter(user_id=uid, kind=kind, post=post, read_at__isnull=True).first()
            if n is not None:
                more = n.count
                CommunityNotice.objects.filter(pk=n.pk).update(count=F('count') + 1, created_at=now, actor=actor, reply=reply,
                                                               text=(text + f' (+{more} more)' if kind == 'react' else text)[:200])
                continue
        made.append(CommunityNotice(user_id=uid, kind=kind, post=post, reply=reply, actor=actor, text=text[:200]))
    if made:
        CommunityNotice.objects.bulk_create(made)
    for uid in ids:
        cache.delete(_unread_key(uid))
    if push and kind in PUSHED:
        quiet = set(CommunityMember.objects.filter(user_id__in=ids, notify_replies=False).values_list('user_id', flat=True))
        _push([u for u in ids if u not in quiet], text, post, reply)
    return len(ids)


def _push(user_ids, text, post, reply=None, title=None):
    if not user_ids:
        return
    try:
        from . import mobile_push as mp
        if not mp.configured():
            return
        msg = mp._shown('community', title or 'TapTap Community', text, {'type': 'community', 'post': post.pk if post else '',
                                                                          'reply': reply.pk if reply else ''},
                        tag=f'community-{post.pk if post else 0}', thread='community')
        transaction.on_commit(lambda: mp.send(list(user_ids), msg, kind='community'))
    except Exception:
        logger.exception('community push')


def _announce(post):
    """TapTap news: a push to every phone whose owner did not switch it off (no notice rows: the feed pins it)."""
    try:
        from .models_community import CommunityMember
        from .models_mobile import MobileDevice
        ids = set(MobileDevice.objects.filter(revoked_at__isnull=True).exclude(push_token='').values_list('user_id', flat=True).distinct())
        ids -= set(CommunityMember.objects.filter(notify_announce=False).values_list('user_id', flat=True))
        ids.discard(post.author_id)
        if ids:
            from . import mobile_push as mp
            if mp.configured():
                mp.send(list(ids), mp._shown('community', '📣 TapTap news', headline(post, 150),
                                             {'type': 'community', 'post': post.pk}, tag=f'community-{post.pk}', thread='community'),
                        kind='community')
    except Exception:
        logger.exception('announce push')


def read_notices(user, post=None):
    from .models_community import CommunityNotice
    qs = CommunityNotice.objects.filter(user=user, read_at__isnull=True)
    if post is not None:
        qs = qs.filter(post=post)
    n = qs.update(read_at=timezone.now())
    if n:
        cache.delete(_unread_key(user.pk))
    return n


def notices(user, limit=40):
    from .models_community import CommunityNotice
    rows = list(CommunityNotice.objects.filter(user=user).select_related('post', 'actor')[:limit])
    people = _people({n.actor_id for n in rows})
    return [{'n': n, 'actor': people.get(n.actor_id)} for n in rows]


# ═══════════════════════════ reading ═══════════════════════════

def visible(user, staff=False):
    from .models_community import CommunityPost
    qs = CommunityPost.objects.filter(deleted_at__isnull=True, space__active=True)
    if not staff:
        qs = qs.filter(Q(hidden=False) | Q(author=user))
    return qs


def _hot(p, now):
    age = (now - p.created_at).total_seconds() / 3600
    quiet = (now - p.last_activity_at).total_seconds() / 3600
    weight = 1 + p.reaction_count + 2 * p.reply_count + (3 if p.kind in ('question', 'poll') and p.reply_count == 0 else 0)
    return weight / ((0.5 * age + 0.5 * quiet + 2) ** 1.35)


def feed(user, tab='hot', space=None, q='', page=1, staff=False, author=None):
    """(posts, has_more, pinned) — posts as Post rows, for cards()."""
    now = timezone.now()
    qs = visible(user, staff).select_related('space', 'author', 'business')
    if space is not None:
        qs = qs.filter(space=space)
    if author is not None:
        qs = qs.filter(author=author)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(body__icontains=q))
    pinned = []
    if page == 1 and not q and author is None and tab in ('hot', 'new'):
        pinned = list(qs.filter(pinned_until__gt=now).order_by('-created_at')[:3])
    skip = {p.pk for p in pinned}
    page = max(1, int(page or 1))
    lo, hi = (page - 1) * PER_PAGE, page * PER_PAGE
    if tab == 'hot':
        pool = [p for p in qs.filter(last_activity_at__gte=now - timedelta(days=45)).order_by('-last_activity_at')[:400] if p.pk not in skip]
        pool.sort(key=lambda p: _hot(p, now), reverse=True)
        if len(pool) < hi:                                  # a quiet community: older posts after the lively ones
            seen = {p.pk for p in pool} | skip
            pool += [p for p in qs.exclude(pk__in=seen).order_by('-last_activity_at')[:hi - len(pool) + 1]]
        rows = pool[lo:hi + 1]
    else:
        if tab == 'unanswered':
            qs = qs.filter(kind='question', answer__isnull=True).order_by('reply_count', '-created_at')
        elif tab == 'following':
            qs = qs.filter(follows__user=user).order_by('-last_activity_at')
        elif tab == 'ideas':
            qs = qs.filter(kind='idea').order_by('-reaction_count', '-created_at')
        elif tab == 'mine':
            qs = qs.filter(Q(author=user) | Q(replies__author=user)).distinct().order_by('-last_activity_at')
        else:
            qs = qs.order_by('-created_at')
        rows = list(qs.exclude(pk__in=skip)[lo:hi + 1])
    return rows[:PER_PAGE], len(rows) > PER_PAGE, pinned


def cards(posts, user):
    """Everything a list of posts shows, in bulk: author, level, badges, my reaction, poll, first photos."""
    from .models_community import CommunityFollow, CommunityImage, CommunityReaction, CommunityVote
    posts = list(posts)
    if not posts:
        return []
    ids = [p.pk for p in posts]
    people = _people({p.author_id for p in posts})
    mine = dict(CommunityReaction.objects.filter(user=user, post_id__in=ids, reply__isnull=True).values_list('post_id', 'emoji'))
    follows = set(CommunityFollow.objects.filter(user=user, post_id__in=ids).values_list('post_id', flat=True))
    imgs = {}
    for pid, iid, w, h in CommunityImage.objects.filter(post_id__in=ids).values_list('post_id', 'pk', 'width', 'height').order_by('position', 'pk'):
        imgs.setdefault(pid, []).append({'id': iid, 'w': w, 'h': h})
    polls = [p.pk for p in posts if p.kind == 'poll']
    pc, pm = {}, {}
    if polls:
        for pid, opt, n in CommunityVote.objects.filter(post_id__in=polls).values_list('post_id', 'option').annotate(n=Count('id')):
            pc.setdefault(pid, {})[opt] = n
        pm = dict(CommunityVote.objects.filter(post_id__in=polls, user=user).values_list('post_id', 'option'))
    now = timezone.now()
    out = []
    for p in posts:
        a = people.get(p.author_id) or {**GONE, 'level': level(0)}
        out.append({
            'p': p, 'author': a, 'business': p.business.business_name if p.business_id and a.get('show_business') else '',
            'kind_label': KIND_LABEL.get(p.kind, 'Post'), 'icon': KIND_ICON.get(p.kind, 'bi-chat'),
            'mine': mine.get(p.pk, ''), 'following': p.pk in follows, 'images': imgs.get(p.pk, [])[:MAX_IMAGES],
            'votes': int((p.reactions or {}).get('👍', 0)),
            'reactions': sorted((p.reactions or {}).items(), key=lambda kv: -kv[1]),
            'poll': poll_result(p, counts=pc.get(p.pk, {}), mine=pm.get(p.pk)) if p.kind == 'poll' else None,
            'pinned': bool(p.pinned_until and p.pinned_until > now), 'solved': bool(p.answer_id),
            'html': render(p.body, [people[u]['name'] for u in (p.mentions or []) if u in people] if p.mentions else ()),
            'mention_names': [], 'is_new': False,
        })
    if any(p.mentions for p in posts):            # names of the people mentioned (another bulk read)
        more = _people({u for p in posts for u in (p.mentions or [])})
        for c in out:
            if c['p'].mentions:
                names = [more[u]['name'] for u in c['p'].mentions if u in more]
                c['html'] = render(c['p'].body, names)
    return out


def thread(post, user, staff=False):
    """The replies of a post, ready to show (author, level, badges, my reaction, quoted reply, photo)."""
    from .models_community import CommunityImage, CommunityReaction
    rows = list(post.replies.filter(deleted_at__isnull=True).select_related('business'))
    if not staff:
        rows = [r for r in rows if not r.hidden or r.author_id == user.pk]
    ids = [r.pk for r in rows]
    people = _people({r.author_id for r in rows} | {u for r in rows for u in (r.mentions or [])})
    mine = dict(CommunityReaction.objects.filter(user=user, reply_id__in=ids).values_list('reply_id', 'emoji'))
    imgs = {}
    for rid, iid, w, h in CommunityImage.objects.filter(reply_id__in=ids).values_list('reply_id', 'pk', 'width', 'height'):
        imgs.setdefault(rid, []).append({'id': iid, 'w': w, 'h': h})
    by = {r.pk: r for r in rows}
    out = []
    for r in rows:
        a = people.get(r.author_id) or {**GONE, 'level': level(0)}
        par = by.get(r.parent_id)
        out.append({'r': r, 'author': a, 'business': r.business.business_name if r.business_id and a.get('show_business') else '',
                    'mine': mine.get(r.pk, ''), 'images': imgs.get(r.pk, []),
                    'reactions': sorted((r.reactions or {}).items(), key=lambda kv: -kv[1]),
                    'html': render(r.body, [people[u]['name'] for u in (r.mentions or []) if u in people]),
                    'parent': {'id': par.pk, 'name': (people.get(par.author_id) or {}).get('name', 'Someone'), 'text': _clip(par.body, 120)} if par else None,
                    'answer': post.answer_id == r.pk})
    return out


def open_post(post, user):
    """Someone opened a post: count the view (once an hour per person), their notices about it are read."""
    if cache.add(f'tt:cm:view:{post.pk}:{user.pk}', 1, 3600):
        type(post).objects.filter(pk=post.pk).update(view_count=F('view_count') + 1)
    read_notices(user, post)


def seen(user):
    """The person came by: remember when (for 'new since your last visit' and the weekly nudge)."""
    from .models_community import CommunityMember
    m = member(user)
    prev = m.last_seen_at
    if not prev or timezone.now() - prev > timedelta(minutes=10):
        CommunityMember.objects.filter(pk=m.pk).update(last_seen_at=timezone.now())
    return m, prev


def people_search(q, post=None, limit=8):
    """@mention suggestions: people in this conversation first, then community members by name."""
    from .models_community import CommunityMember
    ids = []
    if post is not None:
        ids = [post.author_id] + list(post.replies.values_list('author_id', flat=True).distinct()[:50])
    ids = [i for i in dict.fromkeys(ids) if i]
    q = (q or '').strip()
    found = []
    if q:
        found = list(CommunityMember.objects.filter(Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q)
                                                    | Q(user__business__owner_name__icontains=q))
                     .values_list('user_id', flat=True)[:limit * 2])
    people = _people(ids + found)
    rows = [people[i] for i in ids + found if i in people]
    if q:
        rows = [p for p in rows if q.lower() in p['name'].lower()]
    seen_ids, out = set(), []
    for p in rows:
        if p['id'] not in seen_ids and p['name'] != 'TapTap member':
            seen_ids.add(p['id'])
            out.append({'id': p['id'], 'name': p['name'], 'initials': p['initials'], 'level': p['level']['emoji']})
    return out[:limit]


def similar(q, limit=5):
    """Questions already asked that look like this title (shown while typing a question)."""
    words = [w for w in re.findall(r'[\w-]{4,}', (q or '').lower())][:6]
    if not words:
        return []
    from .models_community import CommunityPost
    cond = Q()
    for w in words:
        cond |= Q(title__icontains=w)
    rows = list(CommunityPost.objects.filter(cond, deleted_at__isnull=True, hidden=False).order_by('-reply_count', '-created_at')[:30])
    rows.sort(key=lambda p: -sum(1 for w in words if w in p.title.lower()))
    return [{'id': p.pk, 'title': p.title, 'replies': p.reply_count, 'solved': bool(p.answer_id)} for p in rows[:limit]]


def top_helpers(days=30, n=8):
    """The most helpful people of the last 30 days: replies 1, reactions received 2, chosen answers 15 (cached 10 min)."""
    hit = cache.get('tt:cm:top')
    if hit is not None:
        return hit
    from .models_community import CommunityPost, CommunityReaction, CommunityReply
    since = timezone.now() - timedelta(days=days)
    score = {}
    for uid, k in CommunityReply.objects.filter(created_at__gte=since, deleted_at__isnull=True, hidden=False) \
            .exclude(author__isnull=True).values_list('author').annotate(k=Count('id')):
        score[uid] = score.get(uid, 0) + k
    for uid, k in CommunityReaction.objects.filter(created_at__gte=since, reply__isnull=False).exclude(user=F('reply__author')) \
            .values_list('reply__author').annotate(k=Count('id')):
        if uid:
            score[uid] = score.get(uid, 0) + 2 * k
    for uid, k in CommunityReaction.objects.filter(created_at__gte=since, reply__isnull=True, post__isnull=False) \
            .exclude(user=F('post__author')).values_list('post__author').annotate(k=Count('id')):
        if uid:
            score[uid] = score.get(uid, 0) + 2 * k
    for uid, k in CommunityPost.objects.filter(answered_at__gte=since, answer__isnull=False).exclude(answer__author=F('author')) \
            .values_list('answer__author').annotate(k=Count('id')):
        if uid:
            score[uid] = score.get(uid, 0) + POINTS['answer'] * k
    best = sorted(score.items(), key=lambda kv: -kv[1])[:n]
    from .models_community import CommunityMember
    members = {m.user_id: m for m in CommunityMember.objects.filter(user_id__in=[u for u, _ in best])}
    users = {u.pk: u for u in User.objects.filter(pk__in=[u for u, _ in best]).select_related('business')}
    out = []
    for uid, s in best:
        u = users.get(uid)
        if u is None:
            continue
        nm = name_of(u)
        m = members.get(uid)
        out.append({'id': uid, 'name': nm, 'initials': initials(nm), 'score': s, 'level': level(m.points if m else 0),
                    'color': COLORS[uid % len(COLORS)]})
    cache.set('tt:cm:top', out, 600)
    return out


def stats():
    """Small numbers for the header: people, posts this week, questions solved (cached 10 min)."""
    hit = cache.get('tt:cm:stats')
    if hit is not None:
        return hit
    from .models_community import CommunityMember, CommunityPost
    week = timezone.now() - timedelta(days=7)
    out = {'people': CommunityMember.objects.count(),
           'week': CommunityPost.objects.filter(created_at__gte=week, deleted_at__isnull=True, hidden=False).count(),
           'solved': CommunityPost.objects.filter(kind='question', answer__isnull=False).count()}
    cache.set('tt:cm:stats', out, 600)
    return out


def teaser(user):
    """For the Overview / partner home: the latest TapTap news (14 days), two lively posts, unread count (cached 2 min)."""
    if not user or not user.is_authenticated:
        return None
    from .models_community import CommunityPost
    hit = cache.get('tt:cm:teaser')
    if hit is None:
        now = timezone.now()
        news = CommunityPost.objects.filter(kind='announce', deleted_at__isnull=True, hidden=False, created_at__gte=now - timedelta(days=14)) \
            .order_by('-created_at').values('pk', 'title', 'created_at').first()
        rows = list(CommunityPost.objects.filter(deleted_at__isnull=True, hidden=False, last_activity_at__gte=now - timedelta(days=7))
                    .exclude(kind='announce').select_related('space').order_by('-last_activity_at')[:40])
        rows.sort(key=lambda p: _hot(p, now), reverse=True)
        hit = {'news': news, 'hot': [{'pk': p.pk, 'title': headline(p, 80), 'replies': p.reply_count, 'emoji': p.space.emoji,
                                      'kind': p.kind, 'solved': bool(p.answer_id)} for p in rows[:3]]}
        cache.set('tt:cm:teaser', hit, 120)
    return {**hit, 'unread': unread(user)}


# ═══════════════════════════ TapTap staff ═══════════════════════════

def moderate(actor, action, post=None, r=None, value=''):
    from .models_community import CommunityMember, CommunityReport, CommunitySpace
    if not actor.staff:
        raise CommunityError('Only the TapTap team can do this.')
    now = timezone.now()
    target = r or post
    if action == 'pin':
        days = int(value) if str(value).isdigit() else 7
        post.pinned_until = now + timedelta(days=max(1, min(60, days)))
        post.save(update_fields=['pinned_until'])
    elif action == 'unpin':
        post.pinned_until = None
        post.save(update_fields=['pinned_until'])
    elif action in ('lock', 'unlock'):
        post.locked = action == 'lock'
        post.save(update_fields=['locked'])
    elif action in ('hide', 'show'):
        target.hidden = action == 'hide'
        target.hidden_reason = (str(value) or 'Hidden by the TapTap team')[:120] if target.hidden else ''
        target.save(update_fields=['hidden', 'hidden_reason'])
        CommunityReport.objects.filter(**({'reply': r} if r else {'post': post, 'reply__isnull': True}), resolved_at__isnull=True) \
            .update(resolved_at=now, resolved_by=actor.user, outcome='hidden' if target.hidden else 'kept')
        if target.hidden and target.author_id:
            p = r.post if r else post
            notify([target.author_id], 'mod', p, r, actor.user,
                   f'The TapTap team hid your {"reply" if r else "post"} in “{headline(p, 50)}”: {target.hidden_reason}')
    elif action == 'move':
        sp = CommunitySpace.objects.filter(slug=str(value), active=True).first()
        if sp is None:
            raise CommunityError('Choose a space.')
        post.space = sp
        post.save(update_fields=['space'])
    elif action == 'mute':
        days = int(value) if str(value).isdigit() else 3
        uid = target.author_id
        if uid:
            m, _ = CommunityMember.objects.get_or_create(user_id=uid)
            m.muted_until = now + timedelta(days=max(1, min(90, days))) if days else None
            m.save(update_fields=['muted_until'])
    elif action == 'keep':
        CommunityReport.objects.filter(**({'reply': r} if r else {'post': post, 'reply__isnull': True}), resolved_at__isnull=True) \
            .update(resolved_at=now, resolved_by=actor.user, outcome='kept')
        if target.hidden and target.hidden_reason.startswith('Reported'):
            target.hidden, target.hidden_reason = False, ''
            target.save(update_fields=['hidden', 'hidden_reason'])
    else:
        raise CommunityError('Unknown action.')
    cache.delete('tt:cm:teaser')
    return target


def report(actor, reason, note='', post=None, r=None):
    from .models_community import CommunityReport
    target = r or post
    if target is None:
        raise CommunityError('Nothing to report.')
    if target.author_id == actor.user.pk:
        raise CommunityError('That is your own.')
    _limit(f'report:{actor.user.pk}', 20, 86400, 'reports')
    filt = {'reply': r} if r else {'post': post, 'reply__isnull': True}
    if CommunityReport.objects.filter(reporter=actor.user, resolved_at__isnull=True, **filt).exists():
        return False
    CommunityReport.objects.create(post=post if not r else r.post, reply=r, reporter=actor.user,
                                   reason=reason if reason in dict(CommunityReport.REASONS) else 'other', note=str(note)[:200])
    n = CommunityReport.objects.filter(resolved_at__isnull=True, **filt).values('reporter').distinct().count()
    author_staff = is_staff(target.author) if target.author_id else False
    if n >= REPORTS_TO_HIDE and not target.hidden and not author_staff:
        target.hidden, target.hidden_reason = True, f'Reported by {n} people — waiting for the TapTap team'
        target.save(update_fields=['hidden', 'hidden_reason'])
    return True


def open_reports(limit=50):
    from .models_community import CommunityReport
    rows = list(CommunityReport.objects.filter(resolved_at__isnull=True).select_related('post', 'reply', 'reporter', 'post__author')
                .order_by('-created_at')[:limit])
    grouped = {}
    for x in rows:
        key = ('r', x.reply_id) if x.reply_id else ('p', x.post_id)
        g = grouped.setdefault(key, {'post': x.post, 'reply': x.reply, 'reasons': [], 'n': 0, 'last': x.created_at})
        g['n'] += 1
        g['reasons'].append(x.get_reason_display() + (f' — {x.note}' if x.note else ''))
    return list(grouped.values())


# ═══════════════════════════ on time ═══════════════════════════

def tick(now=None):
    """Hourly: on Monday mornings, a gentle push to people who have not been by for a while (once a week each)."""
    from .models_community import CommunityMember, CommunityPost
    now = now or timezone.now()
    local = timezone.localtime(now)
    if local.weekday() != 0 or not 9 <= local.hour < 12:
        return 0
    week = now - timedelta(days=7)
    posts = CommunityPost.objects.filter(created_at__gte=week, deleted_at__isnull=True, hidden=False).exclude(kind='announce')
    n = posts.count()
    if n < 3:
        return 0
    best = posts.order_by('-reply_count', '-reaction_count').first()
    try:
        from .models_mobile import MobileDevice
        phones = set(MobileDevice.objects.filter(revoked_at__isnull=True).exclude(push_token='').values_list('user_id', flat=True))
    except Exception:
        phones = set()
    due = list(CommunityMember.objects.filter(user_id__in=phones, notify_digest=True)
               .filter(Q(last_seen_at__lt=now - timedelta(days=3)) | Q(last_seen_at__isnull=True))
               .filter(Q(nudged_at__lt=now - timedelta(days=6)) | Q(nudged_at__isnull=True)).values_list('user_id', flat=True)[:5000])
    if not due:
        return 0
    CommunityMember.objects.filter(user_id__in=due).update(nudged_at=now)
    _push(due, f'{n} new posts this week · most talked about: “{headline(best, 80)}”', best, title='This week in TapTap Community')
    return len(due)
