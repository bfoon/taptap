"""
EasyHotSpot appliances: "Connect to TapTap" with an email + password + emailed code.

Flow (JSON API, called by the appliance — never by a browser):

  POST /api/appliance/v1/login     {email, password, appliance_id, router_name, hostname, version}
       → 200 {challenge, masked}             a 6-digit code was emailed
       → 409 {code: claimed_same_account | claimed_other_account, release_ticket, owner, router}
  POST /api/appliance/v1/resend    {challenge}
  POST /api/appliance/v1/verify    {challenge, code, appliance_id}
       → 200 {token: ttl_…, router_id, router_name, business, site}   the router exists in the account
  POST /api/appliance/v1/release-request {release_ticket, note}
       → 200 {request_id, owner}   the current owner gets an approve / deny link by email
  GET  /api/appliance/v1/status?appliance_id=&request=
  POST /api/appliance/v1/disconnect   (Authorization: Bearer ttl_…) {appliance_id}

Rules
* One appliance = one active claim = one router (database constraint). A second connection — to the same
  account or another — is refused until it is disconnected (on the appliance, by "Release appliance" on
  the router page, by deleting the router) or the owner approves a release request.
* Reconnecting to the account that had it before reuses the same router, so it is never duplicated.
"""
import hashlib
import json
import logging
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate
from django.core import signing
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import agent as link
from .auth_security import check_code, client_ip, mask, send_code
from .models import Router
from .models_appliance import ApplianceClaim, ApplianceEnrollment, ApplianceReleaseRequest
from .utils import log

logger = logging.getLogger('taptap.appliance')
APPLIANCE_RE = re.compile(r'^EHS(-[A-Z2-7]{4}){4}$')
CHALLENGE_MINUTES = 15
RELEASE_HOURS = 72
TICKET_SECONDS = 30 * 60
TICKET_SALT = 'taptap.appliance.release'


class Refused(Exception):
    def __init__(self, status, message, code='refused', **extra):
        super().__init__(message)
        self.status, self.message, self.code, self.extra = status, message, code, extra


# ─────────────────────────── helpers ───────────────────────────
def _body(request):
    try:
        data = json.loads(request.body or b'{}')
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {k: v for k, v in request.POST.items()}


def _appliance(value):
    v = str(value or '').strip().upper()
    if not APPLIANCE_RE.match(v):
        raise Refused(400, 'This does not look like an EasyHotSpot appliance id.', 'bad_appliance')
    return v


def _throttle(key, limit, seconds, message):
    k = f'tt:appliance:rl:{key}'
    n = cache.get(k, 0)
    if n >= limit:
        raise Refused(429, message, 'rate_limited')
    cache.set(k, n + 1, seconds)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _business_for(user):
    """The account the user may add routers to: their own business, or one where their role manages the network."""
    from .permissions import allowed, role_permissions
    from .team import business_for_user
    biz, member = business_for_user(user)
    if biz is None:
        raise Refused(403, 'This TapTap login has no business to connect the appliance to.', 'no_business')
    if member is not None:
        perms = role_permissions(member.role, getattr(member, 'extra_permissions', ()))
        if not allowed(perms, 'router_agent_register'):
            raise Refused(403, 'Your TapTap role cannot add routers. Ask the business owner to connect the appliance.',
                          'not_allowed')
    return biz


def _owner_emails(claim):
    out = []
    for e in (getattr(claim.business, 'email', ''), getattr(claim.business.user, 'email', ''),
              getattr(claim.claimed_by, 'email', '') if claim.claimed_by_id else ''):
        e = (e or '').strip().lower()
        if e and e not in out:
            out.append(e)
    return out or [claim.business.user.username]


def _send(to, subject, template, ctx):
    try:
        msg = EmailMultiAlternatives(subject=subject, body=render_to_string(f'core/email/{template}.txt', ctx),
                                     from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None), to=list(to))
        msg.attach_alternative(render_to_string(f'core/email/{template}.html', ctx), 'text/html')
        msg.send()
        return True
    except Exception as exc:
        logger.warning('appliance email %s to %s failed: %s', template, to, exc)
        return False


def active_claim(appliance_id):
    return (ApplianceClaim.objects.select_related('business__user', 'router', 'claimed_by')
            .filter(appliance_id=appliance_id, status='active').first())


