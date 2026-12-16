"""
EasyHotSpot package hotfixes: TapTap's half of the box's "skip it, report it, fix it" package loop.

On the box, packaging/ehs-pkg.py installs every system package every way it can (release, other names, backports,
a .deb, a recipe); what still fails is written to its package report. TapTap gets that report

    · with the box's regular check-in (core/ehs_fleet.py):  data["pkg"]  → EhsBox.packages
    · from an install that could not finish, over its lifeline:  POST /api/fleet/v1/lifeline  → EhsInstall

and answers with hotfixes: a list of declared operations — never a script —

    apt_source  {name, uri (https), suites, components, key_url (https), key_fpr (40 hex), arch?}
    components  {components: [...]}           backports  {packages: [...]}
    pin         {package, release "o=…", priority ≤ 990}
    alias       {package, use: [...]}          deb  {package, url (https), sha256}
    recipe      {package, recipe}              debconf  {lines: ["pkg question type value"]}
    disable_source {file}                      mirror  {uri (https)}
    skip / unskip {package}                    retry  {packages: "failed" | [...]}      rerun_install {}

signed with TapTap's Ed25519 hotfix key (sha256 of the canonical JSON, like the box signs its check-ins). The box
pinned that key (the first answer names it, or the release ships packaging/taptap-hotfix.pub), checks the
signature, that the hotfix names it, has not expired and was not applied before, and every operation again — then
applies it and retries. The result comes back with the next check-in: applied · failed · refused, with its steps and
what still fails.

The playbook (suggest()) proposes fixes from the failure reason and the box's release — one click on the box's
page. With EHS_HOTFIX_AUTOPILOT=1 TapTap sends the safe ones by itself (once per package per 6 hours).
"""
import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from .models_fleet import EhsHotfix, EhsHotfixKey, EhsInstall

logger = logging.getLogger('taptap.hotfix')
LIFETIME = timedelta(days=3)
AUTOPILOT = os.getenv('EHS_HOTFIX_AUTOPILOT', '') in ('1', 'true', 'yes')
AUTO_GAP = timedelta(hours=6)
SAFE_OPS = {'components', 'backports', 'retry', 'recipe', 'mirror'}

PKG_RE = re.compile(r'^[a-z0-9][a-z0-9+.\-]{0,80}$')
NAME_RE = re.compile(r'^[a-z0-9][a-z0-9\-]{0,40}$')
FPR_RE = re.compile(r'^[0-9A-F]{40}$')
SHA_RE = re.compile(r'^[0-9a-f]{64}$')
SUITE_RE = re.compile(r'^[a-z0-9][a-z0-9.\-/]{0,60}$')
COMP_RE = re.compile(r'^[a-z0-9][a-z0-9.\-]{0,40}$')
URI_RE = re.compile(r'^https://[A-Za-z0-9.\-]{1,200}(:\d{1,5})?(/[A-Za-z0-9._~%/+\-]*)?$')
DEBCONF_RE = re.compile(r'^[a-z0-9][a-z0-9+.\-]{0,80} [A-Za-z0-9_./\-]{1,120} (boolean|string|select|note|multiselect)'
                        r' [^\n\r]{0,300}$')
SOURCE_FILE_RE = re.compile(r'^[A-Za-z0-9_.\-]{1,100}\.(list|sources)$')
RECIPES = {'asterisk-source': 'asterisk'}           # recipes the box ships (packaging/recipes/*.sh) → their package
OPS = {'apt_source', 'components', 'backports', 'pin', 'alias', 'deb', 'recipe', 'debconf', 'disable_source', 'retry',
       'rerun_install', 'skip', 'unskip', 'mirror'}
OP_LABEL = {'apt_source': 'Add a repository', 'components': 'Switch on archive components',
            'backports': 'Take it from backports', 'pin': 'Pin a version', 'alias': 'Use another package name',
            'deb': 'Install a .deb from an address', 'recipe': 'Build it (recipe)', 'debconf': 'Answer installer questions',
            'disable_source': 'Switch off a broken repository', 'mirror': 'Use another mirror',
            'retry': 'Try again', 'rerun_install': 'Run the installer again', 'skip': 'Skip it for good',
            'unskip': 'Put it back on the list'}
