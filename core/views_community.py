"""TapTap Community on the website — /community/… (core/community.py does the work)."""
from __future__ import annotations

import hashlib
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, HttpResponseNotModified, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import community as cm

logger = logging.getLogger('taptap.community')
TABS = [('hot', 'For you', 'bi-fire'), ('new', 'New', 'bi-clock'), ('unanswered', 'Unanswered', 'bi-question-circle'),
        ('ideas', 'Ideas', 'bi-lightbulb'), ('following', 'Following', 'bi-bookmark'), ('mine', 'Mine', 'bi-person')]


def _base(request):
    try:
        from .partners import base_template
        return base_template(request)
    except Exception:
        return 'core/base.html'


def _side(request, actor, m):
    me = cm._people([request.user.pk]).get(request.user.pk) or {**cm.GONE, 'name': cm.name_of(request.user), 'level': cm.level(m.points)}
    return {'stats': cm.stats(), 'top': cm.top_helpers()[:5], 'me': {'level': cm.level(m.points), 'm': m, 'name': me['name']},
            'side_me': me, 'emojis': cm.EMOJIS, 'unread': cm.unread(request.user), 'staff': actor.staff,
            'reports_n': len(cm.open_reports()) if actor.staff else 0}


@login_required
def home(request):
    from .models_community import CommunitySpace
    actor = cm.actor_of(request)
    if request.method == 'POST':
        try:
            post = cm.create_post(actor, {**request.POST.dict(), 'options': request.POST.get('options', ''),
                                          'mentions': request.POST.getlist('mentions')}, request.FILES.getlist('photos'))
        except cm.CommunityError as e:
            messages.error(request, str(e))
            return redirect(request.get_full_path())
        messages.success(request, {'question': 'Your question is up — you will be told when someone answers.',
                                   'poll': 'Your poll is up.', 'idea': 'Your idea is up — people can vote for it now.'}
                         .get(post.kind, 'Posted — thank you for sharing!'))
        return redirect('community_post', pk=post.pk)
    m, prev = cm.seen(request.user)
    tab = request.GET.get('tab') or 'hot'
    if tab == 'reports' and actor.staff:
        return render(request, 'core/community/home.html', {
            'tt_base': _base(request), 'tab': tab, 'tabs': TABS, 'spaces': cm.spaces(), 'report_rows': cm.open_reports(),
            'cards': [], **_side(request, actor, m)})
    if tab not in dict((t[0], 1) for t in TABS):
        tab = 'hot'
    space = None
    slug = request.GET.get('space') or ''
    if slug:
        space = CommunitySpace.objects.filter(slug=slug, active=True).first()
    q = (request.GET.get('q') or '').strip()[:80]
    try:
        page = max(1, int(request.GET.get('page') or 1))
    except ValueError:
        page = 1
    rows, more, pinned = cm.feed(request.user, tab, space, q, page, staff=actor.staff)
    cards = cm.cards(pinned + rows, request.user)
    for c in cards:
        c['is_new'] = bool(prev and c['p'].created_at > prev and c['p'].author_id != request.user.pk)
    welcome = m.posts == 0 and m.replies == 0 and page == 1 and not q
    return render(request, 'core/community/home.html', {
        'tt_base': _base(request), 'tab': tab, 'tabs': TABS, 'space': space, 'spaces': cm.spaces(), 'q': q, 'page': page,
        'more': more, 'cards': cards, 'welcome': welcome, 'kinds': [(k, v) for k, v in cm.KIND_LABEL.items() if k != 'announce' or actor.staff],
        'emojis': cm.EMOJIS, 'now': timezone.now().isoformat(), 'business_name': getattr(actor.business, 'business_name', ''),
        **_side(request, actor, m)})


