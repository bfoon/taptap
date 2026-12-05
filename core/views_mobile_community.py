"""TapTap Community in the phone app — /api/mobile/v1/community/…  (core/community.py; the same rules as the website)

    GET  community/?tab=hot|new|unanswered|ideas|following|mine&space=&q=&page=   the feed, spaces, me, unread
    POST community/          space kind title body [options: list|lines] [days] [mentions]   (+ multipart "photo")
    GET  community/<id>/     the post and its replies
    POST community/<id>/     action=reply body [parent] [mentions] (+ multipart "photo")
                             action=react emoji [reply] · vote option · follow · unfollow · answer reply
                             action=edit title body [reply] · delete [reply] · report reason [note] [reply]
    GET  community/notices/  what you were told (POST: all read)
    GET  community/people/?q=&post=   @mention suggestions
Photos load from /community/img/<id>/ with the app's token.
"""
from __future__ import annotations

import logging

from django.http import JsonResponse

from . import community as cm
from .views_mobile import _body, _err, _signed_in, clean

logger = logging.getLogger('taptap.mobile')


def _data(request):
    """JSON body, or the form fields of a multipart request (a photo)."""
    if request.content_type and request.content_type.startswith('multipart/'):
        d = request.POST.dict()
        d['mentions'] = [x for v in request.POST.getlist('mentions') for x in str(v).split(',') if x.strip()]
        return d
    return _body(request)


def _files(request):
    return request.FILES.getlist('photo') + request.FILES.getlist('photos')


def _person(a):
    return {'id': a.get('id'), 'name': a.get('name'), 'initials': a.get('initials'), 'color': a.get('color'),
            'level': a['level']['name'], 'level_emoji': a['level']['emoji'],
            'badges': [b[0] for b in a.get('badges') or [] if b[1] != 'founder'],
            'staff': a.get('staff', False)}


def _card(c):
    p = c['p']
    return {
        'id': p.pk, 'kind': p.kind, 'kind_label': c['kind_label'], 'title': p.title, 'body': p.body,
        'space': {'slug': p.space.slug, 'name': p.space.name, 'emoji': p.space.emoji, 'color': p.space.color},
        'author': _person(c['author']), 'role': p.role, 'business': c['business'], 'at': p.created_at, 'edited': bool(p.edited_at),
        'images': [f'/community/img/{i["id"]}/' for i in c['images']], 'reactions': dict(c['reactions']), 'mine': c['mine'],
        'votes': c['votes'], 'replies': p.reply_count, 'views': p.view_count, 'following': c['following'], 'pinned': c['pinned'],
        'solved': c['solved'], 'idea_status': p.get_idea_status_display() if p.idea_status else '', 'locked': p.locked,
        'hidden': p.hidden, 'is_new': c.get('is_new', False),
        'poll': None if not c['poll'] else {'rows': c['poll']['rows'], 'total': c['poll']['total'], 'voted': c['poll']['voted'],
                                            'closed': c['poll']['closed']},
    }


def _reply(x):
    r = x['r']
    return {'id': r.pk, 'body': r.body, 'author': _person(x['author']), 'role': r.role, 'business': x['business'], 'at': r.created_at,
            'edited': bool(r.edited_at), 'reactions': dict(x['reactions']), 'mine': x['mine'], 'answer': x['answer'], 'hidden': r.hidden,
            'parent': x['parent'], 'images': [f'/community/img/{i["id"]}/' for i in x['images']]}


def _me(request, actor):
    m = cm.member(request.user)
    lv = cm.level(m.points)
    nm = cm.name_of(request.user)
    return {'id': request.user.pk, 'name': nm, 'initials': cm.initials(nm), 'color': cm.COLORS[request.user.pk % len(cm.COLORS)],
            'points': m.points, 'level': lv['name'], 'level_emoji': lv['emoji'], 'next': lv['next'],
            'to_next': lv['to_next'], 'pct': lv['pct'], 'posts': m.posts, 'replies': m.replies, 'solved': m.solved, 'staff': actor.staff}


