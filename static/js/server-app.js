/* Platform › Server › Phone app — what the TapTap app on people's phones reports about itself: how calls went,
   crashes, Android's records of native crashes / freezes / kills, and calls the app never finished.
   Data: /platform/server/app/ (core/views_mobile_reports.py). Every value from the server is inserted as text. */
(function () {
  'use strict';
  var root = document.getElementById('app'), srv = document.getElementById('srv');
  if (!root || !srv) return;
  var css = getComputedStyle(srv);
  function v(n) { return css.getPropertyValue(n).trim(); }
  // how a call ended is a state: status colours, each always shown with an icon and a label
  var ENDS = [
    { key: 'ok', label: 'Ended normally', color: v('--good'), icon: 'bi-check-circle-fill' },
    { key: 'failed', label: 'Could not connect', color: v('--warn'), icon: 'bi-exclamation-triangle-fill' },
    { key: 'dropped', label: 'Line dropped', color: v('--serious'), icon: 'bi-wifi-off' },
    { key: 'crashed', label: 'App closed during the call', color: v('--crit'), icon: 'bi-x-octagon-fill' }
  ];
  var KIND = {
    crash: ['crit', 'Crash', 'bi-bug-fill'], native: ['crit', 'Native crash', 'bi-cpu'], anr: ['warn', 'Froze', 'bi-hourglass-split'],
    killed: ['warn', 'Closed by phone', 'bi-battery-half'], call_lost: ['crit', 'Closed in a call', 'bi-telephone-x-fill'],
    error: ['mute', 'Error', 'bi-exclamation-circle'], call: ['info', 'Call', 'bi-telephone']
  };

  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined && text !== null) e.textContent = String(text); return e; }
  function icon(n) { var i = el('i', 'bi ' + n); i.setAttribute('aria-hidden', 'true'); return i; }
  function add(p) { for (var i = 1; i < arguments.length; i++) { var k = arguments[i]; if (k !== null && k !== undefined && k !== false) p.appendChild(typeof k === 'string' ? document.createTextNode(k) : k); } return p; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function badge(kind, text, ic) { var b = el('span', 'srv-badge ' + kind); if (ic) b.appendChild(icon(ic)); add(b, text); return b; }
  function kindBadge(k) { var x = KIND[k] || ['mute', k, 'bi-question-circle']; return badge(x[0], x[1], x[2]); }
  function dur(s) { s = Math.max(0, Math.round(s || 0)); var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? d + ' d ' + h + ' h' : h ? h + ' h ' + m + ' min' : m ? m + ' min' : s + ' s'; }
  function ago(ts) { if (!ts) return '–'; var s = Date.now() / 1000 - ts; return s < 60 ? 'just now' : dur(s) + ' ago'; }
  var fDT = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  var fD = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' });
  var fT = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  function when(ts) { return fDT.format(new Date(ts * 1000)); }
  function nf(n) { return (Number(n) || 0).toLocaleString(); }

  var S = { days: 7, data: null, chart: null, visible: false, timer: null };

  function get(url) {
    return fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) {
      if (r.redirected || (r.headers.get('Content-Type') || '').indexOf('json') < 0) { location.reload(); throw new Error('signed out'); }
      return r.json();
    });
  }

  function load() {
    return get(root.dataset.health + '?days=' + S.days).then(function (d) { S.data = d; render(d); }).catch(function () { /* next refresh */ });
  }

  function render(d) {
    var c = d.calls, k = d.crashes;
    var cnt = $('#srvCountApp'); cnt.textContent = String(k.total); cnt.className = 'count' + (k.total ? ' crit' : '');
    $('#appStamp').textContent = 'Updated ' + fT.format(new Date());
    renderTiles(c, k);
    renderChart(c.series);
    renderTop(d.top);
    rank($('#appByVersion'), k.by_version, function (r) { return r.app_version || 'unknown'; });
    rank($('#appByDevice'), k.by_device, function (r) { return r.device_name || 'unknown'; });
    renderRecent(d.recent);
  }

  function tile(title, value, sub, extra) {
    var p = el('section', 'panel srv-stat'); add(p, el('small', '', title), el('strong', '', value), el('span', '', sub));
    if (extra) p.appendChild(extra);
    return p;
  }
  function level(x, warn, crit) { return x === null || x === undefined ? null : x >= crit ? 'crit' : x >= warn ? 'warn' : 'good'; }
  var LV = { good: ['good', 'Good', 'bi-check-circle-fill'], warn: ['warn', 'Fair', 'bi-exclamation-triangle-fill'], crit: ['crit', 'Poor', 'bi-x-octagon-fill'] };

  function renderTiles(c, k) {
    var box = clear($('#appTiles'));
    var okLv = c.ok_share === null ? null : c.ok_share >= 95 ? 'good' : c.ok_share >= 85 ? 'warn' : 'crit';
    var chips = el('div', 'd-flex flex-wrap gap-1 mt-1');
    if (okLv) chips.appendChild(badge(LV[okLv][0], c.ok_share + '% ended well', LV[okLv][2]));
    box.appendChild(tile('Calls · ' + S.days + ' days', nf(c.total), c.total ? nf(c.bad) + ' did not end well' : 'No calls reported yet', chips));
    box.appendChild(tile('Talk time', dur(c.talk_secs), c.avg_secs ? 'about ' + dur(c.avg_secs) + ' per connected call' : '–'));
    var q = el('div', 'd-flex flex-wrap gap-1 mt-1'), rl = level(c.rtt_ms, 250, 500), ll = level(c.loss_pct, 3, 8);
    if (rl) q.appendChild(badge(LV[rl][0], 'Round trip ' + LV[rl][1].toLowerCase(), LV[rl][2]));
    if (ll) q.appendChild(badge(LV[ll][0], 'Lost audio ' + LV[ll][1].toLowerCase(), LV[ll][2]));
    box.appendChild(tile('Call quality', c.rtt_ms === null ? '–' : c.rtt_ms + ' ms',
      (c.loss_pct === null ? '' : c.loss_pct + '% audio lost · ') + (c.relay_share === null ? '' : c.relay_share + '% through the relay'), q));
    var kinds = Object.keys(k.by_kind || {}).map(function (x) { return (KIND[x] || [0, x])[1] + ' ' + k.by_kind[x]; }).join(' · ');
    box.appendChild(tile('Crashes & kills', nf(k.total), k.total ? 'on ' + nf(k.phones) + ' phone' + (k.phones === 1 ? '' : 's') + ' · ' + kinds : 'None reported', null));
  }

  function renderChart(series) {
    var lg = clear($('#appLegend'));
    ENDS.forEach(function (e) {
      var sp = el('span'), sw = el('i'); sw.style.background = e.color;
      var tot = series.reduce(function (s, r) { return s + (r[e.key] || 0); }, 0);
      add(sp, sw, e.label + ' ', el('b', '', nf(tot))); lg.appendChild(sp);
    });
    var labels = series.map(function (r) { return fD.format(new Date(r.day + 'T12:00:00')); });
    var sets = ENDS.map(function (e) {
      return { label: e.label, data: series.map(function (r) { return r[e.key] || 0; }), backgroundColor: e.color, borderColor: v('--surface') || '#fff',
        borderWidth: { top: 2, bottom: 0, left: 0, right: 0 }, borderRadius: 4, borderSkipped: false, stack: 'calls', maxBarThickness: 34 };
    });
    if (S.chart) { S.chart.data.labels = labels; S.chart.data.datasets.forEach(function (ds, i) { ds.data = sets[i].data; }); S.chart.update('none'); return; }
    if (!window.Chart) return;
    S.chart = new window.Chart($('#appCallsChart'), {
      type: 'bar', data: { labels: labels, datasets: sets },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { display: false }, tooltip: { callbacks: { footer: function (items) { var t = items.reduce(function (s, i) { return s + i.parsed.y; }, 0); return t + ' call' + (t === 1 ? '' : 's'); } } } },
        scales: {
          x: { stacked: true, grid: { display: false }, ticks: { color: v('--ink3'), maxRotation: 0, autoSkip: true } },
          y: { stacked: true, beginAtZero: true, grid: { color: v('--grid') }, border: { display: false }, ticks: { color: v('--ink3'), precision: 0 } }
        }
      }
    });
  }

  function renderTop(rows) {
    var box = clear($('#appTop'));
    if (!rows.length) { box.appendChild(el('div', 'srv-empty', 'No problems reported in this period.')); return; }
    rows.forEach(function (r) {
      var b = el('button', 'app-issue'); b.type = 'button';
      var head = el('div', 'd-flex align-items-center gap-2'); add(head, kindBadge(r.kind), el('b', 'app-count srv-num', r.count + '×'));
      add(b, head, el('div', 'app-title srv-mono', r.title),
        el('div', 'srv-tiny', r.phones + ' phone' + (r.phones === 1 ? '' : 's') + ' · ' + (r.versions.filter(Boolean).join(', ') || 'version unknown') + ' · last ' + ago(r.last)));
      if (r.sample) b.addEventListener('click', function () { open(r.sample); });
      box.appendChild(b);
    });
  }

  function rank(box, rows, labelFn) {
    clear(box);
    var max = rows.reduce(function (m, r) { return Math.max(m, r.n); }, 1);
    rows.forEach(function (r) {
      var row = el('div'), bar = el('div', 'srv-bar'), fill = el('i');
      fill.style.width = (r.n / max * 100).toFixed(1) + '%'; fill.style.background = v('--s1'); bar.appendChild(fill);
      add(row, el('span', 'text-truncate', labelFn(r)), el('b', 'srv-num', String(r.n)), bar);
      box.appendChild(row);
    });
    if (!rows.length) box.appendChild(el('div', 'srv-empty', 'Nothing yet.'));
  }

  function renderRecent(rows) {
    var tb = clear($('#appRecent tbody'));
    rows.forEach(function (r) {
      var tr = el('tr', 'app-row'); tr.tabIndex = 0;
      add(tr, el('td', 'srv-num text-nowrap', when(r.at)), add(el('td'), kindBadge(r.kind)), add(el('td', 'grow'), el('div', 'text-truncate srv-mono', r.title)),
        el('td', 'srv-num', r.app || '–'), el('td', 'text-nowrap', (r.device || '–') + (r.os ? ' · ' + r.os : '')),
        el('td', 'text-nowrap', [r.user, r.business].filter(Boolean).join(' · ') || '–'));
      tr.addEventListener('click', function () { open(r.id); });
      tr.addEventListener('keydown', function (e) { if (e.key === 'Enter') open(r.id); });
      tb.appendChild(tr);
    });
    if (!rows.length) { var tr0 = el('tr'), td = el('td', 'srv-empty', 'Nothing reported yet. Phones report here once they run app 1.9 or newer.'); td.colSpan = 6; tr0.appendChild(td); tb.appendChild(tr0); }
  }

  // ───────── one report ─────────
  function open(id) {
    get(root.dataset.report.replace(/0\/$/, id + '/')).then(function (d) {
      if (!d.ok) return;
      var r = d.report, data = r.data || {};
      $('#appReportTitle').textContent = r.title;
      $('#appReportSub').textContent = when(r.at) + ' · ' + (r.device || 'phone') + (r.os ? ' · ' + r.os : '') + ' · app ' + (r.app || '?');
      var body = clear($('#appReportBody'));
      var facts = el('div', 'd-flex flex-wrap gap-2 mb-3');
      add(facts, kindBadge(r.kind));
      if (r.user || r.business) facts.appendChild(badge('mute', [r.user, r.business].filter(Boolean).join(' · '), 'bi-person'));
      if (data.exit) facts.appendChild(badge('mute', 'Android: ' + data.exit, 'bi-android2'));
      if (data.status) facts.appendChild(badge('mute', 'status ' + data.status, 'bi-hash'));
      body.appendChild(facts);
      var call = data.call || (r.kind === 'call' ? data : null);
      if (call && (call.secs !== undefined || call.rtt !== undefined)) {
        var g = el('div', 'srv-grid g4 mb-3');
        [['Talked', dur(call.secs || 0)], ['Round trip', call.rtt !== undefined && call.rtt !== null ? call.rtt + ' ms' : '–'],
          ['Lost audio', call.loss !== undefined && call.loss !== null ? call.loss + '%' : '–'], ['Path', call.path || '–']].forEach(function (f) {
          var t = el('div', 'srv-stat'); add(t, el('small', '', f[0]), el('strong', '', f[1])); g.appendChild(t);
        });
        body.appendChild(g);
        if (call.end) body.appendChild(add(el('p', 'small'), 'Ended: ', el('b', '', call.end), call.reconnects ? ' · reconnected ' + call.reconnects + '×' : ''));
      }
      var trail = data.trail || [];
      if (trail.length) {
        add(body, el('h6', 'fw-bold mt-2', 'What the app did before'));
        var list = el('ol', 'app-trail'), t0 = trail[trail.length - 1].t;
        trail.slice().reverse().forEach(function (b, i) {
          var li = el('li', i === 0 ? 'last' : '');
          var dt = (t0 - b.t) / 1000;
          add(li, el('span', 'srv-num srv-tiny', i === 0 ? fT.format(new Date(b.t)) : '−' + (dt < 60 ? dt.toFixed(1) + ' s' : dur(dt))), el('span', 'srv-mono', b.m));
          list.appendChild(li);
        });
        body.appendChild(list);
      }
      if (r.detail) {
        var head = el('div', 'd-flex align-items-center mt-3 mb-1'); add(head, el('h6', 'fw-bold m-0', 'Stack trace'));
        var cp = el('button', 'srv-btn ms-auto'); cp.type = 'button'; add(cp, icon('bi-clipboard'), ' Copy');
        cp.addEventListener('click', function () { if (navigator.clipboard) navigator.clipboard.writeText(r.detail).then(function () { cp.textContent = 'Copied'; }); });
        head.appendChild(cp); body.appendChild(head);
        body.appendChild(el('pre', 'srv-console app-trace', r.detail));
      }
      if (window.bootstrap) window.bootstrap.Offcanvas.getOrCreateInstance($('#appReport')).show();
    }).catch(function () { /* ignore */ });
  }

  $$('#appDays button').forEach(function (b) {
    b.addEventListener('click', function () {
      $$('#appDays button').forEach(function (x) { x.classList.toggle('active', x === b); });
      S.days = Number(b.getAttribute('data-days')) || 7; load();
    });
  });
  document.addEventListener('srv:tab', function (e) {
    S.visible = e.detail === 'app';
    clearInterval(S.timer);
    if (S.visible) { load(); S.timer = setInterval(load, 60000); }
  });
  if (location.hash === '#app') { S.visible = true; load(); S.timer = setInterval(load, 60000); }
  else get(root.dataset.health + '?days=7').then(function (d) { var k = d.crashes || { total: 0 }, c = $('#srvCountApp'); c.textContent = String(k.total); c.className = 'count' + (k.total ? ' crit' : ''); }).catch(function () { /* ignore */ });
})();
