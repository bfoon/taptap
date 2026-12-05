"""TapTap Link pages, public agent endpoints, agent registration and notifications."""
import hmac
import json
from datetime import time as dtime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import agent as link
from .mikrotik import MikroTikService
from .models import AgentCommand, NotificationSettings, Router, RouterAgent
from .notify import EVENTS, email_configured, notify, people, prefs, recipients, send_test, set_receives
from .utils import log


def _b(request):
    return request.user.business


def _client_ip(request):
    return request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', '')).split(',')[0].strip()


def _note_refusal(agent, ip, why):
    """Keep the last refused check-ins: per router when known, otherwise per public IP (unknown token)."""
    item = {'at': timezone.localtime().strftime('%d %b %H:%M:%S'), 'ip': ip, 'why': why}
    key = f'tt:link:refused:agent:{agent.pk}' if agent else f'tt:link:refused:ip:{ip}'
    if not cache.get(key + ':n'):
        cache.set(key, item, 86400)
    cache.set(key + ':n', 1, 30)            # at most one write per 30 s per router / IP


def refusal_for(agent):
    """The latest refusal that concerns this router (by router, or by its last public IP)."""
    if not agent:
        return None
    return cache.get(f'tt:link:refused:agent:{agent.pk}') or (cache.get(f'tt:link:refused:ip:{agent.last_ip}') if agent.last_ip else None)


def _unauthorized():
    # RouterOS expects a WWW-Authenticate header on HTTP 401; without it Fetch
    # reports "401 should contain www-authenticate header" instead of a clean
    # authentication failure.
    response = HttpResponse('', status=401, content_type='text/plain')
    response['WWW-Authenticate'] = 'Bearer realm="TapTap Link"'
    return response


# ─────────────────────────── public agent endpoints ───────────────────────────
@csrf_exempt
def agent_poll(request):
    if request.method != 'POST':
        return HttpResponse(status=405)
    ip = _client_ip(request)
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    agent = link.agent_for_token(token)
    if not agent:
        n = cache.get(f'tt:link:bad:{ip}', 0) + 1
        cache.set(f'tt:link:bad:{ip}', n, 600)
        revoked = RouterAgent.objects.select_related('router__business').filter(token_hash=link._hash(token), revoked=True).first() if token else None
        if revoked:
            notify(
                revoked.router.business,
                'link_rejected',
                f'Revoked TapTap Link token used for {revoked.router.name}',
                f'A router at {ip} tried to connect with the revoked token of {revoked.router.name}. It was refused.',
                key=f'link:revoked:{revoked.pk}',
            )
        _note_refusal(None, ip, 'unknown token (revoked, mistyped or from an old install)')
        return _unauthorized()
    if not agent.ip_allowed(ip):
        _note_refusal(agent, ip, f'pinned to {agent.pinned_ip}, came from {ip}')
        notify(
            agent.router.business,
            'link_rejected',
            f'TapTap Link for {agent.router.name} refused from {ip}',
            f'{agent.router.name} is pinned to {agent.pinned_ip}, but a connection came from {ip}. It was refused.',
            key=f'link:pin:{agent.pk}:{ip}',
        )
        return HttpResponse('', status=403, content_type='text/plain')
    if not cache.add(f'tt:link:rate:{agent.pk}', 1, 2):
        return HttpResponse('', content_type='text/plain')
    if len(request.body or b'') > 200_000:
        _note_refusal(agent, ip, f'check-in too large ({len(request.body)} bytes)')
        return HttpResponse('', status=413, content_type='text/plain')
    data = request.POST if request.POST else {}
    if not data:
        from urllib.parse import parse_qsl
        data = dict(parse_qsl(request.body.decode('utf-8', 'ignore'), keep_blank_values=True))
    import logging, time
    started = time.monotonic()
    try:
        script = link.handle_poll(agent, data, ip, link.base_url(request))
    except Exception as exc:
        # A TapTap-side error must never look like "the router cannot reach TapTap": an HTTP 500 is counted as a
        # missed check-in by the router, and a few in a row were reported to the owner as an internet outage.
        # The router reached TapTap: record the check-in (the watchdog must not call it silent) and answer normally,
        # without commands this time. Its status is settled by the next check-in.
        logging.getLogger('taptap.link').exception('TapTap Link check-in failed on TapTap for router %s', agent.router_id)
        try:
            from django.utils import timezone as _tz
            RouterAgent.objects.filter(pk=agent.pk).update(last_seen_at=_tz.now(), last_ip=ip)
            # A heartbeat arriving is not proof that command delivery or traffic
            # ingestion succeeded. Keep the failure visible beside 'Online'.
            Router.objects.filter(pk=agent.router_id).update(
                last_error=f'TapTap Link server processing failed ({type(exc).__name__}); check web logs'
            )
        except Exception:
            pass
        script = ''
    took = time.monotonic() - started
    if took > 6:
        # The router gives up on a check-in after 20 s (8 s before heartbeat v7). Slow answers at busy hours
        # (many active sessions on many routers) show up here before routers start to look offline.
        logging.getLogger('taptap.link').warning(
            'Slow TapTap Link check-in: %s took %.1f s (%s active sessions)', agent.router_id, took, data.get('n', '?'))
    try:   # what TapTap costs this router's line, and what the pace saves (core/link_breath.py)
        from .link_breath import note_traffic
        note_traffic(agent.router_id, len(request.body or b''), len((script or '').encode()), agent=agent)
    except Exception:
        pass
    return HttpResponse(script, content_type='text/plain; charset=utf-8')