def _safe(fn):
    def inner(request, *a, **kw):
        try:
            return fn(request, *a, **kw)
        except cm.CommunityError as exc:
            return _err(str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            logger.exception('mobile community %s', fn.__name__)
            return _err(f'TapTap hit an error here ({type(exc).__name__}).', 500)
    inner.__name__ = fn.__name__
    return inner


@_signed_in
@_safe
def feed(request):
    from .models_community import CommunitySpace
    actor = cm.actor_of(request)
    if request.method == 'POST':
        d = _data(request)
        post = cm.create_post(actor, d, _files(request))
        return JsonResponse({'ok': True, 'id': post.pk})
    m, prev = cm.seen(request.user)
    tab = request.GET.get('tab') or 'hot'
    space = CommunitySpace.objects.filter(slug=request.GET.get('space') or '', active=True).first()
    try:
        page = max(1, int(request.GET.get('page') or 1))
    except ValueError:
        page = 1
    rows, more, pinned = cm.feed(request.user, tab, space, (request.GET.get('q') or '').strip()[:80], page, staff=actor.staff)
    cards = cm.cards((pinned if page == 1 else []) + rows, request.user)
    for c in cards:
        c['is_new'] = bool(prev and c['p'].created_at > prev and c['p'].author_id != request.user.pk)
    return JsonResponse(clean({
        'ok': True, 'posts': [_card(c) for c in cards], 'more': more, 'page': page, 'unread': cm.unread(request.user), 'me': _me(request, actor),
        'spaces': [{'slug': s.slug, 'name': s.name, 'emoji': s.emoji, 'color': s.color, 'staff_only': s.staff_only, 'about': s.about}
                   for s in cm.spaces()],
        'kinds': [{'kind': k, 'label': v} for k, v in cm.KIND_LABEL.items() if k != 'announce' or actor.staff],
        'emojis': cm.EMOJIS, 'stats': cm.stats(),
        'top': [{'id': t['id'], 'name': t['name'], 'initials': t['initials'], 'color': t['color'], 'score': t['score'],
                 'level_emoji': t['level']['emoji']} for t in cm.top_helpers()[:5]],
    }))


@_signed_in
@_safe
def post(request, pk):
    from .models_community import CommunityPost, CommunityReply
    actor = cm.actor_of(request)
    p = CommunityPost.objects.select_related('space', 'author', 'business', 'answer').filter(pk=pk, deleted_at__isnull=True).first()
    if p is None or (p.hidden and not actor.staff and p.author_id != request.user.pk):
        return _err('This post is no longer here.', 404)
    if request.method == 'POST':
        d = _data(request)
        a = d.get('action') or 'reply'
        rid = str(d.get('reply') or '')
        r = CommunityReply.objects.filter(pk=int(rid), post=p, deleted_at__isnull=True).first() if rid.isdigit() else None
        out = {'ok': True}
        if a == 'reply':
            x = cm.reply(actor, p, d, _files(request))
            out['id'] = x.pk
        elif a == 'react':
            counts, mine = cm.react(actor, d.get('emoji', ''), post=p if r is None else None, reply=r)
            out.update(reactions=counts, mine=mine)
        elif a == 'vote':
            res = cm.vote(actor, p, d.get('option'))
            out['poll'] = {'rows': res['rows'], 'total': res['total'], 'voted': True, 'closed': res['closed']}
        elif a in ('follow', 'unfollow'):
            out['following'] = cm.follow(actor, p, a == 'follow')
        elif a == 'answer':
            out['answer'] = cm.accept(actor, p, r).answer_id
        elif a == 'edit':
            if r is not None:
                cm.edit_reply(actor, r, d)
            else:
                cm.edit_post(actor, p, d)
        elif a == 'delete':
            if r is not None:
                cm.delete_reply(actor, r)
            else:
                cm.delete_post(actor, p)
        elif a == 'report':
            out['done'] = cm.report(actor, d.get('reason', 'other'), d.get('note', ''), post=p, r=r)
        else:
            return _err('Unknown action.', 400)
        return JsonResponse(clean(out))
    cm.seen(request.user)
    cm.open_post(p, request.user)
    card = cm.cards([p], request.user)[0]
    replies = cm.thread(p, request.user, actor.staff)
    return JsonResponse(clean({
        'ok': True, 'post': _card(card), 'replies': [_reply(x) for x in replies], 'emojis': cm.EMOJIS,
        'can': {'answer': p.kind == 'question' and (p.author_id == request.user.pk or actor.staff),
                'edit': p.author_id == request.user.pk or actor.staff, 'reply': not p.locked or actor.staff, 'me': request.user.pk},
        'answer': p.answer_id, 'unread': cm.unread(request.user),
    }))


@_signed_in
@_safe
def notices(request):
    if request.method == 'POST':
        cm.read_notices(request.user)
        return JsonResponse({'ok': True, 'unread': 0})
    rows = cm.notices(request.user, 50)
    return JsonResponse(clean({'ok': True, 'unread': cm.unread(request.user), 'rows': [
        {'id': x['n'].pk, 'kind': x['n'].kind, 'text': x['n'].text, 'post': x['n'].post_id, 'reply': x['n'].reply_id,
         'read': bool(x['n'].read_at), 'at': x['n'].created_at, 'actor': _person(x['actor']) if x['actor'] else None} for x in rows]}))


@_signed_in
@_safe
def people(request):
    from .models_community import CommunityPost
    pid = request.GET.get('post', '')
    p = CommunityPost.objects.filter(pk=int(pid)).first() if pid.isdigit() else None
    return JsonResponse({'ok': True, 'people': cm.people_search(request.GET.get('q', ''), p)})


@_signed_in
@_safe
def similar(request):
    """Questions already asked that look like the title being typed."""
    return JsonResponse({'ok': True, 'rows': cm.similar(request.GET.get('q', ''))})


@_signed_in
@_safe
def member(request, uid):
    """A person's community profile (their level, badges, numbers, latest posts); your own also has your settings."""
    from django.contrib.auth.models import User
    actor = cm.actor_of(request)
    person = User.objects.filter(pk=uid, is_active=True).select_related('business').first()
    if person is None:
        return _err('This person is not in the community.', 404)
    me = person.pk == request.user.pk
    pm = cm.member(person)
    if request.method == 'POST':
        if not me:
            return _err('You can only change your own profile.', 403)
        d = _data(request)
        if 'bio' in d:
            pm.bio = str(d.get('bio') or '').strip()[:160]
        for f in ('show_business', 'notify_replies', 'notify_announce', 'notify_digest'):
            if f in d:
                setattr(pm, f, d.get(f) in (True, 'true', '1', 1, 'on'))
        pm.save(update_fields=['bio', 'show_business', 'notify_replies', 'notify_announce', 'notify_digest'])
    info = cm._people([person.pk]).get(person.pk)
    lv = cm.level(pm.points)
    rows, _, _ = cm.feed(request.user, 'new', author=person, staff=actor.staff)
    biz = getattr(person, 'business', None)
    out = {'ok': True, 'me': me, 'id': person.pk, 'name': info['name'], 'initials': info['initials'], 'color': info['color'],
           'badges': [b[0] for b in info['badges']], 'bio': pm.bio, 'joined': pm.joined_at,
           'business': biz.business_name if biz is not None and pm.show_business else '',
           'level': lv['name'], 'level_emoji': lv['emoji'], 'points': pm.points, 'next': lv['next'], 'to_next': lv['to_next'], 'pct': lv['pct'],
           'posts': pm.posts, 'replies': pm.replies, 'solved': pm.solved, 'reactions': pm.reactions_got,
           'recent': [_card(c) for c in cm.cards(rows[:10], request.user)]}
    if me:
        out['settings'] = {'show_business': pm.show_business, 'notify_replies': pm.notify_replies, 'notify_announce': pm.notify_announce,
                           'notify_digest': pm.notify_digest}
    return JsonResponse(clean(out))


def home_block(user):
    """For Today: the latest TapTap news, three lively posts, what is new for you and your level (cached reads)."""
    t = cm.teaser(user) or {}
    m = cm.member(user)
    lv = cm.level(m.points)
    news = t.get('news')
    return {'unread': t.get('unread', 0), 'level': lv['name'], 'level_emoji': lv['emoji'], 'points': m.points, 'me': user.pk,
            'news': {'id': news['pk'], 'title': news['title'], 'at': news['created_at']} if news else None,
            'hot': [{'id': h['pk'], 'title': h['title'], 'replies': h['replies'], 'emoji': h['emoji'], 'kind': h['kind'],
                     'solved': h['solved']} for h in t.get('hot', [])]}


URLS = [
    ('api/mobile/v1/community/similar/', similar, 'mobile_community_similar'),
    ('api/mobile/v1/community/u/<int:uid>/', member, 'mobile_community_member'),
    ('api/mobile/v1/community/', feed, 'mobile_community'),
    ('api/mobile/v1/community/notices/', notices, 'mobile_community_notices'),
    ('api/mobile/v1/community/people/', people, 'mobile_community_people'),
    ('api/mobile/v1/community/<int:pk>/', post, 'mobile_community_post'),
]


def install():
    from django.urls import path
    from . import urls
    names = {getattr(x, 'name', None) for x in urls.urlpatterns}
    for route, view, name in URLS:
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))
