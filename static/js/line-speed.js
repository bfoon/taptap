/* Speed & main line — the Internet lines page (core/line_speed.py).
 *
 *  The road     this device → TapTap → router → internet, each hop measured
 *  Line cards   live download / upload (a 3-minute sparkline), tested speed, how full it is, may it be main
 *  Main line    "I choose" (Make main, with what will happen) or "Automatic" (the fastest working line)
 *  Advice       what to do, most urgent first, with a button when there is one
 */
(function () {
  'use strict';
  var cfg = document.getElementById('lsUrls'), root = document.getElementById('lineSpeed');
  if (!cfg || !root) return;
  var U = JSON.parse(cfg.textContent);
  var B = window.TTBoard || {};
  var esc = B.esc || function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var toast = B.toast || function (m) { window.alert(m); };
  var ask = B.ask || function (o) { return Promise.resolve(window.confirm(o.title)); };
  var COLORS = B.COLORS || ['#5aa1ff', '#3ddc97', '#ffb547', '#c792ff', '#ff7a90', '#4fd1e0'];
  var S = { st: null, hist: {}, watching: [], watchTimer: 0, you: null, busy: false };
  var ICONS = { down: 'bi-x-octagon', swap: 'bi-arrow-left-right', speed: 'bi-speedometer2', full: 'bi-hourglass-split', loss: 'bi-reception-1',
                test: 'bi-play-circle', clock: 'bi-clock-history', reach: 'bi-cloud-slash', single: 'bi-plug', share: 'bi-diagram-3', auto: 'bi-magic', check: 'bi-check2-circle' };

  /* ───────── server ───────── */
  function csrf() { var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  function call(url, body) {
    var o = { credentials: 'same-origin', headers: { 'Accept': 'application/json', 'X-CSRFToken': csrf() } };
    if (body !== undefined) { o.method = 'POST'; o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    return fetch(url, o).then(function (r) {
      return r.json().catch(function () { return { ok: false, message: r.status === 404 ? 'This TapTap update is not installed on the server yet.' : 'TapTap answered ' + r.status + '.' }; });
    }, function () { return { ok: false, message: 'TapTap could not be reached.' }; });
  }
  function q(url, params) { return url + (url.indexOf('?') < 0 ? '?' : '&') + Object.keys(params).map(function (k) { return k + '=' + encodeURIComponent(params[k]); }).join('&'); }
  function fmt(m) { return m == null ? '–' : (m < 10 ? (+m).toFixed(1) : String(Math.round(m))); }

  /* ───────── drawing ───────── */
  root.innerHTML = '<div class="ls-head"><div><h3><i class="bi bi-speedometer2"></i> Speed &amp; main line</h3><p>Reading the lines…</p></div></div>' +
    '<div class="ls-lines"><div class="ls-skel"></div><div class="ls-skel"></div></div>';

  function spark(iface) {
    var h = S.hist[iface] || [];
    if (h.length < 2) return '<svg class="ls-spark" viewBox="0 0 100 34" preserveAspectRatio="none" aria-hidden="true"></svg>';
    var max = Math.max.apply(null, h.concat([0.5])), n = h.length, pts = h.map(function (v, i) { return [(i / (n - 1)) * 100, 32 - (v / max) * 28]; });
    var d = pts.map(function (p, i) { return (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1); }).join(' ');
    return '<svg class="ls-spark" viewBox="0 0 100 34" preserveAspectRatio="none" role="img" aria-label="Download over the last minutes, up to ' + fmt(max) + ' Mbit/s">' +
      '<path class="area" d="' + d + ' L100 34 L0 34 Z"/><path d="' + d + '" vector-effect="non-scaling-stroke"/></svg>';
  }

  function road(st) {
    var r = st.reach, carrying = (st.lines || []).filter(function (l) { return l.carrying; })[0];
    var hopYou = S.you != null ? '<b>' + S.you + ' ms</b>reply' : '<b>…</b>';
    var hopRouter = r && r.ok ? '<b>' + (r.api_ms != null ? r.api_ms + ' ms' : (r.ms != null ? r.ms + ' ms' : '✓')) + '</b>' + (r.mbps != null ? fmt(r.mbps) + ' Mbit/s' : 'reply') + (r.ago ? ' · ' + esc(r.ago) : '')
      : (r && r.running ? '<b>testing…</b>' : '<b>?</b>not measured');
    var hopNet = carrying && carrying.test ? '<b>' + fmt(carrying.test.mbps) + ' Mbit/s</b>' + esc(carrying.label) : (carrying ? '<b>?</b>' + esc(carrying.label) : '<b>?</b>');
    return '<div class="ls-road" aria-label="The road from you to the internet">' +
      '<span class="ls-node"><i class="bi bi-laptop"></i>You</span><span class="ls-hop">' + hopYou + '</span>' +
      '<span class="ls-node"><i class="bi bi-cloud"></i>TapTap</span><span class="ls-hop">' + hopRouter + '</span>' +
      '<span class="ls-node"><i class="bi bi-router"></i>' + esc(st.router.name) + '</span><span class="ls-hop">' + hopNet + '</span>' +
      '<span class="ls-node"><i class="bi bi-globe2"></i>Internet</span>' +
      (st.can_manage !== false ? '<button type="button" class="btn btn-sm btn-light" data-act="reach"' + (st.running ? ' disabled' : '') + '><i class="bi bi-arrow-repeat"></i> Test TapTap ↔ router</button>' : '') +
      '</div>';
  }

  function card(l, i, st) {
    var v = l.verdict || {}, t = l.test, run = l.running;
    var cap = l.capacity, load = l.load, pct = load != null ? Math.min(100, Math.round(load * 100)) : null;
    var role = { main: 'Main', backup: 'Backup', resting: 'Main · down', off: 'Down', shared: 'Sharing', spare: 'Not used' }[l.role] || '';
    return '<article class="ls-card' + (l.role === 'main' ? ' main' : '') + (!l.up ? ' down' : '') + '" style="--c:' + COLORS[i % COLORS.length] + '" data-iface="' + esc(l.interface) + '">' +
      '<div class="ls-top"><span class="ls-dot' + (l.up ? '' : ' off') + '" aria-hidden="true"></span><b>' + esc(l.label) + '</b><small>' + esc(l.interface) + '</small>' +
      '<span class="ls-role ' + esc(l.role) + '">' + esc(role) + '</span></div>' +
      '<div class="ls-now" aria-live="polite"><span><i class="bi bi-arrow-down"></i><b data-rx>' + fmt(l.rx_mbps) + '</b>Mbit/s</span>' +
      '<span><i class="bi bi-arrow-up"></i><b data-tx>' + fmt(l.tx_mbps) + '</b>Mbit/s</span><span>now</span></div>' +
      '<div data-spark>' + spark(l.interface) + '</div>' +
      (cap ? '<div class="ls-cap"><div class="ls-bar" title="How full the line is now"><i data-bar class="' + (pct >= 85 ? 'hot' : pct >= 60 ? 'warm' : '') + '" style="width:' + (pct || 0) + '%"></i></div>' +
        '<span data-cap>' + (pct != null ? pct + '% of its ' + fmt(cap) + ' Mbit/s in use' : '') + '</span></div>' : '') +
      (t ? '<div class="ls-test"><span><b>' + fmt(t.mbps) + '</b> Mbit/s tested' + (t.approx ? ' (about)' : '') + '</span>' +
        (t.ms != null ? '<span>' + t.ms + ' ms</span>' : '') + (t.loss ? '<span>' + t.loss + '% lost</span>' : '') + '<span>' + esc(t.ago) + '</span></div>'
        : (l.last_test && !l.last_test.ok ? '<div class="ls-test"><span>Last test: ' + esc(l.last_test.note) + '</span></div>' : '')) +
      (run ? '<div class="ls-running"><span>' + (run.status === 'waiting' ? 'Waiting for the router' : 'Testing') + '</span><span class="bar"></span></div>' : '') +
      (v.text ? '<div class="ls-verdict ' + esc(v.state) + '">' + esc(v.text) + '</div>' : '') +
      (st.can_manage !== false ? '<div class="ls-acts">' +
        '<button type="button" class="btn btn-sm btn-outline-primary" data-act="test" data-iface="' + esc(l.interface) + '"' + (st.running || l.off ? ' disabled' : '') + '><i class="bi bi-speedometer"></i> Test</button>' +
        (st.lines.length > 1 && !l.carrying ? '<button type="button" class="btn btn-sm ' + (v.can_main ? 'btn-primary' : 'btn-light') + '" data-act="main" data-iface="' + esc(l.interface) + '"' +
          (!v.can_main && v.state !== 'untested' ? ' title="' + esc(v.text) + '"' : '') + (st.pending ? ' disabled' : '') + '>' +
          (v.state === 'untested' && l.up ? '<i class="bi bi-play"></i> Test &amp; make main' : '<i class="bi bi-signpost-split"></i> Make main') + '</button>' : '') +
        '</div>' : '') +
      '</article>';
  }

  function draw() {
    var st = S.st; if (!st) return;
    var auto = st.main.mode === 'auto';
    var adv = (st.advice || []).map(function (a, n) {
      return '<div class="ls-tip ' + esc(a.tone) + '"><i class="bi ' + (ICONS[a.icon] || 'bi-info-circle') + '"></i><div><b>' + esc(a.title) + '</b><p>' + esc(a.text) + '</p></div>' +
        (a.action && st.can_manage !== false ? '<button type="button" class="btn btn-sm btn-outline-primary" data-tip="' + n + '">' + esc(a.action.label) + '</button>' : '') + '</div>';
    }).join('');
    var hist = (st.main.history || []).slice(0, 3).map(function (h) { return esc(h.label) + ' (' + (h.mode === 'auto' ? 'automatic' : esc(h.by)) + ', ' + esc(new Date(h.at).toLocaleString()) + ')'; }).join(' · ');
    root.innerHTML =
      '<div class="ls-head"><div><h3><i class="bi bi-speedometer2"></i> Speed &amp; main line</h3>' +
      '<p>' + (st.lines.length > 1 ? 'Each line’s speed right now and when tested. The main line carries your customers; the router moves them to the backup by itself when it fails.'
        : 'This line’s speed right now and when tested.') + (st.stale ? ' <b>' + esc(st.stale) + '</b> — showing the last copy.' : '') + '</p></div>' +
      '<div class="ls-tools">' +
      (st.lines.length > 1 && st.can_manage !== false ? '<div class="ls-seg" role="group" aria-label="Who chooses the main line"><button type="button" data-mode="manual" aria-pressed="' + !auto + '">I choose</button>' +
        '<button type="button" data-mode="auto" aria-pressed="' + auto + '"><i class="bi bi-magic"></i> Automatic</button></div>' : '') +
      (st.can_manage !== false ? '<button type="button" class="btn btn-sm btn-primary" data-act="all"' + (st.running ? ' disabled' : '') + '><i class="bi bi-speedometer2"></i> ' + (st.running ? 'Testing…' : 'Test all lines') + '</button>' : '') +
      '</div></div>' +
      road(st) +
      '<div class="ls-lines">' + (st.lines.length ? st.lines.map(function (l, i) { return card(l, i, st); }).join('') :
        '<p class="text-secondary small">TapTap does not see an internet line on this router yet.</p>') + '</div>' +
      (adv ? '<div class="ls-advice" aria-label="Advice">' + adv + '</div>' : '') +
      (st.pending ? '<p class="ls-note"><i class="bi bi-hourglass-split"></i> An Internet lines change is on its way to the router — main-line buttons come back when it is confirmed.</p>' : '') +
      (auto && st.main.retest_hours ? '<p class="ls-note"><i class="bi bi-magic"></i> Automatic tests the lines every ' + st.main.retest_hours + ' h and keeps the fastest working one as main.</p>' : '') +
      (hist ? '<p class="ls-hist"><i class="bi bi-clock-history"></i> Main line: ' + hist + '</p>' : '');
  }

  function drawLive() {
    var st = S.st; if (!st) return;
    st.lines.forEach(function (l) {
      var el = root.querySelector('.ls-card[data-iface="' + CSS.escape(l.interface) + '"]'); if (!el) return;
      var rx = el.querySelector('[data-rx]'), tx = el.querySelector('[data-tx]'), sp = el.querySelector('[data-spark]'), bar = el.querySelector('[data-bar]'), cap = el.querySelector('[data-cap]');
      if (rx) rx.textContent = fmt(l.rx_mbps);
      if (tx) tx.textContent = fmt(l.tx_mbps);
      if (sp) sp.innerHTML = spark(l.interface);
      if (bar && l.capacity) {
        var pct = Math.min(100, Math.round(l.rx_mbps / l.capacity * 100));
        bar.style.width = pct + '%'; bar.className = pct >= 85 ? 'hot' : pct >= 60 ? 'warm' : '';
        if (cap) cap.textContent = pct + '% of its ' + fmt(l.capacity) + ' Mbit/s in use';
      }
    });
  }

  /* ───────── reading ───────── */
  function load() {
    return call(U.state).then(function (d) {
      if (!d.ok) { root.innerHTML = '<div class="ls-head"><div><h3><i class="bi bi-speedometer2"></i> Speed &amp; main line</h3><p>' + esc(d.message || 'Not available.') + '</p></div>' +
        '<div class="ls-tools"><button type="button" class="btn btn-sm btn-light" data-act="reload"><i class="bi bi-arrow-repeat"></i> Try again</button></div></div>'; return; }
      S.st = d;
      d.lines.forEach(function (l) { var h = S.hist[l.interface] = S.hist[l.interface] || []; if (!h.length) h.push(l.rx_mbps || 0); });
      draw();
      if (d.running) watchRunning();
    });
  }
  function you() {
    var t0 = performance.now();
    call(q(U.state, { ping: 1 })).then(function (d) { if (d.ok) { S.you = Math.round(performance.now() - t0); if (S.st) draw(); } });
  }
  function pulse() {
    if (document.hidden || !S.st) return;
    call(U.live).then(function (d) {
      if (!d.ok || !S.st) return;
      S.st.lines.forEach(function (l) {
        var r = d.rates[l.interface]; if (!r) return;
        l.rx_mbps = r.rx_mbps; l.tx_mbps = r.tx_mbps;
        var h = S.hist[l.interface] = S.hist[l.interface] || []; h.push(r.rx_mbps || 0); if (h.length > 36) h.shift();
      });
      drawLive();
      if ((d.running || []).length && !S.watching.length) { S.watching = d.running.map(function (t) { return t.id; }); watchTests(); }
    });
  }

  /* ───────── tests ───────── */
  function watchRunning() {
    call(U.live).then(function (d) { if (d.ok && (d.running || []).length) { S.watching = d.running.map(function (t) { return t.id; }); watchTests(); } });
  }
  function watchTests(then) {
    clearTimeout(S.watchTimer);
    if (!S.watching.length) return;
    S.watchTimer = setTimeout(function () {
      call(q(U.tests, { ids: S.watching.join(',') })).then(function (d) {
        if (!d.ok) { S.watching = []; return; }
        var left = d.tests.filter(function (t) { return t.running; });
        if (left.length) { watchTests(then); return; }
        S.watching = [];
        d.tests.forEach(function (t) { toast(t.kind === 'reach' ? 'TapTap ↔ router: ' + t.note : t.note, t.ok ? 'ok' : 'bad'); });
        load().then(function () { if (then) then(d.tests); });
      });
    }, 2500);
  }
  function startTest(what, iface, then) {
    if (S.busy) return; S.busy = true;
    var body = { action: 'test', what: what }; if (iface) body.interface = iface;
    call(U.state, body).then(function (d) {
      S.busy = false;
      if (!d.ok) { toast(d.message, 'bad'); return; }
      toast(d.message, 'wait');
      S.watching = d.tests.map(function (t) { return t.id; });
      if (S.st) { S.st.running = true; d.tests.forEach(function (t) { S.st.lines.forEach(function (l) { if (l.interface === t.interface) l.running = t; }); }); draw(); }
      watchTests(then);
    });
  }

  /* ───────── main line ───────── */
  function makeMain(iface) {
    call(q(U.main, { interface: iface })).then(function (p) {
      if (!p.ok) { toast(p.message, 'bad'); return; }
      if (p.already) { toast(p.label + ' is already the main line.'); return; }
      if (p.verdict && p.verdict.state === 'untested') {
        ask({ title: 'Test ' + p.label + ' first?', icon: 'bi-speedometer2', text: 'TapTap needs its speed before it can be the main line. Test it now — if it is fast enough, you can make it main right after.', ok: 'Test ' + p.label })
          .then(function (yes) { if (yes) startTest('line', iface, function (tests) { var t = tests[0]; if (t && t.ok) makeMain(iface); }); });
        return;
      }
      if (!p.can) { toast(p.verdict ? p.verdict.text : 'This line cannot be the main line.', 'bad'); return; }
      ask({ title: 'Make ' + p.label + ' the main line?', icon: 'bi-signpost-split',
            html: '<ul class="ls-effects">' + p.effects.map(function (e) { return '<li>' + esc(e) + '</li>'; }).join('') + '</ul>' +
              (p.verdict && p.verdict.state === 'weaker' ? '<p class="small text-warning-emphasis mb-0">' + esc(p.verdict.text) + '</p>' : ''),
            ok: 'Make ' + p.label + ' main' })
        .then(function (yes) {
          if (!yes) return;
          toast('Changing the main line on ' + S.st.router.name + '…', 'wait');
          call(U.state, { action: 'main', interface: iface }).then(function (d) {
            toast(d.message || (d.ok ? 'Done.' : 'It did not work.'), d.ok ? 'ok' : 'bad');
            setTimeout(load, 1500);
          });
        });
    });
  }
  function setMode(mode) {
    if (!S.st || S.st.main.mode === mode) return;
    if (mode === 'manual') {
      call(U.state, { action: 'manual' }).then(function (d) { toast(d.message, d.ok ? 'ok' : 'bad'); load(); });
      return;
    }
    var choices = (S.st.limits.retest_choices || [0, 6, 12, 24]).map(function (h) {
      return '<option value="' + h + '"' + (h === (S.st.main.retest_hours || 0) ? ' selected' : '') + '>' +
        (h ? 'Test the lines every ' + h + ' h (about ' + Math.round(26 * S.st.lines.length * 24 / h) + ' MB a day)' : 'Only when I test') + '</option>';
    }).join('');
    ask({ title: 'Let TapTap choose the main line?', icon: 'bi-magic',
          html: '<ul class="ls-effects"><li>The fastest working line (tested) becomes the main line; the others wait as backups.</li>' +
            '<li>TapTap only switches when another line is clearly faster (1.5×), at most every 30 minutes, with the usual safety timer.</li>' +
            '<li>A slow line (under ' + fmt(S.st.limits.min_main_mbps) + ' Mbit/s) or one losing pings is never made main.</li>' +
            '<li>When the main line fails, the router moves customers to the next one within seconds — no need to wait for TapTap.</li></ul>' +
            '<label class="form-label small mt-2 mb-1" for="lsRetest">Speed tests</label><select class="form-select form-select-sm" id="lsRetest">' + choices + '</select>',
          ok: 'Turn on Automatic' })
      .then(function (yes) {
        if (!yes) { draw(); return; }
        var sel = document.getElementById('lsRetest');
        toast('Turning on Automatic…', 'wait');
        call(U.state, { action: 'auto', retest_hours: sel ? +sel.value : 0 }).then(function (d) { toast(d.message, d.ok ? 'ok' : 'bad'); setTimeout(load, 1200); });
      });
  }

  root.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b || !root.contains(b)) return;
    if (b.dataset.mode) { setMode(b.dataset.mode); return; }
    if (b.dataset.tip !== undefined && S.st) {
      var a = S.st.advice[+b.dataset.tip].action;
      if (a.kind === 'main') makeMain(a.interface); else if (a.kind === 'test') startTest(a.interface ? 'line' : 'all', a.interface);
      return;
    }
    var act = b.dataset.act;
    if (act === 'all') startTest('all');
    else if (act === 'reach') startTest('reach');
    else if (act === 'test') startTest('line', b.dataset.iface);
    else if (act === 'main') makeMain(b.dataset.iface);
    else if (act === 'reload') load();
  });

  load().then(you);
  setInterval(pulse, 5000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) pulse(); });
})();
