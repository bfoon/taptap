/* Platform › Server — live monitor of the Debian host and its Docker containers.
   Data: /platform/server/api/<kind>/ (relayed from the host monitor agent, tools/hostmon/agent.py).
   Charts: small SVG gauges and sparklines drawn here; history with Chart.js (static/vendor/chart.umd.min.js).
   Every name that comes from the server (containers, processes, log lines, IPs) is inserted as text, never HTML. */
(function () {
  'use strict';
  var root = document.getElementById('srv');
  if (!root) return;
  var API = root.getAttribute('data-api'), RESET = root.getAttribute('data-reset'), CSRF = root.getAttribute('data-csrf');
  var css = getComputedStyle(root);
  function v(name) { return css.getPropertyValue(name).trim(); }
  var C = {
    s: ['--s1', '--s2', '--s3', '--s4', '--s5', '--s6', '--s7', '--s8'].map(v), other: v('--s-other'),
    good: v('--good'), warn: v('--warn'), crit: v('--crit'), ink: v('--ink'), ink2: v('--ink2'), ink3: v('--ink3'),
    grid: v('--grid'), axis: v('--axis'), track: v('--track')
  };
  // Colour follows the container (its compose service), never its rank: a container that stops keeps nobody's colour.
  var SERVICE_SLOT = { web: 0, worker: 1, live: 2, vouchers: 3, db: 4, redis: 5, monitor: 6, tunnel: 7 };
  var SERVICE_ORDER = ['web', 'worker', 'live', 'vouchers', 'db', 'redis', 'monitor', 'tunnel'];
  function colorOf(key) { return key in SERVICE_SLOT ? C.s[SERVICE_SLOT[key]] : C.other; }
  var LEVEL = {
    good: { icon: 'bi-check-circle-fill', label: 'Normal', color: C.good },
    warn: { icon: 'bi-exclamation-triangle-fill', label: 'High', color: C.warn },
    crit: { icon: 'bi-exclamation-octagon-fill', label: 'Critical', color: C.crit }
  };

  // ───────────────────────── helpers ─────────────────────────
  function $(sel, r) { return (r || document).querySelector(sel); }
  function $$(sel, r) { return Array.prototype.slice.call((r || document).querySelectorAll(sel)); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function icon(name, cls) { var i = el('i', 'bi ' + name + (cls ? ' ' + cls : '')); i.setAttribute('aria-hidden', 'true'); return i; }
  function clear(n) { while (n && n.firstChild) n.removeChild(n.firstChild); return n; }
  function add(parent) { for (var i = 1; i < arguments.length; i++) { var k = arguments[i]; if (k !== null && k !== undefined) parent.appendChild(typeof k === 'string' ? document.createTextNode(k) : k); } return parent; }
  function svgEl(tag, attrs) { var e = document.createElementNS('http://www.w3.org/2000/svg', tag); for (var k in attrs || {}) e.setAttribute(k, attrs[k]); return e; }
  function bytes(b, d) {
    b = Number(b) || 0;
    var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
    while (Math.abs(b) >= 1024 && i < u.length - 1) { b /= 1024; i++; }
    return (i >= 3 ? b.toFixed(d === undefined ? 1 : d) : Math.round(b)) + ' ' + u[i];
  }
  function rate(b) { return bytes(b) + '/s'; }
  function pct(x, d) { return (x === null || x === undefined) ? '–' : Number(x).toFixed(d || 0) + '%'; }
  function dur(s) {
    s = Math.max(0, Math.round(Number(s) || 0));
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return d + ' d ' + h + ' h';
    if (h) return h + ' h ' + m + ' min';
    if (m) return m + ' min';
    return s + ' s';
  }
  function ago(ts) { if (!ts) return '–'; var s = Date.now() / 1000 - ts; return s < 45 ? 'just now' : dur(s) + ' ago'; }
  var fmtClock = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
  var fmtDay = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
  var fmtDayTime = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  var fmtShort = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  function clock(ts) { return fmtClock.format(new Date(ts * 1000)); }
  function day(ts) { return fmtDay.format(new Date(ts * 1000)); }
  function dayTime(ts) { return fmtDayTime.format(new Date(ts * 1000)); }
  function level(x, warn, crit) { return x >= crit ? 'crit' : (x >= warn ? 'warn' : 'good'); }
  function badge(kind, text, ic) { var b = el('span', 'srv-badge ' + kind); if (ic) b.appendChild(icon(ic)); add(b, text); return b; }
  function statusBadge(lv) { var L = LEVEL[lv]; return badge(lv === 'good' ? 'good' : lv, L.label, L.icon); }
  function api(kind, params) {
    var url = API.replace('KIND', kind), q = new URLSearchParams(params || {}).toString();
    return fetch(url + (q ? '?' + q : ''), { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: 'HTTP ' + r.status }; }).then(function (d) {
        if (r.status === 503 || (d && d.unavailable)) { showDown(d && d.error); throw new Error('unavailable'); }
        if (!r.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
        hideDown();
        return d;
      });
    });
  }
  function copy(text, btn) {
    var done = function () { if (btn) { var o = btn.innerHTML; btn.textContent = 'Copied'; setTimeout(function () { btn.innerHTML = o; }, 1200); } };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    else { fallbackCopy(text); done(); }
  }
  function fallbackCopy(text) { var t = el('textarea'); t.value = text; document.body.appendChild(t); t.select(); try { document.execCommand('copy'); } catch (e) { /* ignore */ } t.remove(); }

  // ───────────────────────── SVG marks ─────────────────────────
  function arcPath(cx, cy, r, a0, a1) {
    var rad = Math.PI / 180, x0 = cx + r * Math.cos(a0 * rad), y0 = cy + r * Math.sin(a0 * rad), x1 = cx + r * Math.cos(a1 * rad), y1 = cy + r * Math.sin(a1 * rad);
    return 'M' + x0.toFixed(2) + ' ' + y0.toFixed(2) + ' A' + r + ' ' + r + ' 0 ' + (a1 - a0 > 180 ? 1 : 0) + ' 1 ' + x1.toFixed(2) + ' ' + y1.toFixed(2);
  }
  function gaugeSvg(fraction, color, value, unit, label) {
    var s = svgEl('svg', { viewBox: '0 0 120 96', 'class': 'arc', role: 'img', 'aria-label': label });
    var f = Math.max(0, Math.min(1, fraction || 0));
    s.appendChild(svgEl('path', { d: arcPath(60, 58, 46, 150, 390), fill: 'none', stroke: C.track, 'stroke-width': 10, 'stroke-linecap': 'round' }));
    if (f > 0.004) s.appendChild(svgEl('path', { d: arcPath(60, 58, 46, 150, 150 + 240 * f), fill: 'none', stroke: color, 'stroke-width': 10, 'stroke-linecap': 'round' }));
    var t = svgEl('text', { x: 60, y: 62, 'text-anchor': 'middle', 'class': 'val' }); t.textContent = value; s.appendChild(t);
    var u = svgEl('text', { x: 60, y: 78, 'text-anchor': 'middle', 'class': 'unit' }); u.textContent = unit; s.appendChild(u);
    return s;
  }
  function sparkSvg(values, color, opts) {
    opts = opts || {};
    var n = values.length, s = svgEl('svg', { viewBox: '0 0 100 40', preserveAspectRatio: 'none', 'class': opts.cls || 'spark', 'aria-hidden': 'true' });
    if (n < 2) return s;
    var nums = values.filter(function (x) { return x !== null && x !== undefined; });
    var max = opts.max !== undefined ? opts.max : Math.max.apply(null, nums.concat([1e-9])) * 1.12, min = opts.min || 0;
    var span = (max - min) || 1, d = '', area = '', started = false, first = 0, last = 0;
    values.forEach(function (y, i) {
      var x = (i / (n - 1)) * 100;
      if (y === null || y === undefined) { if (started && area) area += ' L' + last.toFixed(2) + ' 40'; started = false; return; }
      var py = 38 - ((Math.min(max, y) - min) / span) * 34;
      if (!started) { d += ' M' + x.toFixed(2) + ' ' + py.toFixed(2); area += (area ? ' Z' : '') + ' M' + x.toFixed(2) + ' 40 L' + x.toFixed(2) + ' ' + py.toFixed(2); first = x; started = true; }
      else { d += ' L' + x.toFixed(2) + ' ' + py.toFixed(2); area += ' L' + x.toFixed(2) + ' ' + py.toFixed(2); }
      last = x;
    });
    if (started) area += ' L' + last.toFixed(2) + ' 40 Z';
    if (opts.fill !== false) s.appendChild(svgEl('path', { d: area, fill: color, 'fill-opacity': 0.12, stroke: 'none' }));
    if (opts.limit) { var ly = 38 - ((opts.limit - min) / span) * 34; s.appendChild(svgEl('line', { x1: 0, x2: 100, y1: ly, y2: ly, stroke: C.axis, 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke' })); }
    s.appendChild(svgEl('path', { d: d, fill: 'none', stroke: color, 'stroke-width': 2, 'vector-effect': 'non-scaling-stroke', 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
    return s;
  }
  function bar(fraction, color, title) {
    var b = el('div', 'srv-bar'), i = el('i');
    i.style.width = Math.max(0, Math.min(100, fraction * 100)).toFixed(1) + '%';
    if (color) i.style.background = color;
    b.appendChild(i);
    if (title) b.title = title;
    return b;
  }

  // A container's memory against its limit. Docker counts the file cache it read (a database's tables, mostly) as
  // used; the kernel takes that back before it would kill anything, so it is drawn lighter and the warning is judged
  // only on what the container's processes hold themselves (the monitor agent splits the two: mem_held, mem_cache).
  function ctrMem(c, m) {
    var cache = Math.max(0, Math.min(m.mem || 0, m.mem_cache || 0)), held = (m.mem || 0) - cache;
    var lim = c.mem_limit || 0;
    return {
      cache: cache, held: held, lim: lim,
      frac: lim ? (m.mem || 0) / lim : (m.mem_pct_host || 0) / 100,
      lv: lim ? level(held / lim * 100, 80, 90) : 'good',
      showCache: cache >= 16 * 1048576 && cache >= 0.05 * (m.mem || 0)
    };
  }

  function memBar(x, color) {
    if (!x.lim || !x.showCache) return bar(x.frac, color, bytes(x.held + x.cache) + (x.lim ? ' of ' + bytes(x.lim) : ' (no limit)'));
    var b = el('div', 'srv-bar srv-split'), a = el('i'), k = el('i', 'cache');
    a.style.width = Math.max(0, Math.min(100, x.held / x.lim * 100)).toFixed(1) + '%';
    k.style.width = Math.max(0, Math.min(100 - x.held / x.lim * 100, x.cache / x.lim * 100)).toFixed(1) + '%';
    a.style.background = k.style.background = color;
    add(b, a, k);
    b.title = bytes(x.held) + ' held by its processes + ' + bytes(x.cache) + ' file cache (given back when needed) of ' + bytes(x.lim);
    return b;
  }

  // ───────────────────────── state ─────────────────────────
  var state = { tab: 'overview', ov: null, range: '24h', incDays: 7, incKind: '', secHours: 24, lastOk: 0, charts: {}, hoverX: null, marks: [] };
  var downEl = $('#srvDown');
  function showDown(why) {
    downEl.hidden = false; $('#srvDownWhy').textContent = why || 'No answer.';
    setState('crit', 'Monitor offline');
    var live = $('#srvLive'); live.classList.add('stale'); live.lastChild.textContent = 'no data';
  }
  function hideDown() { downEl.hidden = true; }
  function setState(kind, text) {
    var s = $('#srvState'); s.className = 'srv-state ' + kind; clear(s);
    add(s, icon(kind === 'good' ? 'bi-check-circle-fill' : (kind === 'warn' ? 'bi-exclamation-triangle-fill' : 'bi-exclamation-octagon-fill')), el('span', '', text));
  }

  // ───────────────────────── overview ─────────────────────────
  function svcKey(c) { return c.service || c.name; }

  function renderHero(ov) {
    var st = ov.static || {}, h = ov.host || {}, mem = h.mem || {};
    $('#srvHost').textContent = st.hostname || 'Server';
    $('#srvSpecs').textContent = [st.os, st.kernel ? 'kernel ' + st.kernel : '', (st.cores || '?') + ' × ' + (st.cpu_model || 'CPU').replace(/\s+/g, ' '), bytes(mem.total) + ' RAM'].filter(Boolean).join(' · ');
    var alerts = ov.alerts || [], crit = alerts.filter(function (a) { return a.severity === 'critical'; }).length, warn = alerts.filter(function (a) { return a.severity === 'warning'; }).length;
    if (crit) setState('crit', crit + ' critical' + (warn ? ' · ' + warn + ' warning' + (warn > 1 ? 's' : '') : ''));
    else if (warn) setState('warn', warn + ' warning' + (warn > 1 ? 's' : ''));
    else setState('good', 'All systems normal');
    var live = $('#srvLive'); live.classList.remove('stale'); live.lastChild.textContent = 'live · ' + clock(ov.t);
    var running = (ov.containers || []).filter(function (c) { return c.state === 'running'; }).length;
    var lc = ov.last_crash;
    var facts = [
      ['Uptime', dur(h.uptime), ''],
      ['Booted', st.boot_time ? fmtShort.format(new Date(st.boot_time * 1000)) : '–', ''],
      ['Last crash', lc ? fmtShort.format(new Date(lc.ts * 1000)) + ' · ' + ago(lc.ts) : 'none recorded', lc && (Date.now() / 1000 - lc.ts) < 7 * 86400 ? 'bad' : ''],
      ['OOM kills 24 h', String(ov.oom_24h || 0), ov.oom_24h ? 'bad' : ''],
      ['Containers', running + ' / ' + (ov.containers || []).length + ' running', running < (ov.containers || []).length ? 'bad' : ''],
      ['Load', (h.load || [0, 0, 0]).map(function (x) { return x.toFixed(2); }).join('  '), '']
    ];
    var box = clear($('#srvFacts'));
    facts.forEach(function (f) { var d = el('div', 'srv-fact ' + f[2]); add(d, el('small', '', f[0]), el('b', '', f[1])); d.title = f[0] + ': ' + f[1]; box.appendChild(d); });
    var pb = clear($('#srvProbes'));
    Object.keys(ov.probes || {}).forEach(function (k) {
      var p = ov.probes[k], row = el('div', 'srv-probe');
      add(row, icon(p.ok ? 'bi-check-circle-fill' : 'bi-x-octagon-fill'), el('b', '', k));
      row.firstChild.style.color = p.ok ? '#5ee38a' : '#ff7a7a';
      add(row, sparkSvg((p.spark || []).map(function (x) { return x.ms; }), '#7cc4ff', { fill: false }));
      add(row, el('small', '', p.ok ? Math.round(p.ms) + ' ms' : (p.error ? 'no answer' : 'HTTP ' + p.code)));
      row.title = p.url + (p.error ? ' — ' + p.error : '');
      pb.appendChild(row);
    });
    $('#srvCountDocker').textContent = running + '/' + (ov.containers || []).length;
  }

  function renderAlerts(alerts) {
    var box = clear($('#srvAlerts'));
    (alerts || []).forEach(function (a) {
      var row = el('div', 'srv-alert ' + a.severity);
      var ic = a.severity === 'critical' ? 'bi-exclamation-octagon-fill' : (a.severity === 'warning' ? 'bi-exclamation-triangle-fill' : 'bi-info-circle-fill');
      var body = el('div'); add(body, el('b', '', a.title), a.detail ? el('span', '', a.detail) : null);
      add(row, icon(ic), body, el('em', '', 'for ' + dur(Date.now() / 1000 - a.since)));
      box.appendChild(row);
    });
    if (window.ttServerBanner) window.ttServerBanner.render(alerts);
  }

  function gaugeCard(title, ic, fraction, lv, value, unit, sub, sparkVals, sparkOpts, extra) {
    var card = el('section', 'panel srv-gauge');
    var top = el('div', 'top'); add(top, add(el('b'), icon(ic), ' ' + title), statusBadge(lv)); card.appendChild(top);
    card.appendChild(gaugeSvg(fraction, LEVEL[lv].color === C.good ? C.s[0] : LEVEL[lv].color, value, unit, title + ' ' + value + unit));
    card.appendChild(el('div', 'sub', sub));
    if (extra) card.appendChild(extra);
    if (sparkVals) card.appendChild(sparkSvg(sparkVals, LEVEL[lv].color === C.good ? C.s[0] : LEVEL[lv].color, sparkOpts));
    return card;
  }

  function renderGauges(ov) {
    var h = ov.host || {}, mem = h.mem || {}, live = ov.live || [], th = ov.thresholds || {}, cores = (ov.static || {}).cores || 1;
    var box = clear($('#srvGauges'));
    var coreBars = el('div', 'cores'); coreBars.title = 'Each core';
    (h.cores || []).forEach(function (c, i) { var b = el('i'); b.style.height = Math.max(4, c) + '%'; b.title = 'Core ' + i + ': ' + pct(c); coreBars.appendChild(b); });
    box.appendChild(gaugeCard('CPU', 'bi-cpu', (h.cpu || 0) / 100, level(h.cpu || 0, 80, 95), Math.round(h.cpu || 0), '%',
      'I/O wait ' + pct(h.iowait, 1) + (h.steal > 1 ? ' · steal ' + pct(h.steal, 1) : ''), live.map(function (p) { return p.cpu; }), { max: 100 }, coreBars));
    var mlv = level(mem.used_pct || 0, th.mem_warn || 85, th.mem_crit || 95);
    box.appendChild(gaugeCard('Memory', 'bi-memory', (mem.used_pct || 0) / 100, mlv, Math.round(mem.used_pct || 0), '%',
      bytes(mem.used) + ' of ' + bytes(mem.total) + ' · ' + bytes(mem.available) + ' free', live.map(function (p) { return p.mem_pct; }), { max: 100 }));
    var swapLv = !mem.swap_total ? 'warn' : (mem.swap_used >= (th.swap_mb || 100) * 1048576 ? (mem.swap_pct >= 50 ? 'crit' : 'warn') : 'good');
    box.appendChild(gaugeCard('Swap', 'bi-hdd-stack', mem.swap_total ? mem.swap_used / mem.swap_total : 0, swapLv,
      mem.swap_total ? Math.round(mem.swap_pct || 0) : '–', mem.swap_total ? '%' : 'none',
      mem.swap_total ? bytes(mem.swap_used) + ' of ' + bytes(mem.swap_total) : 'No swap: a spike freezes the server', live.map(function (p) { return p.swap; }), {}));
    var rootFs = (h.disks || []).filter(function (d) { return d.mount === '/'; })[0] || (h.disks || [])[0] || { used_pct: 0 };
    box.appendChild(gaugeCard('Disk /', 'bi-hdd', rootFs.used_pct / 100, level(rootFs.used_pct, th.disk_warn || 85, th.disk_crit || 95), Math.round(rootFs.used_pct), '%',
      bytes(rootFs.free) + ' free of ' + bytes(rootFs.total) + ((h.disks || []).length > 1 ? ' · +' + ((h.disks || []).length - 1) + ' more' : ''), live.map(function (p) { return p.dw; }), { fill: true }));
    var l = (h.load || [0, 0, 0]);
    box.appendChild(gaugeCard('Load', 'bi-speedometer', Math.min(1, l[0] / (cores * 2)), level(l[0], cores, cores * 2), l[0].toFixed(2), 'on ' + cores + ' core' + (cores > 1 ? 's' : ''),
      '5 min ' + l[1].toFixed(2) + ' · 15 min ' + l[2].toFixed(2), live.map(function (p) { return p.load1; }), { limit: cores, max: Math.max(cores * 1.2, Math.max.apply(null, live.map(function (p) { return p.load1; }).concat([0])) * 1.15) }));
  }

  function renderMemory(ov) {
    var h = ov.host || {}, mem = h.mem || {}, total = mem.total || 1;
    var ctrs = (ov.containers || []).filter(function (c) { return c.state === 'running' && c.metrics && c.metrics.mem; });
    ctrs.sort(function (a, b) { var ia = SERVICE_ORDER.indexOf(svcKey(a)), ib = SERVICE_ORDER.indexOf(svcKey(b)); return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || b.metrics.mem - a.metrics.mem; });
    var segs = [], sumC = 0, otherCtr = 0;
    ctrs.forEach(function (c) {
      if (svcKey(c) in SERVICE_SLOT) { segs.push({ name: c.service || c.name, value: c.metrics.mem, color: colorOf(svcKey(c)) }); }
      else otherCtr += c.metrics.mem;
      sumC += c.metrics.mem;
    });
    if (otherCtr) segs.push({ name: 'other containers', value: otherCtr, color: C.other });
    var used = Math.max(mem.used || 0, sumC);
    segs.push({ name: 'rest of the server', value: Math.max(0, (mem.used || 0) - sumC), color: '#5d6e82' });
    segs.push({ name: 'cache (reclaimable)', value: Math.max(0, total - (mem.free || 0) - used), cls: 'cache' });
    segs.push({ name: 'free', value: mem.free || 0, cls: 'free' });
    var stack = clear($('#srvMemStack')), legend = clear($('#srvMemLegend'));
    stack.setAttribute('aria-label', segs.map(function (s) { return s.name + ' ' + bytes(s.value); }).join(', '));
    segs.forEach(function (s) {
      if (s.value <= 0) return;
      var d = el('div', s.cls || ''), w = s.value / total * 100;
      d.style.flex = '0 0 calc(' + w.toFixed(3) + '% - 2px)';
      if (s.color) { d.style.background = s.color; if (s.color === C.s[3]) d.classList.add('light'); }
      if (w > 9) d.textContent = s.name.split(' ')[0];
      d.title = s.name + ': ' + bytes(s.value) + ' (' + w.toFixed(1) + '%)';
      stack.appendChild(d);
      var lg = el('span'), sw = el('i');
      if (s.color) sw.style.background = s.color; else sw.style.background = s.cls === 'cache' ? 'repeating-linear-gradient(135deg,#cfd8e2 0 3px,#eef2f6 3px 6px)' : C.track;
      add(lg, sw, s.name + ' ', el('b', '', bytes(s.value)));
      legend.appendChild(lg);
    });
    $('#srvMemSub').textContent = bytes(mem.used) + ' used by programs, ' + bytes(mem.available) + ' available of ' + bytes(total) + '.';
    var sw = clear($('#srvSwapStack'));
    $('#srvSwapText').textContent = mem.swap_total ? bytes(mem.swap_used) + ' of ' + bytes(mem.swap_total) + ' · swappiness ' + (h.swappiness === undefined ? '?' : h.swappiness) : 'none configured';
    if (mem.swap_total) {
      var u = el('div'); u.style.flex = '0 0 ' + Math.max(0.5, mem.swap_used / mem.swap_total * 100).toFixed(2) + '%'; u.style.background = C.s[1]; u.title = 'Swap used ' + bytes(mem.swap_used);
      var f = el('div', 'free'); f.style.flex = '1';
      add(sw, u, f);
    } else { var n = el('div', 'free'); n.style.flex = '1'; sw.appendChild(n); }
  }

  function renderNow(ov) {
    var h = ov.host || {}, live = ov.live || [], box = clear($('#srvNow'));
    var ps = (h.pressure || {}).memory, psi = ps && ps.some ? ps.some.avg10 : null, vm = h.vm || {};
    var tiles = [
      ['Network in', rate((h.net || {}).rx), Object.keys((h.net || {}).ifaces || {}).join(', ') || '–', live.map(function (p) { return p.rx; }), C.s[0]],
      ['Network out', rate((h.net || {}).tx), 'all real interfaces', live.map(function (p) { return p.tx; }), C.s[1]],
      ['Disk read / write', rate((h.disk_io || {}).read) + ' / ' + rate((h.disk_io || {}).write), 'whole disks', live.map(function (p) { return p.dw; }), C.s[1]],
      ['Swap activity', rate((vm.swap_in || 0) + (vm.swap_out || 0)), 'in ' + rate(vm.swap_in) + ' · out ' + rate(vm.swap_out), null, null],
      ['Memory pressure', psi === null ? 'n/a' : pct(psi, 1), psi === null ? 'kernel PSI not enabled' : 'time spent waiting for memory', live.map(function (p) { return p.psi_mem; }), C.s[0]],
      ['Processes', String(h.procs || 0), (h.procs_running || 0) + ' running · ' + (h.tcp || 0) + ' TCP connections', null, null]
    ];
    tiles.forEach(function (t) {
      var d = el('div', 'srv-stat'); add(d, el('small', '', t[0]), el('strong', '', t[1]), el('span', '', t[2]));
      if (t[3]) d.appendChild(sparkSvg(t[3], t[4], {}));
      box.appendChild(d);
    });
  }

  function ctrState(c) {
    if (c.restarting) return badge('crit', 'Restarting', 'bi-arrow-repeat');
    if (c.state !== 'running') return badge(c.exit_code ? 'crit' : 'mute', (c.state || '?').replace(/^./, function (x) { return x.toUpperCase(); }) + (c.exit_code ? ' (' + c.exit_code + ')' : ''), c.exit_code ? 'bi-x-octagon-fill' : 'bi-stop-circle');
    if (c.health === 'unhealthy') return badge('warn', 'Unhealthy', 'bi-heart-pulse');
    if (c.health === 'healthy') return badge('good', 'Healthy', 'bi-check-circle-fill');
    return badge('good', 'Running', 'bi-play-fill');
  }

  function renderCtrTable(ov) {
    var tb = clear($('#srvCtrTable tbody'));
    (ov.containers || []).forEach(function (c) {
      var m = c.metrics || {}, tr = el('tr');
      var name = el('td'), dot = el('span', 'srv-dot'); dot.style.background = colorOf(svcKey(c));
      add(name, add(el('span', 'd-inline-flex align-items-center gap-2'), dot, el('b', '', c.service || c.name)));
      var memTd = el('td', 'grow');
      if (m.mem) {
        var x = ctrMem(c, m), lv = x.lv;
        var under = el('div', 'd-flex align-items-center gap-2 mt-1');
        add(under, el('span', 'srv-tiny srv-num text-nowrap', bytes(m.mem) + (c.mem_limit ? ' of ' + bytes(c.mem_limit, 1) : ' · no limit') +
          (x.lim && x.showCache ? ' · ' + bytes(x.cache) + ' cache' : '')), lv !== 'good' ? statusBadge(lv) : null);
        add(memTd, memBar(x, colorOf(svcKey(c))), under);
      } else memTd.appendChild(el('span', 'srv-tiny', '–'));
      add(tr, name, add(el('td'), ctrState(c)), el('td', 'r srv-num', m.cpu === undefined ? '–' : pct(m.cpu, 1)), memTd,
        add(el('td', 'r srv-num'), c.restarts_30m ? badge('warn', c.restart_count + ' (' + c.restarts_30m + ' recent)', 'bi-arrow-repeat') : String(c.restart_count || 0)));
      tb.appendChild(tr);
    });
    if (!(ov.containers || []).length) { var tr = el('tr'), td = el('td', 'srv-empty', ov.status && ov.status.docker !== 'ok' ? 'Docker: ' + ov.status.docker : 'No containers.'); td.colSpan = 5; tr.appendChild(td); tb.appendChild(tr); }
  }

  function renderTop(ov) {
    var tb = clear($('#srvTop tbody')), rows = (ov.top || []).slice(0, 10), max = rows.length ? rows[0].rss : 1;
    var byName = {}; (ov.containers || []).forEach(function (c) { byName[c.name] = c; byName[c.id] = c; });
    rows.forEach(function (p) {
      var tr = el('tr'), c = byName[p.container_name] || byName[(p.container || '').slice(0, 12)];
      var nm = el('td', 'grow'); add(nm, el('b', '', p.name), el('span', 'srv-cmd', p.cmd)); nm.title = p.cmd + ' (pid ' + p.pid + ')';
      var ct = el('td');
      if (c) { var chip = el('span', 'srv-chip'), d = el('span', 'srv-dot'); d.style.background = colorOf(svcKey(c)); add(chip, d, c.service || c.name); ct.appendChild(chip); }
      else ct.appendChild(el('span', 'srv-tiny', p.container ? p.container.slice(0, 12) : 'host'));
      var mm = el('td'), w = el('div', 'd-flex align-items-center gap-2');
      add(w, bar(p.rss / max, c ? colorOf(svcKey(c)) : C.other), el('span', 'srv-tiny srv-num text-nowrap', bytes(p.rss)));
      w.firstChild.style.flex = '1'; mm.appendChild(w);
      add(tr, nm, ct, mm, el('td', 'r srv-num', pct(p.cpu, 1)));
      tb.appendChild(tr);
    });
  }

  function renderChecks(d) {
    var box = clear($('#srvChecks')), checks = d.checks || [], ok = checks.filter(function (c) { return c.ok === true; }).length;
    var sc = $('#srvCheckScore'); sc.className = 'srv-badge ' + (ok === checks.length ? 'good' : 'warn'); sc.textContent = ok + ' of ' + checks.length + ' in place';
    checks.sort(function (a, b) { return (a.ok === false ? 0 : a.ok === null ? 1 : 2) - (b.ok === false ? 0 : b.ok === null ? 1 : 2); });
    checks.forEach(function (c) {
      var row = el('div', 'srv-check ' + (c.ok === true ? 'ok' : c.ok === null ? 'unk' : 'bad'));
      row.appendChild(icon(c.ok === true ? 'bi-check-circle-fill' : c.ok === null ? 'bi-question-circle-fill' : 'bi-exclamation-triangle-fill'));
      var body = el('div', 'flex-grow-1'); body.style.minWidth = '0';
      add(body, el('b', '', c.label), el('span', '', c.value));
      if (c.fix) {
        var fx = el('div', 'srv-fix'), code = el('code', '', c.fix), b = el('button', '', ''); b.type = 'button'; b.title = 'Copy the command';
        b.appendChild(icon('bi-clipboard')); b.addEventListener('click', function () { copy(c.fix, b); });
        add(fx, code, b); body.appendChild(fx);
      }
      row.appendChild(body); box.appendChild(row);
    });
  }

  // ───────────────────────── docker ─────────────────────────
  function renderDocker(ov) {
    var ctrs = ov.containers || [], df = ov.docker_df || {};
    var running = ctrs.filter(function (c) { return c.state === 'running'; }), unhealthy = ctrs.filter(function (c) { return c.health === 'unhealthy'; });
    var logs = ctrs.reduce(function (s, c) { return s + (c.log_size || 0); }, 0), memSum = running.reduce(function (s, c) { return s + ((c.metrics || {}).mem || 0); }, 0);
    var tiles = clear($('#srvDockerTiles'));
    [['Running', running.length + ' of ' + ctrs.length, unhealthy.length ? unhealthy.length + ' unhealthy' : 'all healthy or no health check'],
      ['Memory used by containers', bytes(memSum), pct(memSum / Math.max(1, ((ov.host || {}).mem || {}).total) * 100) + ' of the server'],
      ['Restarts (all time)', String(ctrs.reduce(function (s, c) { return s + (c.restart_count || 0); }, 0)), ctrs.filter(function (c) { return c.oom_killed; }).length + ' last stopped for memory'],
      ['Disk', bytes(df.images || 0) + ' images', bytes(df.volumes || 0) + ' volumes · ' + bytes(logs) + ' logs']
    ].forEach(function (t) { var p = el('section', 'panel srv-stat'); add(p, el('small', '', t[0]), el('strong', '', t[1]), el('span', '', t[2])); tiles.appendChild(p); });
    var grid = clear($('#srvCtrs'));
    ctrs.forEach(function (c) {
      var m = c.metrics || {}, color = colorOf(svcKey(c)), card = el('article', 'srv-ctr' + (c.state !== 'running' || c.restarting ? ' down' : ''));
      card.style.setProperty('--c', color);
      var hd = el('div', 'hd'), nm = el('div', 'nm');
      add(nm, el('b', '', c.name), el('small', '', (c.service ? c.service + ' · ' : '') + c.image));
      add(hd, nm, ctrState(c)); card.appendChild(hd);
      var tags = el('div', 'tags');
      if (c.state === 'running' && c.started_at) tags.appendChild(badge('mute', 'up ' + dur(Date.now() / 1000 - c.started_at), 'bi-clock'));
      tags.appendChild(badge(c.restart_count ? 'warn' : 'mute', c.restart_count + ' restart' + (c.restart_count === 1 ? '' : 's'), 'bi-arrow-repeat'));
      if (c.oom_killed) tags.appendChild(badge('crit', 'OOM-killed', 'bi-memory'));
      if (c.restarts_30m >= 2) tags.appendChild(badge('crit', c.restarts_30m + ' restarts in 30 min', 'bi-arrow-repeat'));
      if (!c.mem_limit && c.state === 'running') tags.appendChild(badge('warn', 'no memory limit', 'bi-exclamation-triangle-fill'));
      if (c.restart_policy) tags.appendChild(badge('mute', c.restart_policy));
      card.appendChild(tags);
      if (c.state === 'running') {
        var r2 = el('div', 'row2'), cpu = el('div', 'metric'), mem = el('div', 'metric');
        add(cpu, add(el('small'), 'CPU', el('b', '', pct(m.cpu, 1))), sparkSvg((c.spark || []).map(function (x) { return x.cpu; }), color, {}));
        var x = ctrMem(c, m), frac = c.mem_limit ? x.frac : 0, lv = x.lv;
        add(mem, add(el('small'), 'Memory', el('b', '', bytes(m.mem))), sparkSvg((c.spark || []).map(function (x) { return x.mem; }), color, { limit: c.mem_limit || undefined, max: c.mem_limit ? c.mem_limit * 1.05 : undefined }));
        var lim = el('div', 'limit');
        add(lim, el('span', '', c.mem_limit ? pct(frac * 100) + ' of ' + bytes(c.mem_limit, 1) + ' limit' +
          (x.showCache ? ' · ' + bytes(x.cache) + ' of it file cache, given back when needed' : '') : 'no limit — can take the whole server'), lv !== 'good' ? statusBadge(lv) : null);
        mem.appendChild(memBar(x, color));
        mem.appendChild(lim);
        add(r2, cpu, mem); card.appendChild(r2);
      } else {
        card.appendChild(el('div', 'srv-tiny', c.status_text + (c.finished_at ? ' · stopped ' + ago(c.finished_at) : '')));
      }
      if (c.health_output && c.health !== 'healthy') card.appendChild(el('div', 'srv-tiny srv-mono', c.health_output));
      var ft = el('div', 'ft');
      if (c.state === 'running') {
        add(ft, add(el('span'), icon('bi-arrow-down'), rate(m.net_rx)), add(el('span'), icon('bi-arrow-up'), rate(m.net_tx)), add(el('span'), icon('bi-diagram-3'), (m.pids || 0) + ' PIDs'));
      }
      var lg = add(el('span'), icon('bi-journal-code'), bytes(c.log_size) + ' logs');
      if (!c.log_rotated) lg.appendChild(badge('warn', 'not rotated'));
      lg.title = c.log_rotated ? 'Rotated at ' + (c.log_max || 'its driver\'s limit') : 'This container\'s log file grows without limit';
      ft.appendChild(lg);
      var btn = el('button', 'srv-btn'); btn.type = 'button'; add(btn, icon('bi-terminal'), 'Logs');
      btn.addEventListener('click', function () { openLogs(c.name); });
      ft.appendChild(btn);
      card.appendChild(ft);
      grid.appendChild(card);
    });
    if (!ctrs.length) grid.appendChild(el('div', 'srv-empty panel', ov.status && ov.status.docker !== 'ok' ? 'Docker: ' + ov.status.docker : 'No containers.'));
  }

  // ───────────────────────── logs ─────────────────────────
  var logsState = { name: '', lines: [], timer: null };
  var ERR_RX = /\b(error|exception|traceback|critical|fatal|failed|killed|oom|refused|timeout|timed out)\b/i, WARN_RX = /\bwarn(ing)?\b/i;
  function openLogs(name) {
    var sel = clear($('#srvLogCtr'));
    ((state.ov || {}).containers || []).forEach(function (c) { var o = el('option', '', c.service ? c.service + ' — ' + c.name : c.name); o.value = c.name; sel.appendChild(o); });
    sel.value = name; logsState.name = name;
    if (window.bootstrap) window.bootstrap.Offcanvas.getOrCreateInstance($('#srvLogs')).show();
    loadLogs(false);
  }
  function loadLogs(follow) {
    var name = $('#srvLogCtr').value || logsState.name, con = $('#srvConsole');
    if (!name) return;
    if (!follow) con.classList.add('srv-loading');
    var params = { container: name, tail: $('#srvLogTail').value }; if (follow) params.follow = 1;
    api('logs', params).then(function (d) {
      logsState.lines = d.lines || []; logsState.name = name;
      $('#srvLogsTitle').textContent = 'Logs · ' + (d.container || name);
      $('#srvLogsSub').textContent = (d.lines || []).length + ' lines · ' + (d.id || '') + ' · updated ' + clock(Date.now() / 1000);
      renderLogs(follow);
    }).catch(function (e) { if (e.message !== 'unavailable') { clear(con).appendChild(el('div', 'err', 'Could not read the logs: ' + e.message)); } })
      .then(function () { con.classList.remove('srv-loading'); });
  }
  function renderLogs(keepBottom) {
    var con = $('#srvConsole'), atBottom = con.scrollTop + con.clientHeight >= con.scrollHeight - 30;
    var find = $('#srvLogFind').value.trim().toLowerCase(), errOnly = $('#srvLogErr').checked;
    clear(con);
    var frag = document.createDocumentFragment(), shown = 0;
    logsState.lines.forEach(function (ln, i) {
      var text = ln.line || '', isErr = ERR_RX.test(text), isWarn = !isErr && WARN_RX.test(text);
      if (errOnly && !isErr) return;
      if (find && text.toLowerCase().indexOf(find) < 0) return;
      shown++;
      var row = el('div', isErr ? 'err' : (isWarn ? 'warnl' : ''));
      var t = ln.t ? new Date(ln.t) : null;
      add(row, el('span', 'n', String(i + 1)), el('span', 't', t && !isNaN(t) ? t.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : ''));
      var body = el('span');
      if (find) {
        var low = text.toLowerCase(), pos = 0, at;
        while ((at = low.indexOf(find, pos)) >= 0) { add(body, text.slice(pos, at), el('mark', '', text.slice(at, at + find.length))); pos = at + find.length; }
        add(body, text.slice(pos));
      } else body.textContent = text;
      row.appendChild(body); frag.appendChild(row);
    });
    con.appendChild(frag);
    if (!shown) con.appendChild(el('div', 't', logsState.lines.length ? 'No line matches the filter.' : 'No log lines.'));
    if (!keepBottom || atBottom) con.scrollTop = con.scrollHeight;
  }
  function visibleLogText() { return $$('#srvConsole > div').map(function (d) { return d.textContent; }).join('\n'); }

  // ───────────────────────── history (Chart.js) ─────────────────────────
  var overlay = {
    id: 'srvOverlay',
    beforeDatasetsDraw: function (chart) {
      var gaps = chart.$srvGaps || [], x = chart.scales.x, a = chart.chartArea, ctx = chart.ctx;
      if (!gaps.length || !x) return;
      ctx.save();
      if (!overlay.pattern) {
        var p = document.createElement('canvas'); p.width = p.height = 8; var pc = p.getContext('2d');
        pc.fillStyle = '#f4f6f9'; pc.fillRect(0, 0, 8, 8); pc.strokeStyle = '#dfe6ee'; pc.lineWidth = 2; pc.beginPath(); pc.moveTo(0, 8); pc.lineTo(8, 0); pc.stroke();
        overlay.pattern = ctx.createPattern(p, 'repeat');
      }
      ctx.fillStyle = overlay.pattern;
      gaps.forEach(function (g) { var x0 = Math.max(a.left, x.getPixelForValue(g[0])), x1 = Math.min(a.right, x.getPixelForValue(g[1])); if (x1 > x0) ctx.fillRect(x0, a.top, x1 - x0, a.bottom - a.top); });
      ctx.restore();
    },
    afterDatasetsDraw: function (chart) {
      var x = chart.scales.x, a = chart.chartArea, ctx = chart.ctx;
      if (!x) return;
      ctx.save();
      (state.marks || []).forEach(function (m) {
        var px = x.getPixelForValue(m.ts * 1000);
        if (px < a.left || px > a.right) return;
        var col = /oom|crash|down/.test(m.kind) ? C.crit : (m.kind === 'reboot' ? C.ink3 : '#d69400');
        ctx.strokeStyle = col; ctx.globalAlpha = 0.75; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.moveTo(px, a.top + 6); ctx.lineTo(px, a.bottom); ctx.stroke();
        ctx.globalAlpha = 1; ctx.fillStyle = col; ctx.beginPath(); ctx.moveTo(px - 4, a.top); ctx.lineTo(px + 4, a.top); ctx.lineTo(px, a.top + 6); ctx.closePath(); ctx.fill();
      });
      if (state.hoverX !== null && state.hoverX >= x.min && state.hoverX <= x.max) {
        var hx = x.getPixelForValue(state.hoverX);
        ctx.strokeStyle = C.ink3; ctx.lineWidth = 1; ctx.globalAlpha = 0.6;
        ctx.beginPath(); ctx.moveTo(hx, a.top); ctx.lineTo(hx, a.bottom); ctx.stroke();
      }
      ctx.restore();
    },
    afterEvent: function (chart, args) {
      var e = args.event, x = chart.scales.x;
      if (!x) return;
      var hx = null;
      if (e.type === 'mousemove' && args.inChartArea) hx = x.getValueForPixel(e.x);
      if (e.type === 'mouseout' || !args.inChartArea) hx = null;
      if (hx === state.hoverX) return;
      state.hoverX = hx;
      Object.keys(state.charts).forEach(function (k) { var c = state.charts[k]; if (c !== chart) c.draw(); });
    }
  };

  function tickFmt(span) {
    return function (val) { var d = new Date(val); return span > 2 * 86400 ? fmtDay.format(d) : fmtClock.format(d); };
  }
  function marksNear(xms, bucket) {
    var out = (state.marks || []).filter(function (m) { return Math.abs(m.ts * 1000 - xms) <= bucket * 500 + 1; }).map(function (m) { return '▲ ' + m.title; });
    return out.slice(0, 4);
  }
  function chartOpts(yFmt, span, bucket, extra) {
    var o = {
      responsive: true, maintainAspectRatio: false, animation: false, parsing: false, normalized: true, spanGaps: false,
      interaction: { mode: 'index', intersect: false, axis: 'x' },
      elements: { point: { radius: 0, hoverRadius: 4, hitRadius: 10 }, line: { borderWidth: 2, tension: 0.25, borderJoinStyle: 'round' } },
      plugins: {
        legend: { position: 'top', align: 'start', labels: { color: C.ink2, boxWidth: 18, boxHeight: 2, font: { size: 11 }, usePointStyle: false } },
        tooltip: {
          backgroundColor: '#102033', titleColor: '#fff', bodyColor: '#dbe8f6', footerColor: '#ffb0b0', padding: 10, boxWidth: 12, boxHeight: 2,
          callbacks: {
            title: function (items) { return items.length ? fmtDayTime.format(new Date(items[0].parsed.x)) : ''; },
            label: function (ctx) { return '  ' + (ctx.parsed.y === null ? '–' : yFmt(ctx.parsed.y)) + '   ' + ctx.dataset.label; },
            footer: function (items) { return items.length ? marksNear(items[0].parsed.x, bucket) : []; }
          }
        }
      },
      scales: {
        x: { type: 'linear', grid: { display: false }, border: { color: C.axis }, ticks: { color: C.ink3, maxRotation: 0, autoSkipPadding: 18, maxTicksLimit: 7, callback: tickFmt(span), font: { size: 11 } } },
        y: { beginAtZero: true, grid: { color: C.grid }, border: { display: false }, ticks: { color: C.ink3, maxTicksLimit: 5, callback: function (v) { return yFmt(v); }, font: { size: 11 } } }
      }
    };
    if (extra) extra(o);
    return o;
  }
  function series(t, arr) { var out = []; for (var i = 0; i < t.length; i++) out.push({ x: t[i] * 1000, y: arr ? (arr[i] === undefined ? null : arr[i]) : null }); return out; }
  function line(label, data, color, opts) { return Object.assign({ label: label, data: data, borderColor: color, backgroundColor: color, fill: false }, opts || {}); }
  function drawChart(id, datasets, yFmt, h, extra) {
    var span = h.t.length ? (h.t[h.t.length - 1] - h.t[0]) : 86400, existing = state.charts[id];
    var opts = chartOpts(yFmt, span, h.bucket, extra);
    opts.scales.x.min = h.t[0] * 1000; opts.scales.x.max = h.t[h.t.length - 1] * 1000;
    if (existing) { existing.data.datasets = datasets; existing.options = opts; existing.$srvGaps = state.gaps; existing.update('none'); return; }
    if (!window.Chart) return;
    var c = new window.Chart(document.getElementById(id), { type: 'line', data: { datasets: datasets }, options: opts, plugins: [overlay] });
    c.$srvGaps = state.gaps; state.charts[id] = c;
  }
  function gapsOf(t, arr, bucket) {
    var gaps = [], seen = false, start = null;
    for (var i = 0; i < t.length; i++) {
      var has = arr[i] !== null && arr[i] !== undefined;
      if (has) { if (start !== null && seen) gaps.push([start * 1000 - bucket * 500, t[i] * 1000 - bucket * 500]); start = null; seen = true; }
      else if (seen && start === null) start = t[i];
    }
    return gaps;
  }

  function loadHistory() {
    var pane = $('[data-pane="history"]'); pane.classList.add('srv-loading');
    $('#srvCsv').href = API.replace('KIND', 'history') + '?range=' + state.range + '&format=csv';
    return api('history', { range: state.range }).then(function (h) {
      var t = h.t, host = h.host;
      state.marks = h.marks || [];
      state.gaps = gapsOf(t, host.cpu, h.bucket);
      drawChart('chCpu', [line('CPU', series(t, host.cpu), C.s[0], { fill: { target: 'origin', above: C.s[0] + '1a' } }), line('I/O wait', series(t, host.iowait), C.s[1])], function (x) { return Math.round(x) + '%'; }, h,
        function (o) { o.scales.y.max = 100; });
      var totalLine = series(t, host.mem_total);
      drawChart('chMem', [line('Used', series(t, host.mem), C.s[0], { fill: { target: 'origin', above: C.s[0] + '1a' } }), line('Swap used', series(t, host.swap), C.s[1]),
        line('Installed RAM', totalLine, C.ink3, { borderWidth: 1, tension: 0 })], bytesTick, h);
      var names = Object.keys(h.containers || {}), keyed = names.slice().sort(function (a, b) { var ia = SERVICE_ORDER.indexOf(a), ib = SERVICE_ORDER.indexOf(b); return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b); });
      var known = keyed.filter(function (n) { return n in SERVICE_SLOT; }), rest = keyed.filter(function (n) { return !(n in SERVICE_SLOT); });
      var ds = known.map(function (n, i) {
        return line(n, series(t, h.containers[n].mem), colorOf(n), { fill: i === 0 ? 'origin' : '-1', backgroundColor: colorOf(n) + 'cc', borderColor: '#ffffff', borderWidth: 1.5, tension: 0.2, stack: 'm', pointStyle: 'rect' });
      });
      if (rest.length) {
        var other = t.map(function (_, i) { var s = null; rest.forEach(function (n) { var x = h.containers[n].mem[i]; if (x !== null && x !== undefined) s = (s || 0) + x; }); return s; });
        ds.push(line('other containers', series(t, other), C.other, { fill: ds.length ? '-1' : 'origin', backgroundColor: C.other + 'cc', borderColor: '#ffffff', borderWidth: 1.5, stack: 'm' }));
      }
      drawChart('chCtrMem', ds, bytesTick, h, function (o) { o.scales.y.stacked = true; o.plugins.legend.labels.boxHeight = 10; o.plugins.legend.labels.boxWidth = 10; o.plugins.tooltip.boxHeight = 10; });
      drawChart('chNet', [line('In', series(t, host.rx), C.s[0]), line('Out', series(t, host.tx), C.s[1])], function (x) { return rate(x); }, h);
      var cores = h.cores || 1;
      drawChart('chLoad', [line('Load (1 min)', series(t, host.load1), C.s[0], { fill: { target: 'origin', above: C.s[0] + '1a' } }),
        line(cores + ' cores', t.map(function (x) { return { x: x * 1000, y: cores }; }), C.ink3, { borderWidth: 1, tension: 0 })], function (x) { return Number(x).toFixed(1); }, h);
      drawChart('chDisk', [line('Read', series(t, host.dr), C.s[0]), line('Write', series(t, host.dw), C.s[1])], function (x) { return rate(x); }, h);
      var pn = Object.keys(h.probes || {});
      drawChart('chProbe', pn.length ? pn.map(function (n, i) { return line(n, series(t, h.probes[n].ms), C.s[i % 8]); }) : [line('no check configured', [], C.ink3)], function (x) { return x >= 1000 ? (x / 1000).toFixed(1) + ' s' : Math.round(x) + ' ms'; }, h);
    }).catch(function () { /* down card already shown */ }).then(function () { pane.classList.remove('srv-loading'); });
  }
  function bytesTick(x) { return bytes(x, x >= 1073741824 ? 1 : 0); }

  // ───────────────────────── incidents ─────────────────────────
  var KIND = {
    oom: ['OOM kills', 'bi-memory'], earlyoom: ['earlyoom', 'bi-shield-x'], crash: ['Crashes', 'bi-power'], reboot: ['Reboots', 'bi-arrow-clockwise'],
    hung: ['Stalls', 'bi-hourglass-split'], restart: ['Restarts', 'bi-arrow-repeat'], unhealthy: ['Unhealthy', 'bi-heart-pulse'],
    down: ['TapTap down', 'bi-wifi-off'], recovered: ['Recovered', 'bi-check-circle'], stop: ['Stops', 'bi-stop-circle'],
    ssh: ['SSH attacks', 'bi-shield-exclamation'], ban: ['Bans', 'bi-slash-circle'], segfault: ['Segfaults', 'bi-bug']
  };
  var KIND_ORDER = ['oom', 'earlyoom', 'crash', 'hung', 'down', 'restart', 'unhealthy', 'reboot', 'ssh', 'ban', 'segfault', 'stop', 'recovered'];
  var SEQ = ['#f1f4f8', '#cce3fd', '#84b9f3', '#338ced', '#1757ac'];
  function seqStep(n) { return n <= 0 ? 0 : n === 1 ? 1 : n <= 3 ? 2 : n <= 9 ? 3 : 4; }
  function localDay(ts) { var d = new Date(ts * 1000); return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-' + ('0' + d.getDate()).slice(-2); }

  function loadRibbon() {
    return api('incidents', { days: 14 }).then(function (d) {
      var box = clear($('#srvRibbon')), byDay = {}, now = Date.now() / 1000, n = 0;
      (d.items || []).forEach(function (r) {
        var k = localDay(r.ts), x = byDay[k] = byDay[k] || { crit: 0, warn: 0, all: 0, kinds: {} };
        x.all++; x.kinds[r.kind] = (x.kinds[r.kind] || 0) + 1;
        if (/^(oom|earlyoom|crash|down)$/.test(r.kind) && r.severity === 'critical') x.crit++;
        else if (r.severity === 'warning' || r.severity === 'critical') x.warn++;
        if (now - r.ts < 7 * 86400 && r.kind !== 'stop' && r.kind !== 'recovered') n++;
      });
      for (var i = 13; i >= 0; i--) {
        var ts = now - i * 86400, k = localDay(ts), x = byDay[k], cell = el('i');
        cell.className = x ? (x.crit ? 'crit' : (x.warn ? 'warn' : 'good')) : 'good';
        cell.tabIndex = 0;
        cell.title = day(ts) + ': ' + (x ? Object.keys(x.kinds).map(function (kk) { return x.kinds[kk] + ' ' + ((KIND[kk] || [kk])[0]).toLowerCase(); }).join(', ') : 'quiet');
        cell.setAttribute('aria-label', cell.title);
        box.appendChild(cell);
      }
      $('#srvRibbonFrom').textContent = day(now - 13 * 86400);
      var cnt = $('#srvCountInc'); cnt.textContent = String(n); cnt.className = 'count' + ((d.items || []).some(function (r) { return r.severity === 'critical' && now - r.ts < 86400; }) ? ' crit' : '');
    }).catch(function () { /* ignore */ });
  }

  function loadIncidents() {
    var pane = $('[data-pane="incidents"]'); pane.classList.add('srv-loading');
    return api('incidents', { days: state.incDays }).then(function (d) {
      var items = d.items || [];
      var chips = clear($('#srvIncKinds'));
      var allBtn = el('button', '', 'All · ' + items.length); allBtn.type = 'button'; allBtn.setAttribute('aria-pressed', state.incKind ? 'false' : 'true');
      allBtn.addEventListener('click', function () { state.incKind = ''; loadIncidents(); }); chips.appendChild(allBtn);
      KIND_ORDER.filter(function (k) { return (d.kinds || {})[k]; }).forEach(function (k) {
        var b = el('button'); b.type = 'button'; add(b, icon(KIND[k][1]), ' ' + KIND[k][0] + ' · ' + d.kinds[k]);
        b.setAttribute('aria-pressed', state.incKind === k ? 'true' : 'false');
        b.addEventListener('click', function () { state.incKind = state.incKind === k ? '' : k; loadIncidents(); });
        chips.appendChild(b);
      });
      // heat: kinds × days
      var days = Math.max(1, Number(state.incDays)), heat = clear($('#srvHeat')), now = Date.now() / 1000, cols = Math.min(days, 30);
      heat.style.gridTemplateColumns = '7.5rem repeat(' + cols + ', minmax(0, 1fr))';
      var per = {}; items.forEach(function (r) { var k = localDay(r.ts); per[k] = per[k] || {}; per[k][r.kind] = (per[k][r.kind] || 0) + 1; });
      var kinds = KIND_ORDER.filter(function (k) { return (d.kinds || {})[k]; });
      if (!kinds.length) { heat.style.gridTemplateColumns = '1fr'; heat.appendChild(el('div', 'srv-empty', 'Nothing happened in this period.' + (d.journal && d.journal.indexOf('ok') !== 0 ? ' (journal: ' + d.journal + ')' : ''))); }
      kinds.forEach(function (k) {
        heat.appendChild(add(el('span'), icon(KIND[k][1]), ' ' + KIND[k][0]));
        for (var i = cols - 1; i >= 0; i--) {
          var ts = now - i * 86400, key = localDay(ts), n = (per[key] || {})[k] || 0, cell = el('i', 'cell');
          cell.style.background = SEQ[seqStep(n)]; cell.title = day(ts) + ' · ' + KIND[k][0] + ': ' + n; heat.appendChild(cell);
        }
      });
      if (kinds.length) {
        heat.appendChild(el('span'));
        for (var j = cols - 1; j >= 0; j--) { var lab = el('span', 'text-center', (j % Math.ceil(cols / 7) === 0) ? (j === 0 ? 'today' : day(now - j * 86400).replace(/^\w+,?\s*/, '')) : ''); heat.appendChild(lab); }
      }
      // timeline
      var tl = clear($('#srvTimeline')), shown = items.filter(function (r) { return !state.incKind || r.kind === state.incKind; }), last = '';
      $('#srvIncSub').textContent = shown.length + ' event' + (shown.length === 1 ? '' : 's') + ' · from the kernel log, Docker, earlyoom, sshd and fail2ban' + (d.journal && d.journal.indexOf('ok') !== 0 ? ' · journal: ' + d.journal : '');
      shown.slice(0, 300).forEach(function (r) {
        var k = localDay(r.ts);
        if (k !== last) { tl.appendChild(el('div', 'srv-day', day(r.ts))); last = k; }
        var ev = el('div', 'srv-ev ' + r.severity), info = KIND[r.kind] || [r.kind, 'bi-dot'];
        var body = el('div'); add(body, el('b', '', r.title), r.detail ? el('p', '', r.detail) : null);
        var meta = el('div', 'meta');
        meta.appendChild(r.severity === 'critical' ? badge('crit', 'Critical', 'bi-exclamation-octagon-fill') : r.severity === 'warning' ? badge('warn', 'Warning', 'bi-exclamation-triangle-fill') : badge('mute', 'Info'));
        if (r.container) meta.appendChild(el('span', 'srv-chip', r.container));
        meta.appendChild(el('span', 'srv-tiny', r.source));
        body.appendChild(meta);
        var ic = el('div', 'ic'); ic.appendChild(icon(info[1]));
        add(ev, el('time', '', clock(r.ts)), ic, body);
        tl.appendChild(ev);
      });
      if (!shown.length) tl.appendChild(el('div', 'srv-empty', 'No incidents.'));
    }).catch(function () { /* ignore */ }).then(function () { pane.classList.remove('srv-loading'); });
  }

  // ───────────────────────── security ─────────────────────────
  function rankList(box, rows, labelFn, valueFn, color, extraFn) {
    clear(box);
    var max = rows.reduce(function (m, r) { return Math.max(m, valueFn(r)); }, 1);
    rows.forEach(function (r) {
      var row = el('div'), lab = el('span', 'text-truncate'); add(lab, labelFn(r));
      var right = el('span', 'd-inline-flex gap-2 align-items-center srv-num'); add(right, el('b', '', String(valueFn(r))));
      if (extraFn) extraFn(r, right);
      add(row, lab, right, bar(valueFn(r) / max, color));
      box.appendChild(row);
    });
    if (!rows.length) box.appendChild(el('div', 'srv-empty', 'None.'));
  }
  function loadSecurity() {
    var pane = $('[data-pane="security"]'); pane.classList.add('srv-loading');
    return api('security', { hours: state.secHours }).then(function (d) {
      var tot = d.totals || {}, fails = (tot.fail || 0) + (tot.invalid || 0), pwLogins = (d.logins || []).filter(function (l) { return l.method === 'password' && Date.now() / 1000 - l.ts < state.secHours * 3600; }).length;
      var banned = (d.top_ips || []).filter(function (r) { return r.banned; }).length, cfg = d.ssh_settings || {};
      var tiles = clear($('#srvSecTiles'));
      [['Failed attempts', fails.toLocaleString(), (tot.invalid || 0).toLocaleString() + ' on accounts that do not exist', fails > 500 ? 'warn' : null],
        ['Attacking addresses', String(tot.unique_ips || 0), 'distinct IPs', null],
        ['Bans', String(tot.ban || 0), banned + ' of the top addresses banned now', !(tot.ban || 0) && fails > 50 ? 'warn' : null],
        ['Successful logins', String(tot.ok || 0), 'in this period', null],
        ['Password logins', String(pwLogins), cfg.password_auth === 'no' ? 'password logins are off' : 'password logins are allowed', pwLogins || cfg.password_auth !== 'no' ? 'warn' : null]
      ].forEach(function (t) { var p = el('section', 'panel srv-stat'); add(p, el('small', '', t[0]), el('strong', '', t[1]), el('span', '', t[2])); if (t[3]) p.appendChild(statusBadge(t[3])); tiles.appendChild(p); });
      var rh = clear($('#srvRhythm'));
      (d.rhythm || []).forEach(function (r) {
        var c = el('div', 'srv-callout warn mb-3'); c.appendChild(icon('bi-clock-history'));
        add(c, add(el('div'), el('b', '', r.count + ' logins about every hour (at :' + r.minute + ') as ' + r.user + ' from ' + r.ips.join(', ')),
          el('div', 'srv-muted', dayTime(r.start) + ' → ' + dayTime(r.end) + '. A client or script reconnecting by itself? If it is not yours, change the password now and switch to SSH keys.')));
        rh.appendChild(c);
      });
      var labels = d.t.map(function (x) { return x * 1000; });
      var mk = function (lab, arr, col, top) { return { label: lab, data: labels.map(function (x, i) { return { x: x, y: arr[i] || 0 }; }), backgroundColor: col, borderColor: '#fff', borderWidth: { top: top ? 0 : 2, left: 0, right: 0, bottom: 0 }, borderRadius: top ? { topLeft: 4, topRight: 4 } : 0, borderSkipped: false, stack: 's', barPercentage: 0.9, categoryPercentage: 0.92 }; };
      var ds = [mk('Accounts that do not exist', d.series.invalid || [], C.s[0], false), mk('Wrong password, real account', d.series.fail || [], C.s[1], true)];
      var opts = chartOpts(function (x) { return Math.round(x).toLocaleString(); }, state.secHours * 3600, 3600, function (o) {
        o.scales.y.stacked = true; o.scales.x.stacked = true; o.scales.x.offset = true; o.plugins.legend.labels.boxHeight = 10; o.plugins.legend.labels.boxWidth = 10; o.plugins.tooltip.boxHeight = 10;
        o.scales.x.min = labels[0] - 1800000; o.scales.x.max = labels[labels.length - 1] + 1800000;
      });
      opts.plugins.tooltip.callbacks.footer = function () { return []; };
      if (state.charts.chSsh) { state.charts.chSsh.data.datasets = ds; state.charts.chSsh.options = opts; state.charts.chSsh.update('none'); }
      else if (window.Chart) state.charts.chSsh = new window.Chart(document.getElementById('chSsh'), { type: 'bar', data: { datasets: ds }, options: opts });
      var bans = {};
      rankList($('#srvIps'), d.top_ips || [], function (r) { return add(el('span', 'srv-mono'), r.ip); }, function (r) { return r.n; }, C.s[1], function (r, right) {
        if (r.bans >= 2) right.insertBefore(badge(d.bans_grow ? 'mute' : 'warn', 'banned ' + r.bans + '×', 'bi-arrow-repeat'), right.firstChild);
        else if (r.banned) right.insertBefore(badge('good', 'banned', 'bi-slash-circle'), right.firstChild);
        var b = el('button', 'srv-copy'); b.type = 'button'; b.title = 'Copy a firewall rule that blocks ' + r.ip; b.appendChild(icon('bi-clipboard'));
        b.addEventListener('click', function () { copy('ufw insert 1 deny from ' + r.ip, b); });
        right.appendChild(b); bans[r.ip] = r.banned;
      });
      rankList($('#srvUsers'), d.top_users || [], function (r) { return add(el('span', 'srv-mono'), r.user || '(empty)'); }, function (r) { return r.n; }, C.s[0]);
      var cfgBox = clear($('#srvSshCfg'));
      [['Password authentication', cfg.password_auth === 'no', cfg.password_auth === 'no' ? 'off — keys only' : 'on'],
        ['Root login', cfg.root_login !== 'yes', cfg.root_login || '?'],
        ['Keyboard-interactive', cfg.kbd_auth === 'no' || cfg.password_auth === 'no', cfg.kbd_auth || '?']].forEach(function (x) {
        var row = el('div', 'd-flex justify-content-between align-items-center py-2 border-bottom'); add(row, el('span', 'small', x[0]), badge(x[1] ? 'good' : 'warn', x[2], x[1] ? 'bi-check-circle-fill' : 'bi-exclamation-triangle-fill')); cfgBox.appendChild(row);
      });
      var grow = el('div', 'd-flex justify-content-between align-items-center py-2 border-bottom');
      add(grow, el('span', 'small', 'Repeat attackers banned longer'), badge(d.bans_grow ? 'good' : 'warn', d.bans_grow ? 'yes, up to 4 weeks' : 'no', d.bans_grow ? 'bi-check-circle-fill' : 'bi-exclamation-triangle-fill'));
      cfgBox.appendChild(grow);
      cfgBox.appendChild(el('p', 'srv-tiny mt-2 mb-0', 'Switch to keys: add your public key to /root/.ssh/authorized_keys, log in with it in a second window, then put PasswordAuthentication no and PermitRootLogin prohibit-password in /etc/ssh/sshd_config.d/10-taptap.conf, check with sshd -t and run systemctl reload ssh.'));
      var tb = clear($('#srvLogins tbody'));
      (d.logins || []).forEach(function (l) {
        var tr = el('tr'); add(tr, add(el('td'), dayTime(l.ts), el('span', 'srv-tiny', ' · ' + ago(l.ts))), add(el('td'), el('b', '', l.user)), add(el('td', 'srv-mono'), l.ip),
          add(el('td'), l.method === 'publickey' ? badge('good', 'Key', 'bi-key') : badge('warn', l.method === 'password' ? 'Password' : l.method, 'bi-exclamation-triangle-fill')));
        tb.appendChild(tr);
      });
      if (!(d.logins || []).length) { var tr = el('tr'), td = el('td', 'srv-empty', 'No logins recorded' + (d.journal && d.journal.indexOf('ok') !== 0 ? ' (journal: ' + d.journal + ')' : '') + '.'); td.colSpan = 4; tr.appendChild(td); tb.appendChild(tr); }
    }).catch(function () { /* ignore */ }).then(function () { pane.classList.remove('srv-loading'); });
  }

  // ───────────────────────── tasks ─────────────────────────
  function ms(x) { x = Number(x) || 0; return x >= 60000 ? (x / 60000).toFixed(1) + ' min' : x >= 1000 ? (x / 1000).toFixed(1) + ' s' : Math.round(x) + ' ms'; }
  function loadTasks() {
    return api('tasks').then(function (d) {
      var tasks = d.tasks || [], runs = tasks.reduce(function (s, t) { return s + t.runs; }, 0);
      $('#srvTaskSub').textContent = tasks.length + ' tasks · ' + runs.toLocaleString() + ' runs recorded';
      rankList($('#srvTaskGrow'), tasks.filter(function (t) { return t.grew_mb_total > 0; }).slice(0, 8), function (t) { return el('span', 'srv-mono', t.task); }, function (t) { return t.grew_mb_total; }, C.s[1], function (t, right) { right.firstChild.textContent = t.grew_mb_total.toLocaleString() + ' MB'; });
      var byTime = tasks.slice().sort(function (a, b) { return b.ms_total - a.ms_total; }).slice(0, 8);
      rankList($('#srvTaskTime'), byTime, function (t) { return el('span', 'srv-mono', t.task); }, function (t) { return t.ms_total; }, C.s[0], function (t, right) { right.firstChild.textContent = ms(t.ms_total); });
      var tb = clear($('#srvTasks tbody'));
      tasks.forEach(function (t) {
        var tr = el('tr');
        add(tr, add(el('td'), el('b', 'srv-mono', t.task)), el('td', 'r srv-num', t.runs.toLocaleString()), add(el('td', 'r srv-num'), t.failures ? badge('crit', String(t.failures)) : '0'),
          el('td', 'r srv-num', ms(t.avg_ms)), el('td', 'r srv-num', ms(t.max_ms)), add(el('td', 'r srv-num'), t.grew_mb_total >= 50 ? badge('warn', t.grew_mb_total + ' MB', 'bi-exclamation-triangle-fill') : t.grew_mb_total + ' MB'),
          el('td', 'r srv-num', t.grew_mb_max + ' MB'), el('td', 'r srv-num', t.rss_mb_max + ' MB'), el('td', 'r srv-num', ago(t.last_at)));
        tb.appendChild(tr);
      });
      if (!tasks.length) { var tr0 = el('tr'), td0 = el('td', 'srv-empty', 'Nothing recorded yet — the workers report here once they run the updated code.'); td0.colSpan = 9; tr0.appendChild(td0); tb.appendChild(tr0); }
      var rb = clear($('#srvRuns tbody'));
      (d.recent || []).slice(0, 40).forEach(function (r) {
        var tr = el('tr'); if (r.grew >= 20480) tr.style.background = '#fffaf0';
        add(tr, el('td', 'srv-num', clock(r.t) + ' · ' + ago(r.t)), add(el('td'), el('span', 'srv-mono', r.task), r.ok ? null : badge('crit', 'failed')), el('td', 'srv-tiny', r.worker),
          el('td', 'r srv-num', ms(r.ms)), el('td', 'r srv-num', r.grew ? (r.grew / 1024).toFixed(1) + ' MB' : '–'), el('td', 'r srv-num', Math.round(r.rss / 1024) + ' MB'));
        rb.appendChild(tr);
      });
    }).catch(function () { /* ignore */ });
  }

  // ───────────────────────── loops & tabs ─────────────────────────
  function loadOverview() {
    return api('overview').then(function (ov) {
      state.ov = ov; state.lastOk = Date.now();
      renderHero(ov); renderAlerts(ov.alerts);
      if (state.tab === 'overview') { renderGauges(ov); renderMemory(ov); renderNow(ov); renderCtrTable(ov); renderTop(ov); }
      if (state.tab === 'docker') renderDocker(ov);
    }).catch(function () { /* down card shown */ });
  }
  function loadChecks() { return api('checks').then(renderChecks).catch(function () { /* ignore */ }); }

  function show(tab) {
    if (!$('[data-pane="' + tab + '"]')) tab = 'overview';
    state.tab = tab;
    $$('.srv-tabs [data-tab]').forEach(function (b) { b.setAttribute('aria-selected', b.getAttribute('data-tab') === tab ? 'true' : 'false'); });
    $$('[data-pane]').forEach(function (p) { p.hidden = p.getAttribute('data-pane') !== tab; });
    if (history.replaceState) history.replaceState(null, '', '#' + tab);
    if (state.ov) { if (tab === 'overview') { renderGauges(state.ov); renderMemory(state.ov); renderNow(state.ov); renderCtrTable(state.ov); renderTop(state.ov); } if (tab === 'docker') renderDocker(state.ov); }
    if (tab === 'history') loadHistory();
    if (tab === 'incidents') loadIncidents();
    if (tab === 'security') loadSecurity();
    if (tab === 'tasks') loadTasks();
    if (tab === 'overview') loadChecks();
    document.dispatchEvent(new CustomEvent('srv:tab', { detail: tab }));
    Object.keys(state.charts).forEach(function (k) { state.charts[k].resize(); });
  }
  $$('.srv-tabs [data-tab]').forEach(function (b) { b.addEventListener('click', function () { show(b.getAttribute('data-tab')); }); });
  $$('[data-goto]').forEach(function (b) { b.addEventListener('click', function () { show(b.getAttribute('data-goto')); window.scrollTo({ top: $('.srv-tabs').offsetTop - 20, behavior: 'smooth' }); }); });
  function seg(boxSel, attr, setter) {
    $$(boxSel + ' button').forEach(function (b) {
      b.addEventListener('click', function () {
        $$(boxSel + ' button').forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
        setter(b.getAttribute(attr));
      });
    });
  }
  seg('#srvRange', 'data-range', function (r) { state.range = r; loadHistory(); });
  seg('#srvIncDays', 'data-days', function (d) { state.incDays = Number(d); loadIncidents(); });
  seg('#srvSecHours', 'data-hours', function (h) { state.secHours = Number(h); loadSecurity(); });
  $('#srvLogCtr').addEventListener('change', function () { loadLogs(false); });
  $('#srvLogTail').addEventListener('change', function () { loadLogs(false); });
  $('#srvLogFind').addEventListener('input', function () { renderLogs(false); });
  $('#srvLogErr').addEventListener('change', function () { renderLogs(false); });
  $('#srvLogFollow').addEventListener('change', function () {
    clearInterval(logsState.timer);
    if (this.checked) logsState.timer = setInterval(function () { if (!document.hidden) loadLogs(true); }, 5000);
  });
  $('#srvLogs').addEventListener('hidden.bs.offcanvas', function () { clearInterval(logsState.timer); $('#srvLogFollow').checked = false; });
  $('#srvLogCopy').addEventListener('click', function () { copy(visibleLogText(), this); });
  $('#srvLogDl').addEventListener('click', function () {
    var blob = new Blob([logsState.lines.map(function (l) { return (l.t || '') + ' ' + l.line; }).join('\n')], { type: 'text/plain' });
    var a = el('a'); a.href = URL.createObjectURL(blob); a.download = (logsState.name || 'container') + '-logs.txt'; document.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  });
  $('#srvTaskReset').addEventListener('click', function () {
    if (!window.confirm('Reset the task counters? They start again from zero.')) return;
    fetch(RESET, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': CSRF } }).then(loadTasks);
  });

  var tick = 0;
  function loop() {
    if (!document.hidden) {
      var fast = state.tab === 'overview' || state.tab === 'docker';
      if (fast || tick % 6 === 0) loadOverview();
      if (tick % 12 === 0) loadRibbon();
      if (state.tab === 'history' && tick % 12 === 11) loadHistory();
      if (state.tab === 'tasks' && tick % 3 === 2) loadTasks();
      if (state.tab === 'incidents' && tick % 12 === 11) loadIncidents();
      if (state.tab === 'security' && tick % 24 === 23) loadSecurity();
      if (state.tab === 'overview' && tick % 24 === 23) loadChecks();
      if (state.lastOk && Date.now() - state.lastOk > 30000) { var lv = $('#srvLive'); lv.classList.add('stale'); lv.lastChild.textContent = 'last update ' + ago(state.lastOk / 1000); }
    }
    tick++;
  }
  show((location.hash || '#overview').slice(1));
  loadOverview(); loadRibbon();
  setInterval(loop, 5000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) loadOverview(); });
})();
