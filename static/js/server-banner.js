/* Platform console: a banner on every page when the server has a warning or critical alert (Platform › Server).
   Polls once a minute (the answer is cached on the server for 15 s, so many open tabs cost one agent request). */
(function () {
  'use strict';
  var el = document.getElementById('ttSrvBanner');
  var dot = document.getElementById('ttSrvNavDot');
  if (!el) return;
  var url = el.getAttribute('data-url'), link = el.getAttribute('data-link'), here = el.getAttribute('data-here') === '1';

  function render(alerts) {
    var shown = (alerts || []).filter(function (a) { return a.severity === 'critical' || a.severity === 'warning'; });
    var crit = shown.some(function (a) { return a.severity === 'critical'; });
    if (dot) {
      dot.hidden = !shown.length;
      dot.className = 'tt-srv-navdot ' + (crit ? 'crit' : 'warn');
      dot.title = shown.length ? shown.length + ' server alert' + (shown.length > 1 ? 's' : '') : '';
    }
    if (here || !shown.length) { el.hidden = true; return; }
    el.className = 'tt-srv-banner ' + (crit ? 'crit' : 'warn');
    el.textContent = '';
    var icon = document.createElement('i');
    icon.className = 'bi ' + (crit ? 'bi-exclamation-octagon-fill' : 'bi-exclamation-triangle-fill');
    icon.setAttribute('aria-hidden', 'true');
    var label = document.createElement('b');
    label.textContent = crit ? 'Server critical' : 'Server warning';
    var text = document.createElement('span');
    text.textContent = shown.slice(0, 3).map(function (a) { return a.title; }).join(' · ') + (shown.length > 3 ? ' · +' + (shown.length - 3) + ' more' : '');
    var a = document.createElement('a');
    a.href = link; a.textContent = 'Open server monitor';
    el.appendChild(icon); el.appendChild(label); el.appendChild(text); el.appendChild(a);
    el.hidden = false;
  }

  function poll() {
    if (document.hidden) return;
    fetch(url, { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) render(d.alerts); })
      .catch(function () { /* the monitor being away is shown on the Server page itself */ });
  }
  poll();
  setInterval(poll, 60000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
  window.ttServerBanner = { render: render };
})();