def release(claim, reason, by=None):
    """Free the appliance: the claim ends and the router's Link token stops working."""
    with transaction.atomic():
        ApplianceClaim.objects.filter(pk=claim.pk).update(status='released', released_at=timezone.now(),
                                                          release_reason=reason[:200])
        from .models import RouterAgent
        RouterAgent.objects.filter(router_id=claim.router_id).update(revoked=True)
        claim.router.agent_commands.filter(status__in=['queued', 'sent']).update(status='cancelled', done_at=timezone.now())
        Router.objects.filter(pk=claim.router_id).update(status='Appliance released', last_error=reason[:200])
        ApplianceReleaseRequest.objects.filter(claim=claim, status='pending').update(status='cancelled',
                                                                                     decided_at=timezone.now())
    log(claim.business, 'EasyHotSpot', f'{claim.router.name}: appliance {claim.appliance_id} released — {reason}',
        router=claim.router)


def _conflict(claim, user, appliance_id):
    from .team import business_for_user
    biz, _ = business_for_user(user)
    same = biz is not None and biz.pk == claim.business_id
    ticket = signing.dumps({'u': user.pk, 'a': appliance_id}, salt=TICKET_SALT)
    owner = mask(_owner_emails(claim)[0])
    if same:
        raise Refused(409, (f'This appliance is already connected to your TapTap account as "{claim.router.name}". '
                            'Disconnect it first — on the appliance, or in TapTap › Routers › '
                            f'{claim.router.name} › Release appliance — then connect again.'),
                      'claimed_same_account', release_ticket=ticket, owner=owner, router=claim.router.name)
    raise Refused(409, ('This appliance is connected to another TapTap account. Ask the owner to disconnect it, or '
                        f'send them a release request: they get an approve / deny link by email ({owner}).'),
                  'claimed_other_account', release_ticket=ticket, owner=owner)


# ─────────────────────────── steps ───────────────────────────
def start(data, ip):
    appliance_id = _appliance(data.get('appliance_id'))
    email = str(data.get('email') or '').strip().lower()
    _throttle(f'ip:{ip}', 20, 900, 'Too many sign-in attempts from this address. Wait 15 minutes.')
    _throttle(f'login:{email}', 10, 3600, 'Too many sign-in attempts for this email. Wait an hour.')
    user = authenticate(username=email, password=str(data.get('password') or ''))
    if not user or not user.is_active:
        raise Refused(401, 'Wrong email or password.', 'bad_login')
    biz = _business_for(user)
    claim = active_claim(appliance_id)
    if claim:
        _conflict(claim, user, appliance_id)
    ok, msg = send_code(user.email or user.username, 'appliance', user=user, ip=ip, business_name=biz.business_name)
    if not ok:
        raise Refused(429 if ('wait' in msg.lower() or 'many' in msg.lower()) else 503, msg, 'email_wait')
    ApplianceEnrollment.objects.filter(appliance_id=appliance_id, status='pending').update(status='expired')
    enr = ApplianceEnrollment.objects.create(
        challenge=secrets.token_urlsafe(24), appliance_id=appliance_id, user=user, business=biz,
        email=user.email or user.username, router_name=str(data.get('router_name') or '')[:120],
        hostname=str(data.get('hostname') or '')[:120], version=str(data.get('version') or '')[:40], ip_address=ip,
        expires_at=timezone.now() + timedelta(minutes=CHALLENGE_MINUTES))
    return {'challenge': enr.challenge, 'masked': mask(enr.email), 'business': biz.business_name,
            'message': msg}


def _pending(challenge):
    enr = ApplianceEnrollment.objects.select_related('user', 'business').filter(challenge=str(challenge or '')).first()
    if not enr or enr.status != 'pending':
        raise Refused(400, 'This sign-in has ended. Start again.', 'challenge_gone')
    if enr.expires_at < timezone.now():
        ApplianceEnrollment.objects.filter(pk=enr.pk).update(status='expired')
        raise Refused(400, 'This sign-in expired. Start again.', 'challenge_gone')
    return enr


def resend(data, ip):
    enr = _pending(data.get('challenge'))
    ok, msg = send_code(enr.email, 'appliance', user=enr.user, ip=ip, business_name=enr.business.business_name)
    if not ok:
        raise Refused(429 if 'wait' in msg.lower() or 'many' in msg.lower() else 503, msg, 'resend_refused')
    return {'message': msg}