def agent_hello(request):
    """Reachability test for routers: no side effects. Confirms the token when one is sent."""
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    token = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
    if token:
        agent = link.agent_for_token(token)
        if not agent:
            _note_refusal(None, _client_ip(request), 'token test: token not accepted')
            return HttpResponse('TapTap Link: reachable, but this token is NOT accepted (revoked or mistyped)', status=401, content_type='text/plain')
        cache.set(f'tt:link:hello:{agent.pk}', {'at': timezone.localtime().strftime('%d %b %H:%M:%S'), 'ip': _client_ip(request)}, 86400)
        return HttpResponse(f'TapTap Link OK - token accepted for {agent.router.name}', content_type='text/plain')
    # Say what arrived, so a router test can tell "no token sent" from "token refused" (keep "server time
    # YYYY-MM-DD HH:MM UTC" first: the heartbeat's clock repair reads it).
    if 'HTTP_AUTHORIZATION' not in request.META:
        note = 'no Authorization header arrived'
    elif not auth.lower().startswith('bearer '):
        note = f'Authorization header arrived but is not "Bearer <token>" ({len(auth)} characters)'
    else:
        note = 'Authorization header arrived with an empty token'
    return HttpResponse(f'TapTap Link OK - server time {timezone.now():%Y-%m-%d %H:%M} UTC - {note}', content_type='text/plain')


@csrf_exempt
def agent_ack(request):
    try:
        cid = int(request.GET.get('c', '0'))
    except ValueError:
        return HttpResponse(status=400)
    ok = link.handle_ack(cid, request.GET.get('n', ''), request.GET.get('s', ''), request.GET.get('r', '')[:400])
    return HttpResponse('ok' if ok else '', status=200 if ok else 404, content_type='text/plain')


@csrf_exempt
def agent_probe(request):
    """TapTap Link: a MikroTik's answer to "check this router" (core/router_probe.receive_link_probe)."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    if len(request.body or b'') > 16_000:
        return HttpResponse('payload too large', status=413, content_type='text/plain')
    try:
        cid = int(request.GET.get('c', '0'))
    except ValueError:
        return HttpResponse(status=400)
    cmd = AgentCommand.objects.select_related('router__business').filter(pk=cid, kind='site_probe').first()
    if not cmd:
        return HttpResponse(status=404)
    if not hmac.compare_digest(link.nonce(cmd), str(request.GET.get('n', ''))):
        return HttpResponse(status=403)
    if cmd.status in ('failed', 'expired', 'cancelled') or cmd.expires_at < timezone.now():
        return HttpResponse(status=410)
    from .router_probe import receive_link_probe
    res = receive_link_probe(cmd, request.body)
    return JsonResponse({'ok': True, 'reachable': res.get('reachable'), 'web': res.get('web')})


@csrf_exempt
def agent_cleanup(request):
    """TapTap Link: a MikroTik's storage scan or clean result (core/router_cleanup.receive_link)."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    if len(request.body or b'') > 96_000:
        return HttpResponse('payload too large', status=413, content_type='text/plain')
    try:
        cid = int(request.GET.get('c', '0'))
    except ValueError:
        return HttpResponse(status=400)
    cmd = AgentCommand.objects.select_related('router__business').filter(pk=cid, kind='cleanup').first()
    if not cmd:
        return HttpResponse(status=404)
    if not hmac.compare_digest(link.nonce(cmd), str(request.GET.get('n', ''))):
        return HttpResponse(status=403)
    if cmd.status in ('failed', 'expired', 'cancelled') or cmd.expires_at < timezone.now():
        return HttpResponse(status=410)
    from .router_cleanup import receive_link
    job = receive_link(cmd, request.body)
    return JsonResponse({'ok': bool(job)})


