#!/usr/bin/env python3
"""TapTap host monitor agent — the data behind Platform › Server.

A small, read-only, standard-library-only service that runs in its own container next to TapTap:

* the host:    CPU, memory, swap, disks, load, network, pressure (PSI), OOM-kill counter, top processes
               (read from the host's /proc and /sys, mounted read-only)
* Docker:      every container's state, health, restarts, OOM flag, CPU, memory against its limit, network,
               disk I/O, log size and recent logs (Docker socket, GET requests only), plus live events
* the journal: kernel OOM kills, hung tasks, crashes and reboots, earlyoom kills, SSH logins and failures,
               fail2ban bans (journalctl on the host's /var/log/journal, read-only)
* probes:      response time of TapTap itself (HTTP GET every 30 s)

Live values are sampled every 5 s (the last 10 minutes are kept in memory for sparklines) and one row per minute
goes to SQLite on its own volume, kept MONITOR_KEEP_DAYS (14) days. Monitoring therefore keeps recording when
Celery, Redis or Postgres are the thing that is failing.

It answers on the internal Docker network only (no published port). With MONITOR_TOKEN set, every request except
/health needs "Authorization: Bearer <token>". It never starts, stops or changes anything.
"""
from __future__ import annotations

import collections
import http.client
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = '1.0.0'
log = logging.getLogger('hostmon')


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


PROC = os.getenv('HOST_PROC', '/host/proc')
SYS = os.getenv('HOST_SYS', '/host/sys')
ROOT = os.getenv('HOST_ROOT', '/host/root')
DOCKER_SOCK = os.getenv('DOCKER_SOCK', '/var/run/docker.sock')
DATA_DIR = os.getenv('DATA_DIR', '/data')
LISTEN = os.getenv('MONITOR_LISTEN', '0.0.0.0:9100')
TOKEN = os.getenv('MONITOR_TOKEN', '').strip()
SAMPLE_SECONDS = _env_float('MONITOR_SAMPLE_SECONDS', 5)
DOCKER_SECONDS = _env_float('MONITOR_DOCKER_SECONDS', 10)
JOURNAL_SECONDS = _env_float('MONITOR_JOURNAL_SECONDS', 60)
PROBE_SECONDS = _env_float('MONITOR_PROBE_SECONDS', 30)
KEEP_DAYS = _env_float('MONITOR_KEEP_DAYS', 14)
BACKFILL_DAYS = _env_float('MONITOR_BACKFILL_DAYS', 7)
PROBES = os.getenv('MONITOR_PROBES', '')
# Alert thresholds (Platform › Server banner + email).
MEM_WARN = _env_float('MONITOR_MEM_WARN', 85)
MEM_CRIT = _env_float('MONITOR_MEM_CRIT', 95)
SWAP_WARN_MB = _env_float('MONITOR_SWAP_ALERT_MB', 100)
DISK_WARN = _env_float('MONITOR_DISK_WARN', 85)
DISK_CRIT = _env_float('MONITOR_DISK_CRIT', 95)
PROBE_SLOW_MS = _env_float('MONITOR_PROBE_SLOW_MS', 3000)
LIVE_POINTS = int(600 / max(1.0, SAMPLE_SECONDS))          # 10 minutes of live samples
CLK_TCK = os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100
PAGE = os.sysconf('SC_PAGE_SIZE') if hasattr(os, 'sysconf') else 4096


def now():
    return time.time()


def _read(path, default=''):
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            return fh.read()
    except OSError:
        return default


def _first_line(path, default=''):
    return (_read(path, default).splitlines() or [default])[0].strip()