REASON_LABEL = {'no_candidate': 'not in the archive', 'dependency': 'missing dependencies', 'held': 'held packages',
                'conffile': 'a config-file question', 'lock': 'apt was busy', 'dpkg_interrupted': 'dpkg left half-way',
                'disk_full': 'disk full', 'hash_mismatch': 'download corrupted', 'service_failed': 'its service failed',
                'offline': 'no internet', 'dpkg_error': 'dpkg error', 'recipe_failed': 'the build failed',
                'deb_failed': 'the .deb failed', 'unknown': 'unknown'}


# ─────────────────────────── the key
def _key():
    env = os.getenv('EHS_HOTFIX_SIGNING_KEY', '').strip().lower()
    if re.fullmatch(r'[0-9a-f]{64}', env):
        priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(env))
        return priv, priv.public_key().public_bytes_raw().hex()
    k = EhsHotfixKey.objects.order_by('id').first()
    if k is None:
        priv = Ed25519PrivateKey.generate()
        k = EhsHotfixKey.objects.create(private=priv.private_bytes_raw().hex(),
                                        public=priv.public_key().public_bytes_raw().hex())
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(k.private)), k.public


def public_key():
    hit = cache.get('tt:hotfix:pub')
    if hit:
        return hit
    pub = _key()[1]
    cache.set('tt:hotfix:pub', pub, 3600)
    return pub


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def sign(body):
    priv, _ = _key()
    return priv.sign(hashlib.sha256(canonical(body)).digest()).hex()


# ─────────────────────────── checking operations (the box checks again; this keeps staff mistakes here)
class HotfixError(ValueError):
    pass


