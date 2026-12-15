"""EasySign on TapTap (core/easysign.py):

    POST /api/easysign/v1/sync          boxes (signed like the fleet check-in): blocks, witnesses, proofs, alarms
    GET/POST /easysign/verify/          anybody: drop a signed PDF to check it — even when its box is off
    GET  /easysign/verify/<ref>/        the record of one document
    GET  /platform/boxes/easysign/      TapTap staff: the network of EasySign servers, their ledgers, the alarms
"""
import json
import time

from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import easysign as E
from .appliance import APPLIANCE_RE, Refused, _api
from .models_easysign import EasySignAlarm, EasySignBlock, EasySignDoc, EasySignServer, EasySignSettings
from .models_fleet import EhsBox
from .views_fleet import agent_required

MAX_BODY = 4 * 1024 * 1024
MAX_PDF = 40 * 1024 * 1024
CLOCK_SKEW = 15 * 60


def _signed(request):
    from .ehs_fleet import _verify
    if request.method != 'POST':
        raise Refused(405, 'POST only', 'method')
    raw = request.body or b''
    if len(raw) > MAX_BODY:
        raise Refused(413, 'Too large.', 'too_large')
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(400, 'Not JSON.', 'bad_json')
    if not isinstance(data, dict) or data.get('v') != 1:
        raise Refused(400, 'Unknown version.', 'bad_version')
    aid = str(data.get('aid') or '').strip().upper()
    sig = str(request.META.get('HTTP_X_EHS_SIGNATURE') or '').lower()
    if not APPLIANCE_RE.match(aid):
        raise Refused(400, 'Not an EasyHotSpot appliance id.', 'bad_appliance')
    box = EhsBox.objects.filter(appliance_id=aid).first()
    if box is None:
        raise Refused(404, 'TapTap does not know this box yet: it joins EasySign after its first check-in.',
                      'unknown_box')
    if not E.HEX128.match(sig) or not _verify(box.pub, raw, sig):
        raise Refused(403, 'Not signed by the key TapTap knows for this box.', 'bad_sig')
    try:
        ts = int(data.get('ts'))
    except (TypeError, ValueError):
        ts = 0
    if abs(time.time() - ts) > CLOCK_SKEW:
        raise Refused(400, "The box's clock is wrong.", 'clock', now=int(time.time()))
    return box, data


@_api
def api_sync(request):
    box, data = _signed(request)
    if not EasySignSettings.get().on:
        raise Refused(503, 'EasySign witnessing is paused on TapTap.', 'paused')
    return E.sync(box, data)


# ─────────────────────────── anybody: check a PDF ───────────────────────────
def _ctx(doc):
    return {'doc': doc, **E.doc_proof(doc)}


@csrf_exempt
def verify(request):
    ctx = {}
    if request.method == 'POST':
        up = request.FILES.get('pdf')
        if not up:
            ctx['err'] = 'Choose the PDF to check.'
        elif up.size > MAX_PDF:
            ctx['err'] = 'That file is too large to be one EasySign made.'
        else:
            r = E.check_copy(up.read())
            ctx.update({'verdict': r['verdict'], 'sha': r['sha'], 'fname': up.name})
            if r['doc']:
                ctx.update(_ctx(r['doc']))
    return render(request, 'core/easysign/verify.html', ctx)


def verify_ref(request, ref):
    doc = EasySignDoc.objects.filter(ref=ref.upper()).select_related('box', 'block').order_by('-received').first()
    if doc is None:
        return render(request, 'core/easysign/verify.html', {'missing': ref.upper()[:16]}, status=404)
    return render(request, 'core/easysign/verify.html', {'by_ref': True, **_ctx(doc)})


# ─────────────────────────── TapTap staff ───────────────────────────
@agent_required
def platform(request):
    now = timezone.now()
    if request.method == 'POST' and request.user.is_superuser:
        st = EasySignSettings.get()
        st.on = request.POST.get('on') == 'on'
        try:
            st.witnesses = max(1, min(9, int(request.POST.get('witnesses') or 3)))
        except ValueError:
            pass
        st.save()
    servers = (EasySignServer.objects.select_related('box')
               .annotate(given=Count('box__easysign_blocks', distinct=True)).order_by('-last_sync'))
    rows = []
    for s in servers[:300]:
        blocks = EasySignBlock.objects.filter(box=s.box, epoch=s.epoch)
        seen = (blocks.annotate(n=Count('witnesses', filter=~Q(witnesses__aid=E.TAPTAP))).filter(n__gt=0).count())
        rows.append({'s': s, 'covered': seen, 'online': s.last_sync and s.last_sync >= now - E.ACTIVE,
                     'alarms': EasySignAlarm.objects.filter(about=s.box).exclude(kind='reset').count()})
    return render(request, 'core/platform/easysign.html', {
        'tab': 'easysign', 'ov': E.overview(now), 'rows': rows, 'st': EasySignSettings.get(),
        'alarms': EasySignAlarm.objects.select_related('reporter', 'about')[:50],
        'docs': EasySignDoc.objects.select_related('box', 'block')[:30]})
