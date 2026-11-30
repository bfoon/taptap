"""Live chat engine — who can see which conversation, sending, unread counts, presence.

Everyone in a business (the owner and active team members) shares one Team room, can
message each other directly, and has one Support conversation with TapTap. The support
team (superusers + users a superuser marks as support agents) sees every business's
Support conversation in one inbox.

Messages can be answered (reply: quoted above the new message), edited by their sender (shown as "edited") and
deleted by their sender within DELETE_MINUTES of sending (for everyone: the text and any photo are removed and
"Message deleted" stays in its place). Edits and deletes reach every open chat through the poll's `changed` list.
"""
from __future__ import annotations

import os
import re
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db.models import Max, Q
from django.utils import timezone

from .models_chat import ChatMessage, ChatPrefs, ChatRead, ChatThread, SupportAgent

ONLINE_SECONDS = 70
TYPING_SECONDS = 6
DELETE_MINUTES = int(os.getenv('CHAT_DELETE_MINUTES', '60'))   # a sender may delete a message this long after sending
EDIT_MINUTES = int(os.getenv('CHAT_EDIT_MINUTES', '0'))        # 0 = a sender may edit their message at any time


class ChatError(ValueError):
    pass


# ─────────────────────────────── people ───────────────────────────────

def is_agent(user):
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or SupportAgent.objects.filter(user=user, active=True).exists()


def agents():
    ids = set(User.objects.filter(is_superuser=True, is_active=True).values_list('id', flat=True))
    ids |= set(SupportAgent.objects.filter(active=True, user__is_active=True).values_list('user_id', flat=True))
    return User.objects.filter(id__in=ids)


def people_of(business):
    """Owner + active team members of a business."""
    from .models_team import TeamMember
    ids = [business.user_id] + list(TeamMember.objects.filter(business=business, is_active=True).values_list('user_id', flat=True))
    return User.objects.filter(id__in=ids, is_active=True)


def display_name(u):
    if not u:
        return 'Someone'
    return (u.get_full_name() or u.email or u.username or 'User').strip()


def initials(u):
    n = display_name(u)
    parts = [p for p in re.split(r'[\s@._-]+', n) if p]
    return ((parts[0][0] + (parts[1][0] if len(parts) > 1 else '')) if parts else '?').upper()


def prefs(user):
    p, _ = ChatPrefs.objects.get_or_create(user=user)
    return p


# ─────────────────────────────── presence / typing ───────────────────────────────

def touch(user):
    cache.set(f'chat:seen:{user.pk}', timezone.now().timestamp(), 86400)


def last_seen(uid):
    return cache.get(f'chat:seen:{uid}')


def online(uid):
    t = last_seen(uid)
    return bool(t and timezone.now().timestamp() - t < ONLINE_SECONDS)


def set_typing(thread_id, user):
    info = {'name': display_name(user).split(' ')[0], 'initials': initials(user), 'agent': is_agent(user)}
    cache.set(f'chat:typing:{thread_id}:{user.pk}', info, TYPING_SECONDS)
    key = f'chat:typers:{thread_id}'
    ids = set(cache.get(key) or []); ids.add(user.pk)
    cache.set(key, list(ids), 60)


def typing_info(thread_id, exclude_id):
    """Who is typing in a conversation right now: [{name, initials, agent}]."""
    out = []
    for uid in cache.get(f'chat:typers:{thread_id}') or []:
        if uid == exclude_id:
            continue
        n = cache.get(f'chat:typing:{thread_id}:{uid}')
        if isinstance(n, dict):
            out.append(n)
        elif n:
            out.append({'name': n, 'initials': n[:1].upper(), 'agent': False})
    return out


def typing_names(thread_id, exclude_id):
    return [t['name'] for t in typing_info(thread_id, exclude_id)]


def typing_map(thread_ids, exclude_id):
    """{thread_id: ['Awa', ...]} for every conversation where someone is typing (shown in the list)."""
    keys = {f'chat:typers:{t}': t for t in thread_ids}
    found = cache.get_many(list(keys))
    out = {}
    for k, uids in found.items():
        tid = keys[k]
        names = typing_names(tid, exclude_id) if uids else []
        if names:
            out[tid] = names
    return out


def support_online():
    return any(online(u.pk) for u in agents())


# ─────────────────────────────── threads ───────────────────────────────

def team_thread(business):
    t, _ = ChatThread.objects.get_or_create(business=business, kind='team')
    return t


def support_thread(business):
    t, _ = ChatThread.objects.get_or_create(business=business, kind='support')
    return t