@csrf_exempt
def agent_nettest(request):
    """TapTap Link: a MikroTik's answer to a network test (core/nettools.receive_link)."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    if len(request.body or b'') > 32_000:       # Speed per device (core/device_lanes.py) answers can reach ~14 KB
        return HttpResponse('payload too large', status=413, content_type='text/plain')
    try:
        cid = int(request.GET.get('c', '0'))
    except ValueError:
        return HttpResponse(status=400)
    cmd = AgentCommand.objects.select_related('router__business').filter(pk=cid, kind='nettest').first()
    if not cmd:
        return HttpResponse(status=404)
    if not hmac.compare_digest(link.nonce(cmd), str(request.GET.get('n', ''))):
        return HttpResponse(status=403)
    if cmd.status in ('failed', 'expired', 'cancelled') or cmd.expires_at < timezone.now():
        return HttpResponse(status=410)
    try:
        from .link_rhythm import heard
        heard(cmd.router_id)
    except Exception:
        pass
    from .nettools import receive_link
    t = receive_link(cmd, request.body)
    return JsonResponse({'ok': bool(t)})


@csrf_exempt
def agent_inventory(request):
    """Receive one signed/chunked RouterOS inventory section from TapTap Link."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    if len(request.body or b'') > 70_000:
        return HttpResponse('payload too large', status=413, content_type='text/plain')
    try:
        cid = int(request.GET.get('c', '0'))
        part = max(0, int(request.GET.get('part', '0')))
    except ValueError:
        return HttpResponse(status=400)
    cmd = AgentCommand.objects.select_related('router__business').filter(pk=cid, kind='inventory_piece').first()
    if not cmd:
        return HttpResponse(status=404)
    if not hmac.compare_digest(link.nonce(cmd), str(request.GET.get('n', ''))):
        return HttpResponse(status=403)
    if cmd.status in ('failed', 'expired', 'cancelled') or cmd.expires_at < timezone.now():
        return HttpResponse(status=410)
    try:   # an upload proves the router alive as much as a check-in (core/link_rhythm.py)
        from .link_rhythm import heard
        heard(cmd.router_id)
    except Exception:
        pass
    try:
        if request.GET.get('fmt') == 't':
            from .agent_inventory import parse_text_rows
            payload = parse_text_rows(request.body)
        else:  # JSON uploads from routers still running the earlier inventory script
            payload = json.loads((request.body or b'[]').decode('utf-8'))
            if isinstance(payload, dict):
                payload = [payload]
            if not isinstance(payload, list):
                raise ValueError('JSON array required')
        from .agent_inventory import receive_inventory_chunk
        result = receive_inventory_chunk(cmd, payload, part=part, final=request.GET.get('final') == '1')
        return JsonResponse({'ok': True, **result})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)[:300]}, status=400)


def _rhythm(agent):
    """The router's check-in rhythm for the Link page (core/link_rhythm.py), or None."""
    if not agent or not agent.last_seen_at:
        return None
    try:
        from .link_rhythm import summary
        return summary(agent)
    except Exception:
        return None


def _breath(router, agent):
    """TapTap's own load on this router for the Link page (core/link_breath.py), or None."""
    if not agent or not agent.last_seen_at:
        return None
    try:
        from .link_breath import summary
        return summary(router, agent)
    except Exception:
        return None


