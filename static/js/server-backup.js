/* Platform › Server › Backups — back up the database and the server setup, download, test, restore and switch back.
   Talks to /platform/server/backups/... (core/views_server.py), which relays to the backup helper (tools/backup).
   Every name and value that comes from the server is inserted as text, never as HTML. */
(function () {
  'use strict';
  var root = document.getElementById('bk'), srv = document.getElementById('srv');
  if (!root || !srv) return;
  var CSRF = srv.getAttribute('data-csrf');
  var U = {
    status: root.dataset.status, create: root.dataset.create,
    job: function (id) { return root.dataset.job.replace('JOB', id); },
    file: function (name, action) { return root.dataset.file.replace('NAME.tar', encodeURIComponent(name)).replace('ACTION', action); },
    db: function (name, action) { return root.dataset.db.replace('DBNAME', name).replace('ACTION', action); },
    upload: function (id) { return root.dataset.upload.replace('0123456789abcdef', id); },
    finish: function (id) { return root.dataset.finish.replace('0123456789abcdef', id); }
  };
  var css = getComputedStyle(srv);
  var C = { s1: css.getPropertyValue('--s1').trim(), s2: css.getPropertyValue('--s2').trim(), s3: css.getPropertyValue('--s3').trim(),
    s4: css.getPropertyValue('--s4').trim(), good: css.getPropertyValue('--good').trim(), crit: css.getPropertyValue('--crit').trim(),
    ink3: css.getPropertyValue('--ink3').trim(), axis: css.getPropertyValue('--axis').trim() };
  var ORIGIN = { nightly: ['Nightly', C.s1], manual: ['Made by hand', C.s2], uploaded: ['Uploaded', C.s3], safety: ['Before a restore', C.s4] };
  var KIND = { full: 'Everything', database: 'Database', setup: 'Setup' };

  // ───────── helpers ─────────
  function $(s, r) { return (r || document).querySelector(s); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined && text !== null) e.textContent = String(text); return e; }
  function icon(n) { var i = el('i', 'bi ' + n); i.setAttribute('aria-hidden', 'true'); return i; }
  function add(p) { for (var i = 1; i < arguments.length; i++) { var k = arguments[i]; if (k !== null && k !== undefined && k !== false) p.appendChild(typeof k === 'string' ? document.createTextNode(k) : k); } return p; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function svgEl(tag, attrs) { var e = document.createElementNS('http://www.w3.org/2000/svg', tag); for (var k in attrs) e.setAttribute(k, attrs[k]); return e; }
  function bytes(b) { b = Number(b) || 0; var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0; while (b >= 1024 && i < 4) { b /= 1024; i++; } return (i >= 2 ? b.toFixed(1) : Math.round(b)) + ' ' + u[i]; }
  function dur(s) { s = Math.max(0, Math.round(s || 0)); var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? d + ' d ' + h + ' h' : h ? h + ' h ' + m + ' min' : m ? m + ' min ' + (s % 60) + ' s' : s + ' s'; }
  function ago(ts) { var s = Date.now() / 1000 - ts; return s < 60 ? 'just now' : dur(s).replace(/ \d+ s$/, '') + ' ago'; }
  var fDT = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  var fT = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
  var fD = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' });
  function when(ts) { return fDT.format(new Date(ts * 1000)); }
  function badge(kind, text, ic) { var b = el('span', 'srv-badge ' + kind); if (ic) b.appendChild(icon(ic)); add(b, text); return b; }
  function btn(text, ic, cls, onClick) { var b = el('button', 'srv-btn ' + (cls || '')); b.type = 'button'; if (ic) b.appendChild(icon(ic)); add(b, text); if (onClick) b.addEventListener('click', onClick); return b; }
  function originOf(b) { return b.origin === 'uploaded' ? 'uploaded' : b.origin === 'safety' ? 'safety' : b.auto ? 'nightly' : 'manual'; }
  function nf(n) { return (Number(n) || 0).toLocaleString(); }

  function req(method, url, body) {
    var opts = { method: method, credentials: 'same-origin', headers: { Accept: 'application/json', 'X-CSRFToken': CSRF } };
    if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
    return fetch(url, opts).then(function (r) {
      var type = r.headers.get('Content-Type') || '';
      if (r.redirected || type.indexOf('json') < 0) { var e = new Error('signed-out'); e.signedOut = true; throw e; }
      return r.json().then(function (d) {
        if (r.status === 503 && d.unavailable) { showDown(d.error); var e2 = new Error(d.error); e2.down = true; throw e2; }
        if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
        $('#bkDown').hidden = true;
        return d;
      });
    });
  }
  function showDown(why) { $('#bkDown').hidden = false; $('#bkDownWhy').textContent = why || ''; }
  function toast(text, kind) {
    var t = el('div', 'bk-toast ' + (kind || '')); t.textContent = text; document.body.appendChild(t);
    setTimeout(function () { t.classList.add('out'); }, 3800); setTimeout(function () { t.remove(); }, 4400);
  }

  // ───────── state ─────────
  var S = { st: null, visible: false, jobTimer: null, jobId: null, modal: null, analysis: null, modalJob: false };

  function load() {
    return req('GET', U.status).then(function (st) { S.st = st; render(st); return st; }).catch(function (e) { if (e.signedOut) location.reload(); });
  }

  function render(st) {
    var backups = st.backups || [], withDb = backups.filter(function (b) { return b.kind !== 'setup' && !b.problem; });
    var newest = withDb[0], now = Date.now() / 1000;
    var cnt = $('#srvCountBk'); cnt.textContent = String(backups.length); cnt.className = 'count' + (!newest || now - newest.created > 36 * 3600 ? ' crit' : '');
    // hero
    var stateBox = clear($('#bkState')), level, head, sub;
    if (!newest) { level = 'warn'; head = 'No database backup yet'; }
    else if (now - newest.created > 36 * 3600) { level = 'warn'; head = 'Last backup ' + ago(newest.created); }
    else { level = 'good'; head = 'Last backup ' + ago(newest.created); }
    if (newest && newest.tested && !newest.tested.ok) level = 'crit';
    stateBox.className = 'bk-state ' + level;
    stateBox.appendChild(icon(level === 'good' ? 'bi-shield-check' : level === 'crit' ? 'bi-shield-x' : 'bi-shield-exclamation'));
    $('#bkHeadline').textContent = head;
    var sch = st.schedule || {};
    sub = sch.hour >= 0 ? 'Every night at ' + fT.format(new Date(sch.next * 1000)) + ' (next ' + (sch.next ? 'in ' + dur(sch.next - now).replace(/ \d+ s$/, '') : '–') + '), keeping the last ' + sch.keep + '.'
      : 'Nightly backups are off (BACKUP_HOUR=-1).';
    $('#bkSub').textContent = sub + ' Database ' + ((st.database || {}).name || '') + ': ' + bytes((st.database || {}).size) + ', ' + nf((st.database || {}).rows) + ' rows.';
    var chips = clear($('#bkChips'));
    if (newest) {
      chips.appendChild(newest.verified ? badge('good', 'Checked after it was made', 'bi-check-circle-fill') : badge('mute', 'Not checked', 'bi-question-circle'));
      if (newest.tested) chips.appendChild(newest.tested.ok ? badge('good', 'Restore tested ' + ago(newest.tested.at), 'bi-arrow-counterclockwise') : badge('crit', 'Restore test FAILED', 'bi-x-octagon-fill'));
      else { var tb = badge('warn', 'Never test-restored · test it', 'bi-exclamation-triangle-fill'); tb.classList.add('bk-click'); tb.tabIndex = 0; tb.addEventListener('click', function () { startTest(newest.name); }); chips.appendChild(tb); }
      chips.appendChild((newest.downloads || []).length ? badge('good', 'On your computer', 'bi-laptop') : badge('warn', 'Only on this server', 'bi-hdd-network'));
    }
    // tiles
    var tiles = clear($('#bkTiles')), db = st.database || {}, disk = st.disk || {}, kept = st.kept_databases || [];
    [['Database', bytes(db.size), nf(db.tables) + ' tables · ' + nf(db.rows) + ' rows · PostgreSQL ' + String(db.version || '').split(' ')[0]],
      ['Backups here', String(backups.length), bytes(disk.used_by_backups) + ' in all'],
      ['Disk free', bytes(disk.free), 'of ' + bytes(disk.total) + (db.size && disk.free < db.size * 3 ? ' · tight for a restore' : '')],
      ['Kept databases', String(kept.length), kept.length ? bytes(kept.reduce(function (s, k) { return s + k.size; }, 0)) + ' · from restores' : 'none']
    ].forEach(function (t) { var p = el('section', 'panel srv-stat'); add(p, el('small', '', t[0]), el('strong', '', t[1]), el('span', '', t[2])); tiles.appendChild(p); });
    renderTimeline(backups);
    renderList(backups);
    renderKept(kept);
    if (st.job && (st.job.state === 'running' || (st.job.finished && now - st.job.finished < 600)) && !S.modalJob) showJob(st.job, $('#bkJob'));
    if (st.job && st.job.state === 'running') follow(st.job.id);
  }

  function renderTimeline(backups) {
    var box = clear($('#bkTimeline')), W = 1000, H = 86, now = Date.now() / 1000, start = now - 30 * 86400;
    var s = svgEl('svg', { viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'none', role: 'img', 'aria-label': backups.length + ' backups in the last 30 days' });
    s.appendChild(svgEl('line', { x1: 0, x2: W, y1: 46, y2: 46, stroke: C.axis, 'stroke-width': 1 }));
    for (var d = 0; d <= 30; d += 1) {
      var x = d / 30 * W, t = start + d * 86400, tick = svgEl('line', { x1: x, x2: x, y1: 42, y2: d % 7 === 2 ? 52 : 46, stroke: C.axis, 'stroke-width': 1 });
      s.appendChild(tick);
      if (d % 7 === 2 || d === 30) { var lb = svgEl('text', { x: Math.min(W - 30, x), y: 70, 'class': 'bk-tl-lab', 'text-anchor': d === 30 ? 'end' : 'middle' }); lb.textContent = d === 30 ? 'today' : fD.format(new Date(t * 1000)); s.appendChild(lb); }
    }
    var max = Math.max.apply(null, backups.map(function (b) { return b.size; }).concat([1]));
    backups.filter(function (b) { return b.created >= start; }).slice().reverse().forEach(function (b) {
      var o = ORIGIN[originOf(b)], x = 14 + (b.created - start) / (30 * 86400) * (W - 28), r = 5 + 7 * Math.sqrt(b.size / max);
      var g = svgEl('g', { 'class': 'bk-dot', tabindex: 0 });
      var c = svgEl('circle', { cx: x, cy: 46, r: r, fill: o[1], stroke: '#fff', 'stroke-width': 2 });
      var title = svgEl('title', {}); title.textContent = when(b.created) + ' · ' + o[0] + ' · ' + KIND[b.kind] + ' · ' + bytes(b.size) + (b.tested ? (b.tested.ok ? ' · restore tested' : ' · restore test FAILED') : '');
      g.appendChild(title); g.appendChild(c);
      if (b.tested && b.tested.ok) g.appendChild(svgEl('circle', { cx: x, cy: 46, r: r + 4, fill: 'none', stroke: C.good, 'stroke-width': 1.5 }));
      g.addEventListener('click', function () { var row = document.getElementById('bk-' + b.name); if (row) { row.scrollIntoView({ behavior: 'smooth', block: 'center' }); row.classList.add('flash'); setTimeout(function () { row.classList.remove('flash'); }, 1600); } });
      s.appendChild(g);
    });
    box.appendChild(s);
    var lg = clear($('#bkLegend'));
    Object.keys(ORIGIN).forEach(function (k) { var sp = el('span'), sw = el('i'); sw.style.background = ORIGIN[k][1]; sw.style.borderRadius = '50%'; add(sp, sw, ORIGIN[k][0]); lg.appendChild(sp); });
    var tsp = el('span'), tsw = el('i'); tsw.style.border = '1.5px solid ' + C.good; tsw.style.borderRadius = '50%'; tsw.style.background = 'transparent'; add(tsp, tsw, 'restore tested'); lg.appendChild(tsp);
  }

  function renderList(backups) {
    var box = clear($('#bkList'));
    if (!backups.length) { box.appendChild(el('div', 'srv-empty', 'No backups yet. Press “Back up now”: a full backup of a TapTap this size takes under a minute.')); return; }
    backups.forEach(function (b) {
      var o = ORIGIN[originOf(b)], row = el('article', 'bk-row'); row.id = 'bk-' + b.name; row.style.setProperty('--c', o[1]);
      var head = el('div', 'bk-row-head');
      var title = el('div', 'flex-grow-1'); title.style.minWidth = '0';
      add(title, add(el('b'), when(b.created)), el('small', 'srv-muted', ' · ' + ago(b.created) + (b.server ? ' · ' + b.server : '')));
      var tags = el('div', 'd-flex gap-1 flex-wrap mt-1');
      add(tags, badge('mute', o[0]), badge('info', KIND[b.kind] || b.kind), b.label ? badge('mute', b.label, 'bi-tag') : null,
        b.code && b.code.commit ? badge('mute', (b.code.branch ? b.code.branch + ' ' : '') + b.code.commit.slice(0, 7), 'bi-git') : null);
      title.appendChild(tags);
      add(head, title, el('span', 'bk-size', bytes(b.size)));
      row.appendChild(head);
      var parts = el('div', 'bk-parts');
      if (b.kind !== 'setup') {
        var kr = b.key_rows || {};
        add(parts, add(el('span'), icon('bi-database'), ' Database ' + bytes(b.db_size) + ' · ' + nf(b.tables) + ' tables · ' + nf(kr.core_voucher) + ' vouchers · ' + nf(kr.core_business) + ' businesses'));
      }
      if ((b.setup_files || []).length) add(parts, add(el('span'), icon('bi-gear'), ' Setup ' + b.setup_files.length + ' files' + (b.includes_env ? ' (with .env)' : ' (no .env)')));
      if (b.host_files) add(parts, add(el('span'), icon('bi-hdd-rack'), ' Server ' + b.host_files + ' files'));
      if (b.router_files) add(parts, add(el('span'), icon('bi-router'), ' Routers ' + b.router_files + ' files'));
      if (b.problem) add(parts, badge('crit', b.problem, 'bi-x-octagon-fill'));
      row.appendChild(parts);
      var checks = el('div', 'bk-checks');
      if (b.kind !== 'setup') {
        checks.appendChild(b.verified ? badge('good', 'Checked', 'bi-check-circle-fill') : b.verified === false ? badge('crit', 'Check failed', 'bi-x-octagon-fill') : badge('mute', 'Not checked yet', 'bi-question-circle'));
        if (b.tested) checks.appendChild(b.tested.ok ? badge('good', 'Restore tested ' + ago(b.tested.at) + ' · ' + nf(b.tested.rows) + ' rows in ' + Math.round(b.tested.seconds) + ' s', 'bi-arrow-counterclockwise')
          : badge('crit', 'Restore test failed', 'bi-x-octagon-fill'));
      }
      checks.appendChild((b.downloads || []).length ? badge('good', 'Downloaded ' + ago(b.downloads[b.downloads.length - 1]), 'bi-laptop') : badge('warn', 'Never downloaded', 'bi-hdd-network'));
      row.appendChild(checks);
      var acts = el('div', 'bk-acts');
      var dl = el('a', 'srv-btn dark'); dl.href = U.file(b.name, 'download'); dl.setAttribute('download', b.name); add(dl, icon('bi-download'), 'Download');
      dl.addEventListener('click', function () { setTimeout(load, 4000); });
      acts.appendChild(dl);
      if (b.kind !== 'setup') acts.appendChild(btn('Test restore', 'bi-clipboard2-pulse', '', function () { startTest(b.name); }));
      acts.appendChild(btn('Restore…', 'bi-arrow-counterclockwise', '', function () { openRestore(b.name); }));
      acts.appendChild(btn('', 'bi-trash3', 'bk-del', function () {
        if (!window.confirm('Delete ' + b.name + ' from this server? Copies you downloaded are not affected.')) return;
        req('POST', U.file(b.name, 'delete')).then(function () { toast('Backup deleted'); load(); }).catch(function (e) { toast(e.message, 'bad'); });
      }));
      acts.lastChild.title = 'Delete from this server';
      row.appendChild(acts);
      box.appendChild(row);
    });
  }

  function renderKept(kept) {
    $('#bkKeptBox').hidden = !kept.length;
    var box = clear($('#bkKept'));
    kept.forEach(function (k) {
      var row = el('div', 'bk-kept'), info = el('div', 'flex-grow-1');
      add(info, add(el('b', 'srv-mono'), k.name), el('span', 'srv-muted small', ' · the live data until ' + when(k.at) + ' · ' + bytes(k.size)));
      add(row, icon('bi-database-dash'), info,
        btn('Switch back to it', 'bi-arrow-left-right', '', function () { openSwitch(k); }),
        btn('', 'bi-trash3', 'bk-del', function () {
          if (!window.confirm('Delete the kept database ' + k.name + ' for good? You can no longer switch back to it.')) return;
          req('POST', U.db(k.name, 'delete')).then(function () { toast('Kept database deleted'); load(); }).catch(function (e) { toast(e.message, 'bad'); });
        }));
      box.appendChild(row);
    });
  }

  // ───────── jobs ─────────
  function showJob(job, box) {
    box.hidden = false; clear(box);
    var head = el('div', 'srv-h');
    var t = el('div'); add(t, add(el('h3'), job.title), el('p', '', job.state === 'running' ? 'Running for ' + dur(job.elapsed) : (job.state === 'done' ? 'Finished in ' + dur(job.elapsed) : 'Stopped after ' + dur(job.elapsed))));
    var st = job.state === 'done' ? badge('good', 'Done', 'bi-check-circle-fill') : job.state === 'failed' ? badge('crit', 'Failed', 'bi-x-octagon-fill') : badge('info', Math.round(job.progress) + '%', 'bi-arrow-repeat');
    add(head, t, st); box.appendChild(head);
    var bar = el('div', 'bk-progress' + (job.state === 'running' ? ' live' : '')), fill = el('i'); fill.style.width = (job.state === 'done' ? 100 : job.progress) + '%';
    if (job.state === 'failed') fill.style.background = C.crit;
    bar.appendChild(fill); bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-valuenow', Math.round(job.progress)); box.appendChild(bar);
    var steps = el('ol', 'bk-steps');
    job.steps.forEach(function (s) {
      var li = el('li', s.state), ic = s.state === 'running' ? el('span', 'spinner-border spinner-border-sm') : icon(s.state === 'done' ? 'bi-check-circle-fill' : s.state === 'failed' ? 'bi-x-circle-fill' : s.state === 'skipped' ? 'bi-dash-circle' : 'bi-circle');
      add(li, ic, add(el('div'), el('b', '', s.label), s.detail ? el('span', '', s.detail) : null));
      steps.appendChild(li);
    });
    box.appendChild(steps);
    if (job.error) box.appendChild(add(el('div', 'srv-callout warn mt-3'), icon('bi-exclamation-triangle-fill'), el('div', '', job.error)));
    if (job.state === 'done') box.appendChild(jobResult(job));
  }

  function jobResult(job) {
    var r = job.result || {}, out = el('div', 'bk-result');
    if (job.kind === 'backup' && r.backup) {
      var dl = el('a', 'srv-btn dark'); dl.href = U.file(r.backup, 'download'); dl.setAttribute('download', r.backup); add(dl, icon('bi-download'), 'Download it to this computer');
      add(out, dl, btn('Test restore it', 'bi-clipboard2-pulse', '', function () { startTest(r.backup); }), el('span', 'srv-tiny srv-mono', r.backup));
    }
    if (job.kind === 'test' && r.tested) {
      out.appendChild(add(el('div', 'srv-callout'), icon('bi-patch-check-fill'), el('div', '', 'The backup loads: ' + nf(r.tested.rows) + ' rows in ' + r.tested.checked + ' tables, every count matching, in ' + Math.round(r.tested.seconds) + ' s. The scratch copy has been removed.')));
    }
    if (job.kind === 'restore' || job.kind === 'switch') {
      var ul = el('ul', 'bk-done');
      if (r.previous_database) {
        var li = el('li'); add(li, icon('bi-database-check'), 'TapTap now runs on the ' + (job.kind === 'switch' ? 'kept' : 'restored') + ' data. The data it replaced is kept as ', el('b', 'srv-mono', r.previous_database), ' ');
        li.appendChild(btn('Switch back', 'bi-arrow-left-right', '', function () { openSwitch({ name: r.previous_database }); }));
        ul.appendChild(li);
      }
      if (r.safety_backup) ul.appendChild(add(el('li'), icon('bi-shield-check'), 'Safety backup made first: ', el('span', 'srv-mono', r.safety_backup)));
      if (r.sessions_kept !== undefined) ul.appendChild(add(el('li'), icon('bi-person-check'), r.sessions_kept + ' sign-in session' + (r.sessions_kept === 1 ? '' : 's') + ' carried over: people stay signed in.'));
      if (r.verify) ul.appendChild(add(el('li'), icon('bi-list-check'), nf(r.verify.rows) + ' rows loaded; ' + r.verify.checked + ' tables counted, all matching the backup.'));
      if ((r.setup_restored || []).length) {
        var cmd = 'cd /opt/taptap && docker compose up -d --build';
        var li2 = el('li'); add(li2, icon('bi-gear'), 'Setup files put back: ' + r.setup_restored.join(', ') + '. ' + (r.setup_note || ''));
        var code = el('div', 'srv-fix'); add(code, el('code', '', cmd), btn('', 'bi-clipboard', '', function () { navigator.clipboard && navigator.clipboard.writeText(cmd); toast('Copied'); }));
        li2.appendChild(code); ul.appendChild(li2);
      }
      if (r.router_files) ul.appendChild(add(el('li'), icon('bi-router'), r.router_files + ' router backup files put back.'));
      if (r.after) ul.appendChild(add(el('li', 'warn'), icon('bi-exclamation-triangle-fill'), r.after));
      out.appendChild(ul);
    }
    return out;
  }

  function follow(id) {
    S.jobId = id;
    clearInterval(S.jobTimer);
    var misses = 0;
    S.jobTimer = setInterval(function () {
      req('GET', U.job(id)).then(function (job) {
        misses = 0;
        showJob(job, S.modalJob ? $('#bkModalBody') : $('#bkJob'));
        if (job.state !== 'running') { clearInterval(S.jobTimer); S.jobTimer = null; load(); if (S.modalJob) modalDone(job); toast(job.title + (job.state === 'done' ? ' finished' : ' failed'), job.state === 'done' ? '' : 'bad'); }
      }).catch(function (e) {
        misses++;                                    // the database switch makes a request or two fail: keep asking
        var target = S.modalJob ? $('#bkModalBody') : $('#bkJob');
        if (e.signedOut && misses > 3) {
          clearInterval(S.jobTimer);
          clear(target).appendChild(add(el('div', 'srv-callout warn'), icon('bi-box-arrow-in-right'), add(el('div'), 'The data was switched and this browser\'s sign-in is not in it. ', add(el('a', '', 'Sign in again'), ''), ' — the result is waiting on this page.')));
          target.querySelector('a').href = '/login/?next=' + encodeURIComponent(location.pathname + '#backups');
        }
      });
    }, 1000);
  }

  function startBackup(kind) {
    req('POST', U.create, { kind: kind, include_env: $('#bkEnv').checked }).then(function (d) {
      S.modalJob = false; showJob(d.job, $('#bkJob')); follow(d.job.id); $('#bkJob').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }).catch(function (e) { toast(e.message, 'bad'); });
  }
  function startTest(name) {
    req('POST', U.file(name, 'test')).then(function (d) {
      S.modalJob = false; showJob(d.job, $('#bkJob')); follow(d.job.id); $('#bkJob').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }).catch(function (e) { toast(e.message, 'bad'); });
  }

  // ───────── restore wizard ─────────
  function modal() { if (!S.modal && window.bootstrap) S.modal = new window.bootstrap.Modal($('#bkModal')); return S.modal; }
  function modalLoading(title, sub, text) {
    $('#bkModalTitle').textContent = title; $('#bkModalSub').textContent = sub || '';
    clear($('#bkModalBody')).appendChild(add(el('div', 'srv-empty'), el('span', 'spinner-border spinner-border-sm me-2'), text));
    clear($('#bkModalFoot')); S.modalJob = false; modal().show();
  }

  function openRestore(name) {
    modalLoading('Restore', name, 'Reading the backup and comparing it with the data now…');
    req('GET', U.file(name, 'analyze')).then(wizard).catch(function (e) { clear($('#bkModalBody')).appendChild(add(el('div', 'srv-callout warn'), icon('bi-x-octagon-fill'), el('div', '', e.message))); });
  }

  function wizard(a) {
    S.analysis = a;
    var m = a.manifest || {}, body = clear($('#bkModalBody')), foot = clear($('#bkModalFoot')), dbName = ((S.st || {}).database || {}).name || 'taptap';
    $('#bkModalTitle').textContent = 'Restore from ' + when(m.created);
    $('#bkModalSub').textContent = [m.server, KIND[m.kind], bytes(a.size), m.code && m.code.commit ? 'code ' + m.code.commit.slice(0, 7) : '', m.label].filter(Boolean).join(' · ');
    (a.warnings || []).forEach(function (w) { body.appendChild(add(el('div', 'srv-callout warn mb-2'), icon('bi-exclamation-triangle-fill'), el('div', '', w))); });
    var choose = {};
    function section(title, ic, checked, enabled, note) {
      var sec = el('section', 'bk-sec'), h = el('label', 'bk-sec-head'), cb = el('input', 'form-check-input');
      cb.type = 'checkbox'; cb.checked = checked; cb.disabled = !enabled;
      add(h, cb, icon(ic), el('b', '', title), note ? el('span', 'srv-muted small', note) : null);
      sec.appendChild(h); body.appendChild(sec);
      return { sec: sec, cb: cb };
    }
    if (m.database) {
      var s1 = section('The database', 'bi-database', true, true, ' · ' + bytes(m.database.size) + ' · ' + nf(m.database.rows) + ' rows in ' + (m.database.tables || []).length + ' tables');
      choose.database = s1.cb;
      var tbl = el('table', 'srv-table bk-cmp'), thead = el('thead'), tr0 = el('tr');
      ['', 'In the backup', 'Now', 'After restoring'].forEach(function (h, i) { tr0.appendChild(el('th', i ? 'r' : '', h)); });
      thead.appendChild(tr0); tbl.appendChild(thead);
      var tb = el('tbody');
      function row(t) {
        var tr = el('tr'), d = t.now === null ? null : t.backup - t.now;
        add(tr, add(el('td'), el('b', '', t.label || t.table), t.label ? el('span', 'srv-tiny srv-mono', ' ' + t.table) : null),
          el('td', 'r srv-num', nf(t.backup) + (t.exact ? '' : ' ≈')), el('td', 'r srv-num', t.now === null ? '–' : nf(t.now)),
          add(el('td', 'r srv-num'), d === null ? 'table is new' : d === 0 ? el('span', 'srv-muted', 'same') : el('span', 'bk-delta ' + (d < 0 ? 'down' : 'up'), (d > 0 ? '+' : '−') + nf(Math.abs(d)))));
        return tr;
      }
      (a.tables || []).filter(function (t) { return t.key; }).forEach(function (t) { tb.appendChild(row(t)); });
      tbl.appendChild(tb); s1.sec.appendChild(tbl);
      var changed = (a.tables || []).filter(function (t) { return !t.key && t.now !== t.backup; });
      if (changed.length) {
        var det = el('details', 'bk-more'); det.appendChild(el('summary', '', changed.length + ' more table' + (changed.length > 1 ? 's' : '') + ' would change'));
        var t2 = el('table', 'srv-table bk-cmp'), b2 = el('tbody'); changed.forEach(function (t) { b2.appendChild(row(t)); }); t2.appendChild(b2); det.appendChild(t2); s1.sec.appendChild(det);
      }
      if ((a.tables_only_now || []).length) s1.sec.appendChild(el('p', 'srv-tiny mt-2', a.tables_only_now.length + ' table(s) exist now but not in the backup (newer TapTap features): ' + a.tables_only_now.slice(0, 6).join(', ') + (a.tables_only_now.length > 6 ? '…' : '') + '.'));
    }
    choose.setup = [];
    if ((a.setup || []).length) {
      var s2 = section('Setup files', 'bi-gear', false, a.can_restore_setup, a.can_restore_setup ? ' · choose each one; the current version is kept next to it' : ' · the project folder is read-only for the helper');
      s2.cb.addEventListener('change', function () { choose.setup.forEach(function (x) { if (!x.cb.disabled) x.cb.checked = s2.cb.checked; }); validate(); });
      a.setup.forEach(function (f) {
        var line = el('div', 'bk-file'), lab = el('label', 'd-flex align-items-center gap-2 flex-grow-1'), cb = el('input', 'form-check-input');
        cb.type = 'checkbox'; cb.disabled = f.same || !a.can_restore_setup; cb.addEventListener('change', validate);
        add(lab, cb, el('span', 'srv-mono', f.file), f.file === '.env' ? badge('warn', 'passwords and keys', 'bi-key') : null,
          f.same ? badge('mute', 'same as now') : badge('info', '+' + f.added + ' −' + f.removed + ' lines'), !f.exists_now ? badge('mute', 'missing now') : null);
        line.appendChild(lab);
        if (!f.same) {
          var det = el('details', 'bk-diff'); det.appendChild(el('summary', '', 'What changes'));
          var pre = el('pre');
          f.diff.split('\n').forEach(function (l) { pre.appendChild(el('span', l.charAt(0) === '+' && l.slice(0, 3) !== '+++' ? 'add' : l.charAt(0) === '-' && l.slice(0, 3) !== '---' ? 'del' : l.slice(0, 2) === '@@' ? 'hunk' : '', l + '\n')); });
          det.appendChild(pre); line.appendChild(det);
        }
        s2.sec.appendChild(line);
        choose.setup.push({ file: f.file, cb: cb });
      });
    }
    if (m.router_files) { var s3 = section('Router backups', 'bi-router', false, true, ' · ' + m.router_files + ' files (added next to the ones there now)'); choose.routers = s3.cb; s3.cb.addEventListener('change', validate); }
    if (m.database) {
      var how = el('section', 'bk-how');
      add(how, el('b', '', 'What happens'));
      var ol = el('ol');
      ['A safety backup of the data now is made first.', 'The backup is loaded into a new, separate database and every table is counted against it.',
        'TapTap switches to it in a second or two; a page opened at that moment may show an error once.', 'People stay signed in: current sign-ins are carried over.',
        'The data it replaces is kept as its own database: “Switch back” undoes the restore.'].forEach(function (x) { ol.appendChild(el('li', '', x)); });
      how.appendChild(ol);
      var safety = el('label', 'form-check mt-2'), sc = el('input', 'form-check-input'); sc.type = 'checkbox'; sc.checked = true; add(safety, sc, el('span', 'form-check-label small', 'Make the safety backup first (recommended)'));
      how.appendChild(safety); choose.safety = sc; body.appendChild(how);
      var conf = el('div', 'bk-confirm'), lab2 = el('label', 'small fw-bold', 'Type '), inp = el('input', 'form-control'); lab2.appendChild(el('code', '', dbName)); add(lab2, ' to restore the database');
      inp.placeholder = dbName; inp.autocomplete = 'off'; inp.addEventListener('input', validate); add(conf, lab2, inp); body.appendChild(conf); choose.confirm = inp;
    }
    var cancel = el('button', 'btn btn-light', 'Cancel'); cancel.type = 'button'; cancel.setAttribute('data-bs-dismiss', 'modal');
    var go = el('button', 'btn btn-danger fw-bold'); go.type = 'button'; add(go, icon('bi-arrow-counterclockwise'), ' Restore');
    add(foot, cancel, go);
    if (choose.database) choose.database.addEventListener('change', validate);
    function validate() {
      var db = choose.database && choose.database.checked, files = choose.setup.filter(function (x) { return x.cb.checked; }).length, rt = choose.routers && choose.routers.checked;
      go.disabled = !(db || files || rt) || (db && choose.confirm.value.trim() !== dbName);
      if (choose.confirm) choose.confirm.disabled = !db;
    }
    validate();
    go.addEventListener('click', function () {
      go.disabled = true;
      var payload = { database: !!(choose.database && choose.database.checked), setup: choose.setup.filter(function (x) { return x.cb.checked; }).map(function (x) { return x.file; }),
        routers: !!(choose.routers && choose.routers.checked), safety: choose.safety ? choose.safety.checked : true, confirm: choose.confirm ? choose.confirm.value.trim() : '' };
      req('POST', U.file(a.name, 'restore'), payload).then(function (d) {
        S.modalJob = true; $('#bkModalTitle').textContent = 'Restoring'; clear(foot);
        showJob(d.job, $('#bkModalBody')); follow(d.job.id);
      }).catch(function (e) { go.disabled = false; toast(e.message, 'bad'); });
    });
  }

  function modalDone(job) {
    var foot = clear($('#bkModalFoot')), close = el('button', 'btn btn-primary fw-bold', 'Close'); close.type = 'button'; close.setAttribute('data-bs-dismiss', 'modal');
    foot.appendChild(close); S.modalJob = false;
  }

  function openSwitch(k) {
    var dbName = ((S.st || {}).database || {}).name || 'taptap';
    $('#bkModalTitle').textContent = 'Switch back'; $('#bkModalSub').textContent = k.name;
    var body = clear($('#bkModalBody')), foot = clear($('#bkModalFoot'));
    body.appendChild(add(el('div', 'srv-callout'), icon('bi-arrow-left-right'), add(el('div'), 'TapTap will run on ', el('b', 'srv-mono', k.name), ' again. The data in use now is not lost: it is kept as another database you can switch back to. TapTap pauses for a second or two.')));
    var conf = el('div', 'bk-confirm'), lab = el('label', 'small fw-bold', 'Type '), inp = el('input', 'form-control'); lab.appendChild(el('code', '', dbName)); add(lab, ' to switch');
    inp.placeholder = dbName; add(conf, lab, inp); body.appendChild(conf);
    var cancel = el('button', 'btn btn-light', 'Cancel'); cancel.type = 'button'; cancel.setAttribute('data-bs-dismiss', 'modal');
    var go = el('button', 'btn btn-danger fw-bold', 'Switch'); go.type = 'button'; go.disabled = true;
    inp.addEventListener('input', function () { go.disabled = inp.value.trim() !== dbName; });
    go.addEventListener('click', function () {
      go.disabled = true;
      req('POST', U.db(k.name, 'switch'), { confirm: inp.value.trim() }).then(function (d) {
        S.modalJob = true; clear(foot); showJob(d.job, $('#bkModalBody')); follow(d.job.id);
      }).catch(function (e) { go.disabled = false; toast(e.message, 'bad'); });
    });
    add(foot, cancel, go); S.modalJob = false; modal().show();
  }

  // ───────── upload from this computer (in pieces, resumable) ─────────
  function upload(file) {
    var id = Array.from(crypto.getRandomValues(new Uint8Array(12))).map(function (x) { return ('0' + x.toString(16)).slice(-2); }).join('');
    var piece = 4 * 1024 * 1024, offset = 0, t0 = Date.now(), cancelled = false;
    modalLoading('Restore from a file', file.name + ' · ' + bytes(file.size), 'Uploading…');
    var body = clear($('#bkModalBody')), bar = el('div', 'bk-progress live'), fill = el('i'), info = el('p', 'small srv-muted mt-2');
    bar.appendChild(fill); add(body, add(el('p', 'mb-2'), 'Sending ', el('b', '', file.name), ' to the server. Nothing is restored until you have seen what would change.'), bar, info);
    var cancel = el('button', 'btn btn-light', 'Cancel'); cancel.type = 'button'; cancel.addEventListener('click', function () { cancelled = true; modal().hide(); });
    $('#bkModalFoot').appendChild(cancel);
    function next() {
      if (cancelled) return;
      if (offset >= file.size) {
        info.textContent = 'Checking the file…';
        return req('POST', U.finish(id), { filename: file.name }).then(function (d) { load(); wizard(d.analysis); })
          .catch(function (e) { clear(body).appendChild(add(el('div', 'srv-callout warn'), icon('bi-x-octagon-fill'), el('div', '', e.message))); });
      }
      var part = file.slice(offset, Math.min(file.size, offset + piece));
      fetch(U.upload(id) + '?offset=' + offset, { method: 'POST', credentials: 'same-origin', body: part, headers: { 'X-CSRFToken': CSRF, 'Content-Type': 'application/octet-stream' } })
        .then(function (r) {
          if (r.status === 413 && piece > 256 * 1024) { piece = Math.floor(piece / 2); return next(); }   // a proxy limits request size: smaller pieces
          return r.json().then(function (d) {
            if (r.status === 409 && d.size !== undefined) { offset = d.size; return next(); }               // resume where the server is
            if (!r.ok) throw new Error(d.error || 'HTTP ' + r.status);
            offset = d.size;
            var pct = offset / file.size * 100, secs = (Date.now() - t0) / 1000, speed = offset / Math.max(0.5, secs);
            fill.style.width = pct.toFixed(1) + '%';
            info.textContent = bytes(offset) + ' of ' + bytes(file.size) + ' · ' + bytes(speed) + '/s · about ' + dur((file.size - offset) / Math.max(1, speed)) + ' left';
            next();
          });
        }).catch(function (e) { info.textContent = 'Upload stopped: ' + e.message + ' — retrying in 3 s'; setTimeout(next, 3000); });
    }
    next();
  }

  // ───────── wiring ─────────
  $('#bkNow').addEventListener('click', function () { startBackup('full'); });
  Array.prototype.forEach.call(root.querySelectorAll('.bk-kinds [data-kind]'), function (b) { b.addEventListener('click', function () { startBackup(b.getAttribute('data-kind')); }); });
  $('#bkFile').addEventListener('change', function () { var f = this.files[0]; this.value = ''; if (f) upload(f); });
  root.addEventListener('dragover', function (e) { e.preventDefault(); root.classList.add('drop'); });
  root.addEventListener('dragleave', function (e) { if (e.target === root) root.classList.remove('drop'); });
  root.addEventListener('drop', function (e) { e.preventDefault(); root.classList.remove('drop'); var f = e.dataTransfer.files[0]; if (f) upload(f); });
  $('#bkModal').addEventListener('hidden.bs.modal', function () { S.modalJob = false; if (S.jobTimer) $('#bkJob').hidden = false; });
  document.addEventListener('srv:tab', function (e) { S.visible = e.detail === 'backups'; if (S.visible) load(); });
  setInterval(function () { if (S.visible && !document.hidden && !S.jobTimer) load(); }, 30000);
  load();
})();