@login_required
def post_page(request, pk):
    from .models_community import CommunityPost, CommunityReport
    actor = cm.actor_of(request)
    post = get_object_or_404(CommunityPost.objects.select_related('space', 'author', 'business', 'answer'), pk=pk, deleted_at__isnull=True)
    if post.hidden and not actor.staff and post.author_id != request.user.pk:
        raise Http404
    if request.method == 'POST':
        try:
            r = cm.reply(actor, post, {'body': request.POST.get('body'), 'parent': request.POST.get('parent'),
                                       'mentions': request.POST.getlist('mentions')}, request.FILES.getlist('photos'))
        except cm.CommunityError as e:
            messages.error(request, str(e))
            return redirect('community_post', pk=pk)
        return redirect(reverse('community_post', args=[pk]) + f'#r{r.pk}')
    m, _ = cm.seen(request.user)
    cm.open_post(post, request.user)
    card = cm.cards([post], request.user)[0]
    replies = cm.thread(post, request.user, actor.staff)
    can_answer = post.kind == 'question' and (post.author_id == request.user.pk or actor.staff)
    if post.answer_id:                      # the chosen answer is also shown right under the question
        card['answer'] = next((x for x in replies if x['answer']), None)
    return render(request, 'core/community/post.html', {
        'tt_base': _base(request), 'c': card, 'post': post, 'replies': replies, 'can_answer': can_answer, 'own': post.author_id == request.user.pk,
        'emojis': cm.EMOJIS, 'spaces': cm.spaces(), 'idea_states': [s for s in post.IDEA if s[0]], 'last_reply': replies[-1]['r'].pk if replies else 0,
        'reasons': CommunityReport.REASONS, **_side(request, actor, m)})


@login_required
@require_POST
def act(request):
    """Every small action of the pages (JSON): react, vote, follow, answer, edit, delete, report, staff tools."""
    from .models_community import CommunityPost, CommunityReply
    actor = cm.actor_of(request)
    a = request.POST.get('action', '')
    pid, rid = request.POST.get('post', ''), request.POST.get('reply', '')
    post = CommunityPost.objects.filter(pk=int(pid), deleted_at__isnull=True).first() if pid.isdigit() else None
    r = CommunityReply.objects.select_related('post').filter(pk=int(rid), deleted_at__isnull=True).first() if rid.isdigit() else None
    if r is not None:
        post = r.post
    if post is None:
        return JsonResponse({'ok': False, 'message': 'This is no longer here.'}, status=404)
    try:
        out = {'ok': True}
        if a == 'react':
            counts, mine = cm.react(actor, request.POST.get('emoji', ''), post=post if r is None else None, reply=r)
            out.update(counts=counts, mine=mine)
        elif a == 'vote':
            res = cm.vote(actor, post, request.POST.get('option'))
            out.update(poll={'rows': res['rows'], 'total': res['total']})
        elif a in ('follow', 'unfollow'):
            out['following'] = cm.follow(actor, post, a == 'follow')
        elif a == 'answer':
            p = cm.accept(actor, post, r)
            out['answer'] = p.answer_id
        elif a == 'edit':
            if r is not None:
                x = cm.edit_reply(actor, r, request.POST)
                out['html'] = str(cm.render(x.body))
            else:
                x = cm.edit_post(actor, post, {**request.POST.dict(), 'mentions': request.POST.getlist('mentions')})
                out['html'] = str(cm.render(x.body))
                out['title'] = x.title
        elif a == 'delete':
            if r is not None:
                cm.delete_reply(actor, r)
            else:
                cm.delete_post(actor, post)
                out['go'] = reverse('community')
        elif a == 'report':
            out['done'] = cm.report(actor, request.POST.get('reason', 'other'), request.POST.get('note', ''), post=post, r=r)
        elif a == 'idea':
            cm.set_idea(actor, post, request.POST.get('value', ''))
        elif a in ('pin', 'unpin', 'lock', 'unlock', 'hide', 'show', 'move', 'mute', 'keep'):
            cm.moderate(actor, a, post=post, r=r, value=request.POST.get('value', ''))
        else:
            return JsonResponse({'ok': False, 'message': 'Unknown action.'}, status=400)
    except cm.CommunityError as e:
        return JsonResponse({'ok': False, 'message': str(e)}, status=400)
    return JsonResponse(out)


@login_required
def notices_page(request):
    actor = cm.actor_of(request)
    m, _ = cm.seen(request.user)
    if request.method == 'POST':
        cm.read_notices(request.user)
        return redirect('community_notices')
    rows = cm.notices(request.user, 60)
    if request.GET.get('format') == 'json':
        return JsonResponse({'unread': cm.unread(request.user), 'rows': [
            {'id': x['n'].pk, 'kind': x['n'].kind, 'text': x['n'].text, 'post': x['n'].post_id, 'reply': x['n'].reply_id,
             'read': bool(x['n'].read_at), 'at': x['n'].created_at.isoformat()} for x in rows[:15]]})
    return render(request, 'core/community/notices.html', {'tt_base': _base(request), 'rows': rows, **_side(request, actor, m)})