def troubleshooting_steps(site):
    host = site.split('://')[-1].split('/')[0].split(':')[0] or 'your-taptap-address'
    check = 'yes-without-crl'
    return [
        {'title': 'Unfreeze the Link', 'help': 'Use this once if the router stopped checking in (older heartbeats could freeze). It clears the stuck lock and jobs and runs a check-in now; the router then updates itself to the current heartbeat, which recovers on its own.',
         'code': ':global taptapLinkBusy; :set taptapLinkBusy false\n/system script job remove [find where script="taptap-link"]\n/system scheduler enable [find where name="taptap-link"]\n/system script run taptap-link\n:log info "TapTap Link restarted by hand"'},
        {'title': 'Is it running?', 'help': 'The scheduler must be enabled with a short interval, and the log shows every problem the Link meets.',
         'code': '/system scheduler print detail where name="taptap-link"\n/system script print detail where name="taptap-link"\n/system script job print\n/log print where message~"TapTap"'},
        {'title': 'Can the router reach TapTap?', 'help': 'Checks DNS, the clock (HTTPS fails with a wrong date) and HTTPS itself. Expected last line: "TapTap Link OK".',
         'code': f':put [:resolve "{host}"]\n/system clock print\n:put ([/tool fetch url="{site}/api/agent/v1/hello" output=user as-value check-certificate={check} duration=8s idle-timeout=5s]->"data")'},
        {'title': 'Fix the clock and DNS', 'help': 'Only if the date was wrong or the name did not resolve. Sets public NTP and DNS servers.',
         'code': ':do { /system ntp client set enabled=yes servers=pool.ntp.org } on-error={ /system ntp client set enabled=yes server-dns-names=pool.ntp.org }\n/ip dns set servers=1.1.1.1,8.8.8.8\n/system clock print'},
        {'title': 'Certificate problem', 'help': 'If the HTTPS test says "no trusted CA", update RouterOS (newer versions trust public certificates), or on RouterOS 7.19+ enable the built-in trust store.',
         'code': ':do { /certificate settings set builtin-trust-anchors=trusted } on-error={ :put "Not available on this RouterOS - update it" }\n/system package update check-for-updates\n/system package update print'},
        {'title': 'Remove TapTap Link', 'help': 'Removes the Link from this router completely. Also press Revoke in TapTap.',
         'code': '/system scheduler remove [find where name="taptap-link"]\n/system script job remove [find where script="taptap-link"]\n/system script remove [find where name="taptap-link"]\n:global taptapLinkBusy; :set taptapLinkBusy'},
    ]


# ─────────────────────────── owner pages ───────────────────────────
@login_required
@require_POST
def router_agent_register(request):
    """Create a router that is agent-only: no local/private IP is required."""
    name = (request.POST.get('router_name') or '').strip()[:120]
    if not name:
        messages.error(request, 'Enter a router name.')
        return redirect('routers')
    router = Router.objects.create(
        business=_b(request),
        name=name,
        ip_address='',
        username='',
        password='',
        api_port=8728,
        use_ssl=False,
        connection_mode='agent',
        status='Waiting for TapTap Link',
        last_error='',
    )
    token, _agent = link.new_token(router)
    request.session[f'link_token_{router.pk}'] = token
    try:
        from .tasks import enqueue_router_sync
        enqueue_router_sync(router, request.user)
    except Exception as exc:
        messages.warning(request, f'Router created, but initial inventory sync could not be queued yet: {exc}')
    log(router.business, 'TapTap Link', f'{router.name}: registered as an agent-only router', router=router)
    messages.success(request, 'Router created without an IP address. Copy the TapTap Link script into WinBox/New Terminal.')
    return redirect('router_link', pk=router.pk)


