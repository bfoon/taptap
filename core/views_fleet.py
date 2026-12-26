"""Platform › EasyHotSpot boxes (core/ehs_fleet.py): the map of every working box, each box's page, and the help
requests boxes send. For the TapTap support team: superusers and support agents."""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import ehs_fleet as F
from . import ip_geo
from .models_fleet import EhsBox, EhsBoxHelp
from .team import _ip

SHOWS = [('working', 'Working now'), ('behind', 'Behind / updating'), ('failed', 'Update failed'), ('help', 'Asking for help'),
         ('offline', 'Offline'), ('all', 'All boxes')]


def agent_required(view):
    @login_required
    @wraps(view)
    def inner(request, *a, **kw):
        from . import platform_staff
        from .chat import is_agent
        # a platform account: by its areas; a support agent who also has a business: as before
        ok = platform_staff.has(request.user, 'boxes') if platform_staff.row(request.user) else is_agent(request.user)
        if not ok:
            return HttpResponseForbidden('TapTap support team only.')
        return view(request, *a, **kw)
    return inner


def _audit(request, box, action, details=''):
    from .models_team import PlatformAudit
    PlatformAudit.objects.create(actor=request.user, business=box.business if box and box.business_id else None,
                                 action=action[:80], details=str(details)[:500], ip=_ip(request))


def _boxes():
    return list(EhsBox.objects.select_related('business', 'router')
                .annotate(open_help=Count('help_requests', filter=~Q(help_requests__status='solved'), distinct=True),
                          pages_down=Count('incidents', filter=Q(incidents__state='open', incidents__kind='web'),
                                           distinct=True))
                .order_by('-last_seen')[:3000])


def _filter(boxes, show, q, now):
    q = (q or '').strip().lower()
    out = []
    for b in boxes:
        on = F.online(b, now)
        if show == 'working' and not on:
            continue
        if show == 'offline' and on:
            continue
        if show == 'behind' and not (on and b.verdict in ('behind', 'ready', 'installing')):
            continue
        if show == 'failed' and b.verdict != 'failed':
            continue
        if show == 'help' and not b.open_help:
            continue
        if q and q not in ' '.join([b.name, b.hostname, b.appliance_id, b.owner_name, b.ip, b.geo_city, b.geo_country,
                                    b.business.business_name if b.business_id else '', b.commit]).lower():
            continue
        out.append(b)
    return out


@agent_required
def boxes(request):
    now = timezone.now()
    show = request.GET.get('show') if request.GET.get('show') in dict(SHOWS) else 'working'
    q = request.GET.get('q', '')
    every = _boxes()
    shown = _filter(every, show, q, now)
    s = F.summary(every, now)
    return render(request, 'core/platform/boxes.html', {
        'shows': SHOWS, 'show': show, 'q': q, 's': s, 'rows': [F.box_json(b, now) for b in shown[:500]],
        'points': [F.box_json(b, now) for b in shown if not b.private], 'head': F.newest(),
        'help_open': F.open_count(), 'help_recent': EhsBoxHelp.objects.select_related('box', 'assigned_to')
        .exclude(status='solved').order_by('-urgent', '-updated_at')[:6],
        'more': max(0, len(shown) - 500)})


@agent_required
def boxes_api(request):
    """The map's data for its 60-second refresh."""
    now = timezone.now()
    show = request.GET.get('show') if request.GET.get('show') in dict(SHOWS) else 'working'
    every = _boxes()
    shown = _filter(every, show, request.GET.get('q', ''), now)
    return JsonResponse({'summary': F.summary(every, now), 'help_open': F.open_count(),
                         'points': [F.box_json(b, now) for b in shown if not b.private]})


