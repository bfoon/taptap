"""CDNs and "other" traffic, explained: which CDN delivered how much, and what each one was
serving (video, apps, music, websites) — the top services per CDN with their MB/GB."""
from collections import defaultdict

from django.db.models import Sum

from .traffic import cdn_of

OTHER_APPS = {'Other', 'Other sites', 'Other secure websites', 'Other websites'}
KIND = {'Video': 'Video', 'Social': 'Social', 'Messaging & calls': 'Calls & chat', 'Music': 'Audio', 'Updates & downloads': 'Apps & updates',
        'Gaming': 'Games', 'Web & search': 'Websites', 'System': 'System', 'Other': 'Websites'}


def _label(app, domain):
    return domain if app in OTHER_APPS and domain and domain != 'many sites' else app


TRANSPORT = ('plain', 'secure', 'quic')     # AppUsage fields: how it travelled (core/traffic.py transport())


def _sums(qs):
    return dict(d=Sum('download'), u=Sum('upload'), **{t: Sum(t) for t in TRANSPORT})


def cdns(qs, top=14):
    """[{name, bytes, down, up, plain, secure, quic, kinds:{kind: bytes}, services:[{name, kind, bytes, domain, plain,
    secure, quic}]}] biggest first. plain/secure/quic: bytes by how they travelled (0 for hours before TapTap measured)."""
    out = {}
    for r in (qs.exclude(via='').values('via', 'app', 'category', 'domain').annotate(**_sums(qs)).order_by()):
        c = out.setdefault(r['via'], {'name': r['via'], 'bytes': 0, 'down': 0, 'up': 0, 'plain': 0, 'secure': 0, 'quic': 0,
                                      'kinds': defaultdict(int), 'svc': defaultdict(lambda: [0, '', '', 0, 0, 0])})
        b = (r['d'] or 0) + (r['u'] or 0)
        kind = KIND.get(r['category'], 'Websites')
        c['bytes'] += b; c['down'] += r['d'] or 0; c['up'] += r['u'] or 0
        c['kinds'][kind] += b
        s = c['svc'][_label(r['app'], r['domain'])]
        s[0] += b; s[1] = s[1] or kind; s[2] = s[2] or r['domain']
        for i, t in enumerate(TRANSPORT):
            c[t] += r[t] or 0
            s[3 + i] += r[t] or 0
    result = []
    for c in sorted(out.values(), key=lambda x: -x['bytes']):
        svcs = sorted(({'name': k, 'bytes': v[0], 'kind': v[1], 'domain': v[2], 'plain': v[3], 'secure': v[4], 'quic': v[5]}
                       for k, v in c['svc'].items()), key=lambda x: -x['bytes'])
        rest = svcs[top:]
        svcs = svcs[:top]
        if rest:
            svcs.append({'name': f'{len(rest)} more', 'bytes': sum(x['bytes'] for x in rest), 'kind': 'Other', 'domain': '',
                         **{t: sum(x[t] for x in rest) for t in TRANSPORT}})
        result.append({'name': c['name'], 'bytes': c['bytes'], 'down': c['down'], 'up': c['up'],
                       **{t: c[t] for t in TRANSPORT},
                       'kinds': dict(sorted(c['kinds'].items(), key=lambda kv: -kv[1])), 'services': svcs})
    return result


def updates(qs, top=6):
    """Apps & updates (Google Play, Apple, Windows…): how much came over plain web — what a cache such as an
    EasyHotSpot box's update cache keeps — and how much encrypted, which no cache can keep (Google Play and App Store
    apps). measured: the bytes whose way was recorded (hours since TapTap counts it)."""
    rows = list(qs.filter(category='Updates & downloads').values('app').annotate(**_sums(qs)).order_by())
    apps = []
    for r in rows:
        b = (r['d'] or 0) + (r['u'] or 0)
        m = sum(r[t] or 0 for t in TRANSPORT)
        apps.append({'name': r['app'], 'bytes': b, 'measured': m, **{t: r[t] or 0 for t in TRANSPORT}})
    apps.sort(key=lambda a: -a['bytes'])
    tot = {k: sum(a[k] for a in apps) for k in ('bytes', 'measured') + TRANSPORT}
    return {**tot, 'apps': apps[:top]}


def others(qs, top=25):
    """What hides in "Other": the top sites with a guessed kind and the CDN that served them."""
    rows = (qs.filter(app__in=OTHER_APPS).exclude(domain__in=['many sites', 'unresolved', ''])
            .values('domain', 'category', 'via').annotate(d=Sum('download'), u=Sum('upload')).order_by())
    agg = {}
    for r in rows:
        a = agg.setdefault(r['domain'], {'domain': r['domain'], 'bytes': 0, 'kind': KIND.get(r['category'], 'Websites'), 'via': r['via'] or cdn_of(r['domain'])})
        a['bytes'] += (r['d'] or 0) + (r['u'] or 0)
    items = sorted(agg.values(), key=lambda x: -x['bytes'])
    unknown = qs.filter(app__in=OTHER_APPS, domain__in=['many sites', 'unresolved', '']).aggregate(d=Sum('download'), u=Sum('upload'))
    return {'sites': items[:top], 'more': len(items) - top if len(items) > top else 0,
            'unnamed': (unknown['d'] or 0) + (unknown['u'] or 0)}
