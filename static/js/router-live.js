/* The live router badge: [data-router-live="/vouchers/<id>/live/"] shows what the router has for a voucher or
   member and follows a change until the router has it (core/instant.py, core/views_instant.py).
   Text from the server is inserted as text, never as HTML. */
(function () {
  'use strict';
  var ICON = { good: 'bi-check-circle-fill', wait: 'bi-arrow-repeat', warn: 'bi-exclamation-triangle-fill', mute: 'bi-dash-circle' };
  function render(el, d) {
    el.className = 'tt-rlive ' + (d.level || 'mute');
    el.setAttribute('role', 'status');
    while (el.firstChild) el.removeChild(el.firstChild);
    var i = document.createElement('i'); i.className = 'bi ' + (ICON[d.level] || ICON.mute) + (d.busy ? ' spin' : ''); i.setAttribute('aria-hidden', 'true');
    var t = document.createElement('span'); t.textContent = d.line || '';
    el.appendChild(i); el.appendChild(t);
    var done = (d.jobs || []).filter(function (j) { return j.state === 'done' || j.state === 'failed'; })[0];
    el.title = done ? done.label + ': ' + (done.text || '') : (d.via ? 'Via ' + d.via : '');
  }
  function follow(el) {
    var url = el.getAttribute('data-router-live'), started = Date.now(), wasBusy = false, timer = null;
    function tick() {
      fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (!d) return;
        render(el, d);
        if (wasBusy && !d.busy) { el.classList.add('flash'); setTimeout(function () { el.classList.remove('flash'); }, 1600); }
        wasBusy = d.busy;
        var age = Date.now() - started;
        if (d.busy && age < 180000) timer = setTimeout(tick, age < 20000 ? 1200 : 4000);
      }).catch(function () { if (Date.now() - started < 180000) timer = setTimeout(tick, 5000); });
    }
    tick();
    document.addEventListener('visibilitychange', function () { if (!document.hidden && !timer) { started = Date.now(); tick(); } });
  }
  function init() { Array.prototype.forEach.call(document.querySelectorAll('[data-router-live]'), follow); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