@login_required
def router_link(request, pk):
    router = get_object_or_404(_b(request).routers, pk=pk)
    try:
        agent = router.agent
    except RouterAgent.DoesNotExist:
        agent = None
    token = request.session.pop(f'link_token_{router.pk}', None)
    script = link.enrollment_script(router, token, request) if token else ''
    connect_script = link.connect_script(router, token, request) if token else ''
    advanced_script = link.advanced_enrollment_script(router, token, request) if token else ''
    cmds = router.agent_commands.select_related('created_by').order_by('-created_at')[:40]
    return render(request, 'core/router_link.html', {
        'router': router,
        'agent': agent,
        'token': token,
        'script': script,
        'connect_script': connect_script,
        'advanced_script': advanced_script,
        'current_version': link.SCRIPT_VERSION,
        'upgrade_failed': bool(agent and agent.script_version < link.SCRIPT_VERSION
                               and (cache.get(f'tt:link:upgrade-tries:{router.pk}:{link.SCRIPT_VERSION}') or 0) >= 2
                               and not router.agent_commands.filter(kind='self_update', status__in=['queued', 'sent']).exists()),
        'fixes': troubleshooting_steps(link.base_url(request)),
        'last_outage': cache.get(f'tt:link:outage:{router.pk}'),
        'appliance': router.appliance_claims.filter(status='active').select_related('claimed_by').first(),
        'rhythm': _rhythm(agent), 'breath': _breath(router, agent),
        'last_refusal': refusal_for(agent),
        'shared_token': cache.get(f'tt:link:shared:{agent.pk}') if agent else None,
        'shared_text': link.SHARED_TEXT,
        'last_hello': cache.get(f'tt:link:hello:{agent.pk}') if agent else None,
        'pin_refused': bool(agent and agent.last_ip and not agent.ip_allowed(agent.last_ip)),
        'commands': cmds,
        'site': link.base_url(request),
        'https': link.base_url(request).startswith('https://'),
        'tunnel': _tunnel_info(router),
        'tunnel_script': _tunnel_script(),
    })


def _tunnel_script():
    try:
        from .tunnel import existing_router_bootstrap_script, tunnel_enabled
        return existing_router_bootstrap_script() if tunnel_enabled() else ''
    except Exception:
        return ''