def direct_thread(business, a, b):
    if a.pk == b.pk:
        raise ChatError('Pick someone else to talk to.')
    ids = set(people_of(business).values_list('id', flat=True))
    if a.pk not in ids or b.pk not in ids:
        raise ChatError('You can only message people in your business.')
    lo, hi = sorted([a, b], key=lambda u: u.pk)
    t, _ = ChatThread.objects.get_or_create(business=business, kind='direct', user_a=lo, user_b=hi)
    return t


def can_access(user, thread, business):
    if thread.kind == 'support':
        return (business is not None and thread.business_id == business.pk) or is_agent(user)
    if business is None or thread.business_id != business.pk:
        return False
    if thread.kind == 'team':
        return True
    return user.pk in (thread.user_a_id, thread.user_b_id)


def accessible_threads(user, business):
    q = Q(pk__in=[])
    if business is not None:
        team_thread(business); support_thread(business)
        q |= Q(business=business, kind__in=['team', 'support'])
        q |= Q(business=business, kind='direct') & (Q(user_a=user) | Q(user_b=user))
    if is_agent(user):
        q |= Q(kind='support', last_at__isnull=False)
    return ChatThread.objects.filter(q).select_related('business', 'user_a', 'user_b', 'assigned_to').distinct()


def participants(thread):
    """Users who should hear about a new message in this thread."""
    if thread.kind == 'team':
        return list(people_of(thread.business))
    if thread.kind == 'direct':
        return [u for u in (thread.user_a, thread.user_b) if u]
    ppl = list(people_of(thread.business))
    if thread.assigned_to_id:
        ppl.append(thread.assigned_to)
    else:
        ppl += list(agents())
    seen, out = set(), []
    for u in ppl:
        if u.pk not in seen:
            seen.add(u.pk); out.append(u)
    return out


def title_for(thread, user, business):
    """(title, subtitle) as this person sees the conversation."""
    if thread.kind == 'team':
        return f'{thread.business.business_name} team', 'Everyone in your business'
    if thread.kind == 'support':
        if business is not None and thread.business_id == business.pk:
            return 'TapTap Support', 'Online now' if support_online() else 'Leave a message — we reply soon'
        st = thread.get_support_status_display() if thread.support_status else 'New'
        who = f' · {display_name(thread.assigned_to).split(" ")[0]}' if thread.assigned_to_id else ''
        return thread.business.business_name, f'Support · {st}{who}'
    other = thread.user_b if thread.user_a_id == user.pk else thread.user_a
    return display_name(other), 'Online' if other and online(other.pk) else ''


# ─────────────────────────────── messages ───────────────────────────────

def mentioned(thread, body):
    """@FirstName or @email in a team/support message → user ids."""
    tags = {t.lower() for t in re.findall(r'@([\w.\-]+)', body or '')}
    if not tags:
        return []
    out = []
    for u in participants(thread):
        names = {(u.first_name or '').lower(), (u.username or '').lower(), (u.email or '').split('@')[0].lower()}
        if tags & {n for n in names if n}:
            out.append(u.pk)
    return out


def post(thread, user, body, page_url='', page_title='', system=False, attachment='', reply_to=None):
    body = (body or '').strip()
    if not body and not page_url and not attachment:
        raise ChatError('Type a message first.')
    if len(body) > 4000:
        raise ChatError('Messages can be up to 4000 characters.')
    if reply_to:                                  # an id from the app: must be a message in this same conversation
        reply_to = ChatMessage.objects.filter(pk=int(reply_to), thread=thread, system=False).first()
        if reply_to is None:
            raise ChatError('The message you are replying to is no longer there.')
    else:
        reply_to = None
    key = f'chat:rate:{user.pk}'
    n = cache.get(key, 0)
    if n > 40:
        raise ChatError('You are sending messages very fast. Wait a moment.')
    cache.set(key, n + 1, 60)
    m = ChatMessage.objects.create(thread=thread, sender=user, body=body, page_url=(page_url or '')[:300],
                                   page_title=(page_title or '')[:120], mentions=mentioned(thread, body), system=system,
                                   attachment=attachment, reply_to=reply_to)
    thread.last_at = m.created_at
    fields = ['last_at']
    if thread.kind == 'support':
        if is_agent(user) and user.pk not in set(people_of(thread.business).values_list('id', flat=True)):
            if not thread.assigned_to_id:
                thread.assigned_to = user; fields.append('assigned_to')
        elif thread.support_status != 'open':
            thread.support_status = 'open'; fields.append('support_status')
    thread.save(update_fields=fields)
    mark_read(thread, user, m.pk)
    cache.delete(f'chat:typing:{thread.pk}:{user.pk}')
    if not system:
        try:                                  # the mobile app (core/mobile_push.py); nothing happens if push is not set up
            from . import mobile_push
            if mobile_push.configured():
                mobile_push.chat_message(m)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('chat push for message %s', m.pk)
    return m


# ─────────────────────────────── edit / delete ───────────────────────────────

