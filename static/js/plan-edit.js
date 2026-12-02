/* The plan page's in-place editor (core/plan_edit.py).
   Edit → the settings turn into fields where they are; every change asks TapTap what saving would do (the same
   rules as saving, nothing written) and shows it before you save. Also: router progress after a save, and
   "Put back" from the plan's history. */
(function () {
  'use strict';
  var form = document.getElementById('plan-edit');
  var view = document.querySelector('[data-pe-view]');
  var openBtn = document.querySelector('[data-pe-open]');

  // ───────────── router progress after a save ─────────────
  (function rollout() {
    var box = document.querySelector('[data-pe-rollout]');
    if (!box || !box.dataset.busy) return;
    var url = box.dataset.peRollout, list = box.querySelector('[data-pe-roll-list]'), started = Date.now();
    function icon(s) { return s === 'done' ? 'bi-check-circle-fill' : s === 'failed' ? 'bi-exclamation-triangle-fill' : 'bi-arrow-repeat'; }
    function draw(d) {
      list.innerHTML = '';
      (d.routers || []).forEach(function (r) {
        var li = document.createElement('li'), i = document.createElement('i'), b = document.createElement('b'), sp = document.createElement('span');
        li.className = r.state || 'queued'; i.className = 'bi ' + icon(r.state);
        b.textContent = r.name; sp.textContent = r.text || 'Waiting for the worker…';
        li.append(i, ' ', b, ' ', sp); list.appendChild(li);
      });
      box.classList.remove('busy', 'ok', 'bad');
      box.classList.add(d.failed ? 'bad' : d.busy ? 'busy' : 'ok');
    }
    function tick() {
      fetch(url, {credentials: 'same-origin', headers: {'Accept': 'application/json'}})
        .then(function (r) { return r.json(); })
        .then(function (d) {
          draw(d);
          if (d.busy && Date.now() - started < 120000) setTimeout(tick, 2000);
          else if (d.failed && !box.querySelector('form')) location.reload();   // shows "Send again"
        })
        .catch(function () { if (Date.now() - started < 120000) setTimeout(tick, 4000); });
    }
    setTimeout(tick, 1200);
  })();

  if (!form || !openBtn) return;

  // ───────────── open / close ─────────────
  var F = form.elements, initial = null, dirty = false, timer = null, seq = 0, opts = {};
  var preview = form.querySelector('[data-pe-preview]'), saveBtn = form.querySelector('[data-pe-save]');
  var idleHtml = preview.innerHTML;

  function values() {
    var out = {};
    new FormData(form).forEach(function (v, k) { if (k !== 'csrfmiddlewaretoken' && k !== 'reprice_unsold' && k !== 'retime_unused') out[k] = v; });
    return out;
  }
  function setOpen(on) {
    form.hidden = !on; if (view) view.hidden = on;
    openBtn.classList.toggle('on', on);
    openBtn.querySelector('span').textContent = on ? 'Editing…' : 'Edit';
    openBtn.disabled = on;
    if (on) {
      if (!initial) initial = values();
      syncFree(); syncDuration(); mark();
      var first = form.querySelector('[data-pe-field]:not([disabled])');
      if (first && !form.dataset.restored) setTimeout(function () { first.focus(); }, 50);
    }
  }
  function cancel() {
    if (dirty && !confirm('Leave without saving your changes?')) return;
    form.reset(); opts = {}; dirty = false; setOpen(false);
    preview.className = 'pe-preview'; preview.innerHTML = idleHtml;
    form.querySelectorAll('.pe-changed,.pe-bad').forEach(function (x) { x.classList.remove('pe-changed', 'pe-bad'); });
    saveBtn.disabled = true;
  }
  openBtn.addEventListener('click', function () { setOpen(true); });
  form.querySelector('[data-pe-cancel]').addEventListener('click', cancel);

  // ───────────── helpers on the fields ─────────────
  function syncFree() {
    if (!F.is_free || !F.price) return;
    F.price.disabled = F.is_free.checked;
    if (F.is_free.checked) F.price.value = '';
  }
  function syncDuration() {
    if (!F.duration_unit || !F.duration_value) return;
    var un = F.duration_unit.value === 'unlimited';
    F.duration_value.disabled = un;
    if (un) F.duration_value.value = ''; else if (!F.duration_value.value) F.duration_value.value = 1;
    form.querySelectorAll('[data-pe-dur] button').forEach(function (b) {
      b.classList.toggle('on', b.dataset.u === F.duration_unit.value && (un || b.dataset.v === String(F.duration_value.value)));
    });
  }
  function syncSpeed() {
    if (!F.speed_limit) return;
    form.querySelectorAll('[data-pe-speed] button').forEach(function (b) { b.classList.toggle('on', b.dataset.s === F.speed_limit.value.trim()); });
  }
  function fieldBox(name) { var el = F[name]; el = el && el.length && !el.tagName ? el[el.length - 1] : el; return el ? el.closest('.pe-f') : null; }
  function mark() {
    var now = values(), any = false;
    form.querySelectorAll('.pe-f').forEach(function (x) { x.classList.remove('pe-changed'); });
    Object.keys(Object.assign({}, initial, now)).forEach(function (k) {
      if (k === 'version') return;
      if ((initial[k] || '') !== (now[k] || '')) {
        any = true;
        var box = fieldBox(k === 'duration_value' ? 'duration_unit' : k);
        if (box) box.classList.add('pe-changed');
      }
    });
    syncSpeed();
    dirty = any;
    return any;
  }

  form.addEventListener('input', changed);
  form.addEventListener('change', function (e) {
    if (e.target.name === 'is_free') syncFree();
    if (e.target.name === 'duration_unit') syncDuration();
    if (e.target.name === 'reprice_unsold' || e.target.name === 'retime_unused') { opts[e.target.name] = e.target.checked; return; }
    changed();
  });
  form.querySelectorAll('[data-pe-dur] button').forEach(function (b) {
    b.addEventListener('click', function () { F.duration_unit.value = b.dataset.u; F.duration_value.value = b.dataset.v; syncDuration(); changed(); });
  });
  form.querySelectorAll('[data-pe-speed] button').forEach(function (b) {
    b.addEventListener('click', function () { F.speed_limit.value = b.dataset.s; changed(); });
  });
  form.querySelectorAll('[data-step]').forEach(function (b) {
    b.addEventListener('click', function () {
      var n = parseInt(F.max_devices.value, 10) || 1;
      F.max_devices.value = Math.max(1, Math.min(500, n + parseInt(b.dataset.step, 10))); changed();
    });
  });

  // ───────────── what saving would do ─────────────
  function changed() {
    syncDuration();
    if (!mark()) {
      clearTimeout(timer); preview.className = 'pe-preview'; preview.innerHTML = idleHtml; saveBtn.disabled = true; return;
    }
    clearTimeout(timer); timer = setTimeout(ask, 280);
  }
  function el(tag, cls, text) { var x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
  function ask() {
    var mine = ++seq, q = new URLSearchParams();
    new FormData(form).forEach(function (v, k) { if (k !== 'csrfmiddlewaretoken') q.append(k, v); });
    Object.keys(opts).forEach(function (k) { q.set(k, opts[k] ? '1' : ''); });
    fetch(form.dataset.preview + '?' + q.toString(), {credentials: 'same-origin', headers: {'Accept': 'application/json'}})
      .then(function (r) { return r.json(); })
      .then(function (d) { if (mine === seq) draw(d); })
      .catch(function () { if (mine === seq) { preview.className = 'pe-preview err'; preview.replaceChildren(el('p', 'pe-err', 'TapTap could not be reached — check the connection.')); saveBtn.disabled = true; } });
  }
  function draw(d) {
    form.querySelector('[data-pe-stale]').hidden = !d.stale;
    form.querySelectorAll('.pe-bad').forEach(function (x) { x.classList.remove('pe-bad'); });
    if (!d.ok) {
      var bad = d.field && fieldBox(d.field);
      if (bad) { bad.classList.remove('pe-changed'); bad.classList.add('pe-bad'); }
      preview.className = 'pe-preview err';
      preview.replaceChildren(el('p', 'pe-err', d.error || 'This cannot be saved.'));
      saveBtn.disabled = true; return;
    }
    if (d.nothing) { preview.className = 'pe-preview'; preview.innerHTML = idleHtml; saveBtn.disabled = true; return; }
    var frag = document.createDocumentFragment(), chips = el('div', 'pe-chips');
    (d.changes || []).forEach(function (c) {
      var s = el('span'); s.append(el('em', '', c.label), ' ' + c.before + ' ', el('i', 'bi bi-arrow-right'), ' ', el('b', '', c.after)); chips.appendChild(s);
    });
    frag.appendChild(chips);
    var ul = el('ul', 'pe-eff');
    (d.effects || []).forEach(function (x) {
      var li = el('li', x.tone || 'info'), icon = el('i', 'bi ' + (x.icon || 'bi-info-circle'));
      if (x.option) {
        var lab = el('label'), box = document.createElement('input');
        box.type = 'checkbox'; box.name = x.option; box.value = '1'; box.className = 'form-check-input';
        box.checked = !!opts[x.option];
        lab.append(box, el('span', '', x.text)); li.append(icon, lab);
      } else {
        li.append(icon, el('span', '', x.text));
      }
      ul.appendChild(li);
    });
    frag.appendChild(ul);
    preview.className = 'pe-preview'; preview.replaceChildren(frag);
    saveBtn.disabled = !!d.stale;
  }

  // ───────────── save / leave ─────────────
  form.addEventListener('submit', function (e) {
    if (saveBtn.disabled) { e.preventDefault(); return; }
    dirty = false;
    saveBtn.disabled = true; saveBtn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Saving…';
  });
  form.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { e.preventDefault(); cancel(); }
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!saveBtn.disabled) form.requestSubmit(); }
    if (e.key === 'Enter' && e.target.tagName === 'INPUT' && !(e.ctrlKey || e.metaKey)) e.preventDefault();   // no half-checked saves
  });
  window.addEventListener('beforeunload', function (e) { if (dirty && !form.hidden) { e.preventDefault(); e.returnValue = ''; } });

  // ───────────── "Put back" from the history, and what was typed before an error ─────────────
  function fill(vals) {
    setOpen(true);                                           // the saved values become "initial" first
    Object.keys(vals).forEach(function (k) {
      if (k === 'reprice_unsold' || k === 'retime_unused') { opts[k] = vals[k] === true || vals[k] === '1'; return; }
      var f = F[k]; if (!f) return;
      if (f.length && !f.tagName) f = f[f.length - 1];        // "active": the checkbox after its hidden 0
      if (f.type === 'checkbox') f.checked = vals[k] === true || vals[k] === '1' || vals[k] === 1;
      else f.value = vals[k] == null ? '' : vals[k];
    });
    syncFree(); syncDuration(); changed();
  }
  document.querySelectorAll('[data-pe-back]').forEach(function (b) {
    b.addEventListener('click', function () {
      var back;
      try { back = JSON.parse(b.dataset.peBack || '{}'); } catch (err) { return; }
      fill(back);
      form.scrollIntoView({behavior: 'smooth', block: 'start'});
    });
  });
  if (form.dataset.open) {                                   // ?edit=1, or the page after an error
    form.dataset.restored = '1';
    var draft = null;
    try { draft = form.dataset.draft ? JSON.parse(form.dataset.draft) : null; } catch (err) { draft = null; }
    if (draft) fill(draft); else setOpen(true);
    var card = document.getElementById('plan-settings');
    if (card) card.scrollIntoView({block: 'start'});
  }
})();