@agent_required
def box_detail(request, pk):
    box = get_object_or_404(EhsBox.objects.select_related('business', 'router', 'pin_by'), pk=pk)
    if request.method == 'POST':
        act = request.POST.get('action')
        if act == 'pin':
            try:
                lat, lng = float(request.POST.get('lat')), float(request.POST.get('lng'))
                if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                    raise ValueError
            except (TypeError, ValueError):
                messages.error(request, 'That is not a place on the map.')
                return redirect(box_url(box))
            box.pin_lat, box.pin_lng, box.pin_by, box.pin_at = round(lat, 6), round(lng, 6), request.user, timezone.now()
            box.save(update_fields=['pin_lat', 'pin_lng', 'pin_by', 'pin_at'])
            _audit(request, box, 'ehs-box.pin', f'{box.appliance_id} → {lat:.5f},{lng:.5f}')
            messages.success(request, 'Pinned. The box stays here on the map, whatever its address says.')
        elif act == 'unpin':
            box.pin_lat = box.pin_lng = box.pin_by = box.pin_at = None
            box.save(update_fields=['pin_lat', 'pin_lng', 'pin_by', 'pin_at'])
            messages.info(request, 'Back to the place its internet address gives.')
        elif act == 'locate':
            F.geolocate(box)
            messages.info(request, 'Looked up again from its internet address.')
        elif act == 'check_updates':
            EhsBox.objects.filter(pk=box.pk).update(wants_update_check=True)
            _audit(request, box, 'ehs-box.check-updates', box.appliance_id)
            messages.success(request, 'Asked. The box looks for updates at its next check-in (within 10 minutes) — '
                                      'from its own update source, as always.')
        elif act and act.startswith('hotfix_'):
            _hotfix_post(request, box, act)
            return redirect(box_url(box) + '#packages')
        elif act == 'accept_key':
            kc = (box.stats or {}).get('key_conflict') or {}
            if kc.get('pub'):
                stats = dict(box.stats or {})
                stats.pop('key_conflict', None)
                box.pub, box.key_changed_at, box.stats = kc['pub'], timezone.now(), stats
                box.save(update_fields=['pub', 'key_changed_at', 'stats'])
                _audit(request, box, 'ehs-box.accept-key', box.appliance_id)
                messages.success(request, 'New key accepted. The box is taken in full at its next check-in '
                                          '(within 10 minutes).')
        elif act == 'note':
            box.note = request.POST.get('note', '')[:300]
            box.save(update_fields=['note'])
            messages.success(request, 'Note saved.')
        elif act in ('module', 'gift', 'ring') and request.user.is_superuser:
            from . import ehs_store as S
            from .models_fleet import EhsModule
            if act == 'ring' and request.POST.get('ring') in dict(EhsBox.RINGS):
                box.ring = request.POST['ring']
                box.save(update_fields=['ring'])
                _audit(request, box, 'ehs-box.ring', f'{box.appliance_id} → {box.ring}')
                messages.success(request, f'Now: {box.get_ring_display()}.')
            elif act == 'module':
                m = get_object_or_404(EhsModule, key=request.POST.get('key'))
                ov = dict(box.module_overrides or {})
                val = request.POST.get('value')
                if val in ('free', 'off'):
                    ov[m.key] = val
                else:
                    ov.pop(m.key, None)
                box.module_overrides = ov
                box.save(update_fields=['module_overrides'])
                _audit(request, box, 'ehs-box.module', f'{box.appliance_id} {m.key} → {val or "as the catalogue says"}')
                messages.success(request, {'free': f'{m.label or m.key} is free on this box.',
                                           'off': f'{m.label or m.key} is blocked on this box.'}.get(
                    val, f'{m.label or m.key} follows the catalogue again.') + ' The box gets it at its next check-in.')
            elif act == 'gift':
                m = get_object_or_404(EhsModule, key=request.POST.get('key'))
                try:
                    days = int(request.POST.get('days') or 30)
                except ValueError:
                    days = 30
                o = S.gift(box, m, days, request.user, request.POST.get('why', ''))
                _audit(request, box, 'ehs-box.gift', f'{box.appliance_id} {m.key} {days} days ({o.ref})')
                messages.success(request, f'Gave {days} days of {m.label or m.key} — until {o.ends_at:%d %b %Y}.')
        elif act == 'forget' and request.user.is_superuser:
            if box.easysign_blocks.exists():
                messages.error(request, 'This box signed documents with EasySign: its ledger is kept here for good, so '
                                        'the box cannot be forgotten.')
                return redirect(box_url(box))
            _audit(request, box, 'ehs-box.forget', box.appliance_id)
            box.delete()
            messages.info(request, 'Forgotten. If the box is still running it appears again at its next check-in.')
            return redirect('platform_boxes')
        return redirect(box_url(box))
    now = timezone.now()
    lat, lng, how = F.place(box)
    return render(request, 'core/platform/box_detail.html', {
        'box': box, 'j': F.box_json(box, now), 'online': F.online(box, now), 'lat': lat, 'lng': lng, 'how': how,
        'head': F.newest(), 'upd': box.update or {}, 'st': box.stats or {},
        'helps': box.help_requests.select_related('assigned_to').order_by('-updated_at')[:20],
        'incidents': box.incidents.all()[:15],
        'inc_summary': {'freezes': box.incidents.filter(kind='hardware', hw__in=('lockup', 'stall'),
                                                        started_at__gte=now - timezone.timedelta(days=30)).count()},
        'flag': ip_geo.flag(box.geo_cc), **_packages_ctx(box, box.packages or {}), **_store(request, box)})