def _iso(value):
    """Docker / RFC 3339 time ("2026-11-30T06:12:34.123456789Z") → epoch seconds, or None."""
    import calendar
    m = re.match(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?', str(value or ''))
    if not m or m.group(1).startswith('0001'):
        return None
    t = calendar.timegm(time.strptime(m.group(1), '%Y-%m-%dT%H:%M:%S')) + float('0' + (m.group(2) or ''))
    tz = m.group(3) or 'Z'
    if tz != 'Z':
        sign = 1 if tz[0] == '+' else -1
        t -= sign * (int(tz[1:3]) * 3600 + int(tz[4:6]) * 60)
    return t


def _human(seconds):
    seconds = int(max(0, seconds))
    if seconds < 90:
        return f'{seconds} s'
    if seconds < 5400:
        return f'{round(seconds / 60)} min'
    if seconds < 172800:
        return f'{seconds / 3600:.1f} h'
    return f'{seconds / 86400:.1f} days'


# ─────────────────────────────────────────── host readers ───────────────────────────────────────────
# Pure functions of a /proc (or root) path, so they are easy to test against a fake tree.

def cpu_times(proc=PROC):
    """{'cpu': [user, nice, system, idle, iowait, irq, softirq, steal], 'cpu0': [...], ...} in clock ticks."""
    out = {}
    for line in _read(f'{proc}/stat').splitlines():
        if line.startswith('cpu'):
            parts = line.split()
            vals = [int(x) for x in parts[1:9]] + [0] * (8 - len(parts[1:9]))
            out[parts[0]] = vals
    return out


def cpu_percent(prev, cur):
    """(busy %, iowait %, steal %) between two cpu_times rows."""
    if not prev or not cur:
        return 0.0, 0.0, 0.0
    d = [c - p for c, p in zip(cur, prev)]
    total = sum(d)
    if total <= 0:
        return 0.0, 0.0, 0.0
    idle = d[3] + d[4]
    return (round(100.0 * (total - idle) / total, 2), round(100.0 * d[4] / total, 2), round(100.0 * d[7] / total, 2))


def boot_time(proc=PROC):
    for line in _read(f'{proc}/stat').splitlines():
        if line.startswith('btime '):
            return int(line.split()[1])
    return 0


def meminfo(proc=PROC):
    """Bytes for every /proc/meminfo field."""
    out = {}
    for line in _read(f'{proc}/meminfo').splitlines():
        m = re.match(r'^(\w+(?:\(\w+\))?):\s+(\d+)(?:\s+kB)?', line)
        if m:
            out[m.group(1)] = int(m.group(2)) * (1024 if line.rstrip().endswith('kB') else 1)
    return out


def memory_summary(mi):
    total = mi.get('MemTotal', 0)
    avail = mi.get('MemAvailable', mi.get('MemFree', 0) + mi.get('Cached', 0))
    cache = mi.get('Cached', 0) + mi.get('Buffers', 0) + mi.get('SReclaimable', 0) - mi.get('Shmem', 0)
    used = max(0, total - avail)
    swap_total = mi.get('SwapTotal', 0)
    swap_used = max(0, swap_total - mi.get('SwapFree', 0))
    free = mi.get('MemFree', 0)
    return {
        'total': total, 'available': avail, 'used': used, 'free': free,
        'cache': max(0, min(cache, total - free)),
        'used_pct': round(100.0 * used / total, 1) if total else 0.0,
        'swap_total': swap_total, 'swap_used': swap_used,
        'swap_pct': round(100.0 * swap_used / swap_total, 1) if swap_total else 0.0,
        'dirty': mi.get('Dirty', 0), 'shmem': mi.get('Shmem', 0),
    }


def loadavg(proc=PROC):
    parts = _read(f'{proc}/loadavg', '0 0 0 0/0 0').split()
    try:
        running, total = (int(x) for x in parts[3].split('/'))
    except (IndexError, ValueError):
        running, total = 0, 0
    try:
        return float(parts[0]), float(parts[1]), float(parts[2]), running, total
    except (IndexError, ValueError):
        return 0.0, 0.0, 0.0, running, total


def uptime_seconds(proc=PROC):
    try:
        return float(_read(f'{proc}/uptime', '0').split()[0])
    except (IndexError, ValueError):
        return 0.0


def vmstat(proc=PROC):
    out = {}
    for line in _read(f'{proc}/vmstat').splitlines():
        k, _, v = line.partition(' ')
        if k in ('oom_kill', 'pswpin', 'pswpout', 'pgmajfault'):
            try:
                out[k] = int(v)
            except ValueError:
                pass
    return out


def pressure(proc=PROC):
    """Pressure stall information: {'cpu': some avg10/avg60 %, 'memory': ..., 'io': ...} (empty without PSI)."""
    out = {}
    for res in ('cpu', 'memory', 'io'):
        txt = _read(f'{proc}/pressure/{res}')
        for line in txt.splitlines():
            kind, *fields = line.split()
            vals = dict(f.split('=', 1) for f in fields if '=' in f)
            try:
                out.setdefault(res, {})[kind] = {'avg10': float(vals.get('avg10', 0)), 'avg60': float(vals.get('avg60', 0)),
                                                 'avg300': float(vals.get('avg300', 0))}
            except ValueError:
                pass
    return out


def cpu_info(proc=PROC):
    model, cores = '', 0
    for line in _read(f'{proc}/cpuinfo').splitlines():
        if line.startswith('model name') and not model:
            model = line.split(':', 1)[1].strip()
        if line.startswith('processor'):
            cores += 1
    if not cores:
        cores = max(1, len([k for k in cpu_times(proc) if k != 'cpu']))
    return model, cores


def os_release(root=ROOT):
    txt = _read(f'{root}/etc/os-release')
    m = re.search(r'^PRETTY_NAME="?([^"\n]*)"?', txt, re.M)
    return m.group(1) if m else ''


def net_dev(proc=PROC, sys_path=SYS):
    """{iface: (rx_bytes, tx_bytes)} of the HOST network namespace.

    /host/proc/1/net/dev is the host's init process's view (the container's own /proc/net would only show the
    container); /sys/class/net/*/statistics is the fallback."""
    out = {}
    txt = _read(f'{proc}/1/net/dev')
    for line in txt.splitlines()[2:]:
        if ':' not in line:
            continue
        name, data = line.split(':', 1)
        f = data.split()
        if len(f) >= 9:
            out[name.strip()] = (int(f[0]), int(f[8]))
    if not out:
        base = f'{sys_path}/class/net'
        try:
            for name in os.listdir(base):
                rx = _first_line(f'{base}/{name}/statistics/rx_bytes', '0')
                tx = _first_line(f'{base}/{name}/statistics/tx_bytes', '0')
                out[name] = (int(rx or 0), int(tx or 0))
        except OSError:
            pass
    return out


def is_virtual_iface(name):
    """Interfaces left out of the server's traffic: loopback and Docker's own plumbing (container traffic also passes
    the real interface), traffic-shaping and tunnel devices (counted again on the interface they ride on)."""
    return name == 'lo' or name.startswith(('veth', 'br-', 'docker', 'virbr', 'cni', 'flannel', 'kube', 'ifb', 'wg',
                                            'tun', 'tap', 'gre', 'sit', 'ip6tnl'))


def disk_io(proc=PROC):
    """(read bytes, written bytes) summed over whole disks."""
    rd = wr = 0
    for line in _read(f'{proc}/diskstats').splitlines():
        f = line.split()
        if len(f) < 10:
            continue
        name = f[2]
        if re.match(r'^(loop|ram|dm-|sr|zram|md)', name):
            continue
        if re.match(r'^(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+)\d+$', name) or re.match(r'^nvme\d+n\d+p\d+$', name) \
                or re.match(r'^mmcblk\d+p\d+$', name):
            continue                                            # a partition: its disk is already counted
        rd += int(f[5]) * 512
        wr += int(f[9]) * 512
    return rd, wr


REAL_FS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs', 'vfat', 'jfs', 'reiserfs', 'bcachefs'}


def filesystems(proc=PROC, root=ROOT):
    """Usage of the host's real filesystems (one per device), read through the read-only host root mount."""
    seen, out = set(), []
    mounts = _read(f'{proc}/1/mounts') or _read(f'{proc}/mounts')
    for line in mounts.splitlines():
        f = line.split()
        if len(f) < 3 or f[2] not in REAL_FS:
            continue
        dev, mnt = f[0], f[1].replace('\\040', ' ')
        if dev in seen or mnt.startswith(('/var/lib/docker', '/snap', '/run', '/boot/efi')):
            continue
        seen.add(dev)
        path = root + (mnt if mnt != '/' else '')
        try:
            st = os.statvfs(path or '/')
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = total - st.f_bfree * st.f_frsize
        if total <= 0:
            continue
        inodes = st.f_files or 0
        out.append({'mount': mnt, 'device': dev, 'fs': f[2], 'total': total, 'used': used, 'free': free,
                    'used_pct': round(100.0 * used / max(1, used + free), 1),
                    'inodes_pct': round(100.0 * (inodes - st.f_ffree) / inodes, 1) if inodes else 0.0})
    if not out:
        try:
            st = os.statvfs(root or '/')
            total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
            used = total - st.f_bfree * st.f_frsize
            out.append({'mount': '/', 'device': '', 'fs': '', 'total': total, 'used': used, 'free': free,
                        'used_pct': round(100.0 * used / max(1, used + free), 1), 'inodes_pct': 0.0})
        except OSError:
            pass
    out.sort(key=lambda d: (d['mount'] != '/', d['mount']))
    return out


def tcp_inuse(proc=PROC):
    m = re.search(r'^TCP: inuse (\d+)', _read(f'{proc}/1/net/sockstat') or _read(f'{proc}/net/sockstat'), re.M)
    return int(m.group(1)) if m else 0


CONTAINER_RE = re.compile(r'(?:docker[-/]|/docker/|containerd/)([0-9a-f]{64})')


def processes(proc=PROC):
    """{pid: {...}} for every host process: name, RSS, CPU ticks, container id (from its cgroup), command line."""
    out = {}
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        base = f'{proc}/{pid}'
        status = _read(f'{base}/status')
        if not status:
            continue
        fields = {}
        for line in status.splitlines():
            k, _, v = line.partition(':')
            if k in ('Name', 'VmRSS', 'PPid', 'Uid', 'State', 'Threads', 'VmSwap'):
                fields[k] = v.strip()
        stat = _read(f'{base}/stat')
        ticks = 0
        if stat:
            try:
                rest = stat.rsplit(')', 1)[1].split()
                ticks = int(rest[11]) + int(rest[12])
            except (IndexError, ValueError):
                ticks = 0
        rss = 0
        if fields.get('VmRSS'):
            try:
                rss = int(fields['VmRSS'].split()[0]) * 1024
            except ValueError:
                rss = 0
        swap = 0
        if fields.get('VmSwap'):
            try:
                swap = int(fields['VmSwap'].split()[0]) * 1024
            except ValueError:
                swap = 0
        cmd = _read(f'{base}/cmdline').replace('\x00', ' ').strip()
        cg = _read(f'{base}/cgroup')
        m = CONTAINER_RE.search(cg)
        out[int(pid)] = {'pid': int(pid), 'name': fields.get('Name', ''), 'rss': rss, 'swap': swap, 'ticks': ticks,
                         'ppid': int(fields.get('PPid', '0') or 0), 'uid': (fields.get('Uid', '0').split() or ['0'])[0],
                         'state': (fields.get('State', '') or ' ')[0], 'threads': int(fields.get('Threads', '1') or 1),
                         'cmd': (cmd or f'[{fields.get("Name", "")}]')[:240], 'container': m.group(1) if m else ''}
    return out


def swappiness(proc=PROC):
    try:
        return int(_first_line(f'{proc}/sys/vm/swappiness', '60'))
    except ValueError:
        return 60


# ─────────────────────────────────────────── Docker (GET only) ───────────────────────────────────────────

class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__('localhost', timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class Docker:
    def __init__(self, sock=DOCKER_SOCK):
        self.sock = sock

    def available(self):
        return os.path.exists(self.sock)

    def raw(self, path, timeout=10):
        conn = UnixHTTPConnection(self.sock, timeout=timeout)
        try:
            conn.request('GET', path, headers={'Host': 'docker'})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status >= 400:
                raise RuntimeError(f'Docker {path}: HTTP {resp.status} {body[:200]!r}')
            return body
        finally:
            conn.close()

    def get(self, path, timeout=10):
        return json.loads(self.raw(path, timeout) or b'null')

    def containers(self):
        return self.get('/containers/json?all=1')

    def inspect(self, cid):
        return self.get(f'/containers/{cid}/json')

    def stats(self, cid):
        return self.get(f'/containers/{cid}/stats?stream=false&one-shot=true', timeout=15)

    def logs(self, cid, tail=200, since=0, tty=False):
        q = urllib.parse.urlencode({'stdout': 1, 'stderr': 1, 'timestamps': 1, 'tail': int(tail), 'since': int(since)})
        return parse_log_stream(self.raw(f'/containers/{cid}/logs?{q}', timeout=20), tty=tty)

    def disk_usage(self):
        return self.get('/system/df', timeout=90)

    def events(self, since):
        """Yield container events as dicts, forever (until the connection drops)."""
        filters = urllib.parse.quote(json.dumps({'type': ['container']}))
        conn = UnixHTTPConnection(self.sock, timeout=None)
        conn.request('GET', f'/events?since={int(since)}&filters={filters}', headers={'Host': 'docker'})
        resp = conn.getresponse()
        if resp.status >= 400:
            conn.close()
            raise RuntimeError(f'Docker events: HTTP {resp.status}')
        buf = b''
        try:
            while True:
                chunk = resp.read1(65536) if hasattr(resp, 'read1') else resp.read(1)
                if not chunk:
                    return
                buf += chunk
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    line = line.strip()
                    if line:
                        try:
                            yield json.loads(line)
                        except ValueError:
                            continue
        finally:
            conn.close()


def parse_log_stream(data, tty=False):
    """Docker's multiplexed log stream → [{'t': iso, 'stream': 'stdout'|'stderr', 'line': text}]."""
    lines = []

    def add(text, stream):
        for raw in text.splitlines():
            ts, _, rest = raw.partition(' ')
            if not re.match(r'^\d{4}-\d\d-\d\dT', ts):
                ts, rest = '', raw
            lines.append({'t': ts[:23] + ('Z' if ts else ''), 'stream': stream, 'line': rest[:4000]})

    if tty:
        add(data.decode('utf-8', 'replace'), 'stdout')
        return lines
    i, n = 0, len(data)
    while i + 8 <= n:
        kind, size = data[i], int.from_bytes(data[i + 4:i + 8], 'big')
        if kind not in (0, 1, 2) or data[i + 1:i + 4] != b'\x00\x00\x00':
            add(data[i:].decode('utf-8', 'replace'), 'stdout')      # not multiplexed after all
            return lines
        add(data[i + 8:i + 8 + size].decode('utf-8', 'replace'), 'stderr' if kind == 2 else 'stdout')
        i += 8 + size
    return lines


def container_metrics(st, prev=None, host_cores=1):
    """Docker stats JSON (+ the previous sample) → numbers. CPU is % of the whole server (all cores = 100)."""
    st = st or {}
    mem = st.get('memory_stats') or {}
    stats = mem.get('stats') or {}
    usage = int(mem.get('usage') or 0)
    inactive = stats.get('inactive_file', stats.get('total_inactive_file', 0)) or 0
    used = max(0, usage - int(inactive))
    # Of that, the file cache still marked active: pages of files the container read (a database's tables, mostly).
    # The kernel takes it back before it would ever kill anything in the container, so it is shown, not alarmed on.
    active = stats.get('active_file', stats.get('total_active_file', 0)) or 0
    cache = max(0, min(used, int(active)))
    limit = int(mem.get('limit') or 0)
    cpu = st.get('cpu_stats') or {}
    total = int(((cpu.get('cpu_usage') or {}).get('total_usage')) or 0)
    system = int(cpu.get('system_cpu_usage') or 0)
    pct = 0.0
    if prev and system > prev.get('_system', 0) and total >= prev.get('_total', 0):
        pct = round(100.0 * (total - prev['_total']) / (system - prev['_system']), 2)
    rx = tx = 0
    for n in (st.get('networks') or {}).values():
        rx += int(n.get('rx_bytes') or 0)
        tx += int(n.get('tx_bytes') or 0)
    br = bw = 0
    for e in ((st.get('blkio_stats') or {}).get('io_service_bytes_recursive') or []):
        op = str(e.get('op', '')).lower()
        if op == 'read':
            br += int(e.get('value') or 0)
        elif op == 'write':
            bw += int(e.get('value') or 0)
    return {'cpu': max(0.0, min(100.0, pct)), 'mem': used, 'cache': cache, 'mem_limit': limit, 'net_rx_total': rx, 'net_tx_total': tx,
            'blk_r_total': br, 'blk_w_total': bw, 'pids': int(((st.get('pids_stats') or {}).get('current')) or 0),
            '_total': total, '_system': system}


def short_name(c):
    names = c.get('Names') or []
    if names:
        return names[0].lstrip('/')
    return (c.get('Name') or '').lstrip('/') or str(c.get('Id', ''))[:12]


# ─────────────────────────────────────────── journal parsing ───────────────────────────────────────────

RX_OOM = re.compile(r'(Memory cgroup out of memory|Out of memory): Killed process (\d+) \(([^)]+)\).*?anon-rss:(\d+)kB')
RX_OOM_MEMCG = re.compile(r'task_memcg=([^,\s]*)')
RX_OOM_TASK = re.compile(r'[,:]task=([^,]+),pid=(\d+)')
RX_HUNG = re.compile(r'INFO: task (.+?):(\d+) blocked for more than (\d+) seconds')
RX_SEGV = re.compile(r'(\S+)\[(\d+)\]: segfault at')
RX_SSH_FAIL = re.compile(r'Failed (password|publickey|keyboard-interactive/pam) for (invalid user )?(\S+) from (\S+) port \d+')
RX_SSH_INVALID = re.compile(r'Invalid user (\S*) from (\S+) port \d+')
RX_SSH_OK = re.compile(r'Accepted (password|publickey|keyboard-interactive/pam) for (\S+) from (\S+) port (\d+)')
RX_EARLYOOM = re.compile(r'sending (SIGTERM|SIGKILL) to process (\d+) uid \d+ "([^"]+)".*?VmRSS (\d+) MiB')
RX_F2B = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ fail2ban\.actions\s+\[\d+\]: NOTICE\s+\[([^\]]+)\] (Ban|Unban) (\S+)')
RX_BOOT = re.compile(r'^\s*(-?\d+)\s+([0-9a-f]{32})\s+\w{3}\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+(?:UTC|GMT)\s+\w{3}\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+(?:UTC|GMT)')
CLEAN_SHUTDOWN = ('Journal stopped', 'systemd-shutdown', 'Reached target System Power Off', 'Reached target System Reboot',
                  'Reached target Power-Off', 'Reached target Reboot', 'Shutting down.', 'System is rebooting',
                  'System is powering down', 'Stopped target Multi-User System')


def classify_kernel(msg):
    """A kernel journal line → (kind, severity, title, detail, extra) or None."""
    m = RX_OOM.search(msg)
    if m:
        cgroup = m.group(1).startswith('Memory cgroup')
        mb = int(m.group(4)) // 1024
        where = 'its container memory limit' if cgroup else 'the server ran out of memory'
        return ('oom', 'critical', f'OOM kill: {m.group(3)} (pid {m.group(2)}, {mb} MB)',
                f'The kernel killed {m.group(3)} because {where}.', {'process': m.group(3), 'pid': int(m.group(2)),
                                                                     'rss_mb': mb, 'cgroup': cgroup})
    m = RX_HUNG.search(msg)
    if m:
        return ('hung', 'warning', f'Server stalled: {m.group(1)} blocked for {m.group(3)} s',
                'A process could not run for minutes — usually the server was out of memory or waiting on the disk.',
                {'process': m.group(1), 'seconds': int(m.group(3))})
    m = RX_SEGV.search(msg)
    if m:
        return ('segfault', 'info', f'{m.group(1)} crashed (segfault)', msg[:300], {'process': m.group(1)})
    return None


def oom_container(msg):
    """The container id in a kernel 'oom-kill:' context line, if the killed task was in one."""
    if 'oom-kill:' not in msg:
        return None, None
    t = RX_OOM_TASK.search(msg)
    cg = RX_OOM_MEMCG.search(msg)
    c = CONTAINER_RE.search(cg.group(1)) if cg else None
    return (c.group(1) if c else None), (t.group(1) if t else None)


def classify_ssh(msg):
    """An sshd line → (kind, user, ip, method) or None. kind: ok | fail | invalid.

    One count per bad attempt: "Failed password for root" (a real account, each password tried) and "Invalid user
    admin" (a made-up account, once per connection). The follow-up lines sshd writes for the same attempt
    ("Failed password for invalid user …", "Connection closed by … [preauth]", "maximum authentication attempts")
    are not counted again."""
    m = RX_SSH_OK.search(msg)
    if m:
        return 'ok', m.group(2), m.group(3), m.group(1)
    m = RX_SSH_FAIL.search(msg)
    if m:
        if m.group(2):
            return None
        return 'fail', m.group(3), m.group(4), m.group(1)
    m = RX_SSH_INVALID.search(msg)
    if m:
        return 'invalid', m.group(1), m.group(2), ''
    return None


def classify_earlyoom(msg):
    m = RX_EARLYOOM.search(msg)
    if not m:
        return None
    return ('earlyoom', 'critical', f'earlyoom stopped {m.group(3)} (pid {m.group(2)}, {m.group(4)} MB)',
            f'Memory was almost gone, so earlyoom sent {m.group(1)} to the largest process before the server could freeze.',
            {'process': m.group(3), 'pid': int(m.group(2)), 'rss_mb': int(m.group(4))})


def parse_boots(text):
    """journalctl --list-boots (UTC) → [{'idx', 'id', 'first', 'last'}] oldest first."""
    out = []
    for line in text.splitlines():
        m = RX_BOOT.match(line)
        if m:
            out.append({'idx': int(m.group(1)), 'id': m.group(2), 'first': _utc(m.group(3)), 'last': _utc(m.group(4))})
    out.sort(key=lambda b: b['idx'])
    return out


def _utc(s):
    import calendar
    return float(calendar.timegm(time.strptime(s, '%Y-%m-%d %H:%M:%S')))


def parse_f2b(text):
    out = []
    for line in text.splitlines():
        m = RX_F2B.match(line)
        if m:
            # fail2ban writes local time; the agent runs in UTC and the server is set to UTC in most VPS images
            out.append({'ts': _utc(m.group(1)), 'jail': m.group(2), 'action': m.group(3).lower(), 'ip': m.group(4)})
    return out


# Server settings copied into backups for reference (Platform › Server › Backups, host/ in the archive). Never keys.
HOST_FILES = ['etc/hostname', 'etc/os-release', 'etc/fstab', 'etc/crontab', 'etc/docker/daemon.json', 'etc/default/earlyoom',
              'etc/fail2ban/jail.local', 'etc/fail2ban/jail.d/*', 'etc/sysctl.d/*.conf', 'etc/ssh/sshd_config',
              'etc/ssh/sshd_config.d/*.conf', 'etc/ufw/ufw.conf', 'etc/ufw/user.rules', 'etc/ufw/user6.rules',
              'etc/nginx/nginx.conf', 'etc/nginx/sites-enabled/*', 'etc/nginx/conf.d/*.conf', 'etc/systemd/journald.conf.d/*.conf',
              'etc/apt/apt.conf.d/20auto-upgrades', 'etc/apt/apt.conf.d/50unattended-upgrades', 'etc/cron.d/*',
              'var/spool/cron/crontabs/root', 'etc/letsencrypt/renewal/*.conf']
NEVER_RX = re.compile(r'(privkey|\.key$|\.pem$|\.p12$|id_rsa|id_ed25519|shadow|secret)', re.I)


def host_files(root=ROOT, max_file=256 * 1024, max_total=2 * 1024 * 1024):
    """{relative path: text} of the whitelisted server settings (for backups)."""
    import glob
    out, total = {}, 0
    for pattern in HOST_FILES:
        for path in sorted(glob.glob(os.path.join(root, pattern))):
            rel = os.path.relpath(path, root)
            if NEVER_RX.search(rel) or not os.path.isfile(path) or os.path.islink(path) and not os.path.exists(path):
                continue
            try:
                size = os.path.getsize(path)
                if size > max_file or total + size > max_total:
                    continue
                with open(path, 'rb') as fh:
                    data = fh.read()
                if b'\x00' in data or b'PRIVATE KEY' in data:
                    continue
                out[rel] = data.decode('utf-8', 'replace')
                total += size
            except OSError:
                continue
    return out


F2B_GROW_FIX = ("printf '[DEFAULT]\\nbantime.increment = true\\nbantime.maxtime = 4w\\n\\n"
                "[sshd]\\nenabled = true\\nbackend = systemd\\nmaxretry = 4\\nfindtime = 1h\\nbantime = 1h\\n\\n"
                "[recidive]\\nenabled = true\\nbackend = auto\\nlogpath = /var/log/fail2ban.log\\nbantime = 1w\\nfindtime = 1d\\nmaxretry = 3\\n' "
                "> /etc/fail2ban/jail.local && systemctl restart fail2ban && fail2ban-client status")


def f2b_escalates(root=ROOT):
    """Does fail2ban give repeat attackers longer bans (bantime.increment, or the recidive jail)?"""
    text = _read(f'{root}/etc/fail2ban/jail.local')
    d = f'{root}/etc/fail2ban/jail.d'
    try:
        for f in sorted(os.listdir(d)):
            if f.endswith(('.conf', '.local')):
                text += '\n' + _read(os.path.join(d, f))
    except OSError:
        pass
    if re.search(r'^\s*bantime\.increment\s*=\s*(true|yes|1)\b', text, re.M | re.I):
        return True
    section, enabled = '', False
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r'^\[([^\]]+)\]', line)
        if m:
            section = m.group(1).strip().lower()
            continue
        if section == 'recidive' and re.match(r'^enabled\s*=\s*(true|yes|1)\b', line, re.I):
            enabled = True
    return enabled


