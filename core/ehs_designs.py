"""EasyHotSpot boxes: the Portal Studio page and the Voucher Studio designs on the box, both ways.

Portal pages need nothing new: a box takes TapTap's portal install like a MikroTik (core/portal_deploy.py) —
it keeps the pages TapTap downloads into its hotspot folder, shows them to its customers and can pass them on to
the MikroTiks it runs. EasyHotSpot's own page stays on the box: its owner can switch back in one click.

What this adds:

* **Voucher designs.** A box prints its own vouchers, so it gets every Voucher Studio design as one file
  (``/p/ehs-files/<token>/voucher-designs.json`` → ``easyhotspot/voucher-designs.json`` on the box): TapTap's card
  renderer, the business details and the designs. Only boxes get it — a MikroTik is never sent this file.
* **Self-healing.** A box's TapTap Link heartbeat carries ``vd``: the version of the designs it holds. When it is
  not TapTap's, TapTap sends them again (at most every RESEND seconds) — no lost command leaves a box behind,
  and an edited design reaches every box within a heartbeat.
* **What the box shows.** The heartbeat also carries ``pm`` (what its customers see: TapTap's page, a design the
  owner picked, or EasyHotSpot's page) and ``pd`` (the TapTap page it holds): the Portal Studio router list says
  so for each box. A box without this update sends none of these fields; nothing changes for it.
"""
import hashlib
import json
import logging

from django.core import signing
from django.core.cache import cache
from django.http import Http404, HttpResponse

logger = logging.getLogger('taptap.ehs')

SALT = 'taptap-ehs-designs'
TOKEN_MAX_AGE = 2 * 3600
DST = 'easyhotspot/voucher-designs.json'
RESEND = 600                       # seconds between two sends to a box that still reports an old version
STATE_KEY = 'tt:ehs:box:{}'        # what the box reported last: pm / pd / vd
SENT_KEY = 'tt:ehs:vd:sent:{}'
VERSION_KEY = 'tt:ehs:vd:version:{}'
MODES = {'taptap': 'Customers see it on the box', 'design': 'Kept on the box — it shows a design picked on the box',
         'ehs': "Kept on the box — it shows EasyHotSpot's own page"}


def is_box(router):
    """An EasyHotSpot appliance (its Link heartbeat or its API both say board EasyHotSpot)."""
    boards = [getattr(router, 'board', '') or '']
    try:
        boards.append(router.agent.board or '')
    except Exception:
        pass
    return any('easyhotspot' in str(b).lower() for b in boards)


def boxes(business):
    return [r for r in business.routers.all().select_related('agent') if is_box(r)]


# ───────────────────────────────────────── the designs file ─────────────────────────────────────────

def _static(path):
    from .views_studio import STATIC_DIR
    try:
        return (STATIC_DIR / path).read_text(encoding='utf-8')
    except OSError:
        return ''


def renderer():
    """What TapTap's own print page loads: the QR library and the card renderer."""
    return _static('vendor/qrcode.js') + '\n;\n' + _static('studio/voucher-render.js')


def _designs(business):
    from .features import enabled
    if not enabled(business, 'voucher_designer'):
        return []                  # plans without the designer print the plain card: the box keeps its own slips
    return [{'id': d.pk, 'name': d.name, 'is_default': d.is_default, 'config': d.config or {},
             'updated_at': d.updated_at.isoformat() if d.updated_at else ''}
            for d in business.voucher_designs.all()]


def bundle(business, base=''):
    from .views_studio import PAPERS, business_ctx
    rend = renderer()
    body = {'kind': 'taptap-voucher-designs', 'business': business_ctx(business),
            'papers': {k: list(v) for k, v in PAPERS.items()}, 'designs': _designs(business),
            'renderer': rend, 'origin': base}
    body['version'] = version(business, body)
    return body


def version(business, body=None):
    """16 hex characters that change when a design, the business details or the renderer change."""
    if body is None:
        hit = cache.get(VERSION_KEY.format(business.pk))
        if hit:
            return hit
        body = bundle(business)
    blob = json.dumps({k: body[k] for k in ('business', 'papers', 'designs')}, sort_keys=True, default=str)
    v = hashlib.sha1((blob + hashlib.sha1(body['renderer'].encode()).hexdigest()).encode()).hexdigest()[:16]
    cache.set(VERSION_KEY.format(business.pk), v, 300)
    return v