@login_required
@require_POST
def router_link_action(request, pk):
    router = get_object_or_404(_b(request).routers, pk=pk)
    action = request.POST.get('action')
    try:
        agent = router.agent
    except RouterAgent.DoesNotExist:
        agent = None

    if action in ('enroll', 'rotate'):
        token, agent = link.new_token(router)
        request.session[f'link_token_{router.pk}'] = token
        # A reinstall usually follows a lost connection; an old pin (Starlink and 4G public IPs change,
        # a second line has its own IP) would refuse the router again on its first check-in.
        if agent and agent.pinned_ip:
            old_pin = agent.pinned_ip
            RouterAgent.objects.filter(pk=agent.pk).update(pinned_ip=None)
            agent.pinned_ip = None
            messages.info(request, f'The IP pin ({old_pin}) was cleared so the reinstalled router is not refused. '
                                   'Set it again under Settings & security once the router checks in, listing every internet line.')
        if action == 'enroll':
            # TapTap Link becomes authoritative. Never keep retrying a private IP
            # from the cloud after the owner has chosen agent mode.
            Router.objects.filter(pk=router.pk).update(
                connection_mode='agent', ip_address='', username='', password='', use_ssl=False,
                status='Waiting for TapTap Link', last_error='',
            )
            try:
                from .tasks import enqueue_router_sync
                enqueue_router_sync(router, request.user)
            except Exception as exc:
                messages.warning(request, f'Link created, but the initial full sync could not be queued yet: {exc}')
        log(router.business, 'TapTap Link', f'{router.name}: token {"created" if action == "enroll" else "rotated"}', router=router)
        messages.success(request, 'New setup script ready — paste the whole block into the router terminal. The token is shown only now.')

    elif action == 'release_appliance':
        from .appliance import release
        claim = router.appliance_claims.filter(status='active').first()
        if claim:
            release(claim, f'released in TapTap by {request.user.email or request.user.username}')
            messages.success(request, f'Appliance {claim.appliance_id} released. It can be connected again to any TapTap account.')
        else:
            messages.info(request, 'No appliance is connected to this router.')

    elif action == 'revoke' and agent:
        agent.revoked = True
        agent.save(update_fields=['revoked'])
        router.agent_commands.filter(status__in=['queued', 'sent']).update(status='cancelled', done_at=timezone.now())
        Router.objects.filter(pk=router.pk).update(status='Not connected', last_error='TapTap Link revoked')
        log(router.business, 'TapTap Link', f'{router.name}: token revoked', router=router)
        messages.success(request, 'TapTap Link revoked. The router can no longer connect. Remove the taptap-link script/scheduler or rotate the token to reconnect.')

    elif action == 'settings' and agent:
        try:
            agent.poll_seconds = max(10, min(120, int(request.POST.get('poll_seconds') or 10)))
        except ValueError:
            pass
        # Several IPs allowed (comma-separated): a router with two internet lines checks in from either.
        import ipaddress
        raw = request.POST.get('pinned_ip', '').replace(';', ',')
        pins, bad = [], []
        for part in (x.strip() for x in raw.split(',')):
            if not part:
                continue
            try:
                ipaddress.ip_address(part)
                if part not in pins:
                    pins.append(part)
            except ValueError:
                bad.append(part)
        if bad:
            messages.error(request, f'Not saved: {", ".join(bad)} is not a valid IP address. Separate several IPs with commas.')
            return redirect('router_link', pk=router.pk)
        agent.pinned_ip = ', '.join(pins)[:255] or None
        agent.allow_scripts = request.POST.get('allow_scripts') == 'on'
        agent.save(update_fields=['poll_seconds', 'pinned_ip', 'allow_scripts'])
        messages.success(request, 'Saved. Rotate the token and reinstall the generated script if you changed the check-in interval.')

    elif action == 'mode':
        requested = request.POST.get('mode')
        if requested == 'api':
            if not router.ip_address or not router.username:
                messages.error(request, 'Direct API credentials were removed when TapTap Link became authoritative. Add the router again as Direct API if you want to switch transport.')
            else:
                Router.objects.filter(pk=router.pk).update(connection_mode='api')
                messages.success(request, 'This router will use the direct RouterOS API.')
        elif requested == 'agent' and agent and not agent.revoked:
            Router.objects.filter(pk=router.pk).update(connection_mode='agent', ip_address='', username='', password='', use_ssl=False)
            messages.success(request, 'This router now uses TapTap Link only.')

    elif action in ('ping', 'reboot', 'backup', 'script', 'cancel'):
        if not agent or agent.revoked:
            messages.error(request, 'Set up TapTap Link first.')
            return redirect('router_link', pk=pk)
        try:
            if action == 'cancel':
                router.agent_commands.filter(pk=request.POST.get('cmd'), status='queued').update(status='cancelled', done_at=timezone.now())
                messages.success(request, 'Command cancelled.')
            elif action == 'ping':
                link.queue(router, 'ping', label='Test connection', user=request.user)
                messages.success(request, 'Test queued — it shows as Done within one check-in.')
            elif action == 'reboot':
                if request.POST.get('confirm', '').strip() != router.name:
                    messages.error(request, f'Type the router name “{router.name}” to confirm.')
                    return redirect('router_link', pk=pk)
                link.queue(router, 'reboot', label='Reboot router', user=request.user, minutes=5)
                messages.success(request, 'Reboot queued. It runs at the next check-in (only if within 5 minutes).')
            elif action == 'backup':
                f = f'taptap-{router.name}-{timezone.localtime():%Y%m%d-%H%M}'.replace(' ', '-')[:60]
                link.queue(router, 'backup', {'file': f}, label='Back up configuration', user=request.user)
                messages.success(request, 'Backup queued.')
            elif action == 'script':
                link.queue(router, 'script', {'source': request.POST.get('source', '').strip()}, label='Custom script', user=request.user, minutes=10)
                messages.success(request, 'Script queued.')
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect('router_link', pk=pk)


@login_required
def router_test(request, pk):
    """Use the Link for agent routers; never fall back to their old local IP."""
    router = get_object_or_404(_b(request).routers, pk=pk)
    if router.connection_mode != 'agent':
        from . import views as direct_views
        return direct_views.router_test(request, pk)
    try:
        agent = router.agent
    except RouterAgent.DoesNotExist:
        messages.error(request, 'TapTap Link has not been created for this router.')
        return redirect('routers')
    if agent.revoked:
        messages.error(request, 'TapTap Link is revoked. Rotate/reinstall the token first.')
        return redirect('routers')
    from .tunnel import tunnel_ready
    if tunnel_ready(router):
        try:
            svc = MikroTikService(router).connect()
            try:
                svc.test()
            finally:
                svc.close()
            messages.success(request, f'{router.name} answered over TapTap Tunnel (RouterOS API). '
                                      'TapTap Link is standing by as the backup channel.')
            return redirect('routers')
        except Exception as exc:
            messages.warning(request, f'TapTap Tunnel test failed ({exc}); testing through TapTap Link instead.')
    link.queue(router, 'ping', label='Router connection test', user=request.user)
    if agent.online:
        messages.success(request, f'{router.name} is checking in through TapTap Link. A test command has been queued.')
    else:
        messages.warning(request, f'{router.name} has not checked in recently. The test will run when TapTap Link reconnects.')
    return redirect('routers')