def _store(request, box):
    """Modules, orders and the approved update — for the box page."""
    from . import ehs_store as S
    target = S.target_for(box)
    return {'mods': S.box_modules(box), 'orders': box.module_orders.select_related('module')[:20],
            'target': target, 'rings': EhsBox.RINGS, 'can_sell': request.user.is_superuser,
            'recalled': bool(box.commit) and S.EhsRelease.objects.filter(sha=box.commit, status='recalled').exists()}


def box_url(box):
    return f'/platform/boxes/{box.pk}/'


@agent_required
def box_help_list(request):
    show = request.GET.get('show', 'open')
    qs = EhsBoxHelp.objects.select_related('box', 'business', 'assigned_to')
    if show == 'open':
        qs = qs.exclude(status='solved')
    elif show == 'mine':
        qs = qs.exclude(status='solved').filter(assigned_to=request.user)
    elif show == 'solved':
        qs = qs.filter(status='solved')
    return render(request, 'core/platform/box_help_list.html', {
        'items': qs.order_by('-urgent', '-updated_at')[:300] if show != 'solved' else qs.order_by('-updated_at')[:300],
        'show': show, 'help_open': F.open_count(),
        'counts': {'open': EhsBoxHelp.objects.exclude(status='solved').count(),
                   'mine': EhsBoxHelp.objects.exclude(status='solved').filter(assigned_to=request.user).count()}})


@agent_required
def box_help(request, ref):
    hr = get_object_or_404(EhsBoxHelp.objects.select_related('box__business', 'box__router', 'assigned_to'), ref=ref)
    if request.method == 'POST':
        act = request.POST.get('action')
        try:
            if act == 'answer':
                F.answer(hr, request.user, request.POST.get('body', ''))
                if request.POST.get('solve'):
                    F.set_solved(hr, request.user, True)
                messages.success(request, 'Sent. The box gets it within a minute' +
                                 ('' if F.online(hr.box) else ' — as soon as it is back online') + '.')
            elif act == 'solve':
                F.set_solved(hr, request.user, True)
                messages.success(request, f'{hr.ref} closed.')
            elif act == 'reopen':
                F.set_solved(hr, request.user, False)
            elif act == 'take':
                hr.assigned_to = request.user
                hr.save(update_fields=['assigned_to', 'updated_at'])
            elif act == 'check_updates':
                EhsBox.objects.filter(pk=hr.box_id).update(wants_update_check=True)
                messages.success(request, 'Asked the box to look for updates at its next check-in.')
        except ValueError as e:
            messages.error(request, str(e))
        return redirect('platform_box_help', ref=hr.ref)
    health = hr.health or {}
    return render(request, 'core/platform/box_help.html', {
        'hr': hr, 'box': hr.box, 'j': F.box_json(hr.box), 'msgs': hr.messages.select_related('author'),
        'health': health, 'hbox': health.get('box') or {}, 'hupd': health.get('updates') or {},
        'alerts': health.get('alerts') or [], 'htap': health.get('taptap') or {}, 'help_open': F.open_count(),
        'others': hr.box.help_requests.exclude(pk=hr.pk).order_by('-updated_at')[:5]})


# ─────────────────────────── packages & hotfixes (core/ehs_hotfix.py)
def _packages_ctx(target, report):
    from . import ehs_hotfix as HF
    return {'pkg': report, 'pkg_rows': HF.view_rows(report), 'pkg_suggest': HF.suggest(report),
            'hotfixes': target.hotfixes.select_related('created_by')[:15] if target.pk else [],
            'op_labels': sorted(HF.OP_LABEL.items(), key=lambda x: x[1]), 'recipes': sorted(HF.RECIPES),
            'hotfix_key': HF.public_key(), 'autopilot': HF.AUTOPILOT}


