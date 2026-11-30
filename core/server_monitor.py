"""Platform › Server: talks to the host monitor agent (tools/hostmon, the "monitor" service in docker-compose.yml).

The web app never reads the Docker socket or the host's /proc itself: the agent does, read-only, in its own
container, and answers here over the internal Docker network. This module is the client (with a few seconds of
shared cache, so several open dashboards cost the agent one request), and the alert emails sent by Celery beat.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger('taptap.server')

CACHE_PREFIX = 'tt:srvmon:'
STATE_KEY = CACHE_PREFIX + 'email-state'
DOWN_KEY = CACHE_PREFIX + 'agent-down-since'


class MonitorUnavailable(Exception):
    """The agent did not answer (not started, wrong MONITOR_URL / MONITOR_TOKEN, or busy)."""


def base_url():
    return (getattr(settings, 'MONITOR_URL', '') or 'http://monitor:9100').rstrip('/')


def fetch(path, params=None, timeout=4.0, cache_seconds=0):
    """GET one agent endpoint as JSON. Raises MonitorUnavailable."""
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, '')})
    url = f'{base_url()}{path}' + (f'?{query}' if query else '')
    key = CACHE_PREFIX + 'get:' + url
    if cache_seconds:
        hit = cache.get(key)
        if hit is not None:
            return hit
    headers = {'Accept': 'application/json', 'User-Agent': 'TapTap-platform'}
    token = getattr(settings, 'MONITOR_TOKEN', '')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise MonitorUnavailable('The monitor agent refused the token: MONITOR_TOKEN in .env must be the same for web and monitor.')
        if exc.code == 404:
            try:
                return json.loads(exc.read().decode('utf-8'))
            except Exception:
                pass
        raise MonitorUnavailable(f'The monitor agent answered HTTP {exc.code}.')
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, 'reason', exc)
        raise MonitorUnavailable(f'No answer from the monitor agent at {base_url()} ({reason}).')
    if cache_seconds:
        cache.set(key, data, cache_seconds)
    return data


# ─────────────────────────────── alert emails ───────────────────────────────

def _recipients():
    from django.contrib.auth.models import User
    emails = list(getattr(settings, 'MONITOR_ALERT_EMAILS', []) or [])
    if not emails:
        emails = list(User.objects.filter(is_superuser=True, is_active=True).exclude(email='').values_list('email', flat=True))
    seen, out = set(), []
    for e in emails:
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out


def _send(subject, lines, hostname):
    from django.core.mail import EmailMultiAlternatives
    from django.utils.html import escape
    to = _recipients()
    if not to:
        return 0
    site = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    link = f'{site}/platform/server/' if site else '/platform/server/'
    text = '\n'.join(f'{icon} {title}' + (f'\n   {detail}' if detail else '') for icon, title, detail, _ in lines)
    text += f'\n\nOpen the server monitor: {link}\n'
    colors = {'critical': '#dc3c3d', 'warning': '#b77900', 'resolved': '#138453', 'info': '#1769e0'}
    rows = ''.join(
        f'<tr><td style="padding:8px 10px;border-bottom:1px solid #eef1f5;vertical-align:top">'
        f'<span style="display:inline-block;border-radius:999px;padding:2px 8px;font-size:12px;font-weight:700;color:#fff;'
        f'background:{colors.get(sev, "#6c7c90")}">{escape(sev.title())}</span></td>'
        f'<td style="padding:8px 10px;border-bottom:1px solid #eef1f5"><b>{escape(title)}</b>'
        f'<div style="color:#6c7c90;font-size:13px">{escape(detail)}</div></td></tr>'
        for _, title, detail, sev in lines)
    html = (f'<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#102033;max-width:620px">'
            f'<h2 style="margin:0 0 4px">Server {escape(hostname)}</h2>'
            f'<p style="margin:0 0 14px;color:#6c7c90">TapTap server monitor</p>'
            f'<table style="border-collapse:collapse;width:100%">{rows}</table>'
            f'<p style="margin-top:16px"><a href="{escape(link)}" style="background:#1769e0;color:#fff;padding:9px 14px;'
            f'border-radius:8px;text-decoration:none;font-weight:700">Open the server monitor</a></p></div>')
    msg = EmailMultiAlternatives(subject=subject[:180], body=text, from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None), to=to)
    msg.attach_alternative(html, 'text/html')
    msg.send()
    return len(to)


def check_alerts(now=None):
    """Every minute (Celery beat): email new server alerts, a reminder for long ones, and "resolved" when they end.

    An alert is emailed once it has lasted MONITOR_ALERT_AFTER_SECONDS (2 min, so a brief spike does not wake anyone),
    again every MONITOR_ALERT_REPEAT_MINUTES (6 h) while it lasts, and "resolved" after it has been gone 10 minutes
    (memory hovering around 85 % sends one pair of emails, not one every minute)."""
    if not getattr(settings, 'MONITOR_ALERT_EMAIL', True):
        return 'off'
    now = now or time.time()
    after = float(getattr(settings, 'MONITOR_ALERT_AFTER_SECONDS', 120))
    repeat = float(getattr(settings, 'MONITOR_ALERT_REPEAT_MINUTES', 360)) * 60
    state = cache.get(STATE_KEY) or {}
    try:
        data = fetch('/v1/alerts', timeout=6)
        cache.delete(DOWN_KEY)
    except MonitorUnavailable as exc:
        since = cache.get(DOWN_KEY)
        if since is None:
            cache.set(DOWN_KEY, now, 7 * 86400)
        elif now - since >= 600 and not state.get('_agent_down'):
            state['_agent_down'] = {'emailed': now, 'gone': None}
            cache.set(STATE_KEY, state, 7 * 86400)
            try:
                _send('[TapTap server] The server monitor is not answering',
                      [('!', 'The monitor agent has not answered for 10 minutes', str(exc), 'warning')], 'monitor')
            except Exception:
                logger.exception('server alert email')
        return 'agent unavailable'
    hostname = data.get('hostname') or 'TapTap'
    try:
        from .server_backup import alerts as backup_alerts
        data = {**data, 'alerts': list(data.get('alerts') or []) + backup_alerts(now)}
    except Exception:
        logger.exception('backup alerts')
    try:
        from .views_mobile_reports import alerts as app_alerts
        data = {**data, 'alerts': list(data.get('alerts') or []) + app_alerts(now)}
    except Exception:
        logger.exception('phone app alerts')
    active = {a['key']: a for a in data.get('alerts', []) if a.get('severity') in ('critical', 'warning')}
    lines = []
    if '_agent_down' in state:
        state.pop('_agent_down')
        lines.append(('✓', 'The server monitor answers again', '', 'resolved'))
    for key, a in active.items():
        st = state.get(key)
        lasted = now - float(a.get('since') or now)
        if st is None:
            if lasted >= after or (a['severity'] == 'critical' and key.startswith(('oom', 'probe:', 'exited:', 'oomflag:'))):
                state[key] = {'emailed': now, 'gone': None, 'title': a['title']}
                lines.append(('●', a['title'], a.get('detail', ''), a['severity']))
            continue
        if st.get('gone'):
            st['gone'] = None
            if now - st['emailed'] >= 1800:
                st['emailed'] = now
                lines.append(('●', a['title'], (a.get('detail', '') + ' (again)').strip(), a['severity']))
        elif now - st['emailed'] >= repeat:
            st['emailed'] = now
            lines.append(('●', a['title'], f'Still going for {int(lasted // 3600)} h. ' + a.get('detail', ''), a['severity']))
        st['title'] = a['title']
    for key in [k for k in state if k not in active]:
        st = state[key]
        if st.get('gone') is None:
            st['gone'] = now
        elif now - st['gone'] >= 600:
            lines.append(('✓', f'Resolved: {st.get("title") or key}', '', 'resolved'))
            state.pop(key)
    cache.set(STATE_KEY, state, 7 * 86400)
    if not lines:
        return 0
    crit = [t for _, t, _, sev in lines if sev == 'critical']
    warn = [t for _, t, _, sev in lines if sev == 'warning']
    if crit or warn:
        head = (crit + warn)[0]
        more = len(crit) + len(warn) - 1
        subject = f'[TapTap server] {"CRITICAL" if crit else "Warning"}: {head}' + (f' (+{more} more)' if more > 0 else '')
    else:
        subject = f'[TapTap server] {lines[0][1]}'
    try:
        return _send(subject, lines, hostname)
    except Exception:
        logger.exception('server alert email')
        return 0