def ssh_settings(root=ROOT):
    """Effective PasswordAuthentication / PermitRootLogin from sshd_config (first value wins, like sshd)."""
    seen = {}
    files = [f'{root}/etc/ssh/sshd_config']
    d = f'{root}/etc/ssh/sshd_config.d'
    try:
        # Debian's sshd_config starts with "Include /etc/ssh/sshd_config.d/*.conf": those come first.
        files = [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith('.conf')] + files
    except OSError:
        pass
    for path in files:
        for line in _read(path).splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if line.lower().startswith('match '):
                break                                           # Match blocks apply to some users only
            k, _, v = line.partition(' ')
            k = k.lower()
            if k in ('passwordauthentication', 'permitrootlogin', 'kbdinteractiveauthentication') and k not in seen:
                seen[k] = v.strip().split()[0].lower() if v.strip() else ''
    return {'password_auth': seen.get('passwordauthentication', 'yes'), 'root_login': seen.get('permitrootlogin', 'prohibit-password'),
            'kbd_auth': seen.get('kbdinteractiveauthentication', 'yes')}


# ─────────────────────────────────────────── storage ───────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS host_min (ts INTEGER PRIMARY KEY, cpu REAL, cpu_max REAL, iowait REAL, steal REAL,
  mem_used REAL, mem_max REAL, mem_total REAL, cache REAL, swap_used REAL, swap_total REAL, load1 REAL, load5 REAL,
  load15 REAL, net_rx REAL, net_tx REAL, disk_r REAL, disk_w REAL, disk_pct REAL, psi_mem REAL, psi_cpu REAL,
  psi_io REAL, oom_kills INTEGER, swap_in REAL, swap_out REAL, majflt REAL, procs REAL, tcp REAL);
CREATE TABLE IF NOT EXISTS ctr_min (ts INTEGER, name TEXT, cpu REAL, cpu_max REAL, mem REAL, mem_max REAL,
  mem_limit REAL, net_rx REAL, net_tx REAL, blk_r REAL, blk_w REAL, pids REAL, PRIMARY KEY (ts, name));
CREATE TABLE IF NOT EXISTS probe_min (ts INTEGER, name TEXT, ms REAL, ms_max REAL, ok REAL, code INTEGER,
  PRIMARY KEY (ts, name));
CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, severity TEXT,
  title TEXT, detail TEXT, source TEXT, container TEXT, key TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS incidents_ts ON incidents (ts);
