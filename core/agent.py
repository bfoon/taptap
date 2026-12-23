"""TapTap Link — manage MikroTik routers that sit behind NAT or a firewall.

The router never accepts connections from TapTap. Instead a small RouterOS script,
run by the router's scheduler every few seconds, calls TapTap over HTTPS:

    router ──HTTPS POST /api/agent/v1/poll──▶ TapTap      (heartbeat + live sessions)
    router ◀──────── RouterOS script ───────── TapTap      (queued commands, if any)
    router ──HTTPS GET  /api/agent/v1/ack───▶ TapTap      (per-command result)

Security model
* One random token per router (only its SHA-256 is stored; shown once at setup).
* HTTPS with certificate checking; the token travels in an Authorization header.
* TapTap only sends scripts built from a fixed catalogue of safe commands; free-form
  scripts are refused unless the owner switches them on for that router.
* Every command has an expiry (a queued reboot never fires hours later), is sent at
  most twice, and is acknowledged with a per-command HMAC nonce — never the token.
* Optional IP pinning, instant revoke, token rotation, rate limiting, audit log.
* The router-side script runs with ftp, read, write, test, reboot and sensitive rights only —
  never policy/password/winbox/ssh/api, so it cannot change users or management access.
"""
import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .models import AgentCommand, Router, RouterAgent, RouterBackup, Voucher
from .utils import log
from .sync_control import HELD

logger = logging.getLogger('taptap.link')
MAX_SCRIPT = 3600
DEFAULT_EXPIRY = {'reboot': 5, 'shutdown': 5, 'port_restart': 5, 'interface_set': 15, 'port_off_for': 15, 'disconnect': 10}
POLICY = 'ftp,read,write,test,reboot,sensitive'
SAFE_KINDS = {
    'ping', 'interface_set', 'port_restart', 'port_off_for', 'hotspot_users',
    'fup_queues', 'hotspot_user_set', 'hotspot_user_remove', 'hotspot_users_remove', 'hotspot_user_rename', 'app_control', 'hotspot_mac_unlock_all', 'remote_close', 'hotspot_kick_mac', 'share_rules', 'hotspot_user_profile', 'hotspot_profile_shared', 'hotspot_profile_set', 'hotspot_users_repass', 'hotspot_users_disable', 'disconnect', 'binding_set',
    'binding_remove', 'limit', 'unlimit', 'reboot', 'shutdown', 'backup', 'inventory_piece', 'self_update', 'hotspot_users_profile', 'hotspot_users_heal', 'hotspot_profile_remove',
    'binding_upsert', 'security_fix', 'bridge_port', 'wan_dhcp_nat', 'hotspot_user_extend', 'portal_install', 'portal_reset',
    'hotspot_users_limit', 'hotspot_users_time', 'speed_queues', 'admin_password', 'port_blink', 'protection', 'site_probe', 'nettest', 'cleanup', 'filecopy', 'restore', 'online_signin', 'clock', 'member_profiles', 'fit_router_op', 'voucher_unstick',
    'ehs_designs', 'hotspot_users_plan', 'member_passwords', 'ehs_times', 'hotspot_member_free',
}
# Delivery order for queued commands: anything about vouchers first (a customer is waiting), then the rest,
# and the pieces of a full inventory sync last — 61 of them must never hold up a voucher.
VOUCHER_KINDS = ('hotspot_users', 'hotspot_user_set', 'hotspot_user_remove', 'hotspot_users_remove', 'hotspot_user_rename',
                 'hotspot_users_repass', 'hotspot_users_disable', 'hotspot_user_extend', 'hotspot_user_mac', 'hotspot_mac_unlock_all',
                 'hotspot_kick', 'disconnect', 'hotspot_users_limit', 'hotspot_users_profile', 'hotspot_users_heal', 'hotspot_profile_remove',
                 'voucher_unstick', 'hotspot_profile_set', 'hotspot_users_plan', 'member_passwords', 'ehs_times',
                 'hotspot_member_free')


def delivery_order(others_first=False):
    """Vouchers first, sync tables last — except on the other side's turn (``others_first``): then everything but
    vouchers goes oldest first, so a sync queued earlier is never overtaken by a stream of newer commands."""
    from django.db.models import Case, IntegerField, Value, When
    if others_first:
        return Case(When(kind__in=VOUCHER_KINDS, then=Value(3)), default=Value(1), output_field=IntegerField())
    return Case(When(kind__in=VOUCHER_KINDS, then=Value(0)),
                # an EasyHotSpot box's voucher tables (core/ehs_sync.py) ride ahead of a running sync's other tables
                When(kind='inventory_piece', params__ehs=True, then=Value(1)),
                When(kind='inventory_piece', then=Value(2)),
                default=Value(1), output_field=IntegerField())


# Fair turns (TapTap Link): voucher batches went first at every check-in, and a big voucher batch travels alone.
# With a voucher backlog — or a code the router refused, re-sent at every check-in — sync tables and every other
# command waited for ever: syncs failed with "the sync commands never reached the router". Now, while both kinds
# are waiting, check-ins take turns: one for vouchers, one for the rest.
FAIR_WAIT = int(getattr(settings, 'LINK_FAIR_WAIT_SECONDS', 15))     # other work waiting this long gets the next turn
# A code the router refuses this many times is no longer re-sent automatically (it stays marked; Sync tries again).
REFUSE_STRIKES = 3
REFUSED_MARK = 'Refused by the router'


def _strike(ids, why):
    """Count failed attempts per voucher; after REFUSE_STRIKES the voucher stops being re-sent by itself."""
    out = []
    for pk in ids:
        k = f'tt:link:strikes:{pk}'
        n = int(cache.get(k) or 0) + 1
        cache.set(k, n, 7 * 86400)
        if n >= REFUSE_STRIKES:
            out.append(pk)
    if out:
        Voucher.objects.filter(pk__in=out).update(
            mikrotik_sync_status='Error',
            mikrotik_sync_error=(f'{REFUSED_MARK} {REFUSE_STRIKES} times ({why}) — not re-sent automatically. Look for '
                                 '"TapTap: could not save" in the router log, then press Sync to try again.')[:500])
    return out


def clear_refused(router):
    """A sync the owner asked for: try the codes the router refused once more."""
    ids = list(router.vouchers.filter(mikrotik_sync_status='Error', mikrotik_sync_error__startswith=REFUSED_MARK).values_list('pk', flat=True))
    if ids:
        cache.delete_many([f'tt:link:strikes:{pk}' for pk in ids])
        Voucher.objects.filter(pk__in=ids).update(mikrotik_sync_status='Pending', mikrotik_sync_error='')
    return len(ids)


BATCH_GAP = 45   # seconds: one unanswered command must never freeze the whole queue
EXPRESS_MAX = MAX_SCRIPT   # a watched test that fits one protected command may ride on any RouterOS 7 check-in

# ─────────── voucher batch size per router (TapTap Link) ───────────
# One voucher in a hotspot_users command is ~400 bytes of RouterOS script. RouterOS 7 reads up to 63 KiB from a
# check-in; older RouterOS 6 builds cut much earlier, and a cut script never runs (so the batch was re-sent for
# ever and those vouchers never arrived). Batches are therefore sized per router, and shrink by themselves when a
# router stops answering them (they grow back after good answers).
LINK_CHUNK_V7 = int(getattr(settings, 'LINK_VOUCHER_CHUNK', 25))
LINK_CHUNK_V6 = int(getattr(settings, 'LINK_VOUCHER_CHUNK_V6', 8))
LINK_CHUNK_MIN = 3


def ros_major(router):
    try:
        ver = str(router.agent.ros_version or '')
    except Exception:
        return 0
    m = re.match(r'\s*(\d+)', ver)
    return int(m.group(1)) if m else 0


def voucher_chunk(router):
    """How many vouchers go to this router in one Link command."""
    base = LINK_CHUNK_V6 if ros_major(router) == 6 else LINK_CHUNK_V7
    learned = cache.get(f'tt:link:chunk:{router.pk}')
    if learned:
        return max(LINK_CHUNK_MIN, min(base, int(learned)))
    return base