def check_op(op):
    if not isinstance(op, dict) or op.get('op') not in OPS:
        raise HotfixError('unknown operation')
    k = op['op']
    clean = {'op': k}
    if k in ('alias', 'deb', 'recipe', 'skip', 'unskip'):
        if not PKG_RE.match(str(op.get('package', ''))):
            raise HotfixError(f'{OP_LABEL[k]}: bad package name')
        clean['package'] = op['package']
    if k == 'apt_source':
        for f, rx in (('name', NAME_RE), ('uri', URI_RE), ('key_url', URI_RE), ('key_fpr', FPR_RE)):
            v = str(op.get(f, '')).strip()
            if f == 'key_fpr':
                v = v.replace(' ', '').upper()
            if not rx.match(v):
                raise HotfixError(f'Repository: {f} is missing or not valid (addresses must be https)')
            clean[f] = v
        suites = str(op.get('suites', '')).split()
        comps = str(op.get('components') or 'main').split()
        if not suites or not all(SUITE_RE.match(s) for s in suites) or not all(COMP_RE.match(c) for c in comps):
            raise HotfixError('Repository: bad suites or components')
        clean.update(suites=' '.join(suites), components=' '.join(comps))
        if op.get('arch'):
            if not re.fullmatch(r'[a-z0-9]{2,12}', str(op['arch'])):
                raise HotfixError('Repository: bad architecture')
            clean['arch'] = op['arch']
    elif k == 'components':
        comps = op.get('components')
        comps = comps.split() if isinstance(comps, str) else comps
        if not isinstance(comps, list) or not comps or not all(COMP_RE.match(str(c)) for c in comps):
            raise HotfixError('Components: bad list')
        clean['components'] = [str(c) for c in comps]
    elif k == 'backports':
        p = op.get('packages') or []
        p = p.split() if isinstance(p, str) else p
        if not all(PKG_RE.match(str(x)) for x in p):
            raise HotfixError('Backports: bad package names')
        clean['packages'] = [str(x) for x in p]
    elif k == 'pin':
        if not re.fullmatch(r'[a-z0-9+.\-*]{1,80}', str(op.get('package', ''))) or \
                not re.fullmatch(r'[a-zA-Z]=[A-Za-z0-9.\-_ ]{1,60}', str(op.get('release', ''))):
            raise HotfixError('Pin: package and release (like o=Debian Backports) needed')
        try:
            pr = int(op.get('priority'))
        except (TypeError, ValueError):
            raise HotfixError('Pin: priority must be a number') from None
        if not -10 <= pr <= 990:
            raise HotfixError('Pin: priority between -10 and 990')
        clean.update(package=op['package'], release=op['release'], priority=pr)
    elif k == 'alias':
        use = op.get('use')
        use = use.replace(',', ' ').split() if isinstance(use, str) else use
        if not isinstance(use, list) or not use or not all(PKG_RE.match(str(x)) for x in use):
            raise HotfixError('Other name: bad package names')
        clean['use'] = [str(x) for x in use][:5]
    elif k == 'deb':
        url, sha = str(op.get('url', '')).strip(), str(op.get('sha256', '')).strip().lower()
        if not URI_RE.match(url) or not SHA_RE.match(sha):
            raise HotfixError('.deb: an https address and its sha256 are needed')
        clean.update(url=url, sha256=sha)
    elif k == 'recipe':
        r = str(op.get('recipe', ''))
        if r not in RECIPES:
            raise HotfixError('Recipe: the box has no such recipe')
        clean['recipe'] = r
    elif k == 'debconf':
        lines = op.get('lines')
        lines = [l.strip() for l in lines.splitlines() if l.strip()] if isinstance(lines, str) else lines
        if not isinstance(lines, list) or not lines or not all(DEBCONF_RE.match(str(l)) for l in lines):
            raise HotfixError('Installer answers: each line is "package question type value"')
        clean['lines'] = lines[:20]
    elif k == 'disable_source':
        if not SOURCE_FILE_RE.match(str(op.get('file', ''))):
            raise HotfixError('Broken repository: the file name in /etc/apt/sources.list.d/')
        clean['file'] = op['file']
    elif k == 'mirror':
        if not URI_RE.match(str(op.get('uri', ''))):
            raise HotfixError('Mirror: an https address')
        clean['uri'] = op['uri']
    elif k == 'retry':
        p = op.get('packages', 'failed')
        if p not in ('failed', '', None):
            p = p.split() if isinstance(p, str) else p
            if not isinstance(p, list) or not all(PKG_RE.match(str(x)) for x in p):
                raise HotfixError('Try again: bad package names')
            clean['packages'] = [str(x) for x in p]
        else:
            clean['packages'] = 'failed'
    return clean


# ─────────────────────────── making one
def _ref():
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    for _ in range(20):
        r = 'HF-' + ''.join(secrets.choice(alphabet) for _ in range(8))
        if not EhsHotfix.objects.filter(ref=r).exists():
            return r
    return 'HF-' + secrets.token_hex(5).upper()


def create(target, ops, title='', user=None, auto=False, packages=None):
    """target: an EhsBox or an EhsInstall. → EhsHotfix (signed, waiting for the box's next check-in)."""
    from .models_fleet import EhsBox
    if not isinstance(ops, list) or not 1 <= len(ops) <= 20:
        raise HotfixError('A hotfix has 1 to 20 operations.')
    clean = [check_op(o) for o in ops]
    now = timezone.now()
    ref = _ref()
    body = {'id': ref, 'kind': 'pkg', 'title': (title or ', '.join(OP_LABEL[o['op']] for o in clean))[:160],
            'issued': int(time.time()), 'expires': int(time.time() + LIFETIME.total_seconds()), 'ops': clean}
    if isinstance(target, EhsBox):
        body['aid'] = target.appliance_id
    else:
        body['install'] = target.install_id
    body['sig'] = sign(body)
    pk = packages or sorted({o.get('package') for o in clean if o.get('package')} |
                            {p for o in clean for p in (o.get('packages') if isinstance(o.get('packages'), list) else [])})
    return EhsHotfix.objects.create(
        ref=ref, box=target if isinstance(target, EhsBox) else None,
        install=target if isinstance(target, EhsInstall) else None, title=body['title'], ops=clean, payload=body,
        packages=pk, auto=auto, created_by=user if user and user.is_authenticated else None,
        expires_at=now + LIFETIME)


