/* Line fit — the Internet lines page (core/line_fit.py).
 *
 *  For every internet line: the largest packet it carries (fixed on the router when it is under 1,500 bytes),
 *  its port's power-over-cable, and how often the router restarted in the last 24 hours.
 */
(function () {
  'use strict';
  var cfg = document.getElementById('lfUrls'), root = document.getElementById('lineFit');
  if (!cfg || !root) return;
  var U = JSON.parse(cfg.textContent);
  var S = { st: null, timer: 0, busy: false, msg: '' };
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var BADGE = { ok: ['success', 'Full size'], fixed: ['primary', 'Fixed'], small: ['warning', 'Too small'], down: ['secondary', 'Down'],
                bad: ['danger', 'Broken'], unknown: ['secondary', 'Not tested'] };

  function csrf() { var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  function call(body) {
    var o = { credentials: 'same-origin', headers: { 'Accept': 'application/json', 'X-CSRFToken': csrf() } };
    if (body !== undefined) { o.method = 'POST'; o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    return fetch(U.fit, o).then(function (r) {
      return r.json().catch(function () { return { ok: false, message: r.status === 404 ? 'This TapTap update is not installed on the server yet.' : 'TapTap answered ' + r.status + '.' }; });
    }, function () { return { ok: false, message: 'TapTap could not be reached.' }; });
  }
  function ago(iso) {
    if (!iso) return '';
    var s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 172800 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago';
  }
  function running() { var t = S.st && S.st.test; return !!(t && (t.status === 'running' || t.status === 'waiting')); }

  function lineRow(l) {
    var b = BADGE[l.state] || BADGE.unknown;
    var size = l.mtu ? (l.mtu >= 1500 ? '1,500 bytes' : 'up to ' + l.mtu + ' bytes') : '—';
    var poe = l.poe ? ('Power out: ' + esc(l.poe) + (l.poe_status ? ' · ' + esc(l.poe_status) : '') + (l.poe_fixed ? ' → switched off' : '')) : '';
    return '<div class="d-flex gap-3 align-items-start py-2 border-top">' +
      '<span class="badge text-bg-' + b[0] + ' mt-1" style="min-width:84px">' + b[1] + '</span>' +
      '<div class="flex-grow-1"><div class="fw-semibold">' + esc(l.label) + ' <span class="text-secondary small">' + esc(l.interface) + '</span></div>' +
      '<div class="small">' + esc(l.text) + '</div>' +
      '<div class="small text-secondary">Packet size: ' + size + (l.mss ? ' · MSS ' + l.mss : '') + (poe ? ' · ' + poe : '') + '</div></div></div>';
  }

  function render() {
    var st = S.st || {}, t = st.test, r = (t && t.result) || {};
    var head = '<div class="card-body">' +
      '<div class="d-flex flex-wrap gap-2 align-items-start justify-content-between">' +
      '<div><h3 class="h6 mb-1"><i class="bi bi-rulers"></i> Line fit</h3>' +
      '<p class="small text-secondary mb-0">Checks from the router how big a packet each line really carries and makes customer connections fit — ' +
      'a line that passes pings but hangs pages and logins is fixed here. Also switches off power-over-cable on a line port that powers nothing.</p></div>' +
      '<button class="btn btn-sm btn-primary" id="lfRun"' + (running() || S.busy ? ' disabled' : '') + '><i class="bi bi-wrench-adjustable"></i> ' +
      (running() ? 'Checking…' : 'Check & fix lines') + '</button></div>';
    var up = '';
    if (st.uptime || st.restarts_24h) {
      var warn = st.restarts_24h > 0;
      up = '<div class="alert ' + (warn ? 'alert-warning' : 'alert-light') + ' small py-2 mt-3 mb-0">' +
        '<i class="bi ' + (warn ? 'bi-lightning-charge' : 'bi-clock-history') + '"></i> ' +
        (st.uptime ? 'Up for <b>' + esc(st.uptime) + '</b>. ' : '') +
        (warn ? 'Restarted <b>' + st.restarts_24h + '×</b> in the last 24 h (' + esc((st.restart_times || []).join(', ')) + '). ' +
          'Each restart signs every customer out — usually a power cut; a small UPS for the router and the modems keeps them online.' : 'No restarts noticed in the last 24 h.') +
        '</div>';
    }
    var body = '';
    if (S.msg) body += '<div class="small text-secondary mt-2">' + esc(S.msg) + '</div>';
    if (!t) {
      body += '<p class="small mt-3 mb-0">Not checked yet. It also runs by itself after the lines change, when a new line appears and once a day.</p>';
    } else if (running()) {
      body += '<p class="small mt-3 mb-0"><span class="spinner-border spinner-border-sm"></span> ' +
        (t.status === 'waiting' ? 'Waiting for the router’s next check-in…' : 'Testing every line from the router…') + '</p>';
    } else if (t.status === 'failed') {
      body += '<div class="alert alert-danger small mt-3 mb-0">' + esc(r.error || 'The check did not finish.') + '</div>';
    } else {
      body += '<div class="mt-3"><div class="d-flex justify-content-between"><b>' + esc(r.title || '') + '</b>' +
        '<span class="small text-secondary">' + (t.auto ? 'Automatic · ' : '') + ago(t.at) + '</span></div>' +
        (r.lines || []).map(lineRow).join('') + '</div>';
    }
    root.innerHTML = head + up + body + '</div>';
    var btn = document.getElementById('lfRun');
    if (btn) btn.addEventListener('click', run);
  }

  function load() {
    return call().then(function (d) {
      if (d && d.ok !== false) S.st = d;
      render();
      clearTimeout(S.timer);
      if (running()) S.timer = setTimeout(load, 4000);
    });
  }
  function run() {
    S.busy = true; S.msg = ''; render();
    call({ fix: true }).then(function (d) {
      S.busy = false;
      if (d && d.ok === false) { S.msg = d.message || 'Not started.'; render(); return; }
      S.st = d; S.msg = d.message || ''; render(); load();
    });
  }
  render();
  load();
})();