def changed(business):
    """A design was saved, deleted or made default: boxes get it at their next heartbeat."""
    cache.delete(VERSION_KEY.format(business.pk))
    for r in boxes(business):
        cache.delete(SENT_KEY.format(r.pk))
    try:
        from .tasks import push_ehs_designs
        if cache.add(f'tt:ehs:vd:push:{business.pk}', 1, 20):
            push_ehs_designs.apply_async((business.pk,), countdown=20)
    except Exception as exc:
        logger.info('voucher designs for boxes not queued: %s', exc)


def make_token(router):
    return signing.dumps({'b': router.business_id, 'r': router.pk}, salt=SALT)


def read_token(token):
    try:
        return signing.loads(token, salt=SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature:
        return None


def designs_file(request, token):
    """Public, token-protected: the box downloads its voucher designs from here."""
    from .models import Router
    data = read_token(token)
    router = Router.objects.select_related('business').filter(pk=(data or {}).get('r'),
                                                              business_id=(data or {}).get('b')).first() if data else None
    if not router or not is_box(router):
        raise Http404
    from .agent import base_url
    resp = HttpResponse(json.dumps(bundle(router.business, base_url(request))), content_type='application/json')
    resp['Cache-Control'] = 'no-store'
    return resp


# ───────────────────────────────────────── sending ─────────────────────────────────────────

def script(base, token, check):
    from .agent import rs
    url = f'{base}/p/ehs-files/{token}/voucher-designs.json'
    return (f'/tool fetch url={rs(url)} dst-path={rs(DST)} check-certificate={check} duration=60s idle-timeout=30s; '
            ':log info "TapTap: voucher designs sent to this EasyHotSpot box"')


def push(router, base=None, user=None):
    """Send the designs to one box now (Direct/Tunnel: a script over the API; Link: a queued command)."""
    from .agent import base_url, tls_flag
    if not is_box(router):
        return False, f'{router.name} is not an EasyHotSpot box.'
    base = (base or base_url()).rstrip('/')
    if not base.startswith(('http://', 'https://')):
        return False, 'Set SITE_URL in .env so boxes know where to download the designs from.'
    token = make_token(router)
    v = version(router.business)
    try:
        from .linkops import uses_link
        if uses_link(router):
            from . import agent as link
            from .models import AgentCommand
            if AgentCommand.objects.filter(router=router, kind='ehs_designs', status='queued').exists():
                return True, f'{router.name}: already waiting for the box.'
            link.queue(router, 'ehs_designs', {'token': token, 'base': base, 'v': v}, label='Send the voucher designs',
                       user=user, minutes=60)
        else:
            from .portal_deploy import _run_script
            _run_script(router, script(base, token, tls_flag(base)))
    except Exception as exc:
        logger.info('voucher designs to %s: %s', router, exc)
        return False, f'{router.name}: {exc}'
    cache.set(SENT_KEY.format(router.pk), v, RESEND)
    return True, f'{router.name}: voucher designs sent.'


def push_business(business_id):
    from .models import Business
    business = Business.objects.filter(pk=business_id).first()
    if not business:
        return []
    cache.delete(f'tt:ehs:vd:push:{business_id}')
    return [push(r) for r in boxes(business)]


def link_command_body(cmd, check):
    p = cmd.params or {}
    token, base = str(p.get('token', '')), str(p.get('base', '')).rstrip('/')
    if not read_token(token) or not base.startswith(('http://', 'https://')):
        raise ValueError('The voucher designs link expired — TapTap sends a new one at the next heartbeat.')
    return script(base, token, check)


# ───────────────────────────────────────── the heartbeat ─────────────────────────────────────────

def note_heartbeat(router, data):
    """From core.agent.handle_poll: remember what the box shows; send designs it does not have yet."""
    data = data or {}
    if 'vd' not in data and 'pm' not in data:
        return False                                  # a MikroTik, or a box without this update
    state = {k: str(data.get(k, ''))[:40] for k in ('pm', 'pd', 'vd')}
    cache.set(STATE_KEY.format(router.pk), state, 3600)
    if 'vd' not in data:
        return False
    want = version(router.business)
    if state['vd'] == want[:16] or cache.get(SENT_KEY.format(router.pk)) == want:
        return False
    if not _designs(router.business) and not state['vd']:
        return False                                  # nothing to send, and the box has nothing: in step
    ok, _ = push(router)
    return ok


def box_state(router):
    """For the Portal Studio router list."""
    st = cache.get(STATE_KEY.format(router.pk))
    if not st:
        return None
    want = version(router.business)[:16]
    have_designs = bool(_designs(router.business))
    return {'shows': st.get('pm', ''), 'label': MODES.get(st.get('pm', ''), ''),
            'vouchers': 'up to date' if st.get('vd') == want or not have_designs else 'being sent'}