def cancel(hf, user=None):
    if hf.state == 'pending':
        hf.state, hf.detail, hf.done_at = 'cancelled', f'cancelled by {getattr(user, "email", "") or "staff"}'[:500], timezone.now()
        hf.save(update_fields=['state', 'detail', 'done_at'])


# ─────────────────────────── the playbook
def suggest(report, os_info=None):
    """[{title, why, ops, packages}] — fixes worth trying for what the report says failed."""
    report = report if isinstance(report, dict) else {}
    osi = os_info or report.get('os') or {}
    fam = osi.get('family') or osi.get('id') or ''
    code = osi.get('codename') or ''
    out = []
    pk = report.get('packages') or {}
    failed = {p: e for p, e in pk.items() if isinstance(e, dict) and e.get('state') == 'failed'}
    comps = ['universe', 'multiverse'] if fam == 'ubuntu' else ['contrib', 'non-free', 'non-free-firmware']
    for p, e in sorted(failed.items(), key=lambda x: (x[1].get('tier') != 'core', x[0])):
        reason = e.get('reason') or 'unknown'
        if p == 'asterisk' and reason in ('no_candidate', 'dependency'):
            out.append({'title': f'Build asterisk from Asterisk\'s own source ({osi.get("name") or code} has none)',
                        'why': 'Debian 12 dropped asterisk; the recipe builds the LTS series in the background (20–60 min)',
                        'ops': [{'op': 'recipe', 'package': 'asterisk', 'recipe': 'asterisk-source'}], 'packages': [p],
                        'safe': True})
        if reason in ('no_candidate', 'dependency', 'held'):
            out.append({'title': f'{p}: switch on {" ".join(comps)} and backports, try again',
                        'why': 'the package may live in another component of the archive, or only in backports',
                        'ops': [{'op': 'components', 'components': comps}, {'op': 'backports', 'packages': [p]},
                                {'op': 'retry', 'packages': [p]}], 'packages': [p], 'safe': True})
        elif reason in ('offline', 'hash_mismatch'):
            uri = 'https://archive.ubuntu.com/ubuntu' if fam == 'ubuntu' else 'https://deb.debian.org/debian'
            out.append({'title': f'{p}: use the official mirror and try again',
                        'why': 'downloads failed or came broken — usually a bad mirror or a proxy',
                        'ops': [{'op': 'mirror', 'uri': uri}, {'op': 'retry', 'packages': [p]}], 'packages': [p],
                        'safe': True})
        elif reason in ('lock', 'dpkg_interrupted', 'conffile', 'dpkg_error', 'service_failed', 'recipe_failed',
                        'deb_failed', 'unknown'):
            out.append({'title': f'{p}: try again', 'why': f'{REASON_LABEL.get(reason, reason)} — often passes on a '
                        'second run (the box repairs dpkg first)', 'ops': [{'op': 'retry', 'packages': [p]}],
                        'packages': [p], 'safe': True})
        elif reason == 'disk_full':
            out.append({'title': f'{p}: skip it (the disk is full)', 'why': 'free space on the box first, then put it back',
                        'ops': [{'op': 'skip', 'package': p}], 'packages': [p], 'safe': False})
    for d in ((report.get('repos') or {}).get('errors') or [])[-3:]:
        what = str((d or {}).get('what', ''))
        m = re.search(r'/etc/apt/sources\.list\.d/([A-Za-z0-9_.\-]+\.(?:list|sources))', what)
        if m and re.search(r'NO_PUBKEY|not signed|Release file|404', what):
            out.append({'title': f'Switch off the broken repository {m.group(1)}', 'why': what[:200],
                        'ops': [{'op': 'disable_source', 'file': m.group(1)}, {'op': 'retry', 'packages': 'failed'}],
                        'packages': [], 'safe': False})
    if report.get('core_failed'):
        out.append({'title': 'Run the installer again', 'why': 'after the fixes above, finish the whole install',
                    'ops': [{'op': 'retry', 'packages': 'failed'}, {'op': 'rerun_install'}], 'packages': [],
                    'safe': True})
    seen, uniq = set(), []
    for s in out:
        k = json.dumps(s['ops'], sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    return uniq[:8]


def autopilot(target, report):
    """EHS_HOTFIX_AUTOPILOT=1: the playbook's first safe fix, once per package per 6 hours, while nothing is open."""
    if not AUTOPILOT or not report.get('failed'):
        return None
    qs = target.hotfixes.all()
    if qs.filter(state__in=('pending', 'applying')).exists():
        return None
    recent = qs.filter(created_at__gte=timezone.now() - AUTO_GAP)
    tried = {p for h in recent for p in (h.packages or [])}
    for s in suggest(report):
        if s.get('safe') and all(o['op'] in SAFE_OPS for o in s['ops']) and not set(s['packages']) & tried:
            try:
                return create(target, s['ops'], title='Playbook: ' + s['title'], auto=True, packages=s['packages'])
            except HotfixError:
                continue
    return None


# ─────────────────────────── what the box says, what it gets
def _clean_report(pkg):
    if not isinstance(pkg, dict):
        return {}
    raw = json.dumps(pkg)
    if len(raw) > 96 * 1024:
        return {'note': 'package report too large — left out', 'failed': pkg.get('failed', [])[:50]}
    return pkg


def take_results(target, report, now=None):
    """The box's hotfix results → our records. → ["<ref>:<state>"] the box may stop sending."""
    now = now or timezone.now()
    acked = []
    for ref, r in ((report or {}).get('hotfixes') or {}).items():
        if not isinstance(r, dict) or not re.fullmatch(r'HF-[A-Z0-9]{6,12}', str(ref)):
            continue
        hf = target.hotfixes.filter(ref=ref).first()
        state = str(r.get('state', ''))
        if hf is None or state not in ('applying', 'applied', 'failed', 'refused'):
            acked.append(f'{ref}:{state}')                          # not ours / unknown: stop it anyway
            continue
        if hf.state != state or hf.detail != str(r.get('detail', ''))[:500]:
            hf.state = state
            hf.detail = str(r.get('detail', ''))[:500]
            hf.steps = [str(x)[:200] for x in (r.get('steps') or [])][:20]
            hf.still_failed = [str(x)[:80] for x in (r.get('still_failed') or [])][:40]
            if state != 'applying':
                hf.done_at = now
            hf.save(update_fields=['state', 'detail', 'steps', 'still_failed', 'done_at'])
        acked.append(f'{ref}:{state}')
    return acked


def pending_for(target, now=None):
    """The signed hotfixes the box has not reported on yet (sent with every answer until it does)."""
    now = now or timezone.now()
    target.hotfixes.filter(state='pending', expires_at__lt=now).update(state='expired', done_at=now)
    out = []
    for hf in target.hotfixes.filter(state='pending').order_by('created_at')[:5]:
        out.append(hf.payload)
        if hf.delivered_at is None:
            EhsHotfix.objects.filter(pk=hf.pk).update(delivered_at=now)
    return out


def take_box(box, data, now):
    """From a box's check-in (core/ehs_fleet.py) — inside its transaction. → (acked, hotfixes) for the answer."""
    pkg = data.get('pkg') if isinstance(data.get('pkg'), dict) else None
    acked = []
    if pkg is not None:
        box.packages, box.packages_at = _clean_report(pkg), now
        acked = take_results(box, pkg, now)
    elif box.packages and not data.get('private'):
        box.packages, box.packages_at = {}, now                     # nothing to report any more: all installed
    report = box.packages or {}
    if report.get('failed'):
        autopilot(box, report)
    return acked, pending_for(box, now)


# ─────────────────────────── the lifeline
LIFE_PER_IP_HOUR = 30


def lifeline(request):
    from .appliance import Refused
    from .auth_security import client_ip
    raw = request.body or b''
    if len(raw) > 128 * 1024:
        raise Refused(413, 'Too large.', 'too_large')
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused(400, 'Not JSON.', 'bad_json')
    if not isinstance(data, dict) or data.get('v') != 1:
        raise Refused(400, 'Unknown version.', 'bad_version')
    token = str(data.get('token') or '')
    if not re.fullmatch(r'[0-9a-f]{64}', token):
        raise Refused(400, 'Bad token.', 'bad_token')
    ip = client_ip(request)
    k = f'tt:lifeline:ip:{ip}'
    if not cache.add(k, 1, 3600):
        try:
            if cache.incr(k) > LIFE_PER_IP_HOUR:
                raise Refused(429, 'Too many — slow down.', 'rate_limited')
        except ValueError:
            cache.set(k, 1, 3600)
    iid = hashlib.sha256(token.encode()).hexdigest()[:32]          # the box knows itself by the same id
    now = timezone.now()
    report = _clean_report(data.get('report'))
    with transaction.atomic():
        inst = EhsInstall.objects.select_for_update().filter(install_id=iid).first()
        if inst is None:
            if EhsInstall.objects.filter(ip=ip[:64], first_seen__gte=now - timedelta(days=1)).count() > 20:
                raise Refused(429, 'Too many new installs from this address today.', 'rate_limited')
            inst = EhsInstall(install_id=iid, last_seen=now)
        inst.machine = re.sub(r'[^0-9a-f]', '', str(data.get('mid') or ''))[:32]
        inst.hostname = str(data.get('host') or '')[:63]
        inst.os = {k2: str(v)[:80] for k2, v in (data.get('os') or {}).items() if isinstance(k2, str)} \
            if isinstance(data.get('os'), dict) else {}
        inst.stage = str(data.get('stage') or '')[:20]
        inst.report, inst.ip, inst.last_seen = report, ip[:64], now
        inst.checkins = (inst.checkins or 0) + 1
        inst.save()
        acked = take_results(inst, report, now)
        if report.get('failed'):
            autopilot(inst, report)
        hot = pending_for(inst, now)
    if inst.checkins == 1:
        _announce_install(inst)
    return {'ok': True, 'next': 300, 'hotfix_pub': public_key(), 'acked': acked, 'hotfixes': hot}


def _announce_install(inst):
    """A new install that could not finish: every support agent with an address hears it."""
    try:
        from django.contrib.auth.models import User
        from django.core.mail import send_mail
        from .chat import is_agent
        to = [u.email for u in User.objects.filter(is_active=True).exclude(email='') if is_agent(u)][:30]
        if to:
            core = ', '.join((inst.report or {}).get('core_failed') or []) or 'a core package'
            send_mail(f'EasyHotSpot install stuck: {inst.hostname or inst.install_id[:12]}',
                      f'An EasyHotSpot install on {inst.os_name} could not install {core}.\n'
                      f'Its lifeline checks in every 5 minutes — send it a fix from Platform › EasyHotSpot boxes › '
                      f'Installs.', None, to, fail_silently=True)
    except Exception:                                    # noqa: BLE001 — telling people never breaks the lifeline
        logger.exception('lifeline: could not announce')


def api_lifeline_view():
    from .appliance import _api

    @_api
    def api_lifeline(request):
        from .appliance import Refused
        if request.method != 'POST':
            raise Refused(405, 'POST only', 'method')
        return lifeline(request)
    return api_lifeline


api_lifeline = api_lifeline_view()


# ─────────────────────────── what the pages show
def view_rows(report):
    """The report's packages, worst first, with words for people."""
    rows = []
    for p, e in ((report or {}).get('packages') or {}).items():
        if not isinstance(e, dict):
            continue
        rows.append({'name': p, 'state': e.get('state', ''), 'tier': e.get('tier', ''),
                     'reason': REASON_LABEL.get(e.get('reason', ''), e.get('reason', '')), 'detail': e.get('detail', ''),
                     'via': e.get('via', ''), 'tries': e.get('tries', 0), 'module': e.get('module', ''),
                     'recipe': e.get('recipe', '')})
    order = {'failed': 0, 'building': 1, 'skipped': 2}
    return sorted(rows, key=lambda r: (order.get(r['state'], 3), r['tier'] != 'core', r['name']))