def _own(m, user):
    if m.system or not m.sender_id or m.sender_id != user.pk:
        raise ChatError('You can only change your own messages.')
    if m.deleted_at:
        raise ChatError('This message was deleted.')


def can_edit(m, user_id):
    if m.system or m.deleted_at or m.sender_id != user_id or m.attachment in ('opened', 'voice', 'voice_gone'):
        return False                              # a voice message has nothing to edit
    return not EDIT_MINUTES or timezone.now() - m.created_at <= timedelta(minutes=EDIT_MINUTES)


def can_delete(m, user_id):
    return (not m.system and not m.deleted_at and m.sender_id == user_id
            and timezone.now() - m.created_at <= timedelta(minutes=DELETE_MINUTES))


def edit(m, user, body):
    """The sender changes the text of their message (a photo's caption too)."""
    _own(m, user)
    if m.attachment in ('voice', 'voice_gone'):
        raise ChatError('A voice message cannot be edited — delete it and record a new one.')
    if not can_edit(m, user.pk):
        raise ChatError(f'Messages can only be edited within {EDIT_MINUTES} minutes of sending.')
    body = (body or '').strip()
    if not body and not m.attachment and not m.page_url:
        raise ChatError('Type a message first — or delete it.')
    if len(body) > 4000:
        raise ChatError('Messages can be up to 4000 characters.')
    if body == m.body:
        return m
    now = timezone.now()
    m.body, m.mentions, m.edited_at, m.changed_at = body, mentioned(m.thread, body), now, now
    m.save(update_fields=['body', 'mentions', 'edited_at', 'changed_at'])
    return m


def delete(m, user):
    """The sender deletes their message for everyone, within DELETE_MINUTES of sending."""
    _own(m, user)
    if not can_delete(m, user.pk):
        n = DELETE_MINUTES
        raise ChatError('Messages can only be deleted within ' + ('1 hour' if n == 60 else f'{n} minutes') + ' of sending.')
    from .models_chat import ChatImage
    ChatImage.objects.filter(message=m).delete()          # the photo / clip is gone for good too
    now = timezone.now()
    m.body, m.page_url, m.page_title, m.mentions, m.attachment = '', '', '', [], ''
    m.deleted_at = m.changed_at = now
    m.save(update_fields=['body', 'page_url', 'page_title', 'mentions', 'attachment', 'deleted_at', 'changed_at'])
    return m


def mark_read(thread, user, upto):
    r, _ = ChatRead.objects.get_or_create(thread=thread, user=user)
    if upto > r.last_read:
        r.last_read = upto
        r.save(update_fields=['last_read'])
    return r


def agent_ids():
    return set(agents().values_list('id', flat=True))


def message_json(m, me_id, agent_set=None):
    s = m.sender
    agent_set = agent_ids() if agent_set is None else agent_set
    is_ag = bool(s and m.thread.kind == 'support' and s.pk in agent_set and s.pk != m.thread.business.user_id)
    return {'id': m.pk, 'thread': m.thread_id, 'body': m.body, 'mine': bool(s and s.pk == me_id),
            'sender': ('TapTap · ' + display_name(s)) if is_ag else (display_name(s) if s else 'TapTap'),
            'initials': initials(s) if s else 'TT', 'agent': is_ag,
            'at': timezone.localtime(m.created_at).isoformat(), 'page_url': m.page_url, 'page_title': m.page_title,
            'mention_me': me_id in (m.mentions or []), 'system': m.system, 'image': _image_json(m),
            'deleted': bool(m.deleted_at), 'edited': bool(m.edited_at and not m.deleted_at),
            'reply': _reply_json(m), 'can_edit': can_edit(m, me_id),
            'delete_until': (timezone.localtime(m.created_at + timedelta(minutes=DELETE_MINUTES)).isoformat()
                             if can_delete(m, me_id) else None),
            'call': _call_json(m)}


def _call_json(m):
    """A Wi-Fi customer-call note: who it is about and how to reach them, for the buttons under it
    (core/portal_call.call_meta). `here` = their Wi-Fi page is open right now, so a call-back will ring at once."""
    pc = (getattr(m, 'meta', None) or {}).get('pcall') if m.system or m.sender_id is None else None
    if not isinstance(pc, dict):
        return None
    out = {k: pc.get(k) for k in ('kind', 'cust', 'name', 'phone', 'wa', 'by') if pc.get(k) not in (None, '')}
    if pc.get('cust'):
        from .portal_call import seen_key
        out['here'] = bool(cache.get(seen_key(m.thread.business_id, pc['cust'])))
    return out