@login_required
def router_link_status(request, pk):
    router = get_object_or_404(_b(request).routers, pk=pk)
    try:
        a = router.agent
    except RouterAgent.DoesNotExist:
        return JsonResponse({'enrolled': False})
    try:   # someone is looking at this router: check-ins stay fast while they do (core/link_breath.py)
        from .link_breath import watching
        watching(router.business_id)
    except Exception:
        pass
    cmds = [
        {'id': c.id, 'label': c.label, 'status': c.status, 'status_label': c.get_status_display(), 'result': c.result,
         'at': c.created_at.isoformat()}
        for c in router.agent_commands.order_by('-created_at')[:15]
    ]
    return JsonResponse({
        'enrolled': bool(a.enrolled_at), 'online': a.online, 'revoked': a.revoked,
        'last_seen': a.last_seen_at.isoformat() if a.last_seen_at else None,
        'ip': a.last_ip, 'identity': a.identity, 'version': a.ros_version, 'board': a.board,
        'uptime': a.uptime, 'cpu': a.cpu_load, 'mem_free': a.memory_free, 'mem_total': a.memory_total,
        'sessions': a.active_sessions, 'polls': a.polls, 'commands': cmds,
        'last_error': router.last_error,
        'traffic_seen_at': (cache.get(f'tt:tr:now:{router.pk}') or {}).get('at'),
        'interface_rates_at': (cache.get(f'tt:linkrates:{router.pk}') or {}).get('at'),
        'tunnel': _tunnel_info(router),
    })


def _tunnel_info(router):
    try:
        from .tunnel import tunnel_summary
        return tunnel_summary(router)
    except Exception:
        return {'enabled': False}


# ─────────────────────────── notifications ───────────────────────────
@login_required
def notifications(request):
    business = _b(request)
    s = prefs(business)
    if request.method == 'POST':
        s.enabled = request.POST.get('enabled') == 'on'
        s.daily_summary = request.POST.get('daily_summary') == 'on'
        try:
            s.summary_hour = max(0, min(23, int(request.POST.get('summary_hour') or 8)))
        except ValueError:
            pass
        try:
            dm = int(request.POST.get('digest_minutes') or s.digest_minutes)
            if dm in dict(s.DIGEST_CHOICES):
                s.digest_minutes = dm
        except ValueError:
            pass
        s.extra_recipients = ', '.join(x.strip() for x in request.POST.get('extra_recipients', '').replace(';', ',').split(',') if '@' in x)[:500]

        def t(v):
            try:
                h, m = (v or '').split(':')[:2]
                return dtime(int(h), int(m))
            except (ValueError, TypeError):
                return None

        s.quiet_start, s.quiet_end = t(request.POST.get('quiet_start')), t(request.POST.get('quiet_end'))
        s.events = {k: request.POST.get(f'ev_{k}') for k in EVENTS if request.POST.get(f'ev_{k}') in ('instant', 'digest', 'off')}
        s.save()
        if request.POST.get('people_form') == '1':          # "Who receives these": one switch per person
            on = set(request.POST.getlist('recv'))
            for p in people(business, s):
                set_receives(business, p['key'], p['key'] in on, request.user)
        messages.success(request, 'Notification settings saved.')
        email = request.POST.get('business_email', '').strip().lower()
        if not email and business.email:
            business.email = ''
            business.save(update_fields=['email'])
        elif email and email != (business.email or '').lower():
            from .views_auth import start_email_change
            resp = start_email_change(request, email, '/notifications/')
            if resp:
                return resp
        return redirect('notifications')
    from datetime import timedelta as _td
    from django.db.models import Count
    groups = {}
    icons = {'Routers': 'bi-router', 'Network': 'bi-diagram-3', 'Hotspot': 'bi-wifi', 'Security': 'bi-shield-lock', 'Business': 'bi-briefcase'}
    for key, (label, help_, default, sev, group) in EVENTS.items():
        groups.setdefault(group, {'icon': icons.get(group, 'bi-bell'), 'events': []})['events'].append(
            {'key': key, 'label': label, 'help': help_, 'mode': (s.events or {}).get(key) or default, 'default': default, 'severity': sev})
    now = timezone.now()
    week = business.notifications.filter(created_at__gte=now - _td(days=7))
    by_status = dict(week.values_list('status').annotate(n=Count('id')))
    days = []
    for i in range(6, -1, -1):
        d = timezone.localdate() - _td(days=i)
        days.append({'day': d, 'n': week.filter(created_at__date=d).count()})
    peak = max([x['n'] for x in days] + [1])
    for x in days:
        x['pct'] = round(x['n'] * 100 / peak)
    next_digest = (s.last_digest_at + _td(minutes=s.digest_minutes)) if s.last_digest_at else None
    if next_digest and next_digest < now:
        next_digest = now
    summary_at = timezone.localtime(now).replace(hour=s.summary_hour, minute=0, second=0, microsecond=0)
    if summary_at <= timezone.localtime(now):
        summary_at += _td(days=1)
    last_sent = business.notifications.filter(status='sent').order_by('-sent_at').first()
    return render(request, 'core/notifications.html', {
        's': s, 'groups': groups, 'to': recipients(business, s), 'configured': email_configured(),
        'recent': business.notifications.all()[:200], 'hours': range(24),
        'stats': {'sent': by_status.get('sent', 0), 'failed': by_status.get('failed', 0), 'waiting': by_status.get('digest', 0) + by_status.get('queued', 0),
                  'off': by_status.get('skipped', 0), 'days': days, 'last_sent': last_sent, 'next_digest': next_digest, 'summary_at': summary_at,
                  'digest_waiting': business.notifications.filter(status='digest').count()},
        'presets': {
            'calm': {k: ('instant' if v[3] == 'critical' else 'digest') for k, v in EVENTS.items()},
            'balanced': {k: v[2] for k, v in EVENTS.items()},
            'essentials': {k: ('instant' if v[3] == 'critical' else 'digest' if v[3] == 'warning' else 'off') for k, v in EVENTS.items()},
            'everything': {k: 'instant' for k in EVENTS},
        },
        'main_email': business.email or request.user.email,
        'people': people(business, s),
    })