@login_required
def member_page(request, uid):
    from django.contrib.auth.models import User
    actor = cm.actor_of(request)
    m, _ = cm.seen(request.user)
    person = get_object_or_404(User, pk=uid, is_active=True)
    if request.method == 'POST':
        if person.pk != request.user.pk:
            raise Http404
        me = cm.member(request.user)
        me.bio = (request.POST.get('bio') or '').strip()[:160]
        for f in ('show_business', 'notify_replies', 'notify_announce', 'notify_digest'):
            setattr(me, f, request.POST.get(f) == '1')
        me.save(update_fields=['bio', 'show_business', 'notify_replies', 'notify_announce', 'notify_digest'])
        messages.success(request, 'Saved.')
        return redirect('community_member', uid=uid)
    info = cm._people([person.pk]).get(person.pk)
    pm = cm.member(person)
    rows, more, _ = cm.feed(request.user, 'new', author=person, staff=actor.staff)
    biz = getattr(person, 'business', None)
    return render(request, 'core/community/member.html', {
        'tt_base': _base(request), 'person': person, 'info': info, 'pm': pm, 'cards': cm.cards(rows[:10], request.user),
        'is_me': person.pk == request.user.pk, 'biz': biz.business_name if biz is not None and pm.show_business else '',
        **_side(request, actor, m)})


@login_required
def people(request):
    from .models_community import CommunityPost
    pid = request.GET.get('post', '')
    post = CommunityPost.objects.filter(pk=int(pid)).first() if pid.isdigit() else None
    return JsonResponse({'people': cm.people_search(request.GET.get('q', ''), post)})


@login_required
def similar(request):
    return JsonResponse({'rows': cm.similar(request.GET.get('q', ''))})


@login_required
def pulse(request):
    """The open page asks every minute: new posts since it was opened, new replies on this post, unread notices."""
    from .models_community import CommunityPost, CommunityReply
    out = {'unread': cm.unread(request.user)}
    since = request.GET.get('since', '')
    if since:
        from django.utils.dateparse import parse_datetime
        t = parse_datetime(since)
        if t:
            out['posts'] = CommunityPost.objects.filter(created_at__gt=t, deleted_at__isnull=True, hidden=False).exclude(author=request.user).count()
    pid, after = request.GET.get('post', ''), request.GET.get('after', '0')
    if pid.isdigit() and after.isdigit():
        out['replies'] = CommunityReply.objects.filter(post_id=int(pid), pk__gt=int(after), deleted_at__isnull=True, hidden=False) \
            .exclude(author=request.user).count()
    return JsonResponse(out)


@login_required
def image(request, pk):
    from .models_community import CommunityImage
    img = CommunityImage.objects.filter(pk=pk).select_related('post', 'reply').first()
    if img is None:
        raise Http404
    owner = img.post or (img.reply.post if img.reply_id else None)
    if owner is None or owner.deleted_at or (owner.hidden and not cm.is_staff(request.user) and owner.author_id != request.user.pk):
        raise Http404
    tag = '"' + hashlib.sha1(f'{img.pk}-{img.size}'.encode()).hexdigest()[:16] + '"'
    if request.headers.get('If-None-Match') == tag:
        return HttpResponseNotModified()
    resp = HttpResponse(bytes(img.data), content_type=img.mime)
    resp['Cache-Control'] = 'private, max-age=604800'
    resp['ETag'] = tag
    return resp


URLS = [
    ('community/', home, 'community'),
    ('community/p/<int:pk>/', post_page, 'community_post'),
    ('community/act/', act, 'community_act'),
    ('community/notices/', notices_page, 'community_notices'),
    ('community/u/<int:uid>/', member_page, 'community_member'),
    ('community/people/', people, 'community_people'),
    ('community/similar/', similar, 'community_similar'),
    ('community/pulse/', pulse, 'community_pulse'),
    ('community/img/<int:pk>/', image, 'community_image'),
]

_INSTALLED = False


def install():
    """Open to everyone signed in to TapTap: owners and every team role, agents and resellers, TapTap staff — also when
    a subscription has run out (the community is where people ask for help)."""
    global _INSTALLED
    if _INSTALLED:
        return
    from . import middleware, permissions, team, urls
    names = {getattr(p, 'name', None) for p in urls.urlpatterns}
    try:
        from . import partners
        partners.OPEN_NAMES.update(n for _, _, n in URLS)
    except Exception:
        logger.exception('community: partner pages')
    for route, view, name in URLS:
        permissions.MEMBER_ALLOWED.add(name)
        team.PLATFORM_OPEN.add(name)
        try:
            middleware.SubscriptionAccessMiddleware.ALLOWED.add(name)
        except Exception:
            pass
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))
    from .views_mobile_community import install as phone
    phone()                                       # the same community in the phone app (/api/mobile/v1/community/…)
    _INSTALLED = True