CREATE TABLE IF NOT EXISTS ssh (ts REAL, kind TEXT, user TEXT, ip TEXT, method TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ssh_uniq ON ssh (ts, kind, ip, user);
CREATE INDEX IF NOT EXISTS ssh_ts ON ssh (ts);
CREATE TABLE IF NOT EXISTS boots (id TEXT PRIMARY KEY, idx INTEGER, first REAL, last REAL, clean INTEGER);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.executescript(SCHEMA)

    def run(self, sql, params=()):
        with self.lock:
            return self.db.execute(sql, params).rowcount

    def many(self, sql, rows):
        if not rows:
            return
        with self.lock:
            self.db.execute('BEGIN')
            try:
                self.db.executemany(sql, rows)
                self.db.execute('COMMIT')
            except Exception:
                self.db.execute('ROLLBACK')
                raise

    def rows(self, sql, params=()):
        with self.lock:
            cur = self.db.execute(sql, params)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def get(self, k, default=None):
        r = self.rows('SELECT v FROM kv WHERE k=?', (k,))
        return r[0]['v'] if r else default

    def put(self, k, v):
        self.run('INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v', (k, str(v)))

    def incident(self, ts, kind, severity, title, detail='', source='', container='', key=None):
        key = key or f'{kind}:{int(ts)}:{title}'
        try:
            return self.run('INSERT OR IGNORE INTO incidents (ts, kind, severity, title, detail, source, container, key) '
                            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (float(ts), kind, severity, title[:200], (detail or '')[:1500],
                                                                source, container or '', key[:300]))
        except sqlite3.Error:
            log.exception('incident')
            return 0

    def prune(self, keep_days):
        cut = now() - keep_days * 86400
        for table, col in (('host_min', 'ts'), ('ctr_min', 'ts'), ('probe_min', 'ts'), ('ssh', 'ts')):
            self.run(f'DELETE FROM {table} WHERE {col} < ?', (cut,))
        self.run('DELETE FROM incidents WHERE ts < ?', (now() - max(keep_days, 30) * 86400,))


class Acc:
    """Averages and maxima of the samples of one minute."""

    def __init__(self):
        self.sum, self.max, self.n, self.last = collections.Counter(), {}, 0, {}

    def add(self, **vals):
        self.n += 1
        for k, v in vals.items():
            if v is None:
                continue
            v = float(v)
            self.sum[k] += v
            self.max[k] = max(self.max.get(k, v), v)
            self.last[k] = v

    def avg(self, k):
        return self.sum[k] / self.n if self.n else None

    def peak(self, k):
        return self.max.get(k)


def _cpu_index(name):
    try:
        return int(name[3:])
    except ValueError:
        return -1


def _mb(b):
    b = float(b or 0)
    if b >= 1024 ** 3:
        return f'{b / 1024 ** 3:.1f} GB'
    return f'{b / 1024 ** 2:.0f} MB'


def _check(key, label, ok, value, fix):
    """ok: True / False, or None when it cannot be told (Docker not reachable)."""
    if ok is None:
        return {'key': key, 'label': label, 'ok': None, 'value': 'unknown — Docker is not reachable', 'fix': ''}
    return {'key': key, 'label': label, 'ok': bool(ok), 'value': value, 'fix': '' if ok else fix}


def _round(v, n=2):
    return None if v is None else round(v, n)


# ─────────────────────────────────────────── the monitor ───────────────────────────────────────────

class Monitor:
    def __init__(self, store, docker=None):
        self.store = store
        self.docker = docker or Docker()
        self.lock = threading.RLock()
        self.started = now()
        model, cores = cpu_info()
        self.static = {'hostname': _first_line(f'{ROOT}/etc/hostname') or socket.gethostname(), 'os': os_release(),
                       'kernel': _first_line(f'{PROC}/sys/kernel/osrelease'), 'cpu_model': model, 'cores': cores,
                       'boot_time': boot_time(), 'agent': VERSION}
        self.host = {}
        self.live = collections.deque(maxlen=LIVE_POINTS)
        self.prev = {}
        self.minute = int(now() // 60) * 60
        self.acc_host = Acc()
        self.acc_ctr = collections.defaultdict(Acc)
        self.acc_probe = collections.defaultdict(Acc)
        self.containers = {}             # id -> dict
        self.ctr_live = collections.defaultdict(lambda: collections.deque(maxlen=int(600 / max(1.0, DOCKER_SECONDS))))
        self.probes = {}
        self.probe_live = collections.defaultdict(lambda: collections.deque(maxlen=int(600 / max(1.0, PROBE_SECONDS))))
        self.top = []
        self.proc_prev = {}
        self.oom_times = collections.deque(maxlen=200)
        self.alert_since = {}
        self.status = {'docker': 'starting', 'journal': 'starting', 'events': 'starting'}
        self.stopping = {}
        self.unhealthy = set()
        self.df = {}
        self.df_at = 0
        self.last_oom_ctx = (None, None)
        self.sample_n = 0
        self.loops = {}                  # (container id, exit code) -> the one incident a crash loop keeps updating
        self.restart_loops = {}          # container id -> the one incident a restart loop keeps updating

    # ───────── host ─────────
    def sample_host(self):
        t = now()
        ct = cpu_times()
        mi = memory_summary(meminfo())
        l1, l5, l15, running, nprocs = loadavg()
        nd = net_dev()
        rx = sum(v[0] for k, v in nd.items() if not is_virtual_iface(k))
        tx = sum(v[1] for k, v in nd.items() if not is_virtual_iface(k))
        dr, dw = disk_io()
        vm = vmstat()
        ps = pressure()
        fss = filesystems() if self.sample_n % 6 == 0 or 'disks' not in self.host else self.host['disks']
        with self.lock:
            p = self.prev
            dt = max(0.001, t - p.get('t', t - SAMPLE_SECONDS))
            busy, iowait, steal = cpu_percent(p.get('cpu'), ct.get('cpu'))
            cores = [cpu_percent((p.get('cores') or {}).get(k), v)[0] for k, v in sorted(ct.items(), key=lambda kv: _cpu_index(kv[0])) if k != 'cpu']
            rate = lambda cur, key: max(0.0, (cur - p[key]) / dt) if key in p and cur >= p[key] else 0.0   # noqa: E731
            net_rx, net_tx = rate(rx, 'rx'), rate(tx, 'tx')
            disk_r, disk_w = rate(dr, 'dr'), rate(dw, 'dw')
            oom_new = max(0, vm.get('oom_kill', 0) - p['oom']) if 'oom' in p else 0
            swap_in = rate(vm.get('pswpin', 0) * PAGE, 'swin')
            swap_out = rate(vm.get('pswpout', 0) * PAGE, 'swout')
            majflt = rate(vm.get('pgmajfault', 0), 'majflt')
            if oom_new:
                for _ in range(min(oom_new, 20)):
                    self.oom_times.append(t)
            self.prev = {'t': t, 'cpu': ct.get('cpu'), 'cores': {k: v for k, v in ct.items() if k != 'cpu'}, 'rx': rx, 'tx': tx,
                         'dr': dr, 'dw': dw, 'oom': vm.get('oom_kill', 0), 'swin': vm.get('pswpin', 0) * PAGE,
                         'swout': vm.get('pswpout', 0) * PAGE, 'majflt': vm.get('pgmajfault', 0)}
            root_fs = next((f for f in fss if f['mount'] == '/'), fss[0] if fss else None)
            psi_mem = ((ps.get('memory') or {}).get('some') or {}).get('avg10')
            psi_cpu = ((ps.get('cpu') or {}).get('some') or {}).get('avg10')
            psi_io = ((ps.get('io') or {}).get('some') or {}).get('avg10')
            self.host = {
                't': t, 'cpu': busy, 'iowait': iowait, 'steal': steal, 'cores': cores, 'mem': mi,
                'load': [l1, l5, l15], 'procs_running': running, 'procs': nprocs, 'uptime': uptime_seconds(),
                'net': {'rx': net_rx, 'tx': net_tx, 'ifaces': {k: {'rx': v[0], 'tx': v[1]} for k, v in nd.items() if not is_virtual_iface(k)}},
                'disk_io': {'read': disk_r, 'write': disk_w}, 'disks': fss, 'pressure': ps,
                'vm': {'oom_kill_total': vm.get('oom_kill', 0), 'swap_in': swap_in, 'swap_out': swap_out, 'majflt': majflt},
                'tcp': tcp_inuse(), 'swappiness': swappiness(),
            }
            point = {'t': round(t, 1), 'cpu': busy, 'iowait': iowait, 'mem': mi['used'], 'mem_pct': mi['used_pct'],
                     'swap': mi['swap_used'], 'load1': l1, 'rx': round(net_rx), 'tx': round(net_tx),
                     'dr': round(disk_r), 'dw': round(disk_w), 'psi_mem': psi_mem}
            self.live.append(point)
            self.acc_host.add(cpu=busy, iowait=iowait, steal=steal, mem_used=mi['used'], mem_total=mi['total'],
                              cache=mi['cache'], swap_used=mi['swap_used'], swap_total=mi['swap_total'], load1=l1, load5=l5,
                              load15=l15, net_rx=net_rx, net_tx=net_tx, disk_r=disk_r, disk_w=disk_w,
                              disk_pct=root_fs['used_pct'] if root_fs else None, psi_mem=psi_mem, psi_cpu=psi_cpu,
                              psi_io=psi_io, oom_kills=oom_new, swap_in=swap_in, swap_out=swap_out, majflt=majflt,
                              procs=nprocs, tcp=self.host['tcp'])
        if self.sample_n % 2 == 0:
            self.sample_processes(t)
        self.sample_n += 1
        self.maybe_flush(t)

    def sample_processes(self, t):
        procs = processes()
        with self.lock:
            prev, prev_t = self.proc_prev.get('p', {}), self.proc_prev.get('t', t)
            dt = max(0.001, t - prev_t)
            cores = self.static['cores'] or 1
            names = {cid: c['name'] for cid, c in self.containers.items()}
            rows = []
            for pid, pr in procs.items():
                old = prev.get(pid)
                cpu = 0.0
                if old and pr['ticks'] >= old['ticks']:
                    cpu = round(100.0 * (pr['ticks'] - old['ticks']) / CLK_TCK / dt / cores, 2)
                rows.append({**pr, 'cpu': cpu, 'container_name': names.get(pr['container'], pr['container'][:12])})
            self.proc_prev = {'t': t, 'p': {pid: {'ticks': pr['ticks']} for pid, pr in procs.items()}}
            rows.sort(key=lambda r: r['rss'], reverse=True)
            self.top = rows[:40]
            # memory per container from its processes, as a cross-check of Docker's own numbers
            self.proc_count = len(procs)

    def maybe_flush(self, t):
        minute = int(t // 60) * 60
        if minute == self.minute:
            return
        with self.lock:
            ts, self.minute = self.minute, minute
            a, self.acc_host = self.acc_host, Acc()
            ctrs, self.acc_ctr = self.acc_ctr, collections.defaultdict(Acc)
            prb, self.acc_probe = self.acc_probe, collections.defaultdict(Acc)
        try:
            if a.n:
                self.store.run(
                    'INSERT OR REPLACE INTO host_min VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (ts, _round(a.avg('cpu')), _round(a.peak('cpu')), _round(a.avg('iowait')), _round(a.avg('steal')),
                     a.avg('mem_used'), a.peak('mem_used'), a.last.get('mem_total'), a.avg('cache'), a.avg('swap_used'),
                     a.last.get('swap_total'), _round(a.avg('load1')), _round(a.avg('load5')), _round(a.avg('load15')),
                     a.avg('net_rx'), a.avg('net_tx'), a.avg('disk_r'), a.avg('disk_w'), _round(a.avg('disk_pct')),
                     _round(a.avg('psi_mem')), _round(a.avg('psi_cpu')), _round(a.avg('psi_io')),
                     int(a.sum['oom_kills']), a.avg('swap_in'), a.avg('swap_out'), a.avg('majflt'), a.avg('procs'),
                     a.avg('tcp')))
            self.store.many('INSERT OR REPLACE INTO ctr_min VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                            [(ts, name, _round(c.avg('cpu')), _round(c.peak('cpu')), c.avg('mem'), c.peak('mem'),
                              c.last.get('mem_limit'), c.avg('net_rx'), c.avg('net_tx'), c.avg('blk_r'), c.avg('blk_w'),
                              c.avg('pids')) for name, c in ctrs.items() if c.n])
            self.store.many('INSERT OR REPLACE INTO probe_min VALUES (?,?,?,?,?,?)',
                            [(ts, name, _round(c.avg('ms'), 1), _round(c.peak('ms'), 1), _round(c.avg('ok'), 3),
                              int(c.last.get('code') or 0)) for name, c in prb.items() if c.n])
            if a.sum['oom_kills'] and not self.status.get('journal', '').startswith('ok'):
                # no journal to name the process: the kernel counter still records that it happened
                self.store.incident(ts + 30, 'oom', 'critical', f'{int(a.sum["oom_kills"])} OOM kill(s)',
                                    'The kernel killed a process because memory ran out (from /proc/vmstat).',
                                    source='vmstat', key=f'vmstat-oom:{ts}')
            if int(ts) % 3600 == 0:
                self.store.prune(KEEP_DAYS)
        except Exception:
            log.exception('flush')


    # ───────── Docker ─────────
    def sample_docker(self):
        if not self.docker.available():
            self.status['docker'] = f'no Docker socket at {self.docker.sock}'
            return
        t = now()
        try:
            listed = self.docker.containers()
        except Exception as exc:
            self.status['docker'] = f'error: {exc}'[:200]
            return
        self.status['docker'] = 'ok'
        seen = set()
        for c in listed:
            cid = c.get('Id', '')
            seen.add(cid)
            with self.lock:     # work on a copy: the web thread may be reading the stored one
                cur = dict(self.containers.get(cid) or {'id': cid, 'inspected': 0, 'metrics': {}, 'restart_seen': None})
            labels = c.get('Labels') or {}
            cur.update({'name': short_name(c), 'image': c.get('Image', ''), 'state': c.get('State', ''),
                        'status_text': c.get('Status', ''), 'service': labels.get('com.docker.compose.service', ''),
                        'project': labels.get('com.docker.compose.project', ''), 'created': c.get('Created', 0)})
            changed_state = cur.get('_last_state') != cur['state']
            if changed_state or t - cur['inspected'] > DOCKER_SECONDS * 3:
                try:
                    self._inspect(cur, t)
                except Exception as exc:
                    log.debug('inspect %s: %s', cid[:12], exc)
            cur['_last_state'] = cur['state']
            if cur['state'] == 'running':
                try:
                    st = self.docker.stats(cid)
                    m = container_metrics(st, cur.get('_raw'), self.static['cores'])
                    old = cur.get('_raw') or {}
                    dt = max(0.001, t - cur.get('_t', t - DOCKER_SECONDS))
                    rate = lambda k: max(0.0, (m[k] - old[k]) / dt) if k in old and m[k] >= old[k] else 0.0  # noqa: E731
                    limit = cur.get('mem_limit_cfg') or 0
                    held = m['mem'] - m['cache']           # what the container cannot give back: its processes' own
                    metrics = {'cpu': m['cpu'], 'mem': m['mem'],
                               'mem_limit': limit or 0,
                               'mem_pct': round(100.0 * m['mem'] / limit, 1) if limit else None,
                               'mem_cache': m['cache'], 'mem_held': held,
                               'mem_held_pct': round(100.0 * held / limit, 1) if limit else None,
                               'mem_pct_host': round(100.0 * m['mem'] / max(1, (self.host.get('mem') or {}).get('total', 1)), 1),
                               'net_rx': rate('net_rx_total'), 'net_tx': rate('net_tx_total'),
                               'blk_r': rate('blk_r_total'), 'blk_w': rate('blk_w_total'), 'pids': m['pids'],
                               'net_rx_total': m['net_rx_total'], 'net_tx_total': m['net_tx_total']}
                    cur['metrics'], cur['_raw'], cur['_t'] = metrics, m, t
                    key = cur['service'] or cur['name']
                    with self.lock:
                        self.ctr_live[cid].append({'t': round(t, 1), 'cpu': metrics['cpu'], 'mem': metrics['mem']})
                        self.acc_ctr[key].add(cpu=metrics['cpu'], mem=metrics['mem'], mem_limit=limit or None,
                                              net_rx=metrics['net_rx'], net_tx=metrics['net_tx'], blk_r=metrics['blk_r'],
                                              blk_w=metrics['blk_w'], pids=metrics['pids'])
                except Exception as exc:
                    log.debug('stats %s: %s', cid[:12], exc)
            else:
                cur['metrics'] = {}
                cur.pop('_raw', None)
            with self.lock:
                self.containers[cid] = cur
        with self.lock:
            for cid in [k for k in self.containers if k not in seen]:
                self.containers.pop(cid, None)
                self.ctr_live.pop(cid, None)
        if t - self.df_at > 900:
            self.df_at = t
            try:
                df = self.docker.disk_usage()
                self.df = {'images': sum(int(i.get('Size') or 0) for i in (df.get('Images') or [])),
                           'images_count': len(df.get('Images') or []),
                           'volumes': sum(int(((v.get('UsageData') or {}).get('Size')) or 0) for v in (df.get('Volumes') or [])
                                          if int(((v.get('UsageData') or {}).get('Size')) or 0) > 0),
                           'build_cache': sum(int(b.get('Size') or 0) for b in (df.get('BuildCache') or [])),
                           'containers_rw': sum(int(c.get('SizeRw') or 0) for c in (df.get('Containers') or [])),
                           't': t}
            except Exception as exc:
                log.debug('docker df: %s', exc)

    def _inspect(self, cur, t):
        info = self.docker.inspect(cur['id'])
        st = info.get('State') or {}
        hc = info.get('HostConfig') or {}
        health = (st.get('Health') or {})
        last_check = (health.get('Log') or [{}])[-1] if health.get('Log') else {}
        restarts = int(info.get('RestartCount') or 0)
        log_path = info.get('LogPath') or ''
        log_size = 0
        if log_path:
            try:
                base = ROOT + log_path
                log_size = os.path.getsize(base)
                for i in range(1, 10):
                    if os.path.exists(f'{base}.{i}'):
                        log_size += os.path.getsize(f'{base}.{i}')
            except OSError:
                log_size = 0
        cur.update({
            'inspected': t, 'started_at': st.get('StartedAt', ''), 'finished_at': st.get('FinishedAt', ''),
            'exit_code': st.get('ExitCode', 0), 'oom_killed': bool(st.get('OOMKilled')), 'restarting': bool(st.get('Restarting')),
            'health': health.get('Status', ''), 'health_failing': int(health.get('FailingStreak') or 0),
            'health_output': str(last_check.get('Output', ''))[:300], 'restart_count': restarts,
            'restart_policy': (hc.get('RestartPolicy') or {}).get('Name', ''), 'mem_limit_cfg': int(hc.get('Memory') or 0),
            'oom_score_adj': hc.get('OomScoreAdj', 0), 'log_driver': (hc.get('LogConfig') or {}).get('Type', ''),
            'log_opts': (hc.get('LogConfig') or {}).get('Config') or {}, 'log_size': log_size,
            'tty': bool((info.get('Config') or {}).get('Tty')), 'error': st.get('Error', ''),
        })
        seen = cur.get('restart_seen')
        if seen is not None and restarts > seen:
            detail = (f'Docker restarted the container by itself (restart policy "{cur["restart_policy"]}"). '
                      f'Last exit code {cur["exit_code"]}' + (' — it had run out of memory.' if cur['oom_killed'] else '.'))
            rl = self.restart_loops.get(cur['id'])
            if rl and t - rl['last'] < self.LOOP_WINDOW:
                rl['count'] += restarts - seen
                rl['last'] = t
                self.store.run('UPDATE incidents SET ts=?, title=?, detail=? WHERE key=?',
                               (t, f'{cur["name"]} restarted {rl["count"]}× in {_human(t - rl["first"])} ({restarts} restarts so far)',
                                detail, rl['key']))
            else:
                key = f'restart:{cur["id"][:12]}:{restarts}'
                self.restart_loops[cur['id']] = {'key': key, 'first': t, 'last': t, 'count': restarts - seen}
                self.store.incident(t, 'restart', 'warning', f'{cur["name"]} restarted ({restarts} restart{"s" if restarts != 1 else ""} so far)',
                                    detail, source='docker', container=cur['name'], key=key)
            cur.setdefault('restart_times', []).append(t)
            del cur['restart_times'][:-200]
        cur['restart_seen'] = restarts
        if cur['oom_killed'] and cur['finished_at']:
            self.store.incident(_iso(cur['finished_at']) or t, 'oom', 'critical', f'{cur["name"]} was killed: out of memory',
                                'The container reached its memory limit and its main process was killed.', source='docker',
                                container=cur['name'], key=f'oomflag:{cur["id"][:12]}:{cur["finished_at"]}')

    def watch_events(self):
        since = now() - 120
        backoff = 2
        while True:
            if not self.docker.available():
                self.status['events'] = 'no Docker socket'
                time.sleep(30)
                continue
            try:
                self.status['events'] = 'ok'
                for ev in self.docker.events(since):
                    since = float(ev.get('time') or since)
                    backoff = 2
                    try:
                        self.on_event(ev)
                    except Exception:
                        log.exception('event')
            except Exception as exc:
                self.status['events'] = f'reconnecting: {exc}'[:160]
            time.sleep(backoff)
            backoff = min(60, backoff * 2)

    def on_event(self, ev):
        action = str(ev.get('Action') or ev.get('status') or '')
        actor = ev.get('Actor') or {}
        attrs = actor.get('Attributes') or {}
        cid = actor.get('ID') or ev.get('id') or ''
        name = attrs.get('name') or cid[:12]
        t = (ev.get('timeNano') or 0) / 1e9 or float(ev.get('time') or now())
        nano = ev.get('timeNano') or int(t * 1e9)
        if action.startswith('exec_') or action in ('attach', 'resize', 'top', 'archive-path', 'copy', 'export'):
            return
        if action in ('kill', 'stop'):
            self.stopping[cid] = t
            return
        if action == 'oom':
            self.store.incident(t, 'oom', 'critical', f'{name} hit its memory limit',
                                'Docker reported an out-of-memory event for this container: a process inside it was killed.',
                                source='docker', container=name, key=f'ev:{cid[:12]}:{nano}:oom')
        elif action == 'die':
            code = int(attrs.get('exitCode') or 0)
            deliberate = t - self.stopping.pop(cid, 0) < 60
            if deliberate:
                self.store.incident(t, 'stop', 'info', f'{name} was stopped', 'Stopped by Docker on request (a deploy, restart or docker compose down).',
                                    source='docker', container=name, key=f'ev:{cid[:12]}:{nano}:die')
            elif code == 0:
                self.store.incident(t, 'stop', 'info', f'{name} exited', 'The main process finished (exit 0).',
                                    source='docker', container=name, key=f'ev:{cid[:12]}:{nano}:die')
            else:
                self.on_crash(cid, name, code, t, nano)
        elif action.startswith('health_status'):
            state = action.split(':', 1)[1].strip() if ':' in action else ''
            if state == 'unhealthy':
                self.unhealthy.add(cid)
                self.store.incident(t, 'unhealthy', 'warning', f'{name} is unhealthy', 'Its health check failed several times in a row.',
                                    source='docker', container=name, key=f'ev:{cid[:12]}:{nano}:unhealthy')
            elif state == 'healthy' and cid in self.unhealthy:
                self.unhealthy.discard(cid)
                self.store.incident(t, 'recovered', 'info', f'{name} is healthy again', '', source='docker', container=name,
                                    key=f'ev:{cid[:12]}:{nano}:healthy')
        elif action == 'restart':
            self.store.incident(t, 'restart', 'info', f'{name} was restarted', 'Restarted on request (docker restart).',
                                source='docker', container=name, key=f'ev:{cid[:12]}:{nano}:restart')
        # any state change: re-inspect at the next poll
        with self.lock:
            if cid in self.containers:
                self.containers[cid]['inspected'] = 0

    LOOP_WINDOW = 900

    def last_lines(self, cid, n=6):
        """The container's last log lines (what it said just before it stopped), for the incident itself."""
        try:
            with self.lock:
                tty = (self.containers.get(cid) or {}).get('tty', False)
            out = []
            for x in self.docker.logs(cid, tail=n * 3, tty=tty):
                line = x['line'].rstrip()[:220]
                if not line.strip():
                    continue
                if out and out[-1][0] == line:
                    out[-1][1] += 1              # the same line again (a loop): once, with a count
                else:
                    out.append([line, 1])
            return [line + (f'   (×{k})' if k > 1 else '') for line, k in out[-n:]]
        except Exception:
            return []

    def on_crash(self, cid, name, code, t, nano):
        """A container's main process stopped with an error. The first one is an incident with its last log lines; the
        next ones within 15 minutes update that same incident ("keeps stopping: 14× in 13 min") instead of adding one
        row a minute to the timeline."""
        if code == 137:
            sev, why = 'critical', 'SIGKILL from outside the program — almost always the memory limit or the kernel OOM killer.'
        else:
            sev, why = 'warning', 'The main process exited by itself with an error.'
        lines = self.last_lines(cid)
        tail = ('\nLast lines before it stopped:\n' + '\n'.join(lines)) if lines else ''
        lp = self.loops.get((cid, code))
        if lp and t - lp['last'] < self.LOOP_WINDOW:
            lp['count'] += 1
            lp['last'] = t
            lp['lines'] = lines
            self.store.run('UPDATE incidents SET ts=?, severity=?, title=?, detail=? WHERE key=?',
                           (t, 'critical' if code == 137 or lp['count'] >= 5 else sev,
                            f'{name} keeps stopping (exit {code}): {lp["count"]}× in {_human(t - lp["first"])}',
                            (why + ' Docker starts it again each time. ' + tail)[:1500], lp['key']))
            return
        key = f'ev:{cid[:12]}:{nano}:die'
        self.loops[(cid, code)] = {'key': key, 'first': t, 'last': t, 'count': 1, 'name': name, 'code': code, 'lines': lines}
        self.store.incident(t, 'crash', sev, f'{name} stopped with an error (exit {code})' if code != 137 else f'{name} was killed (exit 137)',
                            why + tail, source='docker', container=name, key=key)

    def container_logs(self, ref, tail=200, since=0):
        with self.lock:
            match = [c for c in self.containers.values() if ref in (c['id'], c['id'][:12], c['name'], c.get('service'))]
        if not match:
            raise KeyError(ref)
        c = match[0]
        return {'container': c['name'], 'id': c['id'][:12], 'lines': self.docker.logs(c['id'], tail=max(10, min(int(tail), 2000)),
                                                                                       since=since, tty=c.get('tty', False))}

    # ───────── journal ─────────
    def journal_dir(self):
        for d in (f'{ROOT}/var/log/journal', f'{ROOT}/run/log/journal'):
            try:
                if os.path.isdir(d) and any(os.scandir(d)):
                    return d
            except OSError:
                continue
        return None

    def _journalctl(self, args, timeout=180):
        """Run journalctl and yield parsed JSON entries (streamed: a 7-day backfill never sits in memory)."""
        env = {**os.environ, 'TZ': 'UTC', 'SYSTEMD_COLORS': '0', 'SYSTEMD_PAGER': '', 'LANG': 'C.UTF-8'}
        proc = subprocess.Popen(['journalctl', '--no-pager', '--utc'] + args, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
        deadline = time.monotonic() + timeout
        try:
            for raw in proc.stdout:
                if time.monotonic() > deadline:
                    proc.kill()
                    break
                try:
                    yield json.loads(raw)
                except ValueError:
                    continue
        finally:
            try:
                proc.stdout.close()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

    def _stream(self, name, jdir, matches, backfill_days, handle, grep=None):
        cursor = self.store.get(f'cursor:{name}')
        args = ['-D', jdir, '-o', 'json', '--output-fields=MESSAGE,_COMM,SYSLOG_IDENTIFIER,_SYSTEMD_UNIT'] + matches
        args += ['--after-cursor', cursor] if cursor else ['--since', f'@{int(now() - backfill_days * 86400)}']
        if grep and self.grep_ok:
            args += ['-g', grep]
        last, n = None, 0
        for e in self._journalctl(args):
            last = e.get('__CURSOR') or last
            msg = e.get('MESSAGE')
            if isinstance(msg, list):
                msg = bytes(x for x in msg if isinstance(x, int) and 0 <= x < 256).decode('utf-8', 'replace')
            if not isinstance(msg, str):
                continue
            try:
                ts = int(e.get('__REALTIME_TIMESTAMP') or 0) / 1e6
            except ValueError:
                ts = now()
            handle(ts, msg, e)
            n += 1
        if last:
            self.store.put(f'cursor:{name}', last)
        return n

    def sample_journal(self):
        jdir = self.journal_dir()
        if not jdir:
            self.status['journal'] = 'no journal found under the host root (is the journal persistent?)'
            return
        if not hasattr(self, 'grep_ok'):
            try:
                v = subprocess.run(['journalctl', '--version'], capture_output=True, text=True, timeout=10).stdout
                self.grep_ok = '+PCRE2' in v
            except Exception as exc:
                self.status['journal'] = f'journalctl not available: {exc}'
                return
        try:
            k = self._stream('kernel', jdir, ['_TRANSPORT=kernel'], max(BACKFILL_DAYS, 7), self.on_kernel,
                             grep='Out of memory|oom-kill:|blocked for more than|segfault at')
            s = self._stream('ssh', jdir, ['_COMM=sshd', '_COMM=sshd-session'], min(BACKFILL_DAYS, 3), self.on_ssh,
                             grep='Accepted |Failed |Invalid user')
            e = self._stream('earlyoom', jdir, ['_SYSTEMD_UNIT=earlyoom.service'], max(BACKFILL_DAYS, 7), self.on_earlyoom,
                             grep='sending SIG')
            if now() - float(self.store.get('boots_at', 0) or 0) > 600:
                self.sample_boots(jdir)
                self.store.put('boots_at', now())
            self.sample_fail2ban()
            self.status['journal'] = f'ok ({jdir.replace(ROOT, "") or "/"})'
            return k, s, e
        except Exception as exc:
            log.exception('journal')
            self.status['journal'] = f'error: {exc}'[:200]

    def on_kernel(self, ts, msg, e):
        cid, task = oom_container(msg)
        if task:
            self.last_oom_ctx = (cid, task)
            return
        c = classify_kernel(msg)
        if not c:
            return
        kind, sev, title, detail, extra = c
        container = ''
        if kind == 'oom':
            cid, task = self.last_oom_ctx
            if cid and task and task == extra.get('process'):
                with self.lock:
                    container = (self.containers.get(cid) or {}).get('name') or cid[:12]
                title += f' in {container}'
            self.last_oom_ctx = (None, None)
        self.store.incident(ts, kind, sev, title, detail, source='kernel', container=container,
                            key=f'k:{kind}:{int(ts * 1000)}:{extra.get("pid", "")}')

    def on_earlyoom(self, ts, msg, e):
        c = classify_earlyoom(msg)
        if c:
            kind, sev, title, detail, extra = c
            self.store.incident(ts, kind, sev, title, detail, source='earlyoom', key=f'eo:{int(ts * 1000)}:{extra["pid"]}')

    def on_ssh(self, ts, msg, e):
        c = classify_ssh(msg)
        if c:
            kind, user, ip, method = c
            try:
                self.store.run('INSERT OR IGNORE INTO ssh (ts, kind, user, ip, method) VALUES (?,?,?,?,?)',
                               (ts, kind, (user or '')[:64], ip[:64], method))
            except sqlite3.Error:
                pass

    def sample_boots(self, jdir):
        env = {**os.environ, 'TZ': 'UTC', 'SYSTEMD_COLORS': '0'}
        try:
            out = subprocess.run(['journalctl', '-D', jdir, '--list-boots', '--no-pager', '--utc'], capture_output=True,
                                 text=True, timeout=60, env=env).stdout
        except Exception as exc:
            log.debug('list-boots: %s', exc)
            return
        boots = parse_boots(out)
        if not boots:
            return
        known = {r['id']: r for r in self.store.rows('SELECT * FROM boots')}
        for i, b in enumerate(boots):
            current = i == len(boots) - 1
            row = known.get(b['id'])
            clean = row['clean'] if row else None
            if not current and clean is None:
                msgs = [str(x.get('MESSAGE', '')) for x in
                        self._journalctl(['-D', jdir, '-b', b['id'], '-n', '60', '-o', 'json', '--output-fields=MESSAGE'], timeout=60)]
                clean = 1 if any(any(mark in m for mark in CLEAN_SHUTDOWN) for m in msgs) else 0
            self.store.run('INSERT INTO boots (id, idx, first, last, clean) VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                           'idx=excluded.idx, first=excluded.first, last=excluded.last, clean=excluded.clean',
                           (b['id'], b['idx'], b['first'], b['last'], None if current else clean))
            if current or i + 1 >= len(boots):
                continue
            nxt = boots[i + 1]
            down = max(0, nxt['first'] - b['last'])
            if clean == 0:
                self.store.incident(b['last'], 'crash', 'critical', 'Server went down without shutting down',
                                    f'The last sign of life was at this time (journal), then nothing until it started again '
                                    f'{_human(down)} later. A freeze from running out of memory, a forced reset or a power loss.',
                                    source='journal', key=f'boot-crash:{b["id"]}')
            else:
                self.store.incident(b['last'], 'reboot', 'info', 'Server rebooted (clean shutdown)',
                                    f'Back up {_human(down)} later.', source='journal', key=f'boot-clean:{b["id"]}')

    def sample_fail2ban(self):
        path = f'{ROOT}/var/log/fail2ban.log'
        try:
            size = os.path.getsize(path)
            with open(path, 'rb') as fh:
                fh.seek(max(0, size - 512 * 1024))
                text = fh.read().decode('utf-8', 'replace')
        except OSError:
            return
        rows = [(b['ts'], b['action'], b['jail'], b['ip'], 'fail2ban') for b in parse_f2b(text)]
        try:
            self.store.many('INSERT OR IGNORE INTO ssh (ts, kind, user, ip, method) VALUES (?,?,?,?,?)', rows)
        except sqlite3.Error:
            pass

    # ───────── probes ─────────
    def sample_probes(self):
        for item in [x.strip() for x in PROBES.split(',') if x.strip()]:
            name, _, url = item.partition('=')
            if not url:
                name, url = urllib.parse.urlparse(item).hostname or item, item
            t0 = time.monotonic()
            code, err = 0, ''
            try:
                req = urllib.request.Request(url, headers={'User-Agent': f'taptap-hostmon/{VERSION}'})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    resp.read(65536)
                    code = resp.status
            except urllib.error.HTTPError as exc:
                code = exc.code
            except Exception as exc:
                err = str(exc)[:160]
            ms = round((time.monotonic() - t0) * 1000, 1)
            ok = 1 if code and code < 500 else 0
            t = now()
            with self.lock:
                prev = self.probes.get(name) or {}
                fails = 0 if ok else int(prev.get('fails', 0)) + 1
                self.probes[name] = {'name': name, 'url': url, 'ms': ms, 'code': code, 'ok': bool(ok), 'error': err, 't': t, 'fails': fails}
                self.probe_live[name].append({'t': round(t, 1), 'ms': ms, 'ok': ok})
                self.acc_probe[name].add(ms=ms, ok=ok, code=code)
            if fails == 2:
                self.store.incident(t, 'down', 'critical', f'{name} is not answering', err or f'HTTP {code}', source='probe',
                                    key=f'probe-down:{name}:{int(t)}')
            if prev.get('fails', 0) >= 2 and ok:
                self.store.incident(t, 'recovered', 'info', f'{name} answers again', f'{ms:.0f} ms', source='probe',
                                    key=f'probe-up:{name}:{int(t)}')

    # ───────── alerts ─────────
    def alerts(self):
        t = now()
        out = []
        h = self.host or {}
        mem = h.get('mem') or {}
        MB = 1024 * 1024

        def add(key, severity, title, detail=''):
            since = self.alert_since.setdefault(key, t)
            out.append({'key': key, 'severity': severity, 'title': title, 'detail': detail, 'since': since})

        if mem:
            pct = mem.get('used_pct', 0)
            if pct >= MEM_CRIT:
                add('mem', 'critical', f'Memory at {pct:.0f}%', f'{_mb(mem["available"])} available of {_mb(mem["total"])}.')
            elif pct >= MEM_WARN:
                add('mem', 'warning', f'Memory at {pct:.0f}%', f'{_mb(mem["available"])} available of {_mb(mem["total"])}.')
            if not mem.get('swap_total'):
                add('noswap', 'warning', 'No swap configured',
                    'Without swap a memory spike freezes the server instead of slowing it down. See the checklist.')
            elif mem.get('swap_used', 0) >= SWAP_WARN_MB * MB:
                add('swap', 'warning', f'Swap in use: {_mb(mem["swap_used"])}',
                    'The server ran short of memory and moved some of it to disk. Find what grew in Memory by container.')
        for d in h.get('disks') or []:
            if d['used_pct'] >= DISK_CRIT:
                add(f'disk:{d["mount"]}', 'critical', f'Disk {d["mount"]} {d["used_pct"]:.0f}% full', f'{_mb(d["free"])} free.')
            elif d['used_pct'] >= DISK_WARN:
                add(f'disk:{d["mount"]}', 'warning', f'Disk {d["mount"]} {d["used_pct"]:.0f}% full', f'{_mb(d["free"])} free.')
        cores = self.static.get('cores') or 1
        load = (h.get('load') or [0])[0]
        if load >= cores * 2:
            add('load', 'warning', f'Load {load:.1f} on {cores} core{"s" if cores != 1 else ""}', 'More work is waiting than the CPUs can do.')
        psi = (((h.get('pressure') or {}).get('memory') or {}).get('some') or {}).get('avg60')
        if psi is not None and psi >= 10:
            add('psi', 'warning', f'Memory pressure {psi:.0f}%', 'Processes are waiting for memory a noticeable part of the time.')
        recent_oom = [x for x in self.oom_times if t - x < 1800]
        if recent_oom:
            add('oom', 'critical', f'{len(recent_oom)} OOM kill{"s" if len(recent_oom) != 1 else ""} in the last 30 min',
                'The kernel killed processes because memory ran out. See Incidents.')
        with self.lock:
            ctrs = list(self.containers.values())
            probes = list(self.probes.values())
        looping = {lp['name'] for lp in self.loops.values() if lp['count'] >= 3 and t - lp['last'] <= self.LOOP_WINDOW}
        for c in ctrs:
            name = c.get('name', '')
            if c.get('health') == 'unhealthy':
                add(f'unhealthy:{name}', 'warning', f'{name} is unhealthy', c.get('health_output', '')[:200])
            if c.get('restarting'):
                add(f'restarting:{name}', 'critical', f'{name} keeps restarting', f'{c.get("restart_count", 0)} restarts so far.')
            elif c.get('state') == 'exited' and c.get('exit_code') not in (0, None) and c.get('restart_policy') in ('always', 'unless-stopped'):
                add(f'exited:{name}', 'critical', f'{name} is down (exit {c.get("exit_code")})', c.get('error', '')[:200])
            if c.get('oom_killed') and (_iso(c.get('finished_at')) or 0) > t - 6 * 3600:
                add(f'oomflag:{name}', 'critical', f'{name} was killed for memory', 'It reached its memory limit.')
            rs = [x for x in c.get('restart_times', []) if t - x < 1800]
            if rs and not c.get('restarting') and name not in looping:
                add(f'restarts:{name}', 'warning', f'{name} restarted {len(rs)}× in 30 min', '')
            # judged on what the container holds itself: the file cache it gives back on demand is not a danger
            cm = c.get('metrics') or {}
            held_pct = cm.get('mem_held_pct', cm.get('mem_pct'))
            if c.get('state') == 'running' and held_pct is not None and held_pct >= 90:
                cache = cm.get('mem_cache') or 0
                cache_note = f' (+ {_mb(cache)} file cache, given back when needed)' if cache >= 16 * 1024 * 1024 else ''
                add(f'ctrmem:{name}', 'warning', f'{name} at {held_pct:.0f}% of its memory limit',
                    f'{_mb(cm.get("mem_held", cm.get("mem")))} of {_mb(cm.get("mem_limit"))}{cache_note}.')
        for (cid, code), lp in list(self.loops.items()):
            if t - lp['last'] > self.LOOP_WINDOW:
                if t - lp['last'] > 6 * 3600:
                    self.loops.pop((cid, code), None)
                continue
            if lp['count'] >= 3:
                add(f'loop:{lp["name"]}', 'critical' if code == 137 else 'warning',
                    f'{lp["name"]} keeps stopping (exit {code}): {lp["count"]}× in {_human(lp["last"] - lp["first"])}',
                    ('Last line: ' + lp['lines'][-1]) if lp.get('lines') else 'See its logs (Docker tab).')
        for p in probes:
            if p.get('fails', 0) >= 2:
                add(f'probe:{p["name"]}', 'critical', f'{p["name"]} is not answering', p.get('error') or f'HTTP {p.get("code")}')
            elif p.get('ok') and p.get('ms', 0) >= PROBE_SLOW_MS:
                add(f'probeslow:{p["name"]}', 'warning', f'{p["name"]} is slow ({p["ms"] / 1000:.1f} s)', '')
        hung = self.store.rows("SELECT COUNT(*) AS n FROM incidents WHERE kind='hung' AND ts > ?", (t - 1800,))
        if hung and hung[0]['n']:
            add('hung', 'warning', 'The server stalled in the last 30 min', 'The kernel reported processes stuck for minutes.')
        active = {a['key'] for a in out}
        for k in [k for k in self.alert_since if k not in active]:
            self.alert_since.pop(k, None)
        order = {'critical': 0, 'warning': 1, 'info': 2}
        out.sort(key=lambda a: (order.get(a['severity'], 3), a['since']))
        return out

    # ───────── server checklist ─────────
    def checks(self):
        h = self.host or {}
        mem = h.get('mem') or {}
        names = {p['name'] for p in processes().values()}
        ssh = ssh_settings()
        with self.lock:
            ctrs = list(self.containers.values())
        running = [c for c in ctrs if c.get('state') == 'running']
        docker_ok = self.status.get('docker') == 'ok'
        no_limit = [c['name'] for c in running if not c.get('mem_limit_cfg')]
        no_rotate = [c['name'] for c in running if c.get('log_driver') == 'json-file' and not (c.get('log_opts') or {}).get('max-size')]
        ufw = _read(f'{ROOT}/etc/ufw/ufw.conf')
        auto = _read(f'{ROOT}/etc/apt/apt.conf.d/20auto-upgrades')
        out = [
            _check('swap', 'Swap', bool(mem.get('swap_total')), f'{_mb(mem.get("swap_total", 0))} (swappiness {h.get("swappiness", "?")})'
                   if mem.get('swap_total') else 'none — a memory spike freezes the server',
                   'fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && '
                   "echo '/swapfile none swap sw 0 0' >> /etc/fstab"),
            _check('earlyoom', 'earlyoom', 'earlyoom' in names, 'running' if 'earlyoom' in names else 'not running',
                   'apt install -y earlyoom && systemctl enable --now earlyoom'),
            _check('fail2ban', 'fail2ban', any(n.startswith('fail2ban') for n in names),
                   'running' if any(n.startswith('fail2ban') for n in names) else 'not running',
                   'apt install -y fail2ban && systemctl enable --now fail2ban'),
            _check('f2b_grow', 'fail2ban: longer bans for repeat attackers', f2b_escalates() if any(n.startswith('fail2ban') for n in names) else False,
                   'each ban grows, up to 4 weeks' if f2b_escalates() else 'every ban is short — the same bots come straight back',
                   F2B_GROW_FIX),
            _check('ssh_password', 'SSH password logins', ssh['password_auth'] == 'no',
                   'off — keys only' if ssh['password_auth'] == 'no' else 'allowed (brute-force target)',
                   "Add your key to ~/.ssh/authorized_keys, test it, then set 'PasswordAuthentication no' in "
                   '/etc/ssh/sshd_config.d/10-taptap.conf and run: systemctl reload ssh'),
            _check('ssh_root', 'SSH root login', ssh['root_login'] in ('no', 'prohibit-password', 'without-password', 'forced-commands-only'),
                   {'yes': 'root may log in with a password'}.get(ssh['root_login'], ssh['root_login']),
                   "Set 'PermitRootLogin prohibit-password' (keys only) and run: systemctl reload ssh"),
            _check('ufw', 'Firewall (ufw)', bool(re.search(r'^ENABLED=yes', ufw, re.M)),
                   'enabled' if re.search(r'^ENABLED=yes', ufw, re.M) else ('installed, off' if ufw else 'not installed'),
                   'ufw allow OpenSSH && ufw allow 80,443/tcp && ufw enable'),
            _check('limits', 'Container memory limits', (not no_limit) if docker_ok else None,
                   'every running container has one' if not no_limit else 'missing: ' + ', '.join(no_limit[:6]),
                   'Set mem_limit for each service in docker-compose.yml, then docker compose up -d'),
            _check('logs', 'Container log rotation', (not no_rotate) if docker_ok else None,
                   'every container rotates its logs' if not no_rotate else 'unbounded: ' + ', '.join(no_rotate[:6]),
                   'Add the logging: max-size / max-file options to each service, then docker compose up -d'),
            _check('journal', 'Persistent system journal', os.path.isdir(f'{ROOT}/var/log/journal'),
                   'kept across reboots' if os.path.isdir(f'{ROOT}/var/log/journal') else 'lost at every reboot (crash causes vanish)',
                   'mkdir -p /var/log/journal && systemctl restart systemd-journald'),
            _check('updates', 'Automatic security updates', 'Unattended-Upgrade "1"' in auto,
                   'on' if 'Unattended-Upgrade "1"' in auto else 'off',
                   'apt install -y unattended-upgrades && dpkg-reconfigure -plow unattended-upgrades'),
            _check('reboot', 'Reboot pending', not os.path.exists(f'{ROOT}/run/reboot-required'),
                   'no' if not os.path.exists(f'{ROOT}/run/reboot-required') else 'yes — updates wait for a reboot',
                   'Reboot at a quiet hour: systemctl reboot'),
        ]
        return out

    # ───────── read API ─────────
    def container_list(self):
        with self.lock:
            ctrs = [dict(c) for c in self.containers.values()]
            spark = {cid: list(d) for cid, d in self.ctr_live.items()}
        out = []
        for c in ctrs:
            opts = c.get('log_opts') or {}
            out.append({
                'id': c['id'][:12], 'name': c.get('name', ''), 'service': c.get('service', ''), 'project': c.get('project', ''),
                'image': c.get('image', ''), 'state': c.get('state', ''), 'status_text': c.get('status_text', ''),
                'health': c.get('health', ''), 'health_output': c.get('health_output', ''),
                'restart_count': c.get('restart_count', 0), 'restart_policy': c.get('restart_policy', ''),
                'oom_killed': c.get('oom_killed', False), 'exit_code': c.get('exit_code'), 'restarting': c.get('restarting', False),
                'started_at': _iso(c.get('started_at')), 'finished_at': _iso(c.get('finished_at')),
                'mem_limit': c.get('mem_limit_cfg', 0), 'oom_score_adj': c.get('oom_score_adj', 0),
                'log_size': c.get('log_size', 0), 'log_rotated': c.get('log_driver') != 'json-file' or bool(opts.get('max-size')),
                'log_max': opts.get('max-size', ''), 'metrics': {k: v for k, v in (c.get('metrics') or {}).items()},
                'spark': spark.get(c['id'], []), 'restarts_30m': len([x for x in c.get('restart_times', []) if now() - x < 1800]),
            })
        order = ['web', 'worker', 'live', 'vouchers', 'db', 'redis', 'monitor', 'backup', 'tunnel', 'turn']
        out.sort(key=lambda c: (order.index(c['service']) if c['service'] in order else 99, c['name']))
        return out

    def overview(self):
        t = now()
        with self.lock:
            host = dict(self.host)
            live = list(self.live)
            probes = {k: {**v, 'spark': list(self.probe_live.get(k, []))} for k, v in self.probes.items()}
            top = [dict(p) for p in self.top[:18]]
        last_crash = self.store.rows("SELECT ts, title FROM incidents WHERE kind='crash' AND source='journal' ORDER BY ts DESC LIMIT 1")
        counts = {r['kind']: r['n'] for r in self.store.rows(
            'SELECT kind, COUNT(*) AS n FROM incidents WHERE ts > ? GROUP BY kind', (t - 86400,))}
        boots = self.store.rows('SELECT COUNT(*) AS n FROM boots')
        return {
            'ok': True, 't': t, 'static': self.static, 'host': host, 'live': live, 'containers': self.container_list(),
            'probes': probes, 'alerts': self.alerts(), 'top': top, 'status': dict(self.status),
            'last_crash': last_crash[0] if last_crash else None, 'incidents_24h': counts,
            'oom_24h': counts.get('oom', 0) + counts.get('earlyoom', 0), 'boots_known': boots[0]['n'] if boots else 0,
            'docker_df': self.df, 'agent_uptime': t - self.started,
            'thresholds': {'mem_warn': MEM_WARN, 'mem_crit': MEM_CRIT, 'disk_warn': DISK_WARN, 'disk_crit': DISK_CRIT,
                           'swap_mb': SWAP_WARN_MB, 'probe_slow_ms': PROBE_SLOW_MS},
        }

    RANGES = {'1h': (3600, 60), '6h': (21600, 120), '24h': (86400, 300), '7d': (7 * 86400, 1800), '14d': (14 * 86400, 3600),
              '30d': (30 * 86400, 7200)}

    def history(self, rng='24h'):
        span, bucket = self.RANGES.get(rng, self.RANGES['24h'])
        t = now()
        start = int((t - span) // bucket) * bucket
        end = int(t // bucket) * bucket
        slots = list(range(start, end + 1, bucket))
        index = {s: i for i, s in enumerate(slots)}
        n = len(slots)
        host_cols = ['cpu', 'cpu_max', 'iowait', 'mem', 'mem_max', 'mem_total', 'cache', 'swap', 'load1', 'rx', 'tx', 'dr',
                     'dw', 'disk_pct', 'psi_mem', 'oom', 'swin', 'swout']
        host = {c: [None] * n for c in host_cols}
        for r in self.store.rows(
                'SELECT (ts / ?) * ? AS b, AVG(cpu) AS cpu, MAX(cpu_max) AS cpu_max, AVG(iowait) AS iowait, AVG(mem_used) AS mem, '
                'MAX(mem_max) AS mem_max, MAX(mem_total) AS mem_total, AVG(cache) AS cache, AVG(swap_used) AS swap, '
                'AVG(load1) AS load1, AVG(net_rx) AS rx, AVG(net_tx) AS tx, AVG(disk_r) AS dr, AVG(disk_w) AS dw, '
                'AVG(disk_pct) AS disk_pct, AVG(psi_mem) AS psi_mem, SUM(oom_kills) AS oom, AVG(swap_in) AS swin, '
                'AVG(swap_out) AS swout FROM host_min WHERE ts >= ? GROUP BY b ORDER BY b', (bucket, bucket, start)):
            i = index.get(int(r['b']))
            if i is None:
                continue
            for c in host_cols:
                v = r[c]
                host[c][i] = None if v is None else (round(v, 2) if isinstance(v, float) else v)
        ctr = {}
        for r in self.store.rows(
                'SELECT (ts / ?) * ? AS b, name, AVG(mem) AS mem, MAX(mem_max) AS mem_max, MAX(mem_limit) AS mem_limit, '
                'AVG(cpu) AS cpu, AVG(net_rx) AS rx, AVG(net_tx) AS tx FROM ctr_min WHERE ts >= ? GROUP BY b, name ORDER BY b',
                (bucket, bucket, start)):
            i = index.get(int(r['b']))
            if i is None:
                continue
            d = ctr.setdefault(r['name'], {k: [None] * n for k in ('mem', 'mem_max', 'cpu', 'rx', 'tx')})
            d['limit'] = r['mem_limit'] or d.get('limit') or 0
            for k in ('mem', 'mem_max', 'cpu', 'rx', 'tx'):
                d[k][i] = None if r[k] is None else round(r[k], 2)
        prb = {}
        for r in self.store.rows('SELECT (ts / ?) * ? AS b, name, AVG(ms) AS ms, MAX(ms_max) AS ms_max, AVG(ok) AS ok '
                                 'FROM probe_min WHERE ts >= ? GROUP BY b, name ORDER BY b', (bucket, bucket, start)):
            i = index.get(int(r['b']))
            if i is None:
                continue
            d = prb.setdefault(r['name'], {k: [None] * n for k in ('ms', 'ms_max', 'ok')})
            for k in ('ms', 'ms_max', 'ok'):
                d[k][i] = None if r[k] is None else round(r[k], 3)
        marks = self.store.rows("SELECT ts, kind, severity, title, container FROM incidents WHERE ts >= ? AND "
                                "kind IN ('oom','earlyoom','crash','reboot','hung','down','restart') ORDER BY ts", (start,))
        return {'range': rng, 'bucket': bucket, 't': slots, 'host': host, 'containers': ctr, 'probes': prb, 'marks': marks,
                'cores': self.static.get('cores'), 'ranges': list(self.RANGES)}

    def incidents(self, days=7, kind=''):
        t = now()
        since = t - max(1, min(float(days), 90)) * 86400
        rows = self.store.rows('SELECT ts, kind, severity, title, detail, source, container FROM incidents WHERE ts >= ? '
                               'ORDER BY ts DESC LIMIT 800', (since,))
        # SSH attacks: one entry per day that had busy hours (MONITOR_SSH_SPIKE failed logins in an hour), not one
        # per hour — an internet-facing server is probed all day and the timeline is about what is unusual.
        spike = _env_float('MONITOR_SSH_SPIKE', 60)
        days = collections.OrderedDict()
        for r in self.store.rows("SELECT CAST(ts / 3600 AS INTEGER) * 3600 AS h, COUNT(*) AS n FROM ssh WHERE kind IN ('fail','invalid') "
                                 "AND ts >= ? GROUP BY h HAVING n >= ? ORDER BY h", (since, spike)):
            d = days.setdefault(int(r['h'] // 86400), {'hours': 0, 'n': 0, 'worst': r, 'first': r['h'], 'last': r['h']})
            d['hours'] += 1
            d['n'] += r['n']
            d['last'] = r['h']
            if r['n'] > d['worst']['n']:
                d['worst'] = r
        for key, d in days.items():
            top = self.store.rows("SELECT ip, COUNT(*) AS n FROM ssh WHERE kind IN ('fail','invalid') AND ts >= ? AND ts < ? "
                                  "GROUP BY ip ORDER BY n DESC LIMIT 1", (d['first'], d['last'] + 3600))
            ips = self.store.rows("SELECT COUNT(DISTINCT ip) AS n FROM ssh WHERE kind IN ('fail','invalid') AND ts >= ? AND ts < ?",
                                  (d['first'], d['last'] + 3600))
            w = d['worst']
            rows.append({'ts': w['h'] + 1800, 'kind': 'ssh', 'severity': 'warning' if w['n'] >= spike * 4 else 'info',
                         'title': f'SSH attack: {d["n"]:,} failed logins in {d["hours"]} busy hour{"s" if d["hours"] != 1 else ""}',
                         'detail': (f'Busiest hour {w["n"]:,} attempts; {ips[0]["n"] if ips else "?"} addresses' +
                                    (f', most from {top[0]["ip"]} ({top[0]["n"]:,}×).' if top else '.')),
                         'source': 'sshd', 'container': ''})
        # bans: one incident per address per day — an address that comes back after every ban says so
        grow = f2b_escalates()
        groups = collections.OrderedDict()
        for r in self.store.rows("SELECT ts, user AS jail, ip FROM ssh WHERE kind='ban' AND ts >= ? ORDER BY ts", (since,)):
            groups.setdefault((r['ip'], int(r['ts'] // 86400)), []).append(r)
        for (ip, _day), bans in groups.items():
            last, n = bans[-1], len(bans)
            if n == 1:
                rows.append({'ts': last['ts'], 'kind': 'ban', 'severity': 'info', 'title': f'fail2ban banned {ip}',
                             'detail': f'Jail {last["jail"]}.', 'source': 'fail2ban', 'container': ''})
                continue
            times = ', '.join(time.strftime('%H:%M', time.gmtime(b['ts'])) for b in bans[-6:])
            rows.append({'ts': last['ts'], 'kind': 'ban', 'severity': 'warning' if n >= 3 else 'info',
                         'title': f'fail2ban banned {ip} {n}× — it keeps coming back',
                         'detail': (f'Jail {last["jail"]}. Bans at {times} (UTC). ' +
                                    ('Each ban is longer than the last.' if grow else
                                     'Each ban ends after the same short time, so it simply waits and tries again: make bans grow '
                                     '(Overview › Server checklist) or block it for good: ufw insert 1 deny from ' + ip)),
                         'source': 'fail2ban', 'container': '', 'ip': ip, 'count': n})
        if kind:
            rows = [r for r in rows if r['kind'] in kind.split(',')]
        rows.sort(key=lambda r: r['ts'], reverse=True)
        per_day = collections.defaultdict(collections.Counter)
        for r in rows:
            per_day[time.strftime('%Y-%m-%d', time.gmtime(r['ts']))][r['kind']] += 1
        kinds = collections.Counter(r['kind'] for r in rows)
        return {'days': days, 'items': rows[:600], 'kinds': dict(kinds),
                'per_day': {d: dict(c) for d, c in sorted(per_day.items())}, 'journal': self.status.get('journal')}

    def security(self, hours=24):
        t = now()
        hours = int(max(1, min(float(hours), 24 * 14)))
        since = t - hours * 3600
        start = int(since // 3600) * 3600
        slots = list(range(start, int(t // 3600) * 3600 + 1, 3600))
        idx = {s: i for i, s in enumerate(slots)}
        series = {k: [0] * len(slots) for k in ('fail', 'invalid', 'ok', 'ban')}
        for r in self.store.rows('SELECT CAST(ts / 3600 AS INTEGER) * 3600 AS h, kind, COUNT(*) AS n FROM ssh WHERE ts >= ? '
                                 'GROUP BY h, kind', (start,)):
            i = idx.get(int(r['h']))
            if i is not None and r['kind'] in series:
                series[r['kind']][i] = r['n']
        banned = {r['ip']: r['action'] for r in self.store.rows(
            "SELECT ip, kind AS action FROM ssh WHERE kind IN ('ban','unban') AND ts >= ? ORDER BY ts", (t - 7 * 86400,))}
        ips = self.store.rows("SELECT ip, COUNT(*) AS n, SUM(kind='invalid') AS invalid, MIN(ts) AS first, MAX(ts) AS last, "
                              "COUNT(DISTINCT user) AS users FROM ssh WHERE kind IN ('fail','invalid') AND ts >= ? "
                              "GROUP BY ip ORDER BY n DESC LIMIT 15", (since,))
        times = {r['ip']: r['n'] for r in self.store.rows(
            "SELECT ip, COUNT(*) AS n FROM ssh WHERE kind='ban' AND ts >= ? GROUP BY ip", (t - 7 * 86400,))}
        for r in ips:
            r['banned'] = banned.get(r['ip']) == 'ban'
            r['bans'] = times.get(r['ip'], 0)
        users = self.store.rows("SELECT user, COUNT(*) AS n FROM ssh WHERE kind IN ('fail','invalid') AND ts >= ? "
                                "GROUP BY user ORDER BY n DESC LIMIT 12", (since,))
        logins = self.store.rows("SELECT ts, user, ip, method FROM ssh WHERE kind='ok' AND ts >= ? ORDER BY ts DESC LIMIT 60",
                                 (t - 14 * 86400,))
        tot = {r['kind']: r['n'] for r in self.store.rows('SELECT kind, COUNT(*) AS n FROM ssh WHERE ts >= ? GROUP BY kind', (since,))}
        uniq = self.store.rows("SELECT COUNT(DISTINCT ip) AS n FROM ssh WHERE kind IN ('fail','invalid') AND ts >= ?", (since,))
        return {'hours': hours, 't': slots, 'series': series, 'top_ips': ips, 'top_users': users, 'logins': logins,
                'rhythm': login_rhythm(list(reversed(logins))), 'totals': {**tot, 'unique_ips': uniq[0]['n'] if uniq else 0},
                'ssh_settings': ssh_settings(), 'bans_grow': f2b_escalates(), 'journal': self.status.get('journal')}


def login_rhythm(logins, period=3600, slack=300, min_run=4):
    """Runs of SSH logins that came back at a steady interval (about every hour) — a script or a client reconnecting
    by itself, worth knowing about. ``logins`` oldest first."""
    runs, cur = [], []
    for row in logins:
        if cur and abs((row['ts'] - cur[-1]['ts']) - period) <= slack and row['user'] == cur[-1]['user']:
            cur.append(row)
            continue
        if len(cur) >= min_run:
            runs.append(cur)
        cur = [row]
    if len(cur) >= min_run:
        runs.append(cur)
    return [{'start': r[0]['ts'], 'end': r[-1]['ts'], 'count': len(r), 'user': r[0]['user'],
             'ips': sorted({x['ip'] for x in r}), 'minute': time.strftime('%M', time.gmtime(r[0]['ts']))} for r in runs]


# ─────────────────────────────────────────── HTTP API ───────────────────────────────────────────

def make_handler(mon):
    import hmac

    class Handler(BaseHTTPRequestHandler):
        server_version = f'taptap-hostmon/{VERSION}'

        def log_message(self, fmt, *args):          # quiet: the web app polls every few seconds
            log.debug('%s %s', self.address_string(), fmt % args)

        def _send(self, code, payload):
            body = json.dumps(payload, default=str, separators=(',', ':')).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            url = urllib.parse.urlparse(self.path)
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            if url.path == '/health':
                return self._send(200, {'ok': True, 'version': VERSION})
            if TOKEN:
                given = (self.headers.get('Authorization') or '').removeprefix('Bearer ').strip()
                if not hmac.compare_digest(given.encode(), TOKEN.encode()):
                    return self._send(401, {'ok': False, 'error': 'token required'})
            try:
                if url.path == '/v1/overview':
                    return self._send(200, mon.overview())
                if url.path == '/v1/history':
                    return self._send(200, mon.history(q.get('range', '24h')))
                if url.path == '/v1/incidents':
                    return self._send(200, mon.incidents(q.get('days', 7), q.get('kind', '')))
                if url.path == '/v1/security':
                    return self._send(200, mon.security(q.get('hours', 24)))
                if url.path == '/v1/alerts':
                    return self._send(200, {'alerts': mon.alerts(), 'hostname': mon.static.get('hostname'), 't': now()})
                if url.path == '/v1/hostfiles':
                    return self._send(200, {'files': host_files()})
                if url.path == '/v1/checks':
                    return self._send(200, {'checks': mon.checks()})
                if url.path == '/v1/processes':
                    with mon.lock:
                        return self._send(200, {'processes': [dict(p) for p in mon.top]})
                if url.path == '/v1/logs':
                    try:
                        return self._send(200, mon.container_logs(q.get('container', ''), int(q.get('tail', 200) or 200),
                                                                  int(float(q.get('since', 0) or 0))))
                    except KeyError:
                        return self._send(404, {'ok': False, 'error': 'no such container'})
                return self._send(404, {'ok': False, 'error': 'not found'})
            except Exception as exc:
                log.exception('GET %s', url.path)
                return self._send(500, {'ok': False, 'error': str(exc)[:300]})

    return Handler


def every(seconds, fn, name):
    def run():
        nxt = time.monotonic()
        while True:
            try:
                fn()
            except Exception:
                log.exception('%s failed', name)
            nxt += seconds
            time.sleep(max(0.2, nxt - time.monotonic()))
            if time.monotonic() - nxt > seconds * 3:      # fell far behind (host frozen): start afresh
                nxt = time.monotonic()
    th = threading.Thread(target=run, name=name, daemon=True)
    th.start()
    return th


def main():
    logging.basicConfig(level=os.getenv('MONITOR_LOG_LEVEL', 'INFO'), format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    store = Store(os.path.join(DATA_DIR, 'hostmon.sqlite3'))
    mon = Monitor(store)
    log.info('TapTap host monitor %s — host %s, %s cores, %s; token %s', VERSION, mon.static['hostname'], mon.static['cores'],
             mon.static['os'] or 'unknown OS', 'required' if TOKEN else 'not set (internal network only)')
    every(SAMPLE_SECONDS, mon.sample_host, 'host')
    every(DOCKER_SECONDS, mon.sample_docker, 'docker')
    threading.Thread(target=mon.watch_events, name='events', daemon=True).start()
    every(JOURNAL_SECONDS, mon.sample_journal, 'journal')
    if PROBES.strip():
        every(PROBE_SECONDS, mon.sample_probes, 'probes')
    host, _, port = LISTEN.rpartition(':')
    srv = ThreadingHTTPServer((host or '0.0.0.0', int(port)), make_handler(mon))
    srv.daemon_threads = True
    log.info('listening on %s', LISTEN)
    srv.serve_forever()


if __name__ == '__main__':
    main()