@login_required
@require_POST
def notifications_test(request):
    try:
        to = send_test(_b(request))
        messages.success(request, f'Test email sent to {to}.')
    except Exception as exc:
        messages.error(request, f'Could not send the test email: {exc}')
    return redirect('notifications')


@login_required
@require_POST
def notifications_resend(request):
    """Failed emails: try them again with the next delivery (within a minute)."""
    business = _b(request)
    n = business.notifications.filter(status='failed').update(status='queued', error='')
    messages.success(request, f'{n} email(s) will be tried again within a minute.' if n else 'Nothing to send again.')
    return redirect('notifications')


@csrf_exempt
def notifications_me_off(request, token):
    """Personal unsubscribe link: stops THIS person's emails for THIS business only (no login needed).
    Mail apps' one-click "Unsubscribe" POSTs here directly (RFC 8058); in a browser we ask first."""
    from .models import NotificationRecipient
    r = NotificationRecipient.objects.filter(token=token).select_related('business', 'user').first() if len(token) >= 20 else None
    if not r:
        return HttpResponse('This link is not valid any more.', status=404, content_type='text/plain')
    who = (r.user.email if r.user_id else r.email)
    if request.method == 'POST':
        if r.receives:
            r.receives = False
            r.save(update_fields=['receives', 'updated_at'])
            log(r.business, 'Notifications', f'{who} unsubscribed from email notifications')
        return HttpResponse(f'{who} will not receive email notifications from {r.business.business_name} any more. '
                            f'An owner or admin can switch you back on under Notifications in TapTap.', content_type='text/plain')
    return render(request, 'core/notifications_off.html', {'s': None, 'person': r, 'who': who, 'business': r.business})


def notifications_off(request, token):
    """One-click 'turn off all emails' link from the email footer (no login needed)."""
    s = NotificationSettings.objects.filter(unsubscribe_token=token).select_related('business').first() if len(token) >= 20 else None
    if not s:
        return HttpResponse('This link is not valid any more.', status=404, content_type='text/plain')
    if request.method == 'POST':
        s.enabled = False
        s.save(update_fields=['enabled'])
        return HttpResponse(f'Email notifications for {s.business.business_name} are off. Turn them back on under Notifications in TapTap.', content_type='text/plain')
    return render(request, 'core/notifications_off.html', {'s': s})
