/* Platform › Server › Disk — where the disk goes, and clearing space safely.
   Data: /platform/server/disk/ (core/disk_care.py), which asks the disk helper (tools/janitor) and adds TapTap's own
   files, database and backups. Nothing is removed without a preview of exactly what goes. Every value from the
   server is inserted as text. */
(function () {
  'use strict';
  var root = document.getElementById('dk'), srv = document.getElementById('srv');
  if (!root || !srv) return;
  var css = getComputedStyle(srv);
  function v(n) { return css.getPropertyValue(n).trim(); }
  // fixed order, the page's categorical palette: a category keeps its colour whatever else is on the disk
  var CATS = [['images', v('--s1')], ['build_cache', v('--s2')], ['volumes', v('--s3')], ['containers', v('--s4')],
    ['container_logs', v('--s5')], ['system_logs', v('--s6')], ['packages', v('--s7')]];
  var VOL_NAMES = [[/postgres|pgdata/, 'Database'], [/backups$/, 'Backups'], [/router_backups/, 'Router backups'],
    [/cdn_files/, 'CDN files'], [/redis/, 'Redis'], [/monitor_data/, 'Monitor history'], [/janitor_data/, 'Disk helper'],
    [/static/, 'Static files']];

  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined && text !== null) e.textContent = String(text); return e; }
  function icon(n) { var i = el('i', 'bi ' + n); i.setAttribute('aria-hidden', 'true'); return i; }
  function add(p) { for (var i = 1; i < arguments.length; i++) { var k = arguments[i]; if (k !== null && k !== undefined && k !== false) p.appendChild(typeof k === 'string' ? document.createTextNode(k) : k); } return p; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function badge(kind, text, ic) { var b = el('span', 'srv-badge ' + kind); if (ic) b.appendChild(icon(ic)); add(b, text); return b; }
  function bytes(n) { n = Number(n) || 0; var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0; while (Math.abs(n) >= 1024 && i < u.length - 1) { n /= 1024; i++; } return (i < 2 ? Math.round(n) : n.toFixed(n >= 100 ? 0 : 1)) + ' ' + u[i]; }
  var fDT = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  function when(ts) { return ts ? fDT.format(new Date(ts * 1000)) : '–'; }
  function btn(cls, text, ic) { var b = el('button', cls); b.type = 'button'; if (ic) b.appendChild(icon(ic)); add(b, ' ' + text); return b; }

  var S = { data: null, path: '/', visible: false, timer: null, busy: false };
  function headers() { return { 'X-CSRFToken': srv.dataset.csrf, 'Content-Type': 'application/json', 'Accept': 'application/json' }; }
  function get(url) { return fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) { return r.json().then(function (d) { d._status = r.status; return d; }); }); }
  function post(url, body) { return fetch(url, { method: 'POST', credentials: 'same-origin', headers: headers(), body: JSON.stringify(body || {}) }).then(function (r) { return r.json().then(function (d) { d._status = r.status; return d; }); }); }

  function load(fresh) {
    return get(root.dataset.status + (fresh ? '?fresh=1' : '')).then(function (d) { S.data = d; render(d); }).catch(function () { /* keep the last view */ });
  }

  // ───────── the top: tiles and the stack ─────────
  function rootFs(d) { var fs = d.filesystems || []; return fs.filter(function (f) { return f.mount === '/'; })[0] || fs[0] || null; }
  function safeTotal(d) { return (d.recipes || []).filter(function (r) { return r.safe && r.size > 0 && !(r.needs_docker && d.docker_error); }).reduce(function (s, r) { return s + r.size; }, 0); }

  function renderTiles(d) {
    var fs = rootFs(d), tr = d.trend || {}, tiles = clear($('#dkTiles')), safe = safeTotal(d);
    var count = $('#srvCountDisk');
    if (count) { count.textContent = fs ? Math.round(fs.used_pct) + '%' : '–'; count.className = 'count' + (fs && fs.used_pct >= ((d.auto || {}).at || 85) ? ' crit' : ''); }
    var lv = !fs ? 'mute' : fs.used_pct >= 95 ? 'crit' : fs.used_pct >= ((d.auto || {}).at || 85) ? 'warn' : 'good';
    [['Used', fs ? Math.round(fs.used_pct) + '%' : '–', fs ? bytes(fs.used) + ' of ' + bytes(fs.total) : 'the disk helper measures it', lv],
      ['Free', fs ? bytes(fs.free) : '–', (d.filesystems || []).length > 1 ? (d.filesystems.length) + ' filesystems — fullest counts' : 'on the main disk', null],
      ['Fills in', tr.days_to_full ? '~' + Math.round(tr.days_to_full) + ' days' : tr.per_day !== undefined ? 'not filling' : '–',
        tr.per_day !== undefined ? (tr.per_day > 0 ? '+' : '') + tr.per_day + '% a day over the last week' : 'needs a few days of history', tr.days_to_full && tr.days_to_full < 14 ? 'warn' : null],
      ['Can be freed safely', bytes(safe), 'more with the careful clean-ups below', safe > 0 ? 'info' : null]
    ].forEach(function (t) {
      var p = el('section', 'panel srv-stat'); add(p, el('small', '', t[0]), el('strong', '', t[1]), el('span', '', t[2]));
      if (t[3]) p.appendChild(badge(t[3], t[3] === 'good' ? 'fine' : t[3] === 'warn' ? 'getting full' : t[3] === 'crit' ? 'full' : 'ready', null));
      tiles.appendChild(p);
    });
    var fb = $('#dkFreeSafe');
    fb.hidden = !(safe > 0);
    $('span', fb).textContent = 'Free ' + bytes(safe) + ' safely';
  }

  function volName(n) { for (var i = 0; i < VOL_NAMES.length; i++) if (VOL_NAMES[i][0].test(n)) return VOL_NAMES[i][1]; return /^[0-9a-f]{64}$/.test(n) ? 'unnamed ' + n.slice(0, 8) : n; }

  function renderStack(d) {
    var fs = rootFs(d), stack = clear($('#dkStack')), legend = clear($('#dkLegend')), vols = clear($('#dkVols'));
    if (!fs || !(d.categories || []).length) { $('#dkStackSub').textContent = d.helper ? 'Measuring…' : 'The disk helper measures this.'; return; }
    var total = fs.total || 1, sum = 0, segs = [];
    CATS.forEach(function (c) {
      var cat = (d.categories || []).filter(function (x) { return x.key === c[0]; })[0];
      if (cat && cat.size > 0) { segs.push({ name: cat.title, value: cat.size, color: c[1] }); sum += cat.size; }
    });
    segs.push({ name: 'rest of the server', value: Math.max(0, fs.used - sum), color: '#5d6e82' });
    segs.push({ name: 'free', value: fs.free, cls: 'free' });
    stack.setAttribute('aria-label', segs.map(function (s) { return s.name + ' ' + bytes(s.value); }).join(', '));
    segs.forEach(function (s) {
      if (s.value <= 0) return;
      var w = s.value / total * 100, seg = el('div', s.cls || '');
      seg.style.flex = '0 0 calc(' + w.toFixed(3) + '% - 2px)';
      if (s.color) seg.style.background = s.color;
      if (s.color === v('--s4')) seg.classList.add('light');
      if (w > 9) seg.textContent = s.name.split(' ')[0];
      seg.title = s.name + ': ' + bytes(s.value) + ' (' + w.toFixed(1) + '%)';
      stack.appendChild(seg);
      var lg = el('span'), sw = el('i'); sw.style.background = s.color || v('--track');
      add(lg, sw, s.name + ' ', el('b', '', bytes(s.value))); legend.appendChild(lg);
    });
    $('#dkStackSub').textContent = bytes(fs.used) + ' used of ' + bytes(fs.total) + ' on ' + fs.mount + (d.docker_error ? ' · Docker: ' + d.docker_error : '') + '.';
    (d.volumes || []).filter(function (x) { return x.size > 0; }).slice(0, 12).forEach(function (x) {
      var r = el('div'); r.title = x.name + (x.used_by ? '' : ' — no container uses it');
      add(r, el('span', '', volName(x.name) + (x.used_by ? '' : ' (unused)')), el('b', '', bytes(x.size))); vols.appendChild(r);
    });
  }

  // ───────── recipes ─────────
  function recipeCard(r, d) {
    var off = r.needs_docker && d.docker_error, card = el('div', 'dk-recipe' + (r.size > 0 || r.count ? '' : ' none'));
    var txt = el('div'), t = el('b', '', r.title);
    add(txt, t, el('span', 'src', r.source === 'taptap' ? 'TapTap' : 'server'), el('p', '', r.what));
    if (r.error) txt.appendChild(add(el('p', 'text-danger'), r.error));
    var sz = el('div', 'sz', r.count ? bytes(r.size) : '–'); sz.appendChild(el('small', '', r.count ? r.count + ' item' + (r.count === 1 ? '' : 's') : 'nothing to clear'));
    var act = el('div', 'act'), pv = btn('srv-btn', 'Preview', 'bi-eye'), go = btn('srv-btn' + (r.safe ? ' dark' : ''), 'Clear…', 'bi-trash3');
    pv.disabled = go.disabled = off || !r.count;
    pv.addEventListener('click', function () { preview(r, false); });
    go.addEventListener('click', function () { preview(r, true); });
    add(act, pv, go); add(card, txt, sz, act);
    return card;
  }

  function renderRecipes(d) {
    var safe = clear($('#dkSafe')), careful = clear($('#dkCareful'));
    (d.recipes || []).slice().sort(function (a, b) { return (b.size - a.size) || (b.count - a.count); }).forEach(function (r) { (r.safe ? safe : careful).appendChild(recipeCard(r, d)); });
  }

  var modal = null;
  function openModal(title, sub) {
    $('#dkModalTitle').textContent = title; $('#dkModalSub').textContent = sub || '';
    clear($('#dkModalBody')); clear($('#dkModalFoot'));
    modal = window.bootstrap ? bootstrap.Modal.getOrCreateInstance($('#dkModal')) : null;
    if (modal) modal.show();
  }
  function itemTable(items) {
    var box = el('div', 'dk-list'), t = el('table'), tb = el('tbody');
    items.forEach(function (i) { var tr = el('tr'); add(tr, el('td', '', i.name), el('td', 'srv-muted', i.note || ''), el('td', 'r', i.size ? bytes(i.size) : '')); tb.appendChild(tr); });
    t.appendChild(tb); box.appendChild(t); return box;
  }

  function preview(r, thenClear) {
    openModal(r.title, 'Looking…');
    post(root.dataset.clean, { recipe: r.id, dry_run: true }).then(function (p) {
      if (!p.ok) { $('#dkModalSub').textContent = p.error || 'It could not look.'; return; }
      $('#dkModalSub').textContent = p.count + ' item' + (p.count === 1 ? '' : 's') + ' · ' + bytes(p.size) + (r.id.indexOf('orphans') >= 0 ? ' · moved to the trash for 7 days' : '');
      var body = $('#dkModalBody');
      add(body, el('p', 'small', r.what));
      if (!r.safe) body.appendChild(add(el('div', 'srv-callout mb-2'), icon('bi-exclamation-triangle'), el('div', '', 'Careful: look down the list. What goes cannot be brought back (except from the trash, for files moved there).')));
      body.appendChild(p.items.length ? itemTable(p.items) : el('div', 'srv-empty', 'Nothing to clear right now.'));
      if (p.count > p.items.length) body.appendChild(el('p', 'srv-tiny mt-1', '… and ' + (p.count - p.items.length) + ' more.'));
      var foot = $('#dkModalFoot'), close = btn('btn btn-light', 'Close'); close.setAttribute('data-bs-dismiss', 'modal');
      foot.appendChild(close);
      if (p.count) {
        var go = btn('btn ' + (r.safe ? 'btn-primary' : 'btn-danger') + ' fw-bold', 'Clear ' + p.count + ' item' + (p.count === 1 ? '' : 's') + (p.size ? ' · ' + bytes(p.size) : ''), 'bi-trash3');
        go.addEventListener('click', function () { go.disabled = true; run([r]); });
        foot.appendChild(go);
      }
    }).catch(function () { $('#dkModalSub').textContent = 'No answer.'; });
  }

  function run(list) {
    var body = clear($('#dkModalBody')), foot = clear($('#dkModalFoot')), total = 0, i = 0, rows = el('div', 'srv-rank');
    body.appendChild(rows);
    $('#dkModalSub').textContent = 'Clearing…';
    function next() {
      if (i >= list.length) {
        $('#dkModalSub').textContent = 'Freed ' + bytes(total) + '.';
        var done = btn('btn btn-primary fw-bold', 'Done'); done.setAttribute('data-bs-dismiss', 'modal'); foot.appendChild(done);
        load(true); loadBig(S.path, true); return;
      }
      var r = list[i++], row = el('div'); add(row, el('span', '', r.title), el('b', '', '…')); rows.appendChild(row);
      post(root.dataset.clean, { recipe: r.id, dry_run: false }).then(function (res) {
        var b = $('b', row);
        if (!res.ok && res.error) { b.textContent = res.error; b.className = 'text-danger'; }
        else { total += res.freed || 0; b.textContent = res.moved ? bytes(res.moved) + ' to the trash' : bytes(res.freed) + (res.count ? ' · ' + res.count + ' item' + (res.count === 1 ? '' : 's') : ''); if (res.errors && res.errors.length) row.appendChild(el('small', 'text-danger', res.errors.join('; '))); }
        next();
      }).catch(function () { $('b', row).textContent = 'no answer'; next(); });
    }
    next();
  }

  $('#dkFreeSafe').addEventListener('click', function () {
    var d = S.data || {}, list = (d.recipes || []).filter(function (r) { return r.safe && r.count && !(r.needs_docker && d.docker_error); });
    openModal('Free up space safely', list.length + ' clean-up' + (list.length === 1 ? '' : 's') + ' · ' + bytes(safeTotal(d)));
    var body = $('#dkModalBody');
    body.appendChild(el('p', 'small', 'Only the safe ones, in this order. Each removes what its own preview shows.'));
    body.appendChild(itemTable(list.map(function (r) { return { name: r.title, note: r.count + ' item' + (r.count === 1 ? '' : 's'), size: r.size }; })));
    var foot = $('#dkModalFoot'), close = btn('btn btn-light', 'Cancel'), go = btn('btn btn-primary fw-bold', 'Free ' + bytes(safeTotal(d)), 'bi-stars');
    close.setAttribute('data-bs-dismiss', 'modal');
    go.addEventListener('click', function () { go.disabled = true; run(list); });
    add(foot, close, go);
  });

  // ───────── auto-clean ─────────
  function renderAuto(d) {
    var a = d.auto || {}, list = clear($('#dkAutoList'));
    $('#dkAutoOn').checked = !!a.enabled; $('#dkAutoAt').value = a.at || 85; $('#dkAutoTo').value = a.to || 75;
    var mine = a.recipes || [], helper = a.helper_recipes || [];
    (d.recipes || []).filter(function (r) { return r.safe; }).forEach(function (r) {
      var id = 'dkA-' + r.id, w = el('div', 'form-check'), cb = el('input', 'form-check-input'), lb = el('label', 'form-check-label', r.title);
      cb.type = 'checkbox'; cb.id = id; cb.value = r.id; cb.dataset.source = r.source; lb.htmlFor = id;
      cb.checked = (r.source === 'taptap' ? mine : helper).indexOf(r.id) >= 0;
      if (r.source !== 'taptap' && !d.helper) cb.disabled = true;
      add(w, cb, lb); list.appendChild(w);
    });
    var bd = clear($('#dkAutoBadge'));
    bd.appendChild(a.enabled ? badge('good', 'on', 'bi-check-circle-fill') : badge('mute', 'off'));
    $('#dkAutoSub').textContent = a.note ? a.note + '.' : (a.last_run ? 'Last ran ' + when(a.last_run) + '.' : 'When the disk is this full, the safe clean-ups you tick run, until it is under the second number. At most once an hour.');
  }
  $('#dkAuto').addEventListener('submit', function (e) {
    e.preventDefault();
    var boxes = $$('#dkAutoList input:checked');
    post(root.dataset.auto, { enabled: $('#dkAutoOn').checked, at: Number($('#dkAutoAt').value), to: Number($('#dkAutoTo').value),
      recipes: boxes.filter(function (b) { return b.dataset.source === 'taptap'; }).map(function (b) { return b.value; }),
      helper_recipes: boxes.filter(function (b) { return b.dataset.source !== 'taptap'; }).map(function (b) { return b.value; }) })
      .then(function () { load(); });
  });

  // ───────── TapTap's own data, trash, history ─────────
  function renderTapTap(d) {
    var t = d.taptap || {}, box = clear($('#dkTapTap')), kv = el('div', 'dk-kv'), db = t.database || {};
    [['Database', db.size !== null && db.size !== undefined ? bytes(db.size) : '–'], ['Backups on this server', t.backups && t.backups.helper ? bytes(t.backups.size) + ' · ' + t.backups.count : 'backup helper not answering'],
      ['Kept databases (restores)', t.kept && t.kept.count ? bytes(t.kept.size) + ' · ' + t.kept.count : 'none'], ['CDN files', bytes(t.cdn)], ['Router backup files', bytes(t.router_backups)],
      ['In the trash', bytes((t.trash || []).reduce(function (s, b) { return s + b.size; }, 0))]].forEach(function (r) { add(kv, el('span', '', r[0]), el('b', '', r[1])); });
    box.appendChild(kv);
    if ((db.tables || []).length) {
      box.appendChild(el('h4', 'srv-sub', 'Biggest tables'));
      var rank = el('div', 'srv-rank'), max = db.tables[0].size || 1;
      db.tables.slice(0, 6).forEach(function (x) { var r = el('div'); add(r, el('span', '', x.table.replace(/^core_/, '') + ' · ' + Number(x.rows).toLocaleString() + ' rows'), el('b', '', bytes(x.size))); r.title = (x.size / max * 100).toFixed(0) + '% of the biggest'; rank.appendChild(r); });
      box.appendChild(rank);
    }
    var go = btn('srv-btn mt-2', 'Backups', 'bi-safe2'); go.setAttribute('data-goto-tab', 'backups');
    go.addEventListener('click', function () { var b = $('.srv-tabs [data-tab="backups"]'); if (b) b.click(); });
    box.appendChild(go);
    var trash = t.trash || [], tb = clear($('#dkTrash'));
    $('#dkTrashBox').hidden = !trash.length;
    trash.forEach(function (b) {
      var row = el('div', 'dk-trash'), info = el('div');
      add(info, el('b', '', (b.kind === 'cdn' ? 'CDN files' : 'Router backups') + ' · ' + when(b.at)), el('div', 'srv-tiny', b.files + ' file' + (b.files === 1 ? '' : 's') + (b.sample && b.sample.length ? ': ' + b.sample.join(', ') : '')));
      var back = btn('srv-btn', 'Put back', 'bi-arrow-counterclockwise');
      back.addEventListener('click', function () { back.disabled = true; post(root.dataset.trash, { kind: b.kind, stamp: b.stamp }).then(function () { load(true); }); });
      add(row, info, el('b', '', bytes(b.size)), back); tb.appendChild(row);
    });
  }

  function renderHistory(d) {
    var tb = clear($('#dkHistory tbody'));
    if (!(d.history || []).length) { var tr = el('tr'), td = el('td', 'srv-empty', 'Nothing cleared yet.'); td.colSpan = 6; tr.appendChild(td); tb.appendChild(tr); return; }
    d.history.forEach(function (h) {
      var tr = el('tr'), by = h.auto ? badge('info', 'by itself', 'bi-robot') : el('span', '', h.by || '–');
      add(tr, el('td', '', when(h.t)), el('td', '', h.title || h.recipe), add(el('td'), by),
        el('td', 'r', h.moved ? bytes(h.moved) + ' to trash' : bytes(h.freed)), el('td', 'r', String(h.count || 0)),
        el('td', 'srv-muted', h.before_pct !== undefined && h.before_pct !== null ? h.before_pct + '% → ' + h.after_pct + '%' : ''));
      tb.appendChild(tr);
    });
  }

  // ───────── biggest folders ─────────
  function crumbs(path) {
    var nav = clear($('#dkCrumbs')), parts = path.split('/').filter(Boolean), acc = '';
    var top = btn('', '/'); top.addEventListener('click', function () { loadBig('/'); }); nav.appendChild(top);
    parts.forEach(function (p) { acc += '/' + p; var here = acc, b = btn('', p); b.addEventListener('click', function () { loadBig(here); }); add(nav, el('span', 'srv-muted', '›'), b); });
  }
  function loadBig(path, fresh) {
    S.path = path || '/'; crumbs(S.path);
    var box = clear($('#dkBig')); box.appendChild(el('div', 'srv-empty', 'Measuring ' + S.path + '… (a big folder takes a little while)'));
    get(root.dataset.biggest + '?path=' + encodeURIComponent(S.path) + (fresh ? '&fresh=1' : '')).then(function (d) {
      clear(box);
      if (!d.ok) { box.appendChild(el('div', 'srv-empty', d.unavailable ? 'The disk helper measures folders.' : (d.error || 'Could not open it.'))); return; }
      var max = d.children.reduce(function (m, k) { return Math.max(m, k.size); }, 1);
      $('#dkBigSub').textContent = bytes(d.total) + ' in ' + d.path + (d.partial ? ' (partly measured: it is large)' : '') + '. Only looks; nothing is changed here.';
      d.children.forEach(function (k) {
        var row = el(k.dir && !k.docker ? 'button' : 'div', 'dk-row'), nm = el('span', 'nm'), bar = el('span', 'bar'), fill = el('i');
        if (row.tagName === 'BUTTON') { row.type = 'button'; row.addEventListener('click', function () { loadBig(k.path); }); }
        add(nm, icon(k.dir ? 'bi-folder2' : 'bi-file-earmark'), ' ' + k.name, k.note ? el('small', '', k.note) : null);
        fill.style.width = Math.max(0.5, k.size / max * 100).toFixed(1) + '%'; bar.appendChild(fill);
        add(row, nm, bar, el('span', 'sz', k.docker ? '' : bytes(k.size))); box.appendChild(row);
      });
      if (d.more) box.appendChild(el('div', 'srv-tiny', '… and ' + d.more + ' smaller ones.'));
    }).catch(function () { clear(box).appendChild(el('div', 'srv-empty', 'No answer.')); });
  }

  function render(d) {
    $('#dkDown').hidden = !!d.helper;
    if (!d.helper) $('#dkDownWhy').textContent = d.helper_error || 'No answer.';
    renderTiles(d); renderStack(d); renderRecipes(d); renderAuto(d); renderTapTap(d); renderHistory(d);
  }

  document.addEventListener('srv:tab', function (e) {
    var was = S.visible; S.visible = e.detail === 'disk';
    clearInterval(S.timer);
    if (S.visible) { load(); if (!was) loadBig(S.path); S.timer = setInterval(load, 60000); }
  });
  if (location.hash === '#disk') { S.visible = true; load(); loadBig('/'); S.timer = setInterval(load, 60000); }
  else get(root.dataset.status).then(function (d) { S.data = d; renderTiles(d); }).catch(function () { /* ignore */ });
})();