def verify(data, ip, site=''):
    enr = _pending(data.get('challenge'))
    if data.get('appliance_id') and _appliance(data.get('appliance_id')) != enr.appliance_id:
        raise Refused(400, 'The appliance does not match this sign-in.', 'bad_appliance')
    ok, msg = check_code(enr.email, 'appliance', data.get('code'))
    if not ok:
        if 'Too many' in msg or 'no longer' in msg or 'expired' in msg:
            ApplianceEnrollment.objects.filter(pk=enr.pk).update(status='blocked')
        raise Refused(400, msg, 'bad_code')
    biz = enr.business
    name = (enr.router_name or f'EasyHotSpot {enr.hostname}'.strip() or 'EasyHotSpot').strip()[:120]
    try:
        with transaction.atomic():
            claim = active_claim(enr.appliance_id)
            if claim:
                _conflict(claim, enr.user, enr.appliance_id)
            # Back to the account that had it before: same router, never a duplicate.
            old = (ApplianceClaim.objects.select_related('router').filter(appliance_id=enr.appliance_id, business=biz,
                                                                          status='released').first())
            if old and old.router_id:
                router = old.router
                Router.objects.filter(pk=router.pk).update(
                    name=name if enr.router_name else router.name, connection_mode='agent', ip_address='',
                    username='', password='', use_ssl=False, status='Waiting for TapTap Link', last_error='')
                router.refresh_from_db()
                reused = True
            else:
                router = Router.objects.create(business=biz, name=name, ip_address='', username='', password='',
                                               api_port=8728, use_ssl=False, connection_mode='agent',
                                               status='Waiting for TapTap Link', last_error='')
                reused = False
            claim = ApplianceClaim.objects.create(appliance_id=enr.appliance_id, business=biz, router=router,
                                                  claimed_by=enr.user, hostname=enr.hostname, version=enr.version,
                                                  claimed_ip=ip)
            token, agent = link.new_token(router)
            from .models import RouterAgent
            RouterAgent.objects.filter(pk=agent.pk).update(pinned_ip=None, identity=enr.hostname[:120],
                                                           board='EasyHotSpot appliance')
            ApplianceEnrollment.objects.filter(pk=enr.pk).update(status='done')
    except IntegrityError:
        raise Refused(409, 'This appliance was connected by someone else a moment ago.', 'claimed_other_account')
    try:
        from .tasks import enqueue_router_sync
        enqueue_router_sync(router, enr.user)
    except Exception:
        logger.info('initial sync for appliance router %s not queued', router.pk)
    log(biz, 'EasyHotSpot', f'{router.name}: appliance {enr.appliance_id} {"reconnected" if reused else "connected"} '
                            f'by {enr.email} from {ip}', router=router)
    _send(_owner_emails(claim), f'EasyHotSpot appliance connected: {router.name}', 'appliance_connected',
          {'router': router, 'claim': claim, 'by': enr.email, 'ip': ip, 'site': site, 'business_name': biz.business_name})
    return {'token': token, 'router_id': router.pk, 'router_name': router.name, 'business': biz.business_name,
            'reused': reused, 'site': site}


def request_release(data, ip, site=''):
    try:
        t = signing.loads(str(data.get('release_ticket') or ''), salt=TICKET_SALT, max_age=TICKET_SECONDS)
    except signing.BadSignature:
        raise Refused(400, 'This request expired. Sign in again on the appliance.', 'ticket_gone')
    from django.contrib.auth.models import User
    user = User.objects.filter(pk=t.get('u'), is_active=True).first()
    claim = active_claim(t.get('a') or '')
    if not user:
        raise Refused(400, 'Sign in again on the appliance.', 'ticket_gone')
    if not claim:
        return {'status': 'free', 'message': 'The appliance is free now — connect again.'}
    _throttle(f'release:{claim.appliance_id}', 3, 86400, 'Three release requests were sent today. Wait for the owner.')
    pending = ApplianceReleaseRequest.objects.filter(claim=claim, requester=user, status='pending',
                                                     expires_at__gt=timezone.now()).first()
    if pending:
        return {'request_id': pending.pk, 'status': 'pending', 'owner': mask(_owner_emails(claim)[0]),
                'message': 'A request is already waiting for the owner.'}
    token = secrets.token_urlsafe(32)
    from .team import business_for_user
    rb, _ = business_for_user(user)
    rr = ApplianceReleaseRequest.objects.create(
        claim=claim, appliance_id=claim.appliance_id, requester=user, requester_email=user.email or user.username,
        requester_business=getattr(rb, 'business_name', '')[:180], note=str(data.get('note') or '')[:300],
        token_hash=_hash(token), expires_at=timezone.now() + timedelta(hours=RELEASE_HOURS), ip_address=ip)
    url = f'{site}/appliance/release/{token}/'
    _send(_owner_emails(claim), f'Approve moving EasyHotSpot appliance "{claim.router.name}"?', 'appliance_release',
          {'claim': claim, 'req': rr, 'url': url, 'hours': RELEASE_HOURS, 'ip': ip,
           'business_name': claim.business.business_name})
    log(claim.business, 'EasyHotSpot', f'{claim.router.name}: {rr.requester_email} asked to take over appliance '
                                       f'{claim.appliance_id}', router=claim.router)
    return {'request_id': rr.pk, 'status': 'pending', 'owner': mask(_owner_emails(claim)[0]),
            'message': f'We emailed the owner ({mask(_owner_emails(claim)[0])}). When they approve, connect again.'}