def _reply_json(m):
    """The quoted message above a reply (who, and a one-line preview)."""
    if not m.reply_to_id:
        return None
    r = m.reply_to
    if r is None:
        return {'id': m.reply_to_id, 'sender': '', 'text': 'Message no longer available', 'deleted': True}
    return {'id': r.pk, 'sender': display_name(r.sender) if r.sender else 'TapTap',
            'sender_id': r.sender_id, 'text': preview_text(r)[:140], 'deleted': bool(r.deleted_at)}


def _image_json(m):
    from .chat_media import image_json
    return image_json(m)


def preview_text(m):
    """One-line summary of a message for the conversation list and emails."""
    if m.deleted_at:
        return '🚫 Message deleted'
    if m.attachment in ('image', 'opened'):
        return '📷 Photo' + (' · ' + m.body if m.body else '')
    if m.attachment == 'video':
        return m.body or '🎬 Video clip'
    if m.attachment == 'voice':
        return '🎙️ Voice message'
    if m.attachment == 'voice_gone':
        return '🎙️ Voice message · listened'
    return m.body or m.page_title or 'Shared a page'


def unread_map(user, threads):
    reads = {r.thread_id: r for r in ChatRead.objects.filter(user=user, thread__in=threads)}
    out = {}
    for t in threads:
        r = reads.get(t.pk)
        out[t.pk] = (ChatMessage.objects.filter(thread=t, id__gt=r.last_read if r else 0)
                     .exclude(sender=user).count(), bool(r and r.muted))
    return out


def colleagues(user, business):
    if business is None:
        return []
    return [u for u in people_of(business) if u.pk != user.pk]


# ─────────────────────────────── missed-message emails ───────────────────────────────

def _member_business_id(user):
    from .models_team import TeamMember
    return TeamMember.objects.filter(user=user).values_list('business_id', flat=True).first()


def email_missed(now=None):
    """Email people the chat messages they have not read after their chosen delay (default 10 min),
    at most one email per person every 30 minutes, only while they are away. Run every minute."""
    from datetime import timedelta
    from django.conf import settings
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string
    now = now or timezone.now()
    window = now - timedelta(hours=24)
    # Every minute: the last day's messages. Without the business logo (a data: URL of up to 400 KB, copied onto
    # every message row by the join) and with each conversation's people looked up once, not once per message.
    recent = (ChatMessage.objects.filter(created_at__gte=window, system=False)
              .select_related('thread', 'thread__business', 'thread__user_a', 'thread__user_b', 'thread__assigned_to', 'sender')
              .defer('thread__business__logo_data'))
    per_user = {}
    people = {}
    for m in recent.iterator(chunk_size=500):
        if m.thread_id not in people:
            people[m.thread_id] = participants(m.thread)
        for u in people[m.thread_id]:
            if not u.email or (m.sender_id == u.pk):
                continue
            per_user.setdefault(u.pk, (u, []))[1].append(m)
    sent = 0
    site = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    for uid, (u, msgs) in per_user.items():
        p = prefs(u)
        if not p.email_missed or online(uid):
            continue
        if p.last_email_at and now - p.last_email_at < timedelta(minutes=30):
            continue
        delay = timedelta(minutes=p.email_after_minutes or 10)
        reads = {r.thread_id: r for r in ChatRead.objects.filter(user=u, thread_id__in={m.thread_id for m in msgs})}
        todo = []
        for m in msgs:
            r = reads.get(m.thread_id)
            if r and (m.pk <= r.last_read or m.pk <= r.emailed_upto or (r.muted and uid not in (m.mentions or []))):
                continue
            if now - m.created_at < delay:
                continue
            todo.append(m)
        if not todo:
            continue
        groups = {}
        for m in todo:
            own = m.thread.business if m.thread.business.user_id == u.pk or _member_business_id(u) == m.thread.business_id else None
            title = title_for(m.thread, u, own)[0]
            groups.setdefault(m.thread_id, {'title': title, 'items': []})['items'].append(
                {'who': display_name(m.sender), 'body': preview_text(m)[:500], 'when': timezone.localtime(m.created_at)})
        ctx = {'name': display_name(u).split(' ')[0], 'groups': list(groups.values()), 'count': len(todo), 'site': site}
        try:
            html = render_to_string('core/email/chat_missed.html', ctx)
            text = render_to_string('core/email/chat_missed.txt', ctx)
            msg = EmailMultiAlternatives(subject=f'{len(todo)} unread message{"s" if len(todo) > 1 else ""} on TapTap chat',
                                         body=text, from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None), to=[u.email])
            msg.attach_alternative(html, 'text/html')
            msg.send()
        except Exception:
            continue
        for tid in groups:
            r, _ = ChatRead.objects.get_or_create(thread_id=tid, user=u)
            r.emailed_upto = max(m.pk for m in todo if m.thread_id == tid)
            r.save(update_fields=['emailed_upto'])
        p.last_email_at = now; p.save(update_fields=['last_email_at'])
        sent += 1
    return sent