def _learn_chunk(router, users, answered):
    """A batch of ``users`` vouchers was answered (grow back slowly) or never answered (halve)."""
    try:
        key = f'tt:link:chunk:{router.pk}'
        base = LINK_CHUNK_V6 if ros_major(router) == 6 else LINK_CHUNK_V7
        if answered:
            learned = cache.get(key)
            if learned:
                if int(learned) + 2 >= base:
                    cache.delete(key)
                else:
                    cache.set(key, int(learned) + 2, 86400)
        elif users > LINK_CHUNK_MIN:
            cache.set(key, max(LINK_CHUNK_MIN, users // 2), 86400)
            logger.warning('TapTap Link: %s did not answer a %s-voucher batch — sending %s at a time for now',
                           router, users, max(LINK_CHUNK_MIN, users // 2))
    except Exception:
        logger.debug('chunk learning for %s', router, exc_info=True)


# ─────────── turbo check-in (TapTap Link) ───────────
# A Link router checks in every 10 s or more. While a customer waits on a voucher (login page open) or more voucher
# work is queued, the reply ends with a follow-up check-in 2 s after its commands ran, so the next step (the next
# batch, the router's confirmation) does not wait a whole interval. Bounded per router per minute.
TURBO_LINE = ':do { :delay 2s; /system script run taptap-link } on-error={}'
TURBO_PER_MINUTE = int(getattr(settings, 'LINK_TURBO_PER_MINUTE', 12))
TURBO_MIN_SCRIPT = 4          # heartbeat v4+: the scheduler runs the script by name (single-instance guard)


def mark_urgent(router, seconds=90):
    """A customer is waiting on this router (login page): check-ins speed up for a while."""
    try:
        cache.set(f'tt:link:urgent:{router.pk}', 1, seconds)
        cache.set(f'tt:link:busy:{router.pk}', 1, max(seconds, 120))      # breathing check-ins: stay fast
    except Exception:
        pass


def _wants_turbo(router):
    try:
        if int(getattr(router.agent, 'script_version', 0) or 0) < TURBO_MIN_SCRIPT:
            return False
    except Exception:
        return False
    waiting = bool(cache.get(f'tt:link:urgent:{router.pk}'))
    if not waiting:
        waiting = AgentCommand.objects.filter(router=router, status='queued', kind__in=VOUCHER_KINDS).exists() or \
            router.vouchers.filter(source='taptap').exclude(mikrotik_sync_status__in=['Synced', 'Queued', HELD]) \
            .exclude(status__in=['expired', 'archived']).exists()
    if not waiting:
        return False
    key = f'tt:link:turbo:{router.pk}'
    if cache.add(key, 1, 60):
        return True
    try:
        return cache.incr(key) <= TURBO_PER_MINUTE
    except Exception:
        return False
TRAVEL_ALONE = {'reboot', 'shutdown', 'self_update'}
NEVER_RESEND = {'restore'}     # a restore reboots the router before it can confirm: sending it again would restore twice
ACK_WAIT = {'restore': 3600, 'filecopy': 3600, 'cleanup': 300, 'nettest': 240, 'portal_install': 300, 'ehs_designs': 300, 'inventory_piece': 600, 'backup': 3600, 'hotspot_users': 300, 'self_update': 300, 'clock': 120}   # seconds before a resend
NAME_RE = re.compile(r'^[\w.@:+/<>-]{1,64}$')
MAC_RE = re.compile(r'^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$')


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(router):
    """Create (or rotate) the router token. The plain token is shown only once."""
    token = 'ttl_' + secrets.token_urlsafe(32)
    agent, _ = RouterAgent.objects.update_or_create(
        router=router,
        defaults={'token_hash': _hash(token), 'token_hint': token[:10], 'revoked': False},
    )
    return token, agent


def agent_for_token(token):
    if not token or not token.startswith('ttl_') or len(token) > 80:
        return None
    return RouterAgent.objects.select_related('router__business').filter(token_hash=_hash(token), revoked=False).first()


def base_url(request=None):
    url = getattr(settings, 'SITE_URL', '') or (request.build_absolute_uri('/').rstrip('/') if request else '')
    return url.rstrip('/')


def nonce(cmd):
    return hmac.new(settings.SECRET_KEY.encode(), f'agent:{cmd.pk}:{cmd.router_id}'.encode(), hashlib.sha256).hexdigest()[:24]


def tls_flag(url):
    if not url.startswith('https://'):
        return 'no'
    return 'yes-without-crl' if getattr(settings, 'AGENT_VERIFY_TLS', True) else 'no'


def rs(value):
    """Quote a value as a RouterOS string literal."""
    v = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('\r', '').replace('\n', '\\n')
    return f'"{v}"'


# RouterOS: free a device whose voucher ended — remove its hotspot host and drop it from MikroTik Wi-Fi so the
# phone reconnects and sees the login page again (iPhones only look for it when they join; see
# MikroTikService.release_devices). Wi-Fi menus are reached through :parse: on a router without that package
# a plain command would stop the whole script from running.
# A phone that is already signed in again — with the NEW voucher the customer just bought — is left alone: this
# voucher's own sessions are removed before $drop runs, so any session still on that MAC belongs to someone else.
# (Without this check the expiry clean-up, which can run minutes later, cut the new voucher's session: the phone
# kept showing "you are logged in" with no internet, and no login page came up.)
DROP_DEVICE = (':local drop do={ :local busy 0; :do { :set busy [:len [/ip hotspot active find mac-address=$m]] } on-error={}; '
               ':if ($busy = 0) do={ :do { /ip hotspot host remove [find mac-address=$m] } on-error={}; '
               ':foreach t in={"/interface wireless registration-table";"/caps-man registration-table";'
               '"/interface wifi registration-table";"/interface wifiwave2 registration-table"} do={ '
               ':do { :local f [:parse ($t . " remove [find mac-address=" . $m . "]")]; $f } on-error={} } } }; ')


def free_login(user_expr):
    """RouterOS: end a user's sessions and cookies and free their devices (needs DROP_DEVICE first)."""
    return (f':foreach a in=[/ip hotspot active find user={user_expr}] do={{ :local m [/ip hotspot active get $a mac-address]; '
            f':do {{ /ip hotspot active remove $a }} on-error={{}}; $drop m=$m }}; '
            f':foreach c in=[/ip hotspot cookie find user={user_expr}] do={{ :local m [/ip hotspot cookie get $c mac-address]; '
            f':do {{ /ip hotspot cookie remove $c }} on-error={{}}; $drop m=$m }}')


REL_MAX_ADD = 400 * 86400


def rel_add(u):
    """The ``add`` seconds of a user row (core/router_time.add_seconds), or None."""
    try:
        add = int((u or {}).get('add') or 0)
    except (TypeError, ValueError):
        return None
    return max(60, min(REL_MAX_ADD, add)) if add > 0 else None


def rel_limit(name_lit, add):
    """RouterOS: limit-uptime = what THIS router has counted for the user right now + ``add`` seconds.

    "Counted" is the user's uptime counter plus its sessions still running (RouterOS adds a session to the
    counter only when it ends). TapTap used to write an absolute limit worked out from ITS copy of that counter.
    On a busy TapTap Link router that copy can be hours old (inventories of thousands of users come in pieces,
    and a check-in lists at most 300 sessions), so the limit could land at or below the router's real counter:
    the voucher was cut ("uptime limit reached"), refused at the next login, and every re-send, Reset devices
    or priority sync wrote the same too-small value again. Now the router adds TapTap's time left to its own
    live counter. Wrapped on its own: if anything fails here, the absolute limit written just before stays."""
    return (f':do {{ :local ttLi [:pick [/ip hotspot user find name={name_lit}] 0]; :local ttLu [/ip hotspot user get $ttLi uptime]; '
            f':foreach ttLa in=[/ip hotspot active find user={name_lit}] do={{ :set ttLu ($ttLu + [/ip hotspot active get $ttLa uptime]) }}; '
            f'/ip hotspot user set $ttLi limit-uptime=($ttLu + {int(add)}s) }} on-error={{}}')


# The same, for batches: defined once per command, then one short call per voucher (~40 bytes instead of ~330), so
# a batch of used vouchers still fits the check-in size small RouterOS 6 routers can read.
REL_FN = (':local ttRel do={ :do { :local i [:pick [/ip hotspot user find name=$n] 0]; :local u [/ip hotspot user get $i uptime]; '
          ':foreach x in=[/ip hotspot active find user=$n] do={ :set u ($u + [/ip hotspot active get $x uptime]) }; '
          '/ip hotspot user set $i limit-uptime=($u + [:totime $s]) } on-error={} }')


def rel_call(name_lit, add):
    return f'$ttRel n={name_lit} s="{int(add)}s"'


SCRIPT_VERSION = 9   # v9: a check-in is "missed" only when TapTap cannot be reached — a customer logging out while sessions were listed, or TapTap answering slowly (10 s idle limit → 25 s), no longer counted as an internet outage; the internet-route watch needs a change to hold for two check-ins and moves the tunnel at most every ~2 min; v8: globals re-declared inside nested blocks (the missed-check-in counter stayed at 1 on RouterOS 7, so self-repair never ran); v7: resets the TapTap Tunnel when the router's internet line changes (multi-WAN failover), longer check-in timeout at busy hours; v6: self-healing check-in (DNS fallback, wrong-clock repair, dead-WAN diagnosis) and outage report; v5: reports IP-binding bypass devices (fair usage); v4: direct scheduler execution + single-instance guard


def _wan_watch_block():
    """RouterOS lines that keep the TapTap Tunnel alive across internet-line failover.

    WireGuard is one long-lived UDP flow. When a line fails, the router's routes move to the other
    line, but that flow's connection-tracking entry (and WireGuard's remembered source address) still
    belong to the failed line, and the 25 s keepalive stops them from ever expiring. Packets then leave
    through the working line carrying the dead line's address and are dropped: the tunnel stays down
    although the Internet works. This watch notices the route change on the next heartbeat, removes
    that one entry and restarts the TapTap peer, so the tunnel reconnects through the working line.
    Customer connections are not touched. WireGuard commands go through :parse so RouterOS 6
    (no WireGuard) can still load the heartbeat.
    """
    try:
        from .tunnel import ROUTER_IFNAME, wg_port
        port, ifname = int(wg_port()), ROUTER_IFNAME
    except Exception:
        port, ifname = 51820, 'taptap-wg'
    return f''':global ttWanGw
:global ttWanNew
:global ttWanCool
:if ([:typeof $ttWanGw] != "str") do={{ :set ttWanGw "" }}
:if ([:typeof $ttWanNew] != "str") do={{ :set ttWanNew "" }}
:if ([:typeof $ttWanCool] != "num") do={{ :set ttWanCool 0 }}
:do {{
  :global ttWanGw; :global ttWanNew; :global ttWanCool
  :local wanNow ""
  :foreach rt in=[/ip route find where dst-address="0.0.0.0/0" and active] do={{ :do {{ :set wanNow ($wanNow . [:tostr [/ip route get $rt gateway]] . " ") }} on-error={{}} }}
  :if ($ttWanCool > 0) do={{ :set ttWanCool ($ttWanCool - 1) }}
  :if ([:len $ttWanGw] = 0) do={{ :set ttWanGw $wanNow }}
  :if ($wanNow = $ttWanGw) do={{ :set ttWanNew "" }} else={{
    # A real failover holds: the new route must be seen on two check-ins in a row (a route that flickers, or
    # routes taking turns being active, is not a line change), and the tunnel moves at most every ~2 minutes.
    :if ($wanNow = $ttWanNew and $ttWanCool = 0) do={{
      :log warning ("TapTap: internet route changed (" . $ttWanGw . "-> " . $wanNow . ") - moving the TapTap Tunnel to the working line")
      :do {{ /ip firewall connection remove [find where protocol="udp" and dst-address~":{port}"] }} on-error={{}}
      :do {{
        :local wgReset [:parse "/interface wireguard peers disable [find where interface=\\"{ifname}\\"]; :delay 1s; /interface wireguard peers enable [find where interface=\\"{ifname}\\"]"]
        $wgReset
      }} on-error={{}}
      :set ttWanGw $wanNow
      :set ttWanNew ""
      :set ttWanCool 12
    }} else={{ :set ttWanNew $wanNow }}
  }}
}} on-error={{}}
'''


def agent_script(url, token, check):
    """The RouterOS heartbeat installed as ``taptap-link`` (runs every few seconds).

    v4: the scheduler calls this script directly by name. MikroTik's documented
    :jobname guard prevents overlapping heartbeat instances. Commands still run in
    a separate background job (:execute), so a slow router command does not block
    future heartbeats.
    """
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ''
    return f'''# TapTap Link v{SCRIPT_VERSION}
# Never allow heartbeat instances to overlap. The scheduler calls this script
# directly, so :jobname resolves to taptap-link.
:if ([/system script job print count-only as-value where script=[:jobname]] > 1) do={{
  :error "TapTap Link: previous check-in is still running"
}}
:global ttLinkFail
:global ttLinkWhy
:global ttLinkGw
:global ttLinkOk
:if ([:typeof $ttLinkFail] != "num") do={{ :set ttLinkFail 0 }}
:if ([:typeof $ttLinkOk] != "num") do={{ :set ttLinkOk 0 }}
:if ([:typeof $ttLinkWhy] != "str") do={{ :set ttLinkWhy "" }}
:if ([:typeof $ttLinkGw] != "str") do={{ :set ttLinkGw "" }}
{_wan_watch_block()}:local url {rs(url + "/api/agent/v1")}
:do {{
  :global ttLinkFail; :global ttLinkWhy; :global ttLinkGw; :global ttLinkOk
  :local tok {rs(token)}
  :local ver [/system resource get version]
  :local up [/system resource get uptime]
  :local cpu [/system resource get cpu-load]
  :local mf [/system resource get free-memory]
  :local mt [/system resource get total-memory]
  :local board [/system resource get board-name]
  :local a ""
  :local n 0
  :foreach s in=[/ip hotspot active find] do={{
    :if ($n < 300) do={{
      # A customer who logs out between find and get is skipped. Before v9 that error ended the whole check-in
      # inside the block below, and the router counted it as a missed check-in (a busy hotspot looked offline).
      :do {{
        :local e [/ip hotspot active get $s]
        :set a ($a . ($e->"user") . "," . ($e->"mac-address") . "," . ($e->"address") . "," . ($e->"uptime") . "," . ($e->"bytes-in") . "," . ($e->"bytes-out") . "," . ($e->".id") . ";")
        :set n ($n + 1)
      }} on-error={{}}
    }}
  }}
  :local bp ""
  :local k 0
  :do {{ :foreach h in=[/ip hotspot host find where bypassed=yes] do={{
    :if ($k < 200) do={{
      :local e [/ip hotspot host get $h]
      :set bp ($bp . ($e->"mac-address") . "," . ($e->"address") . "," . ($e->"bytes-in") . "," . ($e->"bytes-out") . "," . ($e->".id") . ";")
      :set k ($k + 1)
    }}
  }} }} on-error={{}}
  :local ic ""
  :local m 0
  :foreach i in=[/interface find where running=yes] do={{
    :if ($m < 60) do={{
      :do {{
        :local f [/interface get $i]
        :set ic ($ic . ($f->"name") . "," . ($f->"rx-byte") . "," . ($f->"tx-byte") . ";")
        :set m ($m + 1)
      }} on-error={{}}
    }}
  }}
  :local body ("id=" . [/system identity get name] . "&ver=" . $ver . "&up=" . $up . "&cpu=" . $cpu . "&mf=" . $mf . "&mt=" . $mt . "&board=" . $board . "&n=" . [:len [/ip hotspot active find]] . "&sv={SCRIPT_VERSION}&ifc=" . $ic . "&act=" . $a . "&bp=" . $bp . "&lf=" . $ttLinkFail . "&lw=" . $ttLinkWhy . "&lg=" . $ttLinkGw)
  :local res [/tool fetch url=($url . "/poll") http-method=post http-data=$body http-header-field=("Authorization: Bearer " . $tok) output=user as-value check-certificate={check} duration=25s idle-timeout=25s]
  :if (($res->"status") = "finished") do={{
    :if ($ttLinkFail > 0) do={{ :log info ("TapTap Link: connected again after " . $ttLinkFail . " missed check-ins") }}
    :set ttLinkFail 0
    :set ttLinkWhy ""
    :set ttLinkGw ""
    # A DNS fallback entry added during an outage is dropped after about an hour of good check-ins, so the
    # router's own DNS takes over again (it is added back within 30 s if that DNS is still broken).
    :if ([:len [/ip dns static find where comment="TapTap Link DNS fallback"]] > 0) do={{
      :set ttLinkOk ($ttLinkOk + 1)
      :if ($ttLinkOk > 360) do={{ :do {{ /ip dns static remove [find where comment="TapTap Link DNS fallback"] }} on-error={{}}; :set ttLinkOk 0 }}
    }}
    :local cmd ($res->"data")
    :if ([:len $cmd] > 0) do={{ :execute script=$cmd }}
  }}
}} on-error={{
  :global ttLinkFail; :global ttLinkWhy; :global ttLinkGw; :global ttLinkOk
  :set ttLinkFail ($ttLinkFail + 1)
  :log warning ("TapTap Link: cannot reach TapTap (" . $ttLinkFail . " in a row)")
  # Every third miss in a row: find out why, and repair what is safe to repair.
  :if (($ttLinkFail % 3) = 0) do={{
    :local host {rs(host)}
    :local why "route"
    # 1) Clock: HTTPS fails when the date is wrong (a board without a clock battery after a power cut).
    :local d [/system clock get date]
    :local y 0
    :do {{ :if ([:pick $d 4 5] = "-") do={{ :set y [:tonum [:pick $d 0 4]] }} else={{ :set y [:tonum [:pick $d ([:len $d] - 4) [:len $d]]] }} }} on-error={{}}
    :if ($y < 2025) do={{
      :set why "clock"
      :do {{
        # Only the time is read here, without the token: nothing private travels unverified.
        :local r [/tool fetch url=($url . "/hello") output=user as-value check-certificate=no duration=8s idle-timeout=5s]
        :local t ($r->"data")
        :local p [:find $t "time "]
        :if ([:typeof $p] = "num") do={{
          :local sd [:pick $t ($p + 5) ($p + 15)]
          :local st ([:pick $t ($p + 16) ($p + 21)] . ":00")
          :local mo [:pick $sd 5 7]
          :if ([:pick $mo 0 1] = "0") do={{ :set mo [:pick $mo 1 2] }}
          :local months {{"jan";"feb";"mar";"apr";"may";"jun";"jul";"aug";"sep";"oct";"nov";"dec"}}
          :local legacy ([:pick $months ([:tonum $mo] - 1)] . "/" . [:pick $sd 8 10] . "/" . [:pick $sd 0 4])
          :do {{ /system clock set date=$sd time=$st }} on-error={{ :do {{ /system clock set date=$legacy time=$st }} on-error={{}} }}
          :log warning ("TapTap Link: the router date was wrong - set to " . $sd . " " . $st . " UTC (NTP refines it)")
        }}
      }} on-error={{}}
    }}
    # 2) DNS: the router's own DNS server can die with one internet link while customers still browse.
    :if ($why = "route") do={{
      :local ok false
      :do {{ :resolve $host; :set ok true }} on-error={{}}
      :if (!$ok) do={{
        :set why "dns"
        :local ip ""
        :foreach srv in={{"1.1.1.1";"8.8.8.8"}} do={{
          :if ([:len $ip] = 0) do={{ :do {{ :set ip [[:parse (":return [:resolve " . $host . " server=" . $srv . "]")]] }} on-error={{}} }}
        }}
        :if ([:len $ip] > 0) do={{
          :do {{ /ip dns static remove [find where comment="TapTap Link DNS fallback"] }} on-error={{}}
          :do {{ /ip dns static add name=$host address=$ip comment="TapTap Link DNS fallback" }} on-error={{}}
          :set ttLinkOk 0
          :log warning ("TapTap Link: the router DNS cannot find " . $host . " - added a fallback entry " . $ip)
        }} else={{ :set why "dns-route" }}
      }}
    }}
    # 3) Route: which internet link the router itself uses (a dead WAN with failover off is the usual cause).
    :local gw ""
    :do {{ :set gw [[:parse ":local g \\"\\"; :foreach rt in=[/ip route find where dst-address=\\"0.0.0.0/0\\" and active] do={{ :set g (\\$g . [:tostr [/ip route get \\$rt gateway]] . \\" \\") }}; :return \\$g"]] }} on-error={{}}
    :set ttLinkGw $gw
    :set ttLinkWhy $why
    :if ($why = "route" or $why = "dns-route") do={{
      :log warning ("TapTap Link: TapTap is unreachable through the router's active internet route via " . $gw . "- if that link is down, switch on failover for it (check-gateway / recursive route)")
    }}
  }}
}}
'''


TERMINAL_CHUNK = 600


def chunked_script_add(name, policy, comment, source, extra=''):
    """``/system script add`` for WinBox › New Terminal, built from short lines.

    The terminal cuts a pasted line of several kilobytes: the start of the line is lost ("bad command
    name -name", "syntax error (line 1 column 3)"), the script is never created and the scheduler then
    fails with "no such item". So the source is assembled in a { } block, a few hundred characters per
    line (each piece escaped on its own, so no escape sequence is ever split), and added in one go.
    """
    pieces = [source[i:i + TERMINAL_CHUNK] for i in range(0, len(source), TERMINAL_CHUNK)] or ['']
    lines = ['{', '  :local s ""']
    lines += [f'  :set s ($s . {rs(piece)})' for piece in pieces]
    lines.append(f'  /system script add name="{name}" policy={policy}{(" " + extra) if extra else ""} comment="{comment}" source=$s')
    need = max(1, len(source) // 2)
    lines.append(f'  :if (([:len [/system script find where name="{name}"]] = 0) or ([:len [/system script get [find where name="{name}"] source]] < {need})) do={{ :error "TapTap: the {name} script was not saved completely - paste the whole block again" }}')
    lines.append('}')
    return '\n'.join(lines)


def self_update_body(url, check):
    """Replace the router heartbeat with the current version and repair its scheduler.

    TapTap stores only a hash of the token, so the router reads the token from its
    installed script and splices it into the new one.
    """
    marker = 'TAPTAP_TOKEN_MARKER'
    new = agent_script(url, marker, check)
    pre, post = new.split(marker, 1)
    quote = rs('"')
    return (':local sid [/system script find where name="taptap-link"]; '
            ':local src [/system script get $sid source]; '
            ':local p [:find $src "ttl_"]; '
            f':local q [:find $src {quote} $p]; '
            ':local tok [:pick $src $p $q]; '
            ':if ([:len $tok] < 20) do={ :error "TapTap Link: token not found in installed script" }; '
            f'/system script set $sid source=({rs(pre)} . $tok . {rs(post)}); '
            '/system scheduler set [find where name="taptap-link"] on-event=taptap-link; '
            ':log info "TapTap Link: heartbeat updated"')


def _backup_helper_block():
    """Quick install: the backup helper, so TapTap Link can make backups (core/backup_server.py)."""
    try:
        from .backup_server import helper_install_command
        return "\n# === Backups: the small helper that lets TapTap Link save backups ===\n" + helper_install_command() + "\n"
    except Exception:
        return ""


def _link_install_lines(router, token, url, check):
    """Step 2 of every installer: (re)install the taptap-link heartbeat and its scheduler, then run it once."""
    try:
        agent = router.agent
    except RouterAgent.DoesNotExist:
        agent = None
    secs = max(10, int(agent.poll_seconds if agent else 10))
    body = agent_script(url, token, check)
    return f'''/system scheduler disable [find where name="taptap-link"]
/system script job remove [find where trace~"scheduler:taptap-link"]
:do {{ /system script job remove [find where script="taptap-link"] }} on-error={{}}
/system scheduler remove [find where name="taptap-link"]
/system script remove [find where name="taptap-link"]
{chunked_script_add("taptap-link", POLICY, "TapTap Link - do not edit", body)}
/system scheduler add name="taptap-link" interval={secs}s start-time=startup policy={POLICY} on-event=taptap-link comment="TapTap Link"
/system script run taptap-link
:log info "TapTap Link installed"
'''


def _router_label(router):
    return re.sub(r'[^\x20-\x7e]', '?', router.name)


def enrollment_script(router, token, request=None):
    """FULL install (the current one): certificates → Link → backup helper → Tunnel → internet-lines check → update check."""
    url = base_url(request)
    check = tls_flag(url)
    name = _router_label(router)
    from .link_trust import trust_block, tunnel_block, update_block, wan_check_block
    text = f'''# --- TapTap Link for "{name}" - FULL install ---
# Paste the whole block into WinBox > New Terminal. It is ONE block: nothing runs until the last line
# has arrived (the terminal drops text pasted while a command is still running). It runs 4 steps:
#   1) clock + certificates  2) TapTap Link  3) TapTap Tunnel (RouterOS 7)  4) internet-lines check + RouterOS update check (no reboot)
# The router connects OUT to {url}; no port-forwarding or public IP is required.
# Keep the token private. Rotate it from TapTap if it is ever exposed.
''' + trust_block(url, check) + '''
# === 2) TapTap Link ===
''' + _link_install_lines(router, token, url, check) + ''':put "Step 2 OK: TapTap Link installed - the TapTap Link page turns green after the first check-in"
''' + _backup_helper_block() + (tunnel_block(token) or _tunnel_trigger(token)) + wan_check_block() + update_block()
    return one_block(text)


def connect_script(router, token, request=None):
    """SHORT install — just connect: clock, HTTPS trust (built-in trust store only) and the TapTap Link heartbeat.

    No embedded root certificates, no backup helper, no Tunnel, no internet-lines or update check — a few lines a
    router reads in a second, for re-connecting a router quickly or a new router that already has HTTPS working.
    Everything else can be added later by pasting the FULL install (same token), or arrives through Link itself.
    """
    url = base_url(request)
    check = tls_flag(url)
    name = _router_label(router)
    hello = rs(url + '/api/agent/v1/hello')
    trust = '' if check == 'no' else f'''
# === 1) Clock and HTTPS trust (short: RouterOS built-in trust store, no certificate import) ===
:do {{ /system ntp client set enabled=yes servers=pool.ntp.org }} on-error={{ :do {{ /system ntp client set enabled=yes server-dns-names=pool.ntp.org }} on-error={{}} }}
{{
  :local ok false
  :do {{ /tool fetch url={hello} output=none check-certificate={check} duration=8s idle-timeout=5s; :set ok true }} on-error={{}}
  :if (!$ok) do={{
    :do {{ /certificate settings set builtin-trust-anchors=trusted }} on-error={{}}
    :delay 2s
    :do {{ /tool fetch url={hello} output=none check-certificate={check} duration=8s idle-timeout=5s; :set ok true }} on-error={{}}
  }}
  :if ($ok) do={{ :put "Step 1 OK: HTTPS to TapTap works" }} else={{ :put "Step 1: HTTPS to TapTap is not trusted on this router - use the FULL install (it brings its own certificates)" }}
}}
'''
    text = f'''# --- TapTap Link for "{name}" - SHORT install (just connect) ---
# Paste into WinBox > New Terminal. Installs only the TapTap Link connection.
# No Tunnel, backups helper or checks: paste the FULL install later if you want those.
# Keep the token private. Rotate it from TapTap if it is ever exposed.
''' + trust + '''
# === 2) TapTap Link ===
''' + _link_install_lines(router, token, url, check) + ''':put "TapTap Link installed - the TapTap Link page turns green after the first check-in"
'''
    return one_block(text)


def _quote_aware_depth(line, depth):
    """Brace depth after one RouterOS line, ignoring braces inside "strings"."""
    in_str = esc = False
    for ch in line:
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == '#' and depth >= 0 and not line.strip().startswith(('/', ':', '{', '}')):
            break
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
    return depth


def one_block(text):
    """Turn a pasted installer into ONE RouterOS block.

    The WinBox terminal reads a { } block completely before running any of it, so text pasted while an
    earlier step is still busy (a fetch, a :delay) can no longer be lost. Inside a block an error stops
    the rest, so every top-level command is wrapped to report its failure and carry on.
    """
    head, body, started = [], [], False
    for line in text.split('\n'):
        if not started and (not line.strip() or line.lstrip().startswith('#')):
            head.append(line)
            continue
        started = True
        body.append(line)
    out, depth = [], 0
    for line in body:
        stripped = line.strip()
        if depth == 0 and stripped and not stripped.startswith(('#', '{', '}')) and stripped.startswith(('/', ':')) \
                and not stripped.startswith((':put ', ':log ', ':local ', ':global ')):
            label = stripped[:60].replace('"', "'").replace('\\', '').replace('$', '')
            out.append(f'  :do {{ {stripped} }} on-error={{ :put "TapTap: this line failed and was skipped: {label}" }}')
        else:
            out.append(('  ' + line) if line else line)
        depth = _quote_aware_depth(line, depth)
    return '\n'.join(head + ['{', '  :put "TapTap: installing - please wait for the last step..."'] + out
                      + ['  :put "TapTap: all steps finished - open the TapTap Link page"', '}']) + '\n'


def _tunnel_trigger(token):
    """RouterOS 7: also request the one-time TapTap Tunnel bootstrap."""
    if not token:
        return ''
    try:
        from .tunnel import enrollment_bootstrap_trigger
        return enrollment_bootstrap_trigger(token)
    except Exception:
        logger.exception('TapTap Tunnel trigger could not be added')
        return ''


def advanced_enrollment_script(router, token, request=None):
    """Recovery installer containing the checks that solved the real RouterOS setup."""
    url = base_url(request)
    install = enrollment_script(router, token, request)
    return f'''# ================================================================
# TapTap Link ADVANCED / RECOVERY setup for {router.name}
# Use this block when the quick install does not check in.
# It safely stops old TapTap jobs, checks HTTPS, then reinstalls Link.
# ================================================================

# 1) Stop an old scheduler and clear only stuck TapTap Link jobs.
/system scheduler disable [find where name="taptap-link"]
/system script job remove [find where trace~"scheduler:taptap-link"]
:do {{ /system script job remove [find where script="taptap-link"] }} on-error={{}}

# 2) Show RouterOS, clock and certificate information.
#    HTTPS fails if the router clock is wrong: make sure the date below is today.
/system resource print
/system clock print
:do {{ /system ntp client set enabled=yes servers=pool.ntp.org }} on-error={{ :do {{ /system ntp client set enabled=yes server-dns-names=pool.ntp.org }} on-error={{}} }}
:do {{ /certificate settings print }} on-error={{}}

# 2b) DNS: the router must resolve TapTap's name.
:do {{ :put ("TapTap resolves to " . [:resolve {rs(url.split('://')[-1].split('/')[0].split(':')[0])}]) }} on-error={{ :put "DNS FAILED - set a DNS server: /ip dns set servers=1.1.1.1,8.8.8.8" }}

# 3) Verify that this MikroTik can reach TapTap with certificate validation.
#    Expected: status=finished and code=200.
:do {{
  :put ([/tool fetch url={rs(url + "/api/agent/v1/hello")} output=user as-value check-certificate=yes-without-crl duration=8s idle-timeout=5s]->"data")
  :log info "TapTap Link HTTPS test passed"
}} on-error={{
  :log warning "TapTap Link HTTPS test failed. If the log says no trusted CA, update RouterOS stable and retry."
}}

# If RouterOS is old and reports 'no trusted CA certificate found', run these manually:
# /system package update check-for-updates
# /system package update install
# After the reboot: /system routerboard upgrade
# Then reboot once more and repeat the HTTPS test above.

# 4) Clean install the current TapTap Link script.
{install}

# 5) Useful diagnostics after installation.
/system scheduler print detail where name="taptap-link"
/system script job print
/log print where message~"TapTap Link"
'''


# Commands whose answer is tried several times: they change the internet lines (Config Studio, Line Hub, Internet
# lines, Internet Doctor), so the router's own internet can blink right when it reports back. Before, the one try
# failed, and the answer was lost — or worse, the failed "ok" fell through to report "fail" for a command that worked.
ACK_RETRY = set()


def _ack(url, cmd, status, check, result=''):
    q = f'{url}/api/agent/v1/ack?c={cmd.pk}&n={nonce(cmd)}&s={status}' + (f'&r={quote(result)}' if result else '')
    fetch = f'/tool fetch url={rs(q)} output=none check-certificate={check} duration=8s idle-timeout=5s'
    if cmd.kind not in ACK_RETRY:
        return fetch
    return (f':local tta 0; :for tti from=1 to=5 do={{ :if ($tta = 0) do={{ :do {{ {fetch}; :set tta 1 }} '
            f'on-error={{ :delay 3s }} }} }}')


UNLIMITED_DEVICES_RE = re.compile(r'^taptap-unlimited-(\d+)-devices?(?:-|$)', re.I)


def _plan_profile_set(prof):
    """RouterOS line that gives an EXISTING Member Plan profile at least the plan's devices ('' = nothing to do).

    hotspot_users only ever created a missing profile: a profile the router already had kept its old shared-users
    for good. A Member Plan made for 1 device and later given 3 still let each member in on ONE device on the
    router — the second phone got "no more sessions are allowed for user", the login page came back and the member
    was told to type the password again, again and again. Member Plan profiles (taptap-member-plan-N,
    taptap-unlimited-member-plan-N) belong to one TapTap plan, and taptap-unlimited-N-device(s) carries its number
    in its name. The router's number is only ever raised here, never lowered, so no member loses a device place
    because of this line. Voucher plan profiles keep their own route (core/plan_edit.py)."""
    from .sticky import is_member_profile
    name = str(prof.get('name') or '')
    if not name or 'shared' not in prof:
        return ''
    member = is_member_profile(name)
    unlimited = None if member else UNLIMITED_DEVICES_RE.match(name)
    if not member and not unlimited:
        return ''
    try:
        shared = max(1, int(unlimited.group(1) if unlimited else (prof.get('shared') or 1)))
    except (TypeError, ValueError):
        return ''
    if shared <= 1:
        return ''                      # every profile allows at least one device
    q = rs(name)
    return (f':do {{ :local ttP [/ip hotspot user profile find name={q}]; :if ([:len $ttP] > 0) do={{ '
            f':if ([:tonum [/ip hotspot user profile get $ttP shared-users]] < {shared}) do={{ '
            f'/ip hotspot user profile set $ttP shared-users={shared} }} }} }} on-error={{}}')


PROFILE_KINDS = ('hotspot_users', 'hotspot_users_limit', 'hotspot_users_time', 'hotspot_users_heal', 'hotspot_users_profile', 'hotspot_user_profile',
                 'hotspot_users_plan')


def _profile_names(p, k):
    if k == 'hotspot_user_profile':
        return [str(p.get('profile') or '')]
    if k in ('hotspot_users_profile', 'hotspot_users_plan'):
        return [str((p.get('profile') or {}).get('name') or '')]
    return [str(pr.get('name') or '') for pr in (p.get('profiles') or [])]


def command_body(cmd):
    """RouterOS commands for one queued command (catalogue only).

    Any command that creates or uses a Member Plan profile also makes that profile keep idle members
    signed in (core/sticky.member_profile_values): a profile created with RouterOS defaults signed a
    sleeping phone out after 2 minutes and the member had to type the password again.
    """
    body = _catalogue_body(cmd)
    p, k = cmd.params or {}, cmd.kind
    if k in ('hotspot_users', 'hotspot_users_heal'):
        try:   # an EasyHotSpot box: members stay members, plans their price, vouchers their batch (core/ehs_sync.py)
            from .ehs_sync import align_lines
            more = align_lines(cmd)
        except Exception:
            logger.info('box alignment lines for %s', getattr(cmd, 'router', None), exc_info=True)
            more = []
        if more:
            body = (body if body and body != ':nothing' else ':nothing') + '; ' + '; '.join(more)
    try:   # an EasyHotSpot box keeps TapTap's clock: the exact end of each voucher and member (core/ehs_clock.py)
        from .ehs_clock import CLOCK_KINDS, clock_lines
        clock = clock_lines(cmd) if k in CLOCK_KINDS else []
    except Exception:
        logger.info('box clock lines for %s', getattr(cmd, 'router', None), exc_info=True)
        clock = []
    if clock:
        body = (body if body and body != ':nothing' else ':nothing') + '; ' + '; '.join(clock)
    if k in PROFILE_KINDS:
        try:
            from .sticky import member_profile_lines
            extra = member_profile_lines(_profile_names(p, k), cmd.router.business)
        except Exception:
            extra = []
        if extra:
            body = (body if body and body != ':nothing' else ':nothing') + '; ' + '; '.join(extra)
    return body


def _catalogue_body(cmd):
    p, k = cmd.params or {}, cmd.kind
    if k == 'fit_router_op':
        from .fit_router import link_body as fit_body, link_task_body
        return link_task_body(p) or fit_body(p)
    if k == 'ehs_times':             # TapTap's time for customers on an EasyHotSpot box (core/ehs_clock.py)
        from .ehs_clock import body as ehs_times_body
        return ehs_times_body(p, rs)
    if k == 'member_passwords':      # an EasyHotSpot box asked for members' passwords (core/ehs_members.py)
        from .ehs_members import body as member_passwords_body
        return member_passwords_body(p, rs)
    if k == 'member_profiles':
        from .sticky import member_profile_lines
        return '; '.join(member_profile_lines(p.get('names', []), cmd.router.business)) or ':nothing'
    name = lambda key='name': rs(p[key])
    if k == 'ping':
        return ':log info "TapTap Link: test from TapTap"'
    if k == 'port_blink':
        from .port_blink import link_body
        return link_body(p)
    if k == 'interface_set':
        return f'/interface set [find name={name()}] disabled={"no" if p.get("enabled") else "yes"}'
    if k == 'port_restart':
        secs = max(1, min(30, int(p.get('seconds', 5))))
        return f'/interface disable [find name={name()}]; :delay {secs}s; /interface enable [find name={name()}]'
    if k == 'port_off_for':
        mins = max(1, min(10080, int(p.get('minutes', 15))))
        sched = f'taptap-on-{p["name"]}'
        ev = f'/interface enable [find name="{p["name"]}"]; /system scheduler remove [find name="{sched}"]'
        return (f'/system scheduler remove [find name={rs(sched)}]; /system scheduler add name={rs(sched)} interval={mins}m '
                f'policy={POLICY} on-event={rs(ev)} comment="TapTap automatic restore"; /interface disable [find name={name()}]')
    if k == 'hotspot_users_heal':
        # Batch page "Profile & stock health" (core/batch_health.py): make unused vouchers work — right profile
        # (created if missing), enabled, no MAC lock, plan time, no old sessions/cookies. Never touches passwords.
        lines = []
        for prof in p.get('profiles', []):
            lines.append(f':if ([:len [/ip hotspot user profile find name={rs(prof["name"])}]] = 0) do={{ /ip hotspot user profile add '
                         f'name={rs(prof["name"])} shared-users={int(prof.get("shared") or 1)}' + (f' rate-limit={rs(prof["rate"])}' if prof.get('rate') else '') + ' }')
        for u in p.get('users', []):
            n = rs(u['n'])
            lim = f' limit-uptime={rs(u["lim"])}' if u.get('lim') else ''
            add = rel_add(u)       # used vouchers: the router's own counter + time left (see rel_limit)
            rel = f'; {rel_call(n, add)}' if add else ''
            lines.append(f':if ([:len [/ip hotspot user find name={n}]] > 0) do={{ /ip hotspot user set [find name={n}] profile={rs(u["prof"])} '
                         f'disabled=no mac-address=00:00:00:00:00:00{lim}{rel}; :do {{ /ip hotspot active remove [find user={n}] }} on-error={{}}; '
                         f':do {{ /ip hotspot cookie remove [find user={n}] }} on-error={{}} }}')
        if any(rel_add(u) for u in p.get('users', [])):
            lines.insert(0, REL_FN)
        return '; '.join(lines) or ':nothing'
    if k == 'hotspot_profile_remove':
        # Delete an unknown profile (*1, *C…) once no hotspot user uses it any more (core/orphan_profiles.py).
        n = rs(p['name'])
        return f':if ([:len [/ip hotspot user find profile={n}]] = 0) do={{ :do {{ /ip hotspot user profile remove [find name={n}] }} on-error={{}} }}'
    if k == 'hotspot_users_profile':
        # Fix "unknown profile" users (core/orphan_profiles.py): create the plan's profile if missing, move the users onto it.
        prof = p['profile']
        line = (f':if ([:len [/ip hotspot user profile find name={rs(prof["name"])}]] = 0) do={{ /ip hotspot user profile add '
                f'name={rs(prof["name"])} shared-users={int(prof.get("shared") or 1)}' + (f' rate-limit={rs(prof["rate"])}' if prof.get('rate') else '') + ' }; ')
        names = ';'.join(rs(n) for n in p.get('names', []))
        return line + f':foreach n in={{{names}}} do={{ :do {{ /ip hotspot user set [find name=$n] profile={rs(prof["name"])} }} on-error={{}} }}'
    if k == 'hotspot_users_plan':
        # Change plan (core/plan_swap.py): the plan's profile (made if missing), each user moved onto it. On a MikroTik a
        # code not used yet also gets the plan's time. On an EasyHotSpot box its own plan decides the time; the box is
        # told the price and how a code in use moves (ehs-price, ehs-plan-mode: fields no RouterOS has).
        prof = p['profile']
        lines = [f':if ([:len [/ip hotspot user profile find name={rs(prof["name"])}]] = 0) do={{ /ip hotspot user profile add '
                 f'name={rs(prof["name"])} shared-users={int(prof.get("shared") or 1)}' + (f' rate-limit={rs(prof["rate"])}' if prof.get('rate') else '') + ' }']
        for u in p.get('users', []):
            extra = f' limit-uptime={rs(u["lim"])}' if u.get('lim') else ''
            if p.get('box'):
                if u.get('price') not in (None, ''):
                    extra += f' ehs-price={rs(u["price"])}'
                if u.get('mode') in ('keep', 'fresh'):
                    extra += f' ehs-plan-mode={u["mode"]}'
            lines.append(f':do {{ /ip hotspot user set [find name={rs(u["n"])}] profile={rs(prof["name"])}{extra} }} on-error={{}}')
        return '; '.join(lines)
    if k == 'hotspot_users':
        lines = []
        # Honest result per voucher: a code the router refused used to be logged on the router only, while the
        # whole batch was acknowledged "ok" and TapTap showed it as Synced (and the customer's login then failed).
        # wrap() hands us a report address; refused codes are sent back to TapTap before the batch's own ok.
        report = getattr(cmd, '_tt_report', None)
        if report:
            lines.append(':local ttBad ""')
        for prof in p.get('profiles', []):
            lines.append(f':if ([:len [/ip hotspot user profile find name={rs(prof["name"])}]] = 0) do={{ /ip hotspot user profile add name={rs(prof["name"])} '
                         f'shared-users={int(prof.get("shared") or 1)}' + (f' rate-limit={rs(prof["rate"])}' if prof.get('rate') else '') + ' }')
            devs = _plan_profile_set(prof)
            if devs:             # a Member Plan's devices also reach a profile the router already had
                lines.append(devs)
            if p.get('sticky'):   # sticky sessions (see core/sticky.py)
                lines.append(f'/ip hotspot user profile set [find name={rs(prof["name"])}] ' + ' '.join(f'{k}={rs(str(v))}' for k, v in p['sticky'].items()))
            if str(prof['name']).startswith('taptap-unlimited-'):   # no time limit may come from the profile
                lines.append(f'/ip hotspot user profile set [find name={rs(prof["name"])}] session-timeout=0s on-login="" on-logout=""')
            # No profile "comment": /ip hotspot user profile has no such property, and the syntax error it causes
            # stops the WHOLE batch script (every command sent with it), not just this line.
        for u in p.get('users', []):
            extra = (f' limit-uptime={rs(u["lim"])}' if u.get('lim') else '') + f' disabled={"yes" if u.get("dis") else "no"}'
            # The password ("pw": a member's own, a TapTap voucher's code) is set on add AND on update, so a changed
            # password — or a member changed into a voucher — reaches the router. Rows without it keep theirs.
            pw_set = f' password={rs(u["pw"])}' if u.get('pw') else ''
            # A standby copy ("… (twin)", core/router_twin.py) that lands on a user the router already had keeps the
            # twin mark: the switch-over turns on only users marked (twin) (core/twin_watch.py). Without it the old
            # user was switched off by the copy and never switched on again — TapTap K's bfoon1, 23 Dec 2026.
            if str(u.get('c') or '').endswith('(twin)'):
                pw_set += f' comment={rs(u["c"])}'
            # Each user on its own: one bad voucher (e.g. a profile the router does not have) must not stop the
            # rest of the batch. An existing user is updated in place ("set"), so its used time is kept.
            note_bad = f'; :set ttBad ($ttBad . "," . {rs(u["n"])})' if report else ''
            # A user already on the router (a used voucher): its limit is the router's own live counter + TapTap's
            # time left (rel_limit), not TapTap's possibly old copy of that counter.
            add = rel_add(u) if not u.get('dis') else None
            rel = f'; {rel_call(rs(u["n"]), add)}' if add else ''
            lines.append(f':do {{ :if ([:len [/ip hotspot user find name={rs(u["n"])}]] = 0) do={{ /ip hotspot user add name={rs(u["n"])} password={rs(u.get("pw") or u["n"])} '
                         f'profile={rs(u["prof"])} comment={rs(u.get("c", "TapTap voucher"))}{extra} }} else={{ /ip hotspot user set [find name={rs(u["n"])}] '
                         f'profile={rs(u["prof"])}{pw_set}{extra}{rel} }} }} on-error={{ :log warning ("TapTap: could not save " . {rs(u["n"])} . " with profile " . {rs(u["prof"])}){note_bad} }}')
        if any(rel_add(u) and not u.get('dis') for u in p.get('users', [])):
            lines.insert(0, REL_FN)
        if report:
            prefix, check = report
            lines.append(f':if ([:len $ttBad] > 0) do={{ :do {{ /tool fetch url=({rs(prefix)} . $ttBad) output=none '
                         f'check-certificate={check} duration=8s idle-timeout=5s }} on-error={{}} }}')
        return '; '.join(lines) or ':nothing'
    if k == 'protection':
        # Security → Protection: DDoS / IDS-IPS rules (core/protection.py)
        from .protection import link_script
        return link_script(p['feature'], p['action'])
    if k in ('hotspot_users_limit', 'hotspot_users_time'):
        # 'hotspot_users_time' = the same write, sent in the background lane: a voucher's 50 % / 75 % time check
        # (core/router_time.py) waits behind every voucher change instead of taking a voucher's place.
        # Fix with plan (core/plan_limits.py): the plan's time, and — when a plan was chosen — the plan's profile
        # (created if missing). Never creates a user.
        lines = [f':if ([:len [/ip hotspot user profile find name={rs(pr["name"])}]] = 0) do={{ /ip hotspot user profile add '
                 f'name={rs(pr["name"])} shared-users={int(pr.get("shared") or 1)}' + (f' rate-limit={rs(pr["rate"])}' if pr.get('rate') else '') + ' }'
                 for pr in p.get('profiles', [])]
        # Verified write: "set [find name=X]" silently does nothing when X is not on the router, and the batch was
        # still acknowledged "ok". Each user is now set and read back; any that did not take the limit makes the
        # command FAIL with its names. Kept compact: Link batches are limited to MAX_SCRIPT bytes.
        lines.append(':local b ""')
        for u in p.get('users', []):
            n = rs(u['n'])
            chk = '' if str(u['lim']) in ('0s', '0') else '; :if ([/ip hotspot user get $i limit-uptime] = 0s) do={ :error x }'
            add = rel_add(u)       # router-time corrections: the router's own counter + time left (see rel_limit)
            rel = f'; {rel_call(n, add)}' if add else ''
            lines.append(f':do {{ :local i [:pick [/ip hotspot user find name={n}] 0]; /ip hotspot user set $i limit-uptime={u["lim"]}'
                         + (f' profile={rs(u["prof"])}' if u.get('prof') else '') + f'{rel}{chk} }} on-error={{ :set b ($b . " " . {n}) }}')
        if any(rel_add(u) for u in p.get('users', [])):
            lines.insert(0, REL_FN)
        lines.append(':if ([:len $b] > 0) do={ :log warning ("TapTap: limit-uptime not applied for" . $b); :error ("not applied for" . $b) }')
        return '; '.join(lines)
    if k == 'admin_password':
        # New password for the default admin account (Security). The password is wiped from TapTap once acknowledged.
        return f'/user set [find name="admin"] password={rs(p["password"])}'
    if k == 'hotspot_user_set':
        return f'/ip hotspot user set [find name={name()}] disabled={"yes" if p.get("disabled") else "no"}'
    if k == 'hotspot_user_extend':
        # Add time on top of what the voucher already used, so a router-side
        # limit-uptime cannot lock it out again; vouchers with no limit keep none.
        # "total" (unused vouchers): the new limit is the whole new duration.
        secs = int(p['seconds']) if p.get('seconds') else int(p.get('hours', 1)) * 3600
        secs = max(60, min(366 * 86400, secs))
        new_limit = f'{secs}s' if p.get('total') else f'([/ip hotspot user get $id uptime] + {secs}s)'
        return (f':local id [/ip hotspot user find name={name()}]; :if ([:len $id] > 0) do={{ '
                f':local lim [/ip hotspot user get $id limit-uptime]; '
                f':if ([:typeof $lim] = \"time\" and $lim > 0s) do={{ '
                f'/ip hotspot user set $id limit-uptime={new_limit} }}; '
                f'/ip hotspot user set $id disabled=no }}')
    if k == 'hotspot_users_disable':
        # Freeze / unfreeze many vouchers: disabling also drops any live session.
        names = ';'.join(rs(n) for n in p.get('names', []))
        if p.get('disabled') and p.get('reason') == 'expired':
            # Time ran out (core/expiry.py): also free the devices so phones — iPhones above all — see the login
            # page again (see MikroTikService.release_devices). Wi-Fi tables are reached through :parse so the
            # script still runs on routers without that package (an unknown menu would stop the whole script).
            extra = ''.join(f' $drop m="{m}";' for m in (p.get('macs') or []) if MAC_RE.match(str(m)))
            return (DROP_DEVICE + f':foreach n in={{{names}}} do={{ /ip hotspot user set [find name=$n] disabled=yes; {free_login("$n")} }};'
                    + extra)
        if p.get('disabled'):
            return (f':foreach n in={{{names}}} do={{ /ip hotspot user set [find name=$n] disabled=yes; '
                    f':do {{ /ip hotspot active remove [find user=$n] }} on-error={{}} }}')
        return f':foreach n in={{{names}}} do={{ /ip hotspot user set [find name=$n] disabled=no }}'
    if k == 'hotspot_user_mac':
        # Lock a one-device voucher to its device on the router (00:00:00:00:00:00 = any device).
        return (f':local id [/ip hotspot user find name={name()}]; :if ([:len $id] > 0) do={{ /ip hotspot user set $id mac-address={rs(p["mac"])} }}; '
                + (f':do {{ /ip hotspot cookie remove [find user={name()}] }} on-error={{}}' if p.get('mac') == '00:00:00:00:00:00' else ':nothing'))
    if k == 'hotspot_kick_mac':   # blacklisted device: drop every session / cookie / host of this MAC
        m = rs(p['mac'])
        return (f':do {{ /ip hotspot active remove [find mac-address={m}] }} on-error={{}}; '
                f':do {{ /ip hotspot cookie remove [find mac-address={m}] }} on-error={{}}; '
                f':do {{ /ip hotspot host remove [find mac-address={m}] }} on-error={{}}')
    if k == 'hotspot_member_free':
        # A member proved the password on the login page and asked to use THIS phone (core/member_heal.py): every
        # other session and login cookie of the account goes, this phone's MAC (when known) stays.
        u, keep = rs(p['user']), rs(p.get('mac') or '')
        return (f':foreach a in=[/ip hotspot active find where user={u}] do={{ :if ([/ip hotspot active get $a mac-address] != {keep}) '
                f'do={{ :do {{ /ip hotspot active remove $a }} on-error={{}} }} }}; '
                f':foreach c in=[/ip hotspot cookie find where user={u}] do={{ :if ([/ip hotspot cookie get $c mac-address] != {keep}) '
                f'do={{ :do {{ /ip hotspot cookie remove $c }} on-error={{}} }} }}')
    if k == 'hotspot_kick':
        # Remove one foreign device from a locked voucher, keeping the locked devices online.
        return (f':do {{ /ip hotspot active remove [find user={rs(p["user"])} mac-address={rs(p["mac"])}] }} on-error={{}}; '
                f':do {{ /ip hotspot cookie remove [find user={rs(p["user"])} mac-address={rs(p["mac"])}] }} on-error={{}}')
    if k == 'hotspot_sticky':
        from .sticky import script
        from types import SimpleNamespace
        return script(SimpleNamespace(sticky_sessions=bool(p.get('on')), sticky_keepalive=p.get('keepalive') or '2h'))
    if k == 'hotspot_user_profile':   # move one user onto a profile (created only if missing); nothing else changes
        prof = rs(p['profile'])
        return (f':if ([:len [/ip hotspot user profile find name={prof}]] = 0) do={{ /ip hotspot user profile add name={prof} shared-users={int(p.get("shared") or 1)}'
                + (f' rate-limit={rs(p["rate"])}' if p.get('rate') else '') + ' }; '
                f':local u [/ip hotspot user find name={rs(p["name"])}]; :if ([:len $u] > 0) do={{ /ip hotspot user set $u profile={prof} }}')
    if k == 'hotspot_profile_shared':   # how many devices a profile allows
        return f'/ip hotspot user profile set [find name={rs(p["profile"])}] shared-users={max(1, int(p.get("shared") or 1))}'
    if k == 'hotspot_profile_set':      # a plan's devices and speed (core/plan_edit.py); rate "" clears the speed limit
        prof = rs(p['profile'])
        return (f':if ([:len [/ip hotspot user profile find name={prof}]] > 0) do={{ /ip hotspot user profile set [find name={prof}] '
                f'shared-users={max(1, int(p.get("shared") or 1))} rate-limit={rs(p.get("rate") or "")} }}')
    if k == 'share_rules':   # Internet sharing detection (core/sharing.py)
        from .sharing import link_script as _share_script
        return _share_script(bool(p.get('enable', True)))
    if k == 'remote_close':   # last remote-admin paths of the removed "Other routers & APs" (core/remote_farewell.py)
        return f':do {{ /ip firewall nat remove [find comment={rs(p["comment"])}] }} on-error={{}}'
    if k == 'hotspot_mac_unlock_all':   # older versions pinned TapTap vouchers to one MAC on the router
        return ':foreach u in=[/ip hotspot user find where comment~"^TapTap" and mac-address!=00:00:00:00:00:00] do={ /ip hotspot user set $u mac-address=00:00:00:00:00:00 }'
    if k == 'app_control':   # App & site control (core/app_control.py builds and escapes every value)
        from .app_control import link_script
        return link_script(p.get('spec') or {'lists': [], 'filter': [], 'mangle': [], 'qtypes': [], 'qtrees': [], 'guard': []})
    if k == 'hotspot_user_rename':
        # Changing a voucher code: rename keeps the used uptime on the router. The voucher logs in
        # with its code as username AND password, so the password follows the code: always for
        # TapTap vouchers ('password': true), otherwise only when it was the old code or empty.
        force = 'true' if p.get('password') else 'false'
        return (f':local id [/ip hotspot user find name={name()}]; :if ([:len $id] > 0) do={{ '
                f':local u [:pick $id 0]; :local pw [/ip hotspot user get $u password]; '
                f':if ({force} or $pw = {name()} or [:len $pw] = 0) do={{ '
                f'/ip hotspot user set $u name={name("new_name")} password={name("new_name")} }} '
                f'else={{ /ip hotspot user set $u name={name("new_name")} }} }}')
    if k == 'hotspot_users_repass':
        # Repair: vouchers whose code was changed before the password followed the code.
        names = ';'.join(rs(n) for n in p.get('names', []))
        return f':foreach n in={{{names}}} do={{ :do {{ /ip hotspot user set [find name=$n] password=$n }} on-error={{}} }}'
    if k == 'hotspot_user_remove':
        return f'/ip hotspot user remove [find name={name()}]'
    if k == 'hotspot_users_remove':
        # Deleted vouchers (recycle bin): drop any session, then the user entry. Missing names are fine.
        names = ';'.join(rs(n) for n in p.get('names', []))
        return (f':foreach n in={{{names}}} do={{ :do {{ /ip hotspot active remove [find user=$n] }} on-error={{}}; '
                f'/ip hotspot user remove [find name=$n] }}')
    if k == 'disconnect':
        return f'/ip hotspot active remove [find user={name("user")}]'
    if k == 'binding_set':
        return f'/ip hotspot ip-binding set [find mac-address={name("mac")}] disabled={"no" if p.get("enabled") else "yes"}'
    if k == 'binding_upsert':
        f = f'type={p.get("type", "bypassed")} server={rs(p.get("server") or "all")} comment={rs(p.get("comment", "TapTap"))} disabled={"yes" if p.get("disabled") else "no"}'
        if p.get('address'):
            f += f' address={rs(p["address"])}'
        return (f':if ([:len [/ip hotspot ip-binding find mac-address={name("mac")}]] = 0) do={{ /ip hotspot ip-binding add mac-address={name("mac")} {f} }} '
                f'else={{ /ip hotspot ip-binding set [find mac-address={name("mac")}] {f} }}')
    if k == 'security_fix':
        from .mikrotik import MikroTikService
        path, lookup, fields, _label = MikroTikService.SECURITY_FIXES[p['key']]
        menu = path.strip('/').replace('/', ' ')
        vals = ' '.join(f'{kk}={vv}' for kk, vv in fields.items())
        if lookup:
            (lk, lv), = lookup.items()
            return f'/{menu} set [find {lk}={rs(lv)}] {vals}'
        return f'/{menu} set {vals}'
    if k == 'bridge_port':
        if p.get('bridge'):
            return (f':if ([:len [/interface bridge port find interface={name()}]] = 0) do={{ /interface bridge port add interface={name()} bridge={rs(p["bridge"])} }} '
                    f'else={{ /interface bridge port set [find interface={name()}] bridge={rs(p["bridge"])} }}')
        return f'/interface bridge port remove [find interface={name()}]'
    if k == 'wan_dhcp_nat':
        return (f':if ([:len [/interface bridge port find interface={name()}]] > 0) do={{ /interface bridge port remove [find interface={name()}] }}; '
                f':if ([:len [/ip dhcp-client find interface={name()}]] = 0) do={{ /ip dhcp-client add interface={name()} disabled=no comment="TapTap WAN" }}; '
                f':if ([:len [/ip firewall nat find chain=srcnat action=masquerade out-interface={name()}]] = 0) do={{ /ip firewall nat add chain=srcnat action=masquerade out-interface={name()} comment="TapTap WAN" }}')
    if k == 'binding_remove':
        return f'/ip hotspot ip-binding remove [find mac-address={name("mac")}]'
    if k == 'limit':
        q = rs(p.get('queue') or f'TapTap limit {p["name"]}')
        lim = rs(f'{int(float(p.get("up", 0)) * 1000)}k/{int(float(p.get("down", 0)) * 1000)}k')
        return (f':if ([:len [/queue simple find name={q}]] = 0) do={{ /queue simple add name={q} target={name()} max-limit={lim} comment="Managed by TapTap" }} '
                f'else={{ /queue simple set [find name={q}] target={name()} max-limit={lim} }}')
    if k == 'fup_queues':
        from .fair_usage import link_script
        return link_script(p)
    if k == 'speed_queues':
        # Traffic speed (core/traffic_speed.py): many TTSPD- queues in ONE command instead of one command per
        # device. Names/IPs/limits are validated in validate(); kept compact for the MAX_SCRIPT batch budget.
        out = []
        for qn, ip, lim in p.get('set', []):
            out.append(f':do {{ :local q [/queue simple find name="{qn}"]; :if ([:len $q] = 0) do={{ /queue simple add '
                       f'name="{qn}" target={ip}/32 max-limit={lim} comment="TapTap traffic speed" }} else={{ '
                       f'/queue simple set $q target={ip}/32 max-limit={lim} disabled=no }} }} on-error={{}}')
        for qn in p.get('remove', []):
            out.append(f':do {{ /queue simple remove [find name="{qn}"] }} on-error={{}}')
        if p.get('set'):
            # Above the hotspot's own per-device queues (a device that signs in gets a new one on top), as the Direct API
            # path already does — added at the bottom they never caught a signed-in device. Fair usage (TTFUP) stays first.
            out.append(':do { :local sp [/queue simple find name~"^TTSPD-"]; :local fu [/queue simple find name~"^TTFUP-"]; :local d ""; '
                       ':foreach q in=[/queue simple find] do={ :if ([:len $d] = 0) do={ '
                       ':if ([:typeof [:find $sp $q]] = "nil" && [:typeof [:find $fu $q]] = "nil") do={ :set d $q } } }; '
                       ':if ([:len $d] > 0 && [:len $sp] > 0) do={ /queue simple move $sp destination=$d } } on-error={}')
        return '; '.join(out) or ':nothing'
    if k == 'unlimit':
        return f'/queue simple remove [find name={rs(p.get("queue") or ("TapTap limit " + p["name"]))}]'
    if k == 'backup':
        b = rs(p['file'])
        # TapTap Link's own rights are not enough for /system backup save: use the backup helper when it is there
        # (core/backup_server.py — "Allow backups on this router").
        return (f':if ([:len [/system script find where name="taptap-backup-local"]] > 0) do={{ :global ttBkBase {b}; '
                f'/system script run taptap-backup-local }} else={{ :do {{ /system backup save name={b} dont-encrypt=yes }} '
                f'on-error={{ /system backup save name={b} }}; /export file={b} }}')
    if k == 'script':
        return str(p.get('source', ''))
    raise ValueError(f'Unknown command {k}')


def wrap(cmd, url, check):
    """A command plus its acknowledgement, isolated so one failure never stops the rest."""
    if cmd.kind == 'reboot':
        return f':do {{ {_ack(url, cmd, "ok", check)}; :delay 2s; /system reboot }} on-error={{}}'
    if cmd.kind == 'shutdown':       # power off (core/router_schedules.py): it stays off until someone powers it on
        return f':do {{ {_ack(url, cmd, "ok", check)}; :delay 2s; /system shutdown }} on-error={{}}'
    if cmd.kind == 'inventory_piece':
        from .agent_inventory import inventory_piece_script
        body = inventory_piece_script(cmd, url, check, nonce(cmd))
    elif cmd.kind in ('portal_install', 'portal_reset'):
        from .portal_deploy import link_command_body
        body = link_command_body(cmd, check)
    elif cmd.kind == 'ehs_designs':         # an EasyHotSpot box: Voucher Studio designs (core/ehs_designs.py)
        from .ehs_designs import link_command_body as designs_body
        body = designs_body(cmd, check)
    elif cmd.kind == 'self_update':
        body = self_update_body(url, check)
    elif cmd.kind == 'site_probe':
        from .router_probe import link_probe_script
        body = link_probe_script(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'nettest':
        from .nettools import link_body
        body = link_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'cleanup':
        from .router_cleanup import link_body as cleanup_body
        body = cleanup_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'filecopy':
        from .router_file_copy import link_body as copy_body
        body = copy_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'restore':
        from .router_restore import link_body as restore_body
        body = restore_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'online_signin':
        from .online_portal import link_body as signin_body
        body = signin_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'login_addresses':
        from .login_addresses import link_body as addresses_body
        body = addresses_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'clock':
        from .router_clock import link_body as clock_body
        body = clock_body(cmd, url, check, nonce(cmd))
    elif cmd.kind == 'voucher_unstick':
        from .voucher_unstick import link_body as unstick_body
        body = unstick_body(cmd, url, check, nonce(cmd))
    else:
        if cmd.kind == 'hotspot_users':      # refused codes are reported back by name (see _catalogue_body)
            cmd._tt_report = (f'{url}/api/agent/v1/ack?c={cmd.pk}&n={nonce(cmd)}&s=part&r=', check)
        body = command_body(cmd)
    result = f'{cmd.params.get("file")}.backup, {cmd.params.get("file")}.rsc' if cmd.kind == 'backup' else ''
    ok, fail = _ack(url, cmd, "ok", check, result), _ack(url, cmd, "fail", check)
    # Each command is compiled on the router by its own [:parse]. A RouterOS syntax error (an unknown
    # property, a menu this RouterOS version lacks) then fails only that command, which reports "fail" —
    # instead of stopping the whole batch script, including every sync table sent with it.
    # (Some RouterOS versions return nothing instead of raising for unparsable code: that counts as an error too.)
    isolated = (f':do {{ :local ttRun [:parse {rs(body)}]; '
                f':if ([:typeof $ttRun] = "nothing" || [:typeof $ttRun] = "nil") do={{ :error "TapTap: command does not parse" }}; '
                f'$ttRun; {ok} }} '
                f'on-error={{ :do {{ {fail} }} on-error={{}} }}')
    if cmd.kind not in TRAVEL_ALONE and len(isolated) <= MAX_SCRIPT:
        return isolated
    # Too big to escape within one check-in (or travels alone anyway): it is sent on its own, as before.
    return f':do {{ {body}; {ok} }} on-error={{ :do {{ {fail} }} on-error={{}} }}'


def queue(router, kind, params=None, label='', user=None, minutes=None):
    if kind not in SAFE_KINDS and kind != 'script':
        raise ValueError('Not an allowed command.')
    if kind == 'script':
        try:
            agent = router.agent
        except RouterAgent.DoesNotExist:
            agent = None
        if not agent or not agent.allow_scripts:
            raise ValueError('Custom scripts are switched off for this router (TapTap Link settings).')
        if len((params or {}).get('source', '')) > 2000:
            raise ValueError('Script is too long (2000 characters max).')
    for key in ('name', 'user'):
        if kind == 'hotspot_profile_remove' and key == 'name':
            continue          # checked above: only unknown-profile IDs such as *1 / *C are accepted
        if params and key in params and not NAME_RE.match(str(params[key])):
            raise ValueError(f'Invalid {key}.')
    if params and 'mac' in params and not MAC_RE.match(str(params['mac'])):
        raise ValueError('Invalid MAC address.')
    if kind == 'port_blink':
        from .port_blink import can_blink
        try:
            secs = int((params or {}).get('seconds') or 0)
        except (TypeError, ValueError):
            secs = 0
        if not can_blink((params or {}).get('port')) or not 5 <= secs <= 60:
            raise ValueError('Invalid port to flash.')
    if kind == 'site_probe':
        import ipaddress as _ip
        try:
            addr = _ip.ip_address(str((params or {}).get('ip', '')))
        except ValueError:
            raise ValueError('Invalid address.')
        if addr.version != 4 or not addr.is_private or addr.is_loopback or addr.is_link_local:
            raise ValueError('Only routers on the local network can be checked.')
        if not re.match(r'^(sr:\d+|auto:([0-9A-F]{2}:){5}[0-9A-F]{2})$', str((params or {}).get('key', ''))):
            raise ValueError('Invalid router.')
    if kind == 'fit_router_op':
        from .fit_router import link_task_body, validate as fit_validate
        if not link_task_body(params or {}):
            fit_validate(params or {})            # raises RouterOpError (a ValueError) when not allowed
    if kind == 'ehs_times':
        from .ehs_clock import validate as ehs_times_ok
        ehs_times_ok(params)
    if kind == 'member_passwords':
        from .ehs_members import validate as member_passwords_ok
        member_passwords_ok(params)
    if kind == 'member_profiles':
        from .sticky import is_member_profile
        names = (params or {}).get('names') or []
        if not names or len(names) > 200 or not all(is_member_profile(n) and NAME_RE.match(str(n)) for n in names):
            raise ValueError('Invalid member profiles.')
    if kind == 'clock':
        from .router_clock import validate_params
        validate_params(params or {})
    if kind == 'online_signin' and not re.fullmatch(r'[A-Za-z0-9.-]{3,253}', str((params or {}).get('host') or '')):
        raise ValueError('Invalid host.')
    if kind == 'restore':
        p = dict(params or {})
        urls_ok = all(re.fullmatch(r'https?://[^\s"$\\]+/api/router-restore/\d+/(file|report)/', str(p.get(k) or ''))
                      for k in ('file_url', 'report_url'))
        if (not isinstance(p.get('restore_id'), int) or not urls_ok
                or not re.fullmatch(r'[A-Za-z0-9_-]{20,80}', str(p.get('token') or ''))
                or re.search(r'["\\$\n\r]', str(p.get('password') or ''))):
            raise ValueError('Invalid restore.')
    if kind == 'filecopy':
        from .router_cleanup import NAME_OK
        p = dict(params or {})
        url = str(p.get('upload_url') or '')
        if (not isinstance(p.get('job_id'), int) or not NAME_OK.match(str(p.get('name') or ''))
                or not re.fullmatch(r'https?://[^\s"$\\]+/api/router-files/\d+/upload/', url)
                or not re.fullmatch(r'[A-Za-z0-9_-]{20,80}', str(p.get('upload_token') or ''))):
            raise ValueError('Invalid file copy.')
    if kind == 'cleanup':
        from .router_cleanup import NAME_OK, PROTECTED_DIRS, LINK_NAMES_BUDGET
        p = dict(params or {})
        files = p.get('files') or []
        if not isinstance(p.get('job_id'), int) or p.get('action') not in ('scan', 'clean') or not isinstance(files, list):
            raise ValueError('Invalid cleanup.')
        if p['action'] == 'scan' and files:
            raise ValueError('Invalid cleanup.')
        if sum(len(str(n)) + 3 for n in files) > LINK_NAMES_BUDGET + 200:
            raise ValueError('Too many files for one command.')
        for n in files:
            if not isinstance(n, str) or not NAME_OK.match(n) or PROTECTED_DIRS.match(n):
                raise ValueError('Invalid file name.')
    if kind == 'nettest':
        from .nettools import clean_params
        p = dict(params or {})
        if not isinstance(p.get('test_id'), int):
            raise ValueError('Invalid test.')
        from .nettools import LAB_KINDS, LINE_KINDS
        if p.get('kind') in LAB_KINDS:                   # built by TapTap itself (core/conn_lab.py); checked again here
            from .conn_lab import validate as lab_validate
            lab_validate(p.get('kind'), p)
        elif p.get('kind') in LINE_KINDS:                # built by TapTap itself (core/line_speed.py); checked again here
            from .line_speed import validate as line_validate
            line_validate(p.get('kind'), p)
        else:
            clean = clean_params(p.get('kind'), p)       # raises ValueError on anything odd
            if p.get('target') != clean.get('target') or any(p.get(k) != v for k, v in clean.items()):
                raise ValueError('Invalid test.')
    if kind == 'protection':
        from .protection import FEATURES
        if (params or {}).get('feature') not in FEATURES or (params or {}).get('action') not in ('enable', 'disable', 'unblock'):
            raise ValueError('Invalid protection.')
    if kind in ('hotspot_users_limit', 'hotspot_users_time'):
        from .plan_limits import LIM_RE
        users = (params or {}).get('users') or []
        profs = (params or {}).get('profiles') or []
        prof_ok = lambda x: bool(re.match(r'^[\w .@:+/-]{1,120}$', str(x or '')))
        if not isinstance(users, list) or not 1 <= len(users) <= 100 or not all(
                NAME_RE.match(str(u.get('n', ''))) and LIM_RE.match(str(u.get('lim', ''))) and u.get('lim')
                and (not u.get('prof') or prof_ok(u['prof'])) for u in users):
            raise ValueError('Invalid user list.')
        if not isinstance(profs, list) or len(profs) > 20 or not all(
                prof_ok(x.get('name')) and 1 <= int(x.get('shared') or 1) <= 100
                and (not x.get('rate') or re.match(r'^[0-9kKmMgG/ ]{1,60}$', str(x['rate']))) for x in profs):
            raise ValueError('Invalid profile list.')
    if kind == 'admin_password':
        pw = str((params or {}).get('password') or '')
        if not 12 <= len(pw) <= 64 or any(ord(c) < 32 for c in pw):
            raise ValueError('Invalid password.')
    if kind == 'hotspot_profile_remove':
        from .orphan_profiles import is_orphan
        if not is_orphan((params or {}).get('name')):
            raise ValueError('Only unknown profiles (like *1) can be removed this way.')
    if kind == 'voucher_unstick':
        from .voucher_unstick import validate as unstick_validate
        unstick_validate(params or {})
    if kind == 'hotspot_users_heal':
        from .plan_limits import LIM_RE
        pr, us = (params or {}).get('profiles') or [], (params or {}).get('users') or []
        prof_ok = lambda x: bool(re.match(r'^[\w .@:+/-]{1,120}$', str(x or '')))
        if not isinstance(us, list) or not 1 <= len(us) <= 100 or len(pr) > 20 \
                or not all(prof_ok(x.get('name')) and 1 <= int(x.get('shared') or 1) <= 100
                           and (not x.get('rate') or re.match(r'^[0-9kKmMgG/ ]{1,60}$', str(x['rate']))) for x in pr) \
                or not all(NAME_RE.match(str(u.get('n', ''))) and prof_ok(u.get('prof')) and (not u.get('lim') or LIM_RE.match(str(u['lim']))) for u in us):
            raise ValueError('Invalid repair list.')
    if kind == 'hotspot_users_profile':
        pr = (params or {}).get('profile') or {}
        names = (params or {}).get('names') or []
        if not re.match(r'^[\w .@:+/-]{1,120}$', str(pr.get('name', ''))) or not 1 <= int(pr.get('shared') or 1) <= 100 \
                or (pr.get('rate') and not re.match(r'^[0-9kKmMgG/ ]{1,60}$', str(pr['rate']))) \
                or not isinstance(names, list) or not 1 <= len(names) <= 100 or not all(NAME_RE.match(str(n)) for n in names):
            raise ValueError('Invalid profile fix.')
    if kind == 'hotspot_users_plan':
        from .plan_limits import LIM_RE
        pr, us = (params or {}).get('profile') or {}, (params or {}).get('users') or []
        if not re.match(r'^[\w .@:+/-]{1,120}$', str(pr.get('name', ''))) or not 1 <= int(pr.get('shared') or 1) <= 100 \
                or (pr.get('rate') and not re.match(r'^[0-9kKmMgG/ ]{1,60}$', str(pr['rate']))) \
                or not isinstance(us, list) or not 1 <= len(us) <= 40 \
                or not all(NAME_RE.match(str(u.get('n', ''))) and (not u.get('lim') or LIM_RE.match(str(u['lim'])))
                           and (u.get('price') in (None, '') or re.match(r'^\d{1,9}(\.\d{1,2})?$', str(u['price'])))
                           and u.get('mode') in (None, '', 'keep', 'fresh') for u in us):
            raise ValueError('Invalid plan change.')
    if kind in ('hotspot_users_remove', 'hotspot_users_disable', 'hotspot_users_repass'):
        names = (params or {}).get('names') or []
        if not isinstance(names, list) or not 1 <= len(names) <= 100 or not all(NAME_RE.match(str(n)) for n in names):
            raise ValueError('Invalid voucher list.')
        macs = (params or {}).get('macs') or []
        if not isinstance(macs, list) or len(macs) > 300 or not all(MAC_RE.match(str(m)) for m in macs):
            raise ValueError('Invalid MAC list.')
    if kind == 'fup_queues':
        from .fair_usage import validate_link_params
        validate_link_params(params or {})
    if kind == 'speed_queues':
        p = params or {}
        qn_ok = lambda x: bool(re.match(r'^TTSPD-[0-9-]{3,60}$', str(x)))
        ip_ok = lambda x: bool(re.match(r'^\d{1,3}(\.\d{1,3}){3}$', str(x)))
        lim_ok = lambda x: bool(re.match(r'^\d{1,7}k/\d{1,7}k$', str(x)))
        sets, rems = p.get('set') or [], p.get('remove') or []
        if not isinstance(sets, list) or not isinstance(rems, list) or not 1 <= len(sets) + len(rems) <= 20 \
                or not all(isinstance(r, (list, tuple)) and len(r) == 3 and qn_ok(r[0]) and ip_ok(r[1]) and lim_ok(r[2]) for r in sets) \
                or not all(qn_ok(n) for n in rems):
            raise ValueError('Invalid traffic speed queues.')
    if kind == 'hotspot_user_extend':
        secs = (params or {}).get('seconds')
        if secs is not None:
            if not isinstance(secs, int) or not 60 <= secs <= 366 * 86400:
                raise ValueError('Extra time must be between 1 minute and 1 year.')
        else:
            hours = (params or {}).get('hours')
            if not isinstance(hours, int) or not 1 <= hours <= 8760:
                raise ValueError('Extra time must be between 1 hour and 1 year.')
    if kind == 'hotspot_profile_set':
        rate, shared = str((params or {}).get('rate') or ''), (params or {}).get('shared')
        # a plan's own speed, or an imported profile's full RouterOS rate-limit ("2M/4M 4M/8M 1500k/3000k 16/16 8")
        if not re.match(r'^[0-9kKmMgG/. ]{0,120}$', rate) or not isinstance(shared, int) or not 1 <= shared <= 100000:
            raise ValueError('Invalid profile devices or speed.')
    if kind in ('hotspot_user_profile', 'hotspot_profile_shared', 'hotspot_profile_set'):
        pr = str((params or {}).get('profile', ''))
        if not re.match(r'^[^"\\$;{}\[\]\r\n]{1,64}$', pr) or (kind == 'hotspot_user_profile' and not NAME_RE.match(str((params or {}).get('name', '')))):
            raise ValueError('Invalid profile or voucher name.')
    if kind == 'remote_close':
        _validate_remote(params or {})
    if kind in ('hotspot_user_mac', 'hotspot_kick', 'hotspot_kick_mac'):
        mac = str((params or {}).get('mac', ''))
        if not re.match(r'^([0-9A-F]{2}:){5}[0-9A-F]{2}$', mac):
            raise ValueError('Invalid MAC address.')
        if kind == 'hotspot_kick' and not NAME_RE.match(str((params or {}).get('user', ''))):
            raise ValueError('Invalid voucher.')
    if kind == 'hotspot_member_free':
        if not NAME_RE.match(str((params or {}).get('user', ''))):
            raise ValueError('Invalid member.')
        if (params or {}).get('mac') and not re.match(r'^([0-9A-F]{2}:){5}[0-9A-F]{2}$', str(params['mac'])):
            raise ValueError('Invalid MAC address.')
    if kind == 'hotspot_sticky' and str((params or {}).get('keepalive', '2h')) not in ('none', '30m', '2h', '12h'):
        raise ValueError('Invalid keepalive.')
    if kind == 'hotspot_user_rename' and not NAME_RE.match(str((params or {}).get('new_name', ''))):
        raise ValueError('Invalid new code.')
    if kind == 'security_fix':
        from .mikrotik import MikroTikService
        if (params or {}).get('key') not in MikroTikService.SECURITY_FIXES:
            raise ValueError('Unknown security fix.')
    if kind == 'binding_upsert' and (params or {}).get('type', 'bypassed') not in ('bypassed', 'regular', 'blocked'):
        raise ValueError('Invalid binding type.')
    if kind == 'bridge_port' and (params or {}).get('bridge') and not NAME_RE.match(str(params['bridge'])):
        raise ValueError('Invalid bridge name.')
    mins = minutes or DEFAULT_EXPIRY.get(kind, 60)
    cmd = AgentCommand.objects.create(
        router=router,
        kind=kind,
        params=params or {},
        label=label[:200] or kind,
        created_by=user,
        expires_at=timezone.now() + timedelta(minutes=mins),
    )
    handed = False
    try:            # a router an EasyHotSpot box is the brain of: everything but voucher work goes through the box
        from .ehs_brain import maybe_hand
        handed = maybe_hand(cmd)
    except Exception:
        logger.warning('handing %s to the box', cmd.pk, exc_info=True)
    if user:
        log(router.business, 'TapTap Link', f'{router.name}: ' + (f'handed to its EasyHotSpot box: {cmd.label}' if handed
                                                                    else f'queued {cmd.label}'), router=router)
    return cmd


def _customer_first(router=None):
    """Order of waiting vouchers: someone asked for it first (core/voucher_priority.py), then vouchers in use
    (a customer is online or at the login page), then sold ones, then the newest stock."""
    from django.db.models import Case, IntegerField, Value, When
    first = []
    if router is not None:
        try:
            from .voucher_priority import watching
            first = [int(k) for k in watching(router.pk)]
        except Exception:
            first = []
    whens = ([When(pk__in=first, then=Value(0))] if first else []) + [
        When(used_at__isnull=False, then=Value(1)), When(sold_at__isnull=False, then=Value(2))]
    return Case(*whens, default=Value(3), output_field=IntegerField())


def push_pending_vouchers(router, limit=None):
    """Queue TapTap vouchers the router does not have yet (newest first: the voucher just sold is the one a
    customer is waiting for). ``limit`` defaults to the router's safe batch size (voucher_chunk)."""
    limit = int(limit or voucher_chunk(router))
    from .voucher_fastlane import release_stuck, user_row
    try:
        release_stuck(router)          # 'Queued' vouchers no command carries any more are sent again
    except Exception as exc:
        logger.info('stuck voucher check %s: %s', router, exc)
    # Only a batch still WAITING here holds the next one back (it goes out at this very check-in). A batch the
    # router already has used to hold every new voucher back until it answered — up to 5 minutes, or for good.
    if AgentCommand.objects.filter(router=router, kind='hotspot_users', status='queued').exists():
        return 0
    todo = list(router.vouchers.filter(source='taptap').exclude(mikrotik_sync_status__in=['Synced', 'Queued', HELD])   # Held: the owner's Sync control
                .exclude(status__in=['expired', 'archived'])                                  # vouchers that are over are never re-sent
                .exclude(mikrotik_sync_status='Error', mikrotik_sync_error__startswith=REFUSED_MARK)   # refused 3×: not every check-in
                .annotate(tt_first=_customer_first(router))
                .order_by('tt_first', '-pk')[:limit])
    if not todo:
        return 0
    plans = {p.name.lower(): p for p in router.business.plans.all()}
    users, profiles = [], {}
    for v in todo:
        # same row as every other path: the plan's time/devices, and frozen or deleted vouchers stay disabled
        row, prof = user_row(v, plans.get((v.plan_name or '').lower()))
        profiles[prof['name']] = prof
        users.append(row)
    from .sticky import profile_values
    queue(router, 'hotspot_users', {'users': users, 'profiles': list(profiles.values()), 'ids': [v.pk for v in todo], 'sticky': profile_values(router.business)},
          label=f'Send {len(users)} voucher(s) to the router', minutes=60 * 24)
    Voucher.objects.filter(pk__in=[v.pk for v in todo]).update(mikrotik_sync_status='Queued', mikrotik_sync_error='')
    return len(users)


def parse_sessions(raw):
    rows = []
    for rec in str(raw or '').split(';'):
        f = rec.split(',')
        if len(f) >= 6 and f[0]:
            rows.append({'user': f[0], 'mac-address': f[1], 'address': f[2], 'uptime': f[3], 'bytes-in': f[4], 'bytes-out': f[5], 'id': f[6] if len(f) > 6 else ''})
    return rows


def parse_bypass(raw):
    """IP-binding bypass devices reported by the heartbeat (v5+): rows shaped like sessions."""
    from .fair_usage import BYPASS
    rows = []
    for rec in str(raw or '').split(';'):
        f = rec.split(',')
        if len(f) >= 4 and f[0]:
            mac = f[0].upper()
            rows.append({'user': BYPASS + mac, 'mac-address': mac, 'address': f[1], 'bytes-in': f[2], 'bytes-out': f[3],
                         'id': 'h' + (f[4] if len(f) > 4 else mac), 'uptime': '', 'bypass': True})
    return rows


OUTAGE_ADVICE = {
    'clock': 'Its date was wrong, so HTTPS to TapTap failed. The router corrected the date itself; keep NTP on '
             '(Control Center › Router clock).',
    'dns': 'Its DNS server could not find TapTap (usually the DNS of an internet link that went down). The router added '
           'a temporary DNS entry for TapTap and reconnected.',
    'dns-route': 'It could reach neither its DNS server nor public DNS: its own traffic was going out through an internet '
                 'link that was down.',
    'route': 'Its own traffic was going out through an internet link that was down (customers may still have been online '
             'through the other link). Turn on failover for that route on the router — check-gateway=ping, or a recursive '
             'route — so the router switches links too.',
}


def note_outage(router, data, ip, covered=False):
    """The first check-in after missed ones: tell the owner how long, why, and what fixes it for good.

    Emailed only when the outage lasted ROUTER_OFFLINE_ALERT_MINUTES or more, and not when the offline / back-online
    emails already told the story (``covered``). A short blip is kept for the Link page and the dashboard only."""
    try:
        missed = int(str(data.get('lf', '0')).strip() or 0)
    except ValueError:
        return None
    if missed < 3:
        return None
    why = str(data.get('lw', '')).strip()[:20] or 'route'
    gw = ' '.join(str(data.get('lg', '')).split())[:120]
    try:
        secs = int(router.agent.poll_seconds or 10)
    except Exception:
        secs = 10
    mins = max(1, missed * secs // 60)
    took = f'{mins // 60} h {mins % 60} min' if mins >= 60 else f'{mins} min'
    advice = OUTAGE_ADVICE.get(why, OUTAGE_ADVICE['route'])
    detail = f'{router.name} missed {missed} check-ins (about {took}) and is connected again from {ip}. {advice}'
    if gw and why in ('route', 'dns-route'):
        detail += f' Its active internet route at the time: {gw}.'
    cache.set(f'tt:link:outage:{router.pk}', {'at': timezone.localtime().strftime('%d %b %Y %H:%M'), 'missed': missed, 'why': why,
                                               'gateway': gw, 'detail': detail}, 30 * 86400)
    from . import uptime_guard
    from .live import push_event
    from .notify import notify
    long_enough = missed * secs >= uptime_guard.alert_minutes() * 60
    push_event(router.business_id, f'{router.name}: TapTap Link back after {took}', 'warn' if long_enough else 'info')
    if long_enough and not covered:
        notify(router.business, 'link_outage', f'{router.name} could not reach TapTap for {took}', detail,
               key=f'link:{router.pk}:outage:{timezone.now():%Y%m%d%H}')
    if long_enough:
        log(router.business, 'TapTap Link', detail[:255], status='Failed', router=router)
    uptime_guard._remember(router.pk, event='blip' if not long_enough else 'outage', secs=missed * secs, why=why)
    return detail


SHARED_WINDOW = 15 * 60      # seconds of check-ins looked at
SHARED_FLIPS = 3             # this many "a different device answered" moments inside the window = two routers


def note_device(agent, data, ip, now):
    """Two MikroTiks using ONE Link token (the same setup script pasted into both, or a router restored from the
    other's backup) look like one router to TapTap: its record flips between the two devices and the other
    router's own record never checks in — "my second MikroTik does not sync and shows no activity".

    A device is recognised by identity + board + RouterOS version, and by its uptime, which only goes up between
    two check-ins of the same router. Several flips in 15 minutes = two devices. Returns the finding or None."""
    from .sync import _routeros_seconds
    fp = '|'.join(str(data.get(k, '')).strip()[:60] for k in ('id', 'board', 'ver'))
    up = _routeros_seconds(data.get('up', ''))
    key = f'tt:link:devices:{agent.pk}'
    hist = [h for h in (cache.get(key) or []) if now.timestamp() - h[3] <= SHARED_WINDOW]
    flips = 0
    if hist:
        last_fp, last_up, _last_ip, last_at = hist[-1]
        expected = last_up + (now.timestamp() - last_at)
        # uptime more than ~3 minutes behind where this device's clock should be = another device answered
        if fp != last_fp or (up and last_up and up < expected - 210):
            flips = 1
    hist.append((fp, up, ip, now.timestamp()))
    hist = hist[-60:]
    flip_times = [x for x in (cache.get(key + ':flips') or []) if now.timestamp() - x <= SHARED_WINDOW]
    if flips:
        flip_times.append(now.timestamp())
    cache.set(key, hist, SHARED_WINDOW * 2)
    cache.set(key + ':flips', flip_times, SHARED_WINDOW * 2)
    if len(flip_times) < SHARED_FLIPS:
        if not flip_times:
            cache.delete(f'tt:link:shared:{agent.pk}')
        return cache.get(f'tt:link:shared:{agent.pk}')
    seen = []
    for h_fp, _u, h_ip, _a in hist:
        label = (h_fp.split('|')[0] or 'unnamed') + (f' ({h_fp.split("|")[1]})' if h_fp.split('|')[1] else '') + f' from {h_ip}'
        if label not in seen:
            seen.append(label)
    finding = {'at': timezone.localtime(now).strftime('%d %b %H:%M'), 'flips': len(flip_times), 'devices': seen[:6]}
    cache.set(f'tt:link:shared:{agent.pk}', finding, 6 * 3600)
    return finding


SHARED_TEXT = ('Two routers are checking in with the same TapTap Link token, so TapTap sees them as one. Open the other '
               'router in TapTap, press "Rotate token" on its TapTap Link page and paste ITS script into that router.')


def handle_poll(agent, data, ip, url):
    """Record heartbeat/live sessions and return RouterOS commands to run."""
    from .notify import notify
    router = agent.router
    now = timezone.now()
    try:
        shared = note_device(agent, data, ip, now)
    except Exception as exc:
        shared = None
        logger.info('link device check %s: %s', router, exc)
    first = agent.enrolled_at is None
    old_ip = agent.last_ip
    ip_changed = bool(old_ip) and old_ip != ip
    agent.polls += 1
    try:   # the router's own rhythm: a busy router is late, not offline (core/link_rhythm.py)
        from .link_rhythm import note_checkin
        note_checkin(agent, now)
    except Exception:
        logger.debug('link rhythm %s', router, exc_info=True)
    agent.last_seen_at, agent.last_ip = now, ip
    try:                   # an EasyHotSpot box: its Link heartbeat keeps it on the platform (core/ehs_fleet.py)
        if 'easyhotspot' in str(data.get('board', '') or agent.board or '').lower():
            from .ehs_fleet import seen_by_link
            seen_by_link(router, now)
    except Exception:
        logger.debug('fleet seen %s', router, exc_info=True)
    agent.identity = str(data.get('id', ''))[:120]
    agent.ros_version = str(data.get('ver', ''))[:60]
    agent.board = str(data.get('board', ''))[:80]
    agent.uptime = str(data.get('up', ''))[:40]
    for f, key in (('cpu_load', 'cpu'), ('memory_free', 'mf'), ('memory_total', 'mt'), ('active_sessions', 'n')):
        try:
            setattr(agent, f, int(str(data.get(key, '')).strip() or 0))
        except ValueError:
            pass
    if first:
        agent.enrolled_at = now
    agent.save()

    was_offline = router.status == 'Offline'
    Router.objects.filter(pk=router.pk).update(
        status='Online', last_error=(SHARED_TEXT + ' Seen: ' + '; '.join(shared['devices']))[:2000] if shared else '',
        last_tested_at=now, last_watch_at=now,
        connection_mode='agent', ip_address='', username='', password='', use_ssl=False,
    )
    if shared and cache.add(f'tt:link:shared:mail:{agent.pk}', 1, 86400):
        notify(router.business, 'link_rejected', f'{router.name}: two routers share one TapTap Link token',
               SHARED_TEXT + ' Seen: ' + '; '.join(shared['devices']), key=f'link:shared:{agent.pk}:{now:%Y%m%d}')
        log(router.business, 'TapTap Link', f'{router.name}: two routers are using its token ({", ".join(shared["devices"][:3])})',
            status='Failed', router=router)
    from .live import push_event
    if first:
        push_event(router.business_id, f'{router.name} connected through TapTap Link', 'good')
    covered = False
    if was_offline and not first:
        push_event(router.business_id, f'{router.name} is back online (TapTap Link)', 'good')
        from . import uptime_guard
        why = OUTAGE_ADVICE.get(str(data.get('lw', '')).strip()[:20], '') if str(data.get('lf', '0')).strip() not in ('', '0') else ''
        covered = uptime_guard.came_back(router, via='TapTap Link', detail=why)
    if first:
        notify(router.business, 'link_connected', f'{router.name} connected with TapTap Link',
               f'{router.name} ({agent.board}, RouterOS {agent.ros_version}) is now managed through TapTap Link from {ip}.')
    elif ip_changed:
        notify(router.business, 'link_ip_change', f'{router.name} now connects from a new address',
               f'TapTap Link for {router.name} moved from {old_ip or "?"} to {ip}. This is normal after an ISP change or reconnect; '
               f'if you did not expect it, revoke the token in TapTap.', key=f'link:{router.pk}:ip:{ip}')

    try:
        from . import uptime_guard as _ug
        note_outage(router, data, ip, covered=covered or _ug.quiet(router.pk))
    except Exception as exc:
        logger.info('link outage note %s: %s', router, exc)

    try:
        sv = int(str(data.get('sv', '1')).strip() or 1)
    except ValueError:
        sv = 1
    if agent.script_version != sv:
        RouterAgent.objects.filter(pk=agent.pk).update(script_version=sv)
    # Automatic heartbeat upgrade: at most two attempts per version. If a router cannot
    # apply it, TapTap stops retrying (so it never clogs the queue) and the Link page
    # asks the owner to reinstall with "Rotate token".
    tries_key = f'tt:link:upgrade-tries:{router.pk}:{SCRIPT_VERSION}'
    if sv >= SCRIPT_VERSION:
        cache.delete(tries_key)
    elif (cache.get(tries_key) or 0) < 2 and cache.add(f'tt:link:upgrade:{router.pk}', 1, 1800) \
            and not AgentCommand.objects.filter(router=router, kind='self_update', status__in=['queued', 'sent']).exists():
        cache.set(tries_key, (cache.get(tries_key) or 0) + 1, 7 * 86400)
        queue(router, 'self_update', {'to': SCRIPT_VERSION}, label=f'Update TapTap Link on the router to v{SCRIPT_VERSION}', minutes=30)
    try:   # a twin with an EasyHotSpot box: take over / hand back right here, so the switch goes in this answer
        from .twin_watch import on_checkin, resting
        on_checkin(router, now)
        if resting(router):
            return _standing_by(router, agent, data, url, now)
    except Exception as exc:
        logger.info('twin watch %s: %s', router, exc)
    try:
        link_traffic_samples(router)
    except Exception as exc:
        logger.info('link traffic sample %s: %s', router, exc)
    try:
        link_guards(router, now)
    except Exception as exc:
        logger.info('link traffic guard %s: %s', router, exc)
    try:
        link_expiries(router, now)
    except Exception as exc:
        logger.info('link binding expiry %s: %s', router, exc)
    try:
        auto_sync(router, first)
    except Exception as exc:
        logger.info('link auto-sync %s: %s', router, exc)
    try:   # an EasyHotSpot box made or changed vouchers itself: sync now, not at the next turn (core/ehs_sync.py)
        from .ehs_sync import note_heartbeat
        note_heartbeat(router, data)
    except Exception as exc:
        logger.info('easyhotspot sync signal %s: %s', router, exc)
    try:   # an EasyHotSpot box whose customers go through a MikroTik: that router's lines (core/ehs_upstream.py)
        from .ehs_upstream import note_heartbeat as upstream_heartbeat
        upstream_heartbeat(router, data)
    except Exception as exc:
        logger.info('easyhotspot upstream %s: %s', router, exc)
    try:   # an EasyHotSpot box: the time it keeps for TapTap's customers is TapTap's (core/ehs_clock.py)
        from .ehs_clock import note_heartbeat as clock_heartbeat
        clock_heartbeat(router, data)
    except Exception as exc:
        logger.info('easyhotspot clock %s: %s', router, exc)
    try:   # an EasyHotSpot box: members it has only hashed get their passwords again (core/ehs_members.py)
        from .ehs_members import note_heartbeat as members_heartbeat
        members_heartbeat(router, data)
    except Exception as exc:
        logger.info('easyhotspot member passwords %s: %s', router, exc)
    try:   # an EasyHotSpot box: what its customers see, and Voucher Studio designs it is missing (core/ehs_designs.py)
        from .ehs_designs import note_heartbeat as designs_heartbeat
        designs_heartbeat(router, data)
    except Exception as exc:
        logger.info('easyhotspot designs %s: %s', router, exc)
    try:   # an older Internet Doctor could leave the router without internet when one line stopped
        from .wan_doctor import link_upgrade
        link_upgrade(router)
    except Exception as exc:
        logger.info('doctor upgrade %s: %s', router, exc)
    try:   # an Internet lines change sent through Link: confirm once the router stays online, undo if a part failed
        from .wan_link import progress as wan_progress
        wan_progress(router, now)
    except Exception as exc:
        logger.info('wan link progress %s: %s', router, exc)
    try:   # a Config Studio change: ask the router where it stands when an answer went missing, keep it by itself
        from .config_studio import link_progress as studio_progress
        studio_progress(router, now)
    except Exception as exc:
        logger.info('studio link progress %s: %s', router, exc)
    rows = parse_sessions(data.get('act', ''))
    try:
        from .linklive import ingest_counters, store_sessions
        store_sessions(router, rows)
        if data.get('ifc'):
            ingest_counters(router, data.get('ifc'), now)
    except Exception as exc:
        logger.info('link counters %s: %s', router, exc)
    try:
        ingest_sessions(router, rows + parse_bypass(data.get('bp', '')), now)   # bypass devices: usage + fair usage
    except Exception as exc:
        logger.info('session ingest %s: %s', router, exc)
    try:   # vouchers someone asked to go first: confirmed → done, lost → sent again (core/voucher_priority.py)
        from .voucher_priority import tick as priority_tick
        priority_tick(router)
    except Exception as exc:
        logger.info('voucher priority %s: %s', router, exc)
    try:
        push_pending_vouchers(router)
    except Exception as exc:
        logger.info('voucher push %s: %s', router, exc)
    script = build_response(router, url)
    try:   # breathing check-ins: fast while there is work, slower when there is none (core/link_breath.py)
        from .link_breath import with_pace
        script = with_pace(router, agent, script)
    except Exception:
        logger.debug('link breath %s', router, exc_info=True)
    return script


def _standing_by(router, agent, data, url, now):
    """The check-in of a standby for an EasyHotSpot box that answers (core/twin_watch.py). Its heartbeat is noted
    above; here only what keeps it ready: a voucher that logs in on it for the first time starts its clock, the box's
    vouchers reach it, its commands go out. No traffic, no sessions kept, no sync — the box is the router TapTap counts."""
    try:
        from .router_twin import ingest as twin_ingest
        twin_ingest(router, parse_sessions(data.get('act', '')), now)
    except Exception as exc:
        logger.info('standby first logins %s: %s', router, exc)
    cache.delete(f'tt:linkactive:{router.pk}')   # its customers are the box's: no page counts them twice
    try:
        push_pending_vouchers(router)            # its own waiting vouchers, and the box's copies (router_twin hook)
    except Exception as exc:
        logger.info('standby voucher push %s: %s', router, exc)
    script = build_response(router, url)
    try:
        from .link_breath import with_pace
        script = with_pace(router, agent, script)
    except Exception:
        logger.debug('link breath %s', router, exc_info=True)
    return script


BACKGROUND_PIECES = ('traffic_dns', 'traffic_conns', 'share_lists')   # samples: never ahead of a voucher change


def link_traffic_samples(router):
    """Apps & sites for Link-only routers: upload the newest DNS names and the busiest connections, as often as the
    router's load allows (core/link_rhythm.py) and when the owner's Sync control allows samples at all.
    Not while voucher changes wait for this router: customers first, the samples follow at the next turn."""
    from .linkops import uses_link
    if not uses_link(router):
        return
    if AgentCommand.objects.filter(router=router, status='queued', kind__in=VOUCHER_KINDS).exists():
        return
    try:   # follow the router's load: every 2 min relaxed, 5 busy, 15 struggling (core/link_rhythm.py)
        from .link_rhythm import sample_interval
        every = sample_interval(router.agent)[0]
    except Exception:
        every = 120
    if not cache.add(f'tt:link:apps:{router.pk}', 1, every):
        return
    from .sync_control import samples_allowed
    if not samples_allowed(router):
        return  # the owner switched samples off, or allows them only in quiet hours (core/sync_control.py)
    if AgentCommand.objects.filter(router=router, kind='inventory_piece', status__in=['queued', 'sent']).exists():
        return  # a full sync is running; it has priority
    kinds = ['traffic_dns', 'traffic_conns']
    try:
        from .sharing import policy as _share_policy
        if _share_policy(router.business).enabled:
            kinds.append('share_lists')           # TTL lists for Internet sharing detection
    except Exception:
        pass
    for kind in kinds:
        queue(router, 'inventory_piece', {'kind': kind}, label='Traffic sample (apps & sites)', minutes=5)


def link_guards(router, now):
    """Traffic guard for Link routers, driven by the speeds reported in each heartbeat."""
    from .linklive import rates
    from .live import push_event
    from .models import PortRule
    from .notify import notify
    from .portctl import port_risk
    rules = list(PortRule.objects.filter(router=router, kind='guard', enabled=True))
    if not rules:
        return
    speeds = rates(router)
    ts = now.timestamp()
    for r in rules:
        qname = f'TapTap guard {r.interface}'
        if r.active:
            if r.restore_at and now >= r.restore_at:
                if r.action == 'throttle':
                    queue(router, 'unlimit', {'name': r.interface, 'queue': qname}, label=f'Traffic guard on {r.interface}: back to normal', minutes=60)
                PortRule.objects.filter(pk=r.pk).update(active=False, restore_at=None)
                cache.delete(f'tt:guard:over:{r.pk}')
                push_event(router.business_id, f'Traffic guard on {router.name} {r.interface}: back to normal')
            continue
        sp = speeds.get(r.interface)
        if not sp:
            continue
        # On a LAN port the router sends the devices' downloads (tx) and receives their uploads (rx).
        down, up = sp['tx_bps'], sp['rx_bps']
        speed = max(down, up) if r.direction == 'any' else (down if r.direction == 'down' else up)
        okey = f'tt:guard:over:{r.pk}'
        if speed < r.threshold_mbps * 1e6:
            cache.delete(okey); continue
        since = cache.get(okey) or ts
        cache.set(okey, since, 3600)
        if ts - since < r.sustain_seconds:
            continue
        action = 'throttle' if (r.action == 'shutdown' and port_risk(router, r.interface)) else r.action
        if action == 'throttle':
            queue(router, 'limit', {'name': r.interface, 'queue': qname, 'down': r.throttle_mbps, 'up': r.throttle_mbps},
                  label=f'Traffic guard: slow {r.interface} to {r.throttle_mbps:g} Mb/s', minutes=15)
            what = f'slowed to {r.throttle_mbps:g} Mb/s'
        else:
            queue(router, 'port_off_for', {'name': r.interface, 'minutes': r.hold_minutes}, label=f'Traffic guard: {r.interface} off for {r.hold_minutes} min', minutes=15)
            what = 'switched off'
        PortRule.objects.filter(pk=r.pk).update(active=True, triggered_at=now, restore_at=now + timedelta(minutes=r.hold_minutes),
                                                times_triggered=r.times_triggered + 1, last_error='')
        push_event(router.business_id, f'Traffic guard: {router.name} {r.interface} reached {speed / 1e6:.1f} Mb/s — {what} for {r.hold_minutes} min', 'bad')
        notify(router.business, 'traffic_guard', f'Traffic guard on {router.name} {r.interface}',
               f'{r.interface} reached {speed / 1e6:.1f} Mb/s and was {what} for {r.hold_minutes} minutes. It is restored automatically.', link='/topology/', key=f'guard:{r.pk}')


def link_expiries(router, now):
    """Timed IP-binding access that ran out: switch it off through the Link."""
    from .models import IPBindingAccessExpiry, SyncedIPBinding
    for exp in IPBindingAccessExpiry.objects.filter(router=router, expires_at__lte=now):
        if exp.mac_address:
            queue(router, 'binding_set', {'mac': exp.mac_address, 'enabled': False}, label=f'Timed access ended for {exp.mac_address}', minutes=60)
            SyncedIPBinding.objects.filter(router=router, mac_address__iexact=exp.mac_address).update(disabled=True)
        exp.delete()


def auto_sync(router, first=False):
    """Full inventory sync on the first check-in, then as the owner's Sync control allows (core/sync_control.py:
    automatic every N minutes, only in quiet hours, or only when someone presses Sync; held back while the router
    is busy).

    Settling syncs left 'running' by a router that went offline mid-sync runs in the worker:
    nothing slow may happen inside the check-in, whose answer the router waits only 8 s for.
    """
    from .tasks import settle_link_router
    if not first and not cache.add(f'tt:link:autosync:{router.pk}', 1, 60):
        return
    try:
        settle_link_router.delay(router.pk)
    except Exception:
        from .agent_inventory import settle_router
        settle_router(router)
    from .sync_control import start_if_due
    start_if_due(router, first=first)


def _release_voucher_batches(cmds, why, unanswered=False):
    """Vouchers of a hotspot_users batch that will never be confirmed go back to Pending — before this they
    stayed 'Queued' for good, push_pending_vouchers() skipped them, and the router never got those codes.
    ``unanswered``: the router never confirmed the batch (expired / no answer) — next batches get smaller."""
    ids = [i for c in cmds if c.kind == 'hotspot_users' for i in ((c.params or {}).get('ids') or [])]
    if unanswered:
        for c in cmds:
            if c.kind == 'hotspot_users' and c.router_id:
                _learn_chunk(c.router, len((c.params or {}).get('users') or []), answered=False)
    if ids:
        from .voucher_fastlane import release_ids, unclaim
        release_ids(ids, why)
        unclaim(ids)


def build_response(router, url):
    """Return the next batch of commands, but only once the previous batch is acknowledged.

    Commands run in a background job on the router, so TapTap waits for the
    acknowledgements before sending more: nothing piles up on a slow router.
    """
    now = timezone.now()
    check = tls_flag(url)
    unanswered = []   # sync tables the router did not deliver: noted on their job by the worker
    expiring = list(AgentCommand.objects.filter(router=router, status__in=['queued', 'sent'], expires_at__lt=now))
    if expiring:
        AgentCommand.objects.filter(pk__in=[c.pk for c in expiring]).update(status='expired', done_at=now)
        _release_voucher_batches(expiring, 'The batch expired before the router confirmed it — sending again', unanswered=True)
        for cmd in expiring:
            if cmd.kind == 'inventory_piece' and not (cmd.params or {}).get('received'):
                cmd.status, cmd.result = 'expired', 'Expired before the router answered'
                unanswered.append(cmd)
    for cmd in AgentCommand.objects.filter(router=router, status='sent'):
        if cmd.sent_at and (now - cmd.sent_at).total_seconds() > ACK_WAIT.get(cmd.kind, 120):
            if (cmd.params or {}).get('superseded'):
                # A newer voucher change replaced it (core/voucher_fastlane.py): sending it again would undo that.
                AgentCommand.objects.filter(pk=cmd.pk).update(status='cancelled', result='Replaced by a newer voucher change', done_at=now)
                _release_voucher_batches([cmd], 'Replaced by a newer change — sending the current state')
            elif cmd.kind in NEVER_RESEND:
                AgentCommand.objects.filter(pk=cmd.pk).update(status='done', result='Sent once (never re-sent)', done_at=now)
            elif cmd.attempts < 2:
                AgentCommand.objects.filter(pk=cmd.pk).update(status='queued')
            else:
                AgentCommand.objects.filter(pk=cmd.pk).update(status='failed', result='No answer from the router', done_at=now)
                _release_voucher_batches([cmd], 'The router never answered — sending again', unanswered=True)
                if cmd.kind == 'inventory_piece':
                    cmd.status, cmd.result = 'failed', 'No answer from the router'
                    unanswered.append(cmd)
    if unanswered:
        from .agent_inventory import note_unanswered
        note_unanswered(router, unanswered)
    in_flight = AgentCommand.objects.filter(router=router, status='sent', sent_at__gte=now - timedelta(seconds=BATCH_GAP))
    voucher_only = False
    if in_flight.exists():
        if in_flight.filter(kind__in=VOUCHER_KINDS).exists():
            # give the router a moment to finish the last batch (never longer than BATCH_GAP) — but when more voucher
            # work is waiting, ask it to check in again in 2 s instead of after its normal interval
            try:
                if AgentCommand.objects.filter(router=router, status='queued', kind__in=VOUCHER_KINDS).exists() and _wants_turbo(router):
                    return TURBO_LINE
            except Exception:
                logger.debug('turbo while waiting on %s', router, exc_info=True)
            return ''
        # Voucher fast lane: a sync piece or other slow job is still running on the router, but a customer is
        # waiting on a voucher change. Voucher commands are tiny and go now; the rest waits as before.
        # Voucher commands still travel one batch at a time, so their order on the router is kept.
        voucher_only = True
    from .agent_inventory import send_function
    parts, size, helper, voucher_work = [], 0, False, False
    pending = AgentCommand.objects.filter(router=router, status='queued')
    turn_key = f'tt:link:lastv:{router.pk}'
    others_turn = False
    vouchers_waiting = pending.filter(kind__in=VOUCHER_KINDS).exists()
    if vouchers_waiting:
        # Vouchers first (core/voucher_priority.py): background samples (apps & sites, sharing lists) never travel
        # while a voucher change waits — they are taken again two minutes later anyway.
        pending = pending.exclude(kind='inventory_piece', params__kind__in=list(BACKGROUND_PIECES))
    if voucher_only:
        pending = pending.filter(kind__in=VOUCHER_KINDS)
    elif cache.get(turn_key) and pending.exclude(kind__in=VOUCHER_KINDS).filter(created_at__lte=now - timedelta(seconds=FAIR_WAIT)).exists():
        others_turn = True          # the last check-in carried vouchers and other work is waiting: its turn now
    # Vouchers ALWAYS ride first. On the other work's turn they keep at most half of the batch, so a sync or a
    # router job still gets through during a long voucher backlog (it used to be the other way round: the other
    # work went first and waiting vouchers — disconnects, switch-offs, customers at the login page — sat behind
    # traffic samples). Vouchers someone asked to go first ("sync this voucher now") lead the batch.
    # vouchers oldest first, then the rest (on the other work's turn: oldest first; otherwise sync tables last).
    # Fetched apart so a long voucher backlog can never push the other work out of the list.
    others = pending.exclude(kind__in=VOUCHER_KINDS)
    others = others.order_by('created_at') if others_turn else others.annotate(prio=delivery_order(False)).order_by('prio', 'created_at')
    rows = list(pending.filter(kind__in=VOUCHER_KINDS).order_by('created_at')[:40]) + list(others[:40])
    keep = 0                    # room kept after the vouchers for work that must get through this time
    if not voucher_only:
        # Vouchers still lead every batch, but room is kept behind them for: a Network tools test a person is waiting
        # for (any turn), and the oldest other command on the other work's turn — before, a long voucher stream filled
        # the batch and a test or a big sync table never fitted ("did not answer within 6 minutes").
        must = [c for c in rows if c.kind == 'nettest'][:1]
        if others_turn:
            oldest = next((c for c in rows if c.kind not in VOUCHER_KINDS and c not in must), None)
            if oldest is not None:
                must.append(oldest)
        if must:
            rows = [c for c in rows if c.kind in VOUCHER_KINDS] + must + [c for c in rows if c.kind not in VOUCHER_KINDS and c not in must]
            for c in must:
                try:
                    keep += len(wrap(c, url, check)) + 10
                    if c.kind == 'inventory_piece':
                        keep += len(send_function()) + 1
                except Exception:
                    pass
        # A restart / shutdown (a schedule picked its moment, or a person pressed it) goes at once, on its own. Behind
        # a never-ending stream of voucher changes on a busy router it used to wait until it expired, and the
        # schedule reported "the router never picked up the command".
        alone = pending.filter(kind__in=['reboot', 'shutdown']).order_by('created_at').first()
        if alone is not None:
            rows = [alone]
    try:
        from .voucher_priority import command_ids
        first = command_ids(router)
    except Exception:
        first = set()
    if first:
        have = {c.pk for c in rows}
        extra_rows = [c for c in pending.filter(pk__in=list(first - have))] if first - have else []
        rows = sorted(rows + extra_rows, key=lambda c: (0 if c.pk in first else 1))      # stable: order kept otherwise
    voucher_budget = MAX_SCRIPT // 2 if others_turn else MAX_SCRIPT
    if keep:
        voucher_budget = max(0, min(voucher_budget, MAX_SCRIPT - keep))
    voucher_size, vouchers_closed = 0, False
    sent_ids, alone_sent = set(), False
    # Sync control, gentle pace (core/sync_control.py): one full-sync table per check-in, and the next only once the
    # router delivered the last — a busy router never prints several big tables at once. None = no limit.
    piece_room = None
    if any(c.kind == 'inventory_piece' and (c.params or {}).get('job_id') for c in rows):
        try:
            from .sync_control import gentle
            if gentle(router):
                printing = any(not (params or {}).get('uploaded') for params in AgentCommand.objects.filter(
                    router=router, kind='inventory_piece', status='sent', params__has_key='job_id',
                    sent_at__gte=now - timedelta(seconds=ACK_WAIT['inventory_piece'])).values_list('params', flat=True)[:20])
                piece_room = 0 if printing else 1
        except Exception:
            logger.debug('gentle sync pace on %s', router, exc_info=True)
    for cmd in rows:
        if cmd.kind in TRAVEL_ALONE and parts:
            break  # these always travel alone
        is_voucher = cmd.kind in VOUCHER_KINDS
        sync_piece = cmd.kind == 'inventory_piece' and bool((cmd.params or {}).get('job_id'))
        if sync_piece and piece_room is not None:
            if piece_room <= 0:
                continue
            piece_room -= 1
        if is_voucher and vouchers_closed:
            continue   # a voucher command left for the next check-in: the later ones wait too (their order matters)
        try:
            chunk = wrap(cmd, url, check)
        except Exception as exc:
            AgentCommand.objects.filter(pk=cmd.pk).update(status='failed', result=str(exc)[:500], done_at=now)
            continue
        extra = len(send_function()) + 1 if cmd.kind == 'inventory_piece' and not helper else 0
        if is_voucher and (parts or others_turn) and voucher_size + len(chunk) > voucher_budget and cmd.pk not in first:
            # over the vouchers' share: on the other work's turn even a first big batch waits for the next check-in
            vouchers_closed = True
            continue
        if parts and size + len(chunk) + extra > MAX_SCRIPT:
            break
        if is_voucher:
            voucher_size += len(chunk) + 1
        if extra:
            parts.insert(0, send_function())
            helper = True
            size += extra
        parts.append(chunk)
        size += len(chunk) + 1
        voucher_work = voucher_work or cmd.kind in VOUCHER_KINDS
        AgentCommand.objects.filter(pk=cmd.pk).update(status='sent', sent_at=now, attempts=cmd.attempts + 1)
        sent_ids.add(cmd.pk)
        if sync_piece:     # while the router prints this table its check-ins may come late: late, not offline
            from .sync_control import note_piece_sent
            note_piece_sent(router.pk)
        if cmd.kind in TRAVEL_ALONE:
            alone_sent = True
            break
    # Express seat: a small test a person is watching right now (the Connection lab marks its steps "watch") rides behind
    # whatever this check-in carries, even past the batch budget, on RouterOS 7 (which reads check-ins far bigger than
    # MAX_SCRIPT). Vouchers are never delayed by it. Before, a busy router's check-ins were always full of voucher
    # changes and the second lab test was never handed over ("could not hand the test to the router for 6 minutes").
    if not voucher_only and not alone_sent:
        try:
            express = next((c for c in rows if c.kind == 'nettest' and c.pk not in sent_ids and (c.params or {}).get('watch')), None)
            if express is not None and ros_major(router) >= 7:
                chunk = wrap(express, url, check)
                if len(chunk) <= EXPRESS_MAX:
                    parts.append(chunk)
                    AgentCommand.objects.filter(pk=express.pk).update(status='sent', sent_at=now, attempts=express.attempts + 1)
        except Exception:
            logger.debug('express seat for %s', router, exc_info=True)
    script = '\n'.join(parts)
    if parts:
        cache.set(turn_key, 1 if voucher_work else 0, 600)
    if voucher_work and parts[-1:] and 'system reboot' not in parts[-1] and 'system shutdown' not in parts[-1]:
        try:
            if _wants_turbo(router):
                script += '\n' + TURBO_LINE      # check in again right after these voucher commands ran
        except Exception:
            logger.debug('turbo check for %s', router, exc_info=True)
    return script


def handle_ack(cmd_id, given_nonce, status, result=''):
    from .live import push_event
    from .notify import notify
    cmd = AgentCommand.objects.select_related('router__business').filter(pk=cmd_id).first()
    if not cmd or not hmac.compare_digest(nonce(cmd), str(given_nonce)) or cmd.status in ('done', 'failed', 'cancelled'):
        return False
    if cmd.kind not in ('reboot', 'shutdown'):     # those answer just before the router goes down on purpose
        try:   # an answer proves the router alive as much as a check-in (core/link_rhythm.py)
            from .link_rhythm import heard
            heard(cmd.router_id)
        except Exception:
            pass
    # 'part' (hotspot_users only): the batch ran, but the router refused the codes listed in ``result``.
    partial = status == 'part' and cmd.kind == 'hotspot_users'
    refused = [n for n in str(result or '').split(',') if n.strip()] if partial else []
    ok = status == 'ok' or partial
    cmd.status = 'done' if ok else 'failed'
    cmd.done_at = timezone.now()
    if partial:
        cmd.result = ('Saved, except: ' + ', '.join(refused))[:500]
    else:
        cmd.result = (result or ('OK' if ok else 'The router reported an error'))[:500]
    cmd.save(update_fields=['status', 'done_at', 'result'])
    r = cmd.router
    if cmd.kind in ('portal_install', 'portal_reset'):
        from .portal_deploy import link_ack
        link_ack(cmd, ok)
    if cmd.kind == 'hotspot_users_remove':
        from .voucher_bin import link_ack
        link_ack(cmd, ok)
    if cmd.kind == 'admin_password':
        # never keep a router password in the command log
        AgentCommand.objects.filter(pk=cmd.pk).update(params={'password': '••••••••'})
        if ok:
            from .security_admin import link_password_ack
            link_password_ack(cmd)
    if cmd.kind == 'hotspot_users_disable' and cmd.params.get('reason') == 'expired':
        from .expiry import link_ack as expiry_ack
        expiry_ack(cmd, ok)
    if cmd.kind == 'hotspot_users':
        # An old command may acknowledge after the voucher has moved to another router.
        # Only this router's vouchers can be marked Synced by its acknowledgement.
        ids = list(Voucher.objects.filter(pk__in=cmd.params.get('ids', []), router=r)
                   .values_list('pk', flat=True))
        Voucher.objects.filter(pk__in=ids).update(mikrotik_sync_status='Synced' if ok else 'Error', mikrotik_sync_error='' if ok else 'Router rejected the batch')
        bad_ids = []
        if refused:
            names = {n.strip().upper() for n in refused} | {n.strip().replace(' ', '+').upper() for n in refused}
            bad_ids = [v.pk for v in Voucher.objects.filter(pk__in=ids).only('pk', 'code') if v.code.upper() in names]
            Voucher.objects.filter(pk__in=bad_ids).update(
                mikrotik_sync_status='Error',
                mikrotik_sync_error='The router refused this code — see its log ("TapTap: could not save"). It is sent again.')
            _strike(bad_ids, 'the router would not save it')
        if not ok:
            _strike(ids, 'the whole batch failed on the router')
        if ok:
            _learn_chunk(r, len(cmd.params.get('users') or []), answered=True)
            cache.delete_many([f'tt:link:strikes:{pk}' for pk in ids if pk not in bad_ids])
            try:      # the router confirmed these exact states: the login check trusts them (core/voucher_ready.py)
                from .voucher_ready import confirm, unconfirm
                confirm([i for i in ids if i not in bad_ids])
                unconfirm(bad_ids)
            except Exception:
                logger.debug('ready confirm', exc_info=True)
        if (cmd.params or {}).get('pool'):     # Online sales: ready vouchers made for the shop (core/online_pool.py)
            try:
                from .online_pool import link_ack as pool_ack
                pool_ack(cmd, ok, refused)
            except Exception:
                logger.exception('pool ack %s', cmd.pk)
    elif cmd.kind == 'interface_set' and ok:
        r.interfaces.filter(name=cmd.params.get('name')).update(disabled=not cmd.params.get('enabled'))
    elif cmd.kind == 'backup':
        f = cmd.params.get('file', 'taptap-backup')
        RouterBackup.objects.create(router=r, name=f, backup_file=f + '.backup' if ok else '', export_file=f + '.rsc' if ok else '',
                                    automatic=cmd.params.get('automatic', False), error='' if ok else 'The router reported an error', created_by=cmd.created_by)
        Router.objects.filter(pk=r.pk).update(last_backup_at=timezone.now())
        notify(r.business, 'backup_done' if ok else 'backup_failed', f'Backup {"saved" if ok else "failed"} on {r.name}',
               f'{f}.backup and {f}.rsc are on the router (WinBox › Files).' if ok else f'The router could not save {f}.')
    elif cmd.kind == 'inventory_piece':
        from .agent_inventory import inventory_command_ack
        inventory_command_ack(cmd, ok)
    push_event(r.business_id, f'{r.name}: {cmd.label} — {"done" if ok else "failed"}', 'info' if ok else 'bad')
    return True


def ingest_sessions(router, rows, now):
    """Same effect as live sync for API routers: sales timing, enforcement, consumption."""
    from .finance import mark_activated
    from .live import voucher_problem
    from .models import SessionIncident
    from .sync import _routeros_seconds
    from .traffic import collect_sessions
    collect_sessions(router, rows, now)
    try:   # fair usage: slow down / restore customers by data used (TapTap Link)
        from .fair_usage import enforce
        enforce(router, rows, now)
    except Exception:
        logger.exception('fair usage (link) on %s', router)
    codes = [r['user'] for r in rows if r.get('user') and not r['user'].upper().startswith('T-')]
    vouchers = {v.code.upper(): v for v in Voucher.objects.filter(business=router.business, router=router, code__in=codes)}
    bad = {}
    lock_rows = []
    for s in rows:
        v = vouchers.get(str(s.get('user', '')).upper())
        if not v:
            continue
        if not v.used_at:
            mark_activated(v, now - timedelta(seconds=_routeros_seconds(s.get('uptime'))))
            v.refresh_from_db(fields=['used_at', 'expires_at', 'status'])
        if v.used_at and not v.expires_at and v.duration_minutes:
            v.expires_at = v.used_at + timedelta(minutes=v.duration_minutes)
            Voucher.objects.filter(pk=v.pk, expires_at__isnull=True).update(expires_at=v.expires_at)
        problem = voucher_problem(v, now)
        if problem:
            bad[(v.code.upper(), str(s.get('mac-address', '')).upper())] = (s, v, problem)
        else:
            lock_rows.append((v, s))
    if lock_rows:   # sticky vouchers: lock devices, remove foreign ones (queued on TapTap Link)
        try:
            from .device_lock import enforce_sessions
            enforce_sessions(router, lock_rows)
        except Exception:
            logger.exception('device lock (link) on %s', router)
        try:      # members locked to their own Wi-Fi router (core/member_wifi_lock.py)
            from .member_wifi_lock import enforce as wifi_lock
            wifi_lock(router, lock_rows)
        except Exception:
            logger.exception('wifi lock (link) on %s', router)
        try:      # Home + Roam family plans: roaming data away from home (core/family_roam.py)
            from .family_roam import enforce as roam
            roam(router, lock_rows, now=now)
        except Exception:
            logger.exception('home + roam (link) on %s', router)
    business = router.business
    open_ = {(i.username.upper(), i.mac_address.upper()): i for i in SessionIncident.objects.filter(router=router, status__in=['open', 'ignored'])}
    grace = timedelta(minutes=business.enforce_grace_minutes or 0)
    for key, (s, v, (reason, detail)) in bad.items():
        inc = open_.get(key) or SessionIncident.objects.create(
            business=business, router=router, voucher=v, username=v.code, mac_address=key[1],
            ip_address=s.get('address', ''), session_id=s.get('id', ''), reason=reason, detail=detail,
            first_seen=now, last_seen=now, fix_due_at=now + grace,
        )
        SessionIncident.objects.filter(pk=inc.pk).update(last_seen=now, detail=detail)
        strict = reason == 'expired' and inc.status in ('open', 'ignored')     # time ran out: at once, always
        if (strict or (inc.status == 'open' and business.auto_enforce and inc.fix_due_at and inc.fix_due_at <= now)) \
                and not cache.get(f'tt:linkfix:{inc.pk}'):
            cache.set(f'tt:linkfix:{inc.pk}', 1, 300)
            fix_incident_via_link(inc, by='auto')
    ended = [i.pk for k, i in open_.items() if k not in bad and i.status == 'open']
    if ended:
        SessionIncident.objects.filter(pk__in=ended).update(status='ended', fixed_at=now, fixed_by='router')


def _already_pending(router, kind, **params):
    """True when the same command is still waiting for (or on its way to) the router."""
    q = AgentCommand.objects.filter(router=router, kind=kind, status__in=['queued', 'sent'])
    return q.filter(**{f'params__{k}': v for k, v in params.items()}).exists()


def fix_incident_via_link(inc, user=None, by='user'):
    from .live import push_event
    from .notify import notify
    # While the router has not picked up the last disconnect/disable yet, the session is still reported
    # active and a new incident is opened at every heartbeat. Queue each command only once — copies
    # added every 10 seconds piled up at the front of the queue and held back everything else.
    if not _already_pending(inc.router, 'disconnect', user=inc.username):
        queue(inc.router, 'disconnect', {'user': inc.username}, label=f'Disconnect {inc.username}', minutes=10)
    if not _already_pending(inc.router, 'hotspot_user_set', name=inc.username, disabled=True):
        queue(inc.router, 'hotspot_user_set', {'name': inc.username, 'disabled': True}, label=f'Disable voucher {inc.username}', minutes=60)
    if inc.voucher_id:
        new_status = 'expired' if inc.reason == 'expired' else 'disabled'
        v = Voucher.objects.filter(pk=inc.voucher_id).first()
        if v:
            before = v.status
            Voucher.objects.filter(pk=v.pk).update(status=new_status)
            from .voucher_history import record
            record(v, 'enforced', user=user, source='auto' if by == 'auto' else 'user', via='TapTap Link',
                   reason=inc.get_reason_display(), router_result='Queued: disconnect and disable',
                   status_before=before, status_after=new_status,
                   text=f'{inc.mac_address or inc.ip_address} on {inc.router.name}')
    inc.status, inc.fixed_at, inc.fixed_by, inc.fixed_user = 'fixed', timezone.now(), by, user
    inc.save(update_fields=['status', 'fixed_at', 'fixed_by', 'fixed_user'])
    msg = f'{"Auto-fixed" if by == "auto" else "Fixed"}: {inc.username} disconnected on {inc.router.name} through TapTap Link'
    push_event(inc.business_id, msg, 'fix')
    if by == 'auto':
        notify(inc.business, 'session_enforced', f'Expired voucher disconnected on {inc.router.name}', f'{msg} ({inc.get_reason_display().lower()}).')
    return True, msg


def check_offline_agents():
    """Called from the live-sync beat: mark Link routers offline when they stop calling in.

    * Most routers silent at the same moment = TapTap's server or connection (a restart, an overloaded server):
      nobody is marked offline or emailed (core/uptime_guard.taptap_side_incident).
    * The status turns Offline after max(90 s, 6 check-ins) without a check-in; the owner is emailed only when it
      stays silent for ROUTER_OFFLINE_ALERT_MINUTES (core/uptime_guard.still_down)."""
    from . import uptime_guard
    from .live import push_event
    now = timezone.now()
    agents = list(RouterAgent.objects.select_related('router__business').filter(revoked=False, last_seen_at__isnull=False, router__connection_mode='agent'))
    def limit(a):
        return a.grace_seconds                  # the same rule as RouterAgent.online (core/models.py)
    recent = [a for a in agents if (now - a.last_seen_at).total_seconds() < 6 * 3600]      # long-dead routers do not count
    # last_heard: a check-in, or an answer / upload from the router (core/link_rhythm.py)
    silent_now = [a for a in recent if (now - a.last_heard).total_seconds() > limit(a) and a.router.status == 'Online']
    if uptime_guard.taptap_side_incident(len(silent_now), len(recent)):
        return
    for agent in agents:
        silent = (now - agent.last_heard).total_seconds()
        if silent <= limit(agent):
            continue
        if agent.router.status == 'Online':
            Router.objects.filter(pk=agent.router_id).update(status='Offline', last_error=f'No TapTap Link check-in for {int(silent)} s')
            push_event(agent.router.business_id, f'{agent.router.name} stopped calling in (TapTap Link)', 'bad')
            agent.router.status = 'Offline'
        if agent.router.status == 'Offline':
            uptime_guard.still_down(agent.router, since=agent.last_seen_at, why='no TapTap Link check-in', via='TapTap Link')



def _validate_remote(p):
    """Only a TapTap remote-admin comment can be removed (core/remote_farewell.py)."""
    if not re.match(r'^TT-REMOTE [A-Za-z0-9_-]{6,20}$', str(p.get('comment', ''))):
        raise ValueError('Invalid remote admin comment.')