def status(appliance_id, request_id=None):
    appliance_id = _appliance(appliance_id)
    claim = active_claim(appliance_id)
    out = {'claimed': bool(claim)}
    if request_id:
        rr = ApplianceReleaseRequest.objects.filter(pk=request_id, appliance_id=appliance_id).first()
        if rr:
            if rr.status == 'pending' and rr.expires_at < timezone.now():
                ApplianceReleaseRequest.objects.filter(pk=rr.pk).update(status='expired')
                rr.status = 'expired'
            out['release'] = rr.status
    return out


def disconnect(token, data):
    agent = link.agent_for_token(token)
    if not agent:
        raise Refused(401, 'This appliance is not connected (token unknown or revoked).', 'bad_token')
    appliance_id = _appliance(data.get('appliance_id'))
    claim = ApplianceClaim.objects.select_related('router', 'business').filter(
        appliance_id=appliance_id, router=agent.router, status='active').first()
    if not claim:
        raise Refused(404, 'No connection for this appliance on that router.', 'no_claim')
    release(claim, 'disconnected from the appliance')
    return {'released': True}


# ─────────────────────────── HTTP ───────────────────────────
def _api(fn):
    @csrf_exempt
    def view(request, *a, **kw):
        try:
            return JsonResponse(fn(request, *a, **kw))
        except Refused as e:
            return JsonResponse({'error': e.message, 'code': e.code, **e.extra}, status=e.status)
    view.__name__ = fn.__name__
    return view


def _site(request):
    return link.base_url(request)


@_api
def api_login(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    return start(_body(request), client_ip(request))


@_api
def api_resend(request):
    return resend(_body(request), client_ip(request))


@_api
def api_verify(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    return verify(_body(request), client_ip(request), _site(request))


@_api
def api_release_request(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    return request_release(_body(request), client_ip(request), _site(request))


@_api
def api_status(request):
    return status(request.GET.get('appliance_id'), request.GET.get('request'))


@_api
def api_disconnect(request):
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    auth = request.META.get('HTTP_AUTHORIZATION', '')
    return disconnect(auth[7:].strip() if auth.lower().startswith('bearer ') else '', _body(request))


def release_page(request, token):
    """The owner's approve / deny page (from the email). GET shows, POST decides — mail scanners only GET."""
    rr = (ApplianceReleaseRequest.objects.select_related('claim__router', 'claim__business')
          .filter(token_hash=_hash(token)).first())
    state = 'missing' if not rr else rr.status
    if rr and rr.status == 'pending' and rr.expires_at < timezone.now():
        ApplianceReleaseRequest.objects.filter(pk=rr.pk).update(status='expired')
        state = 'expired'
    if rr and state == 'pending' and rr.claim.status != 'active':
        ApplianceReleaseRequest.objects.filter(pk=rr.pk).update(status='cancelled')
        state = 'cancelled'
    if request.method == 'POST' and rr and state == 'pending':
        decision = request.POST.get('decision')
        if decision in ('approve', 'deny'):
            ApplianceReleaseRequest.objects.filter(pk=rr.pk).update(
                status='approved' if decision == 'approve' else 'denied', decided_at=timezone.now(),
                decided_ip=client_ip(request))
            if decision == 'approve':
                release(rr.claim, f'owner approved the move to {rr.requester_email}')
            state = 'approved' if decision == 'approve' else 'denied'
            _send([rr.requester_email], f'EasyHotSpot appliance: request {state}', 'appliance_release_result',
                  {'req': rr, 'state': state, 'router': rr.claim.router, 'business_name': rr.requester_business})
    return render(request, 'core/appliance_release.html', {'rr': rr, 'state': state})