def _hotfix_post(request, target, act):
    """One POST from the Packages panel of a box or an install."""
    from . import ehs_hotfix as HF
    from .models_fleet import EhsBox
    who = target.appliance_id if isinstance(target, EhsBox) else f'install {target.install_id[:12]}'
    p = request.POST
    try:
        if act == 'hotfix_suggest':
            report = target.packages if isinstance(target, EhsBox) else target.report
            sug = HF.suggest(report or {})
            i = int(p.get('i', -1))
            if not 0 <= i < len(sug):
                raise HF.HotfixError('That suggestion is gone — the box reported again. Look at the list once more.')
            hf = HF.create(target, sug[i]['ops'], title=sug[i]['title'], user=request.user, packages=sug[i]['packages'])
        elif act == 'hotfix_build':
            kind = p.get('op', '')
            op = {'op': kind}
            for f in ('package', 'name', 'uri', 'suites', 'components', 'key_url', 'key_fpr', 'arch', 'release',
                      'priority', 'use', 'url', 'sha256', 'recipe', 'lines', 'file', 'packages'):
                if p.get(f, '').strip():
                    op[f] = p[f].strip()
            if kind == 'components' and 'components' in op:
                op['components'] = op['components'].split()
            ops = [op]
            if p.get('and_retry') and kind not in ('retry', 'rerun_install', 'skip', 'recipe'):
                ops.append({'op': 'retry', 'packages': p.get('package', '').split() or 'failed'})
            hf = HF.create(target, ops, title=p.get('title', ''), user=request.user)
        elif act == 'hotfix_json':
            if not request.user.is_superuser:
                return HttpResponseForbidden('Superusers only.')
            import json
            try:
                ops = json.loads(p.get('ops', '[]'))
            except ValueError:
                raise HF.HotfixError('That is not JSON.') from None
            hf = HF.create(target, ops, title=p.get('title', ''), user=request.user)
        elif act == 'hotfix_cancel':
            hf = get_object_or_404(target.hotfixes, ref=p.get('ref', ''))
            HF.cancel(hf, request.user)
            messages.info(request, f'{hf.ref} cancelled (if the box has not taken it already).')
            _audit(request, target if isinstance(target, EhsBox) else None, 'ehs-hotfix.cancel', f'{who} {hf.ref}')
            return None
        else:
            return None
    except HF.HotfixError as e:
        messages.error(request, str(e))
        return None
    _audit(request, target if isinstance(target, EhsBox) else None, 'ehs-hotfix.send',
           f'{who} {hf.ref}: {hf.title}')
    messages.success(request, f'{hf.ref} signed and waiting: the box takes it at its next check-in '
                              f'({"within 5 minutes — its lifeline" if not isinstance(target, EhsBox) else "within 10 minutes"}) '
                              'and reports back how it went.')
    return None


@agent_required
def installs(request):
    from .models_fleet import EhsInstall
    now = timezone.now()
    show = request.GET.get('show', 'stuck')
    qs = EhsInstall.objects.annotate(open_fix=Count('hotfixes', filter=Q(hotfixes__state__in=('pending', 'applying'))))
    if show == 'stuck':
        qs = qs.filter(last_seen__gte=now - timezone.timedelta(days=2))
    return render(request, 'core/platform/box_installs.html', {
        'items': qs.order_by('-last_seen')[:300], 'show': show, 'now': now,
        'quiet_after': now - timezone.timedelta(minutes=20)})


@agent_required
def install_detail(request, pk):
    from .models_fleet import EhsInstall
    inst = get_object_or_404(EhsInstall, pk=pk)
    if request.method == 'POST':
        act = request.POST.get('action', '')
        if act.startswith('hotfix_'):
            r = _hotfix_post(request, inst, act)
            if r is not None:
                return r
        elif act == 'note':
            inst.note = request.POST.get('note', '')[:300]
            inst.save(update_fields=['note'])
        return redirect('platform_box_install', pk=inst.pk)
    now = timezone.now()
    return render(request, 'core/platform/box_install.html', {
        'inst': inst, 'online': inst.last_seen >= now - timezone.timedelta(minutes=20),
        **_packages_ctx(inst, inst.report or {})})
