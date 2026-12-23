/* TapTap Portal renderer.
 * One renderer for three places: the Studio preview (iframe), the hosted page
 * (/p/<slug>/) and the self-contained login.html/alogin.html exported to a
 * MikroTik router. No dependencies, no strict mode (MikroTik CHAP values are
 * octal-escaped string literals).
 */
(function (global) {
  var FONT_STACKS = {
    system: 'system-ui,-apple-system,"Segoe UI",Roboto,sans-serif', outfit: '"Outfit",system-ui,sans-serif', sora: '"Sora",system-ui,sans-serif',
    grotesk: '"Space Grotesk",system-ui,sans-serif', bricolage: '"Bricolage Grotesque",system-ui,sans-serif', syne: '"Syne",system-ui,sans-serif',
    archivo: '"Archivo Black","Arial Black",sans-serif', fraunces: '"Fraunces",Georgia,serif', dmserif: '"DM Serif Display",Georgia,serif',
    nunito: '"Nunito",system-ui,sans-serif', rubik: '"Rubik",system-ui,sans-serif', mono: '"JetBrains Mono",ui-monospace,monospace',
    caveat: '"Caveat","Comic Sans MS",cursive', bebas: '"Bebas Neue",Impact,sans-serif'
  };
  var FONT_QUERY = {
    outfit: 'Outfit:wght@400;600;800', sora: 'Sora:wght@400;600;800', grotesk: 'Space+Grotesk:wght@400;600;700',
    bricolage: 'Bricolage+Grotesque:opsz,wght@12..96,400;12..96,700;12..96,800', syne: 'Syne:wght@500;700;800', archivo: 'Archivo+Black',
    fraunces: 'Fraunces:opsz,wght@9..144,400;9..144,700', dmserif: 'DM+Serif+Display', nunito: 'Nunito:wght@400;700;900',
    rubik: 'Rubik:wght@400;600;800', mono: 'JetBrains+Mono:wght@400;700;800', caveat: 'Caveat:wght@500;700', bebas: 'Bebas+Neue'
  };


  var CLOCK_CSS = '.tp-clk{margin:0 0 14px;border-radius:16px;padding:12px 14px;font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#422006;background:#fff7e6;border:1px solid #f5c26b;text-align:left;animation:tpClk .35s ease}' +
    '@keyframes tpClk{from{opacity:0;transform:translateY(-6px)}}' +
    '.tp-clk.minor{display:flex;gap:10px;align-items:flex-start;background:#fffbeb;border-color:#fde68a}.tp-clk.good{background:#ecfdf5;border-color:#6ee7b7;color:#065f46}' +
    '.tp-clk.date{background:#fff1f0;border-color:#fca5a5;color:#7f1d1d}' +
    '.tp-clk-h{display:flex;gap:10px;align-items:flex-start}.tp-clk-h b{display:block;font-size:16px}.tp-clk-h small{display:block;opacity:.85}' +
    '.tp-clk-i{font-size:22px;line-height:1;animation:tpRing 2.2s ease-in-out infinite}@keyframes tpRing{0%,80%,100%{transform:rotate(0)}85%{transform:rotate(-14deg)}90%{transform:rotate(12deg)}95%{transform:rotate(-8deg)}}' +
    '.tp-clk-cmp{display:flex;align-items:stretch;gap:8px;margin:10px 0 8px}.tp-clk-cmp>div{flex:1;border-radius:12px;padding:8px;text-align:center;background:#fff;border:1px solid rgba(0,0,0,.08)}' +
    '.tp-clk-cmp small{display:block;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;opacity:.7}' +
    '.tp-clk-cmp b{display:block;font:800 24px/1.1 ui-monospace,Menlo,Consolas,monospace;color:#0f172a}.tp-clk-cmp b i{font-style:normal;font-size:14px;opacity:.6}' +
    '.tp-clk-cmp em{display:block;font-style:normal;font-size:12px;opacity:.8}.tp-clk-cmp .ph .diff{color:#dc2626}.tp-clk-cmp .ok b{color:#047857}' +
    '.tp-clk-cmp .vs{flex:0 0 auto;background:none;border:0;display:flex;flex-direction:column;justify-content:center;font-size:18px;color:#b45309;padding:0}.tp-clk-cmp .vs small{font-size:10px;text-transform:none;letter-spacing:0;line-height:1.2}' +
    '.tp-clk ol{margin:6px 0 4px;padding-left:20px}.tp-clk li{margin:2px 0}.tp-clk-note{margin:6px 0 0;font-size:13px}' +
    '.tp-clk-go{display:block;text-align:center;margin:8px 0 4px;padding:11px;border-radius:12px;background:#0f172a;color:#fff!important;font-weight:800;text-decoration:none}' +
    '.tp-clk-acts{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}.tp-clk-acts button{flex:1;border:0;border-radius:10px;padding:10px;font-weight:700;background:#b45309;color:#fff;cursor:pointer;min-width:130px}' +
    '.tp-clk-acts .ghost{background:rgba(0,0,0,.06);color:inherit}';

  /* ---------- tiny helpers ---------- */
  // A router refusal in words a customer understands (same rules as core/member_heal.explain).
  function plainError(e) {
    var raw = String(e == null ? '' : e).replace(/^\s+|\s+$/g, ''), t = raw.toLowerCase();
    if (!t) return 'The Wi-Fi did not accept the login.';
    if (t.indexOf('failed to add queue') >= 0 || t.indexOf('already have such name') >= 0) return 'The Wi-Fi router could not start your session: a speed queue left over from an earlier session is stuck on it (a MikroTik fault). Ask the shop to restart the router.';
    if (/^[A-Z]/.test(raw) && /[.!]$/.test(raw)) return raw;
    if (t.indexOf('radius') >= 0) return "The Wi-Fi's login server did not answer. Try again in a minute.";
    if (t.indexOf('no more sessions') >= 0 || t.indexOf('session limit') >= 0 || t.indexOf('already online') >= 0) return 'This account is already online on the most devices its plan allows.';
    if (t.indexOf('uptime') >= 0 && t.indexOf('limit') >= 0) return 'The Wi-Fi says the time on this account is used up.';
    if ((t.indexOf('traffic') >= 0 || t.indexOf('bytes') >= 0) && t.indexOf('limit') >= 0) return 'The Wi-Fi says the data on this account is used up.';
    if (t.indexOf('disabled') >= 0) return 'This account is switched off on the Wi-Fi.';
    if (t.indexOf('mac') >= 0) return 'The Wi-Fi has this account locked to another device.';
    if (t.indexOf('invalid username or password') >= 0 || t.indexOf('invalid password') >= 0 || t.indexOf('invalid user') >= 0) return 'The Wi-Fi did not accept this username and password.';
    return 'The Wi-Fi said: "' + raw.slice(0, 120) + '".';
  }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function h(tag, attrs, html) { var e = document.createElement(tag); if (attrs) for (var k in attrs) { if (k === 'class') e.className = attrs[k]; else if (k === 'style') e.style.cssText = attrs[k]; else e.setAttribute(k, attrs[k]); } if (html != null) e.innerHTML = html; return e; }
  function hexA(hex, a) { if (!hex || hex.charAt(0) !== '#') return hex; var n = hex.slice(1); if (n.length === 3) n = n.replace(/./g, '$&$&'); var r = parseInt(n.slice(0, 2), 16), g = parseInt(n.slice(2, 4), 16), b = parseInt(n.slice(4, 6), 16); return 'rgba(' + r + ',' + g + ',' + b + ',' + a + ')'; }
  function isDark(hex) { if (!hex || hex.charAt(0) !== '#') return false; var n = hex.slice(1); if (n.length === 3) n = n.replace(/./g, '$&$&'); var r = parseInt(n.slice(0, 2), 16), g = parseInt(n.slice(2, 4), 16), b = parseInt(n.slice(4, 6), 16); return (r * 299 + g * 587 + b * 114) / 1000 < 140; }
  // Plans carry exact minutes; designs saved before minute plans only have hours.
  function durOf(p) { return p.minutes != null ? +p.minutes : (+p.hours || 0) * 60; }
  function dur(m) { m = +m || 0; if (m <= 0) return 'Unlimited'; if (m % 43200 === 0) return (m / 43200) + (m === 43200 ? ' month' : ' months'); if (m % 1440 === 0) { var d = m / 1440; if (d % 7 === 0 && d < 28) return (d / 7) + (d === 7 ? ' week' : ' weeks'); return d + (d === 1 ? ' day' : ' days'); } if (m % 60 === 0) return (m / 60) + ' h'; if (m < 60) return m + ' min'; return Math.floor(m / 60) + ' h ' + (m % 60) + ' min'; }
  function money(ctx, v, free) { var n = +v || 0; if (free && !n) return 'Free'; return (ctx.business.currency || 'D') + (n % 1 ? n.toFixed(2) : n.toLocaleString()); }

  /* ---------- MD5 for MikroTik CHAP (compact, public-domain style) ---------- */
  function md5(str) {
    function rh(n) { var s = '', j; for (j = 0; j <= 3; j++) s += ((n >> (j * 8 + 4)) & 15).toString(16) + ((n >> (j * 8)) & 15).toString(16); return s; }
    function ad(x, y) { var l = (x & 0xFFFF) + (y & 0xFFFF); return (((x >> 16) + (y >> 16) + (l >> 16)) << 16) | (l & 0xFFFF); }
    function rl(n, c) { return (n << c) | (n >>> (32 - c)); }
    function cm(q, a, b, x, s, t) { return ad(rl(ad(ad(a, q), ad(x, t)), s), b); }
    function ff(a, b, c, d, x, s, t) { return cm((b & c) | ((~b) & d), a, b, x, s, t); }
    function gg(a, b, c, d, x, s, t) { return cm((b & d) | (c & (~d)), a, b, x, s, t); }
    function hh(a, b, c, d, x, s, t) { return cm(b ^ c ^ d, a, b, x, s, t); }
    function ii(a, b, c, d, x, s, t) { return cm(c ^ (b | (~d)), a, b, x, s, t); }
    var nb = ((str.length + 8) >> 6) + 1, x = new Array(nb * 16), i;
    for (i = 0; i < nb * 16; i++) x[i] = 0;
    for (i = 0; i < str.length; i++) x[i >> 2] |= (str.charCodeAt(i) & 0xFF) << ((i % 4) * 8);
    x[i >> 2] |= 0x80 << ((i % 4) * 8); x[nb * 16 - 2] = str.length * 8;
    var a = 1732584193, b = -271733879, c = -1732584194, d = 271733878;
    for (i = 0; i < x.length; i += 16) {
      var oa = a, ob = b, oc = c, od = d;
      a = ff(a, b, c, d, x[i], 7, -680876936); d = ff(d, a, b, c, x[i + 1], 12, -389564586); c = ff(c, d, a, b, x[i + 2], 17, 606105819); b = ff(b, c, d, a, x[i + 3], 22, -1044525330);
      a = ff(a, b, c, d, x[i + 4], 7, -176418897); d = ff(d, a, b, c, x[i + 5], 12, 1200080426); c = ff(c, d, a, b, x[i + 6], 17, -1473231341); b = ff(b, c, d, a, x[i + 7], 22, -45705983);
      a = ff(a, b, c, d, x[i + 8], 7, 1770035416); d = ff(d, a, b, c, x[i + 9], 12, -1958414417); c = ff(c, d, a, b, x[i + 10], 17, -42063); b = ff(b, c, d, a, x[i + 11], 22, -1990404162);
      a = ff(a, b, c, d, x[i + 12], 7, 1804603682); d = ff(d, a, b, c, x[i + 13], 12, -40341101); c = ff(c, d, a, b, x[i + 14], 17, -1502002290); b = ff(b, c, d, a, x[i + 15], 22, 1236535329);
      a = gg(a, b, c, d, x[i + 1], 5, -165796510); d = gg(d, a, b, c, x[i + 6], 9, -1069501632); c = gg(c, d, a, b, x[i + 11], 14, 643717713); b = gg(b, c, d, a, x[i], 20, -373897302);
      a = gg(a, b, c, d, x[i + 5], 5, -701558691); d = gg(d, a, b, c, x[i + 10], 9, 38016083); c = gg(c, d, a, b, x[i + 15], 14, -660478335); b = gg(b, c, d, a, x[i + 4], 20, -405537848);
      a = gg(a, b, c, d, x[i + 9], 5, 568446438); d = gg(d, a, b, c, x[i + 14], 9, -1019803690); c = gg(c, d, a, b, x[i + 3], 14, -187363961); b = gg(b, c, d, a, x[i + 8], 20, 1163531501);
      a = gg(a, b, c, d, x[i + 13], 5, -1444681467); d = gg(d, a, b, c, x[i + 2], 9, -51403784); c = gg(c, d, a, b, x[i + 7], 14, 1735328473); b = gg(b, c, d, a, x[i + 12], 20, -1926607734);
      a = hh(a, b, c, d, x[i + 5], 4, -378558); d = hh(d, a, b, c, x[i + 8], 11, -2022574463); c = hh(c, d, a, b, x[i + 11], 16, 1839030562); b = hh(b, c, d, a, x[i + 14], 23, -35309556);
      a = hh(a, b, c, d, x[i + 1], 4, -1530992060); d = hh(d, a, b, c, x[i + 4], 11, 1272893353); c = hh(c, d, a, b, x[i + 7], 16, -155497632); b = hh(b, c, d, a, x[i + 10], 23, -1094730640);
      a = hh(a, b, c, d, x[i + 13], 4, 681279174); d = hh(d, a, b, c, x[i], 11, -358537222); c = hh(c, d, a, b, x[i + 3], 16, -722521979); b = hh(b, c, d, a, x[i + 6], 23, 76029189);
      a = hh(a, b, c, d, x[i + 9], 4, -640364487); d = hh(d, a, b, c, x[i + 12], 11, -421815835); c = hh(c, d, a, b, x[i + 15], 16, 530742520); b = hh(b, c, d, a, x[i + 2], 23, -995338651);
      a = ii(a, b, c, d, x[i], 6, -198630844); d = ii(d, a, b, c, x[i + 7], 10, 1126891415); c = ii(c, d, a, b, x[i + 14], 15, -1416354905); b = ii(b, c, d, a, x[i + 5], 21, -57434055);
      a = ii(a, b, c, d, x[i + 12], 6, 1700485571); d = ii(d, a, b, c, x[i + 3], 10, -1894986606); c = ii(c, d, a, b, x[i + 10], 15, -1051523); b = ii(b, c, d, a, x[i + 1], 21, -2054922799);
      a = ii(a, b, c, d, x[i + 8], 6, 1873313359); d = ii(d, a, b, c, x[i + 15], 10, -30611744); c = ii(c, d, a, b, x[i + 6], 15, -1560198380); b = ii(b, c, d, a, x[i + 13], 21, 1309151649);
      a = ii(a, b, c, d, x[i + 4], 6, -145523070); d = ii(d, a, b, c, x[i + 11], 10, -1120210379); c = ii(c, d, a, b, x[i + 2], 15, 718787259); b = ii(b, c, d, a, x[i + 9], 21, -343485551);
      a = ad(a, oa); b = ad(b, ob); c = ad(c, oc); d = ad(d, od);
    }
    return rh(a) + rh(b) + rh(c) + rh(d);
  }

  /* ---------- icons (24×24 stroke) ---------- */
  var ICONS = {
    wifi: '<path d="M2 8.5a15 15 0 0 1 20 0"/><path d="M5 12a10.5 10.5 0 0 1 14 0"/><path d="M8.5 15.5a5.5 5.5 0 0 1 7 0"/><circle cx="12" cy="19" r="1.2" fill="currentColor"/>',
    phone: '<path d="M5 3h4l2 5-2.5 1.5a11 11 0 0 0 6 6L16 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 5a2 2 0 0 1 2-2z"/>',
    whatsapp: '<path d="M3.5 20.5l1.3-4.2A8.5 8.5 0 1 1 8 19.3z"/><path d="M9 8.5c0 3 2.5 6 6 6.5l1-1.6-2-1-1 .8a4 4 0 0 1-2.2-2.2l.8-1-1-2z"/>',
    mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    facebook: '<path d="M14 8h3V4h-3a4 4 0 0 0-4 4v3H7v4h3v6h4v-6h3l1-4h-4V8z"/>',
    instagram: '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1" fill="currentColor"/>',
    tiktok: '<path d="M14 3v11.5a3.5 3.5 0 1 1-3.5-3.5"/><path d="M14 3c.5 3 2.5 5 5.5 5"/>',
    gift: '<rect x="3" y="8" width="18" height="4"/><path d="M5 12v9h14v-9M12 8v13M12 8c-1-4-6-4-6-1s6 1 6 1zm0 0c1-4 6-4 6-1s-6 1-6 1z"/>',
    printer: '<path d="M7 9V3h10v6"/><rect x="3" y="9" width="18" height="8" rx="2"/><path d="M7 14h10v7H7z"/>', bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
    trophy: '<path d="M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M7 6H4a3 3 0 0 0 3 4M17 6h3a3 3 0 0 1-3 4M12 14v4M8 21h8"/>',
    'cup-hot': '<path d="M4 10h13v5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5z"/><path d="M17 12h1.5a2.5 2.5 0 0 1 0 5H17M8 3c0 1.5 1 1.5 1 3M12 3c0 1.5 1 1.5 1 3"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
    qr: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM20 14v1M14 20h1M17 17h4v4h-4"/>',
    warn: '<path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18v.5"/>',
    check: '<path d="M4 12.5l5 5L20 6.5"/>', lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>', download: '<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>', devices: '<rect x="2" y="5" width="14" height="10" rx="1.5"/><path d="M6 19h6"/><rect x="17" y="9" width="5" height="11" rx="1"/>'
  };
  function icon(name, size) { return '<svg class="tp-ico" width="' + (size || 18) + '" height="' + (size || 18) + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICONS[name] || ICONS.info) + '</svg>'; }

  /* ---------- background patterns ---------- */
  function pattern(name, color, op) {
    var c = color, s;
    switch (name) {
      case 'waves': s = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40"><path d="M0 20 Q15 5 30 20 T60 20 T90 20 T120 20" fill="none" stroke="' + c + '" stroke-width="2"/></svg>'; break;
      case 'dots': s = '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22"><circle cx="3" cy="3" r="1.6" fill="' + c + '"/></svg>'; break;
      case 'grid': s = '<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28"><path d="M28 0H0V28" fill="none" stroke="' + c + '" stroke-width="1"/></svg>'; break;
      case 'stripes': s = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><path d="M-4 4l8-8M0 16L16 0M12 20l8-8" stroke="' + c + '" stroke-width="3"/></svg>'; break;
      case 'kente': s = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="10" fill="#d7263d"/><rect y="10" width="64" height="4" fill="#111"/><rect y="14" width="64" height="6" fill="#1b998b"/><rect x="0" y="20" width="16" height="24" fill="#111"/><rect x="32" y="20" width="16" height="24" fill="#d7263d"/><rect y="44" width="64" height="4" fill="#111"/><rect y="48" width="64" height="6" fill="#1b998b"/><rect y="54" width="64" height="10" fill="#d7263d"/></svg>'; break;
      case 'leaves': s = '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><path d="M10 50 Q10 20 40 10 Q40 40 10 50z M10 50 L34 18" fill="none" stroke="' + c + '" stroke-width="1.6"/></svg>'; break;
      case 'palms': s = '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="140"><g fill="none" stroke="' + c + '" stroke-width="2" stroke-linecap="round"><path d="M70 130 Q74 90 70 60"/><path d="M70 60 Q50 45 25 52M70 60 Q60 38 40 30M70 60 Q78 36 98 30M70 60 Q92 46 118 54M70 60 Q70 40 70 25"/></g></svg>'; break;
      case 'pitch': s = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"><g fill="none" stroke="' + c + '" stroke-width="2"><rect x="10" y="10" width="180" height="180"/><path d="M10 100H190"/><circle cx="100" cy="100" r="28"/><rect x="60" y="10" width="80" height="34"/><rect x="60" y="156" width="80" height="34"/></g></svg>'; break;
      default: return '';
    }
    return 'url("data:image/svg+xml;utf8,' + encodeURIComponent(s) + '")';
  }

  /* ---------- CSS ---------- */

  var EXTRA_CSS = '.tp-ad{position:relative}.tp-ad-in{display:block;text-decoration:none;color:inherit;border-radius:var(--tp-r,16px);overflow:hidden;border:1px solid rgba(127,127,127,.18);background:rgba(127,127,127,.06)}' +
    '.tp-ad-img{display:block;width:100%;height:auto;max-height:260px;object-fit:cover}.tp-ad-banner .tp-ad-img{max-height:120px}' +
    '.tp-ad-txt{display:flex;flex-wrap:wrap;align-items:center;gap:.25rem .6rem;padding:.7rem .85rem}.tp-ad-txt b{flex-basis:100%;font-size:1rem}.tp-ad-txt span{flex-basis:100%;font-size:.86rem;opacity:.85}' +
    '.tp-ad-cta{font-style:normal;font-weight:800;font-size:.8rem;margin-top:.2rem;padding:.35rem .75rem;border-radius:999px;background:rgba(127,127,127,.18)}' +
    '.tp-ad-lab{display:block;font-size:.66rem;letter-spacing:.06em;text-transform:uppercase;opacity:.6;margin:0 0 .3rem}' +
    '.tp-ad-empty{display:flex;gap:.6rem;align-items:center;border:1.5px dashed rgba(127,127,127,.4);border-radius:14px;padding:.8rem;font-size:.82rem;opacity:.8}' +
    '.tp-ad-car{position:relative}.tp-ad-car .tp-ad{display:none}.tp-ad-car .tp-ad.on{display:block;animation:tpFade .5s}.tp-ad-dots{display:flex;justify-content:center;gap:6px;margin-top:.5rem}' +
    '.tp-ad-dots i{width:7px;height:7px;border-radius:50%;background:currentColor;opacity:.25;cursor:pointer}.tp-ad-dots i.on{opacity:.8}@keyframes tpFade{from{opacity:0}to{opacity:1}}' +
    '.tp-ad-over{position:fixed;inset:0;z-index:50;background:rgba(5,10,20,.78);display:grid;place-items:center;padding:1rem}.tp-ad-box{width:min(420px,100%);background:#fff;color:#102033;border-radius:18px;padding:.8rem;box-shadow:0 20px 60px rgba(0,0,0,.4)}' +
    '.tp-ad-skip{display:block;margin:.7rem auto 0;border:0;border-radius:999px;padding:.5rem 1.1rem;font-weight:800;background:#102033;color:#fff}.tp-ad-skip:disabled{opacity:.55}' +
    '.tp-happy{--hh:#18a66a;position:relative;overflow:hidden;margin:0 0 1rem;padding:1rem 1rem .9rem;border-radius:18px;color:#fff;text-align:center;' +
    'background:var(--hh);background:linear-gradient(135deg,var(--hh),color-mix(in srgb,var(--hh) 55%,#000));box-shadow:0 10px 26px -12px var(--hh)}' +
    '.tp-happy.soon{background:linear-gradient(135deg,color-mix(in srgb,var(--hh) 70%,#fff),var(--hh))}' +
    '.tp-happy:before{content:"";position:absolute;inset:-40%;background:radial-gradient(circle,rgba(255,255,255,.22) 2px,transparent 3px) 0 0/22px 22px;transform:rotate(12deg);pointer-events:none}' +
    '.tp-hh-top{position:relative;display:flex;justify-content:space-between;align-items:center;gap:.5rem;font-size:.82rem;margin-bottom:.35rem}' +
    '.tp-hh-badge{background:rgba(255,255,255,.22);padding:.15rem .6rem;border-radius:99px;font-weight:700}.tp-hh-clock b{font-variant-numeric:tabular-nums;font-size:1.05rem}' +
    '.tp-hh-title{position:relative;display:block;font-size:1.15rem;line-height:1.25}.tp-hh-text,.tp-hh-note{position:relative;margin:.3rem 0 .2rem;opacity:.95;font-size:.9rem}' +
    '.tp-hh-btn{position:relative;margin-top:.6rem;background:#fff!important;color:var(--hh)!important;animation:tpHh 1.6s ease-in-out infinite}' +
    '@keyframes tpHh{0%,100%{transform:scale(1)}50%{transform:scale(1.035)}}.tp-hh-out .tp-hint{position:relative;color:#fff;opacity:.95;margin:.5rem 0 0}.tp-hh-err{font-weight:700}' +
    '.tp-trial{text-align:center}.tp-faq details{border-bottom:1px solid rgba(127,127,127,.2);padding:.55rem 0}.tp-faq summary{cursor:pointer;font-weight:700}.tp-faq p{margin:.4rem 0 0;opacity:.8;font-size:.9rem}' +
    '.tp-ticker{display:flex;align-items:center;gap:.5rem;border-radius:12px;padding:.45rem .7rem;background:rgba(127,127,127,.1);overflow:hidden}.tp-tk-w{overflow:hidden;flex:1}' +
    '.tp-tk-r{display:inline-flex;white-space:nowrap;animation:tpTick var(--tk,20s) linear infinite}.tp-tk-r span{padding-right:2.5rem}.tp-tk-r i{font-style:normal;opacity:.5;margin:0 .7rem}' +
    '@keyframes tpTick{from{transform:translateX(0)}to{transform:translateX(-50%)}}@media(prefers-reduced-motion:reduce){.tp-tk-r{animation:none;white-space:normal}.tp-tk-r span+span{display:none}}' +
    '.tp-privacy{font-size:.72rem;opacity:.6;margin:.5rem 0 0;text-align:center}';

  function css(t) {
    var bg = t.bg || {}, F = FONT_STACKS[t.font] || FONT_STACKS.system, HF = FONT_STACKS[t.heading_font] || F;
    var patColor = isDark(bg.color1) ? '#ffffff' : '#000000';
    var layers = [];
    var pat = bg.pattern && bg.pattern !== 'none' ? pattern(bg.pattern, patColor) : '';
    var base = bg.type === 'gradient' ? 'linear-gradient(' + (bg.angle || 150) + 'deg,' + bg.color1 + ',' + (bg.color2 || bg.color1) + ')' : (bg.type === 'image' && bg.image ? 'url("' + bg.image + '") center/cover no-repeat' : bg.color1);
    var overlay = bg.type === 'image' && bg.image ? 'linear-gradient(rgba(0,0,0,' + (bg.overlay || 0) + '),rgba(0,0,0,' + (bg.overlay || 0) + ')),' : '';
    var surf = t.surface_opacity < 1 ? hexA(t.surface, t.surface_opacity) : t.surface;
    var sh = { none: 'none', soft: '0 24px 60px -18px rgba(9,20,40,.35)', strong: '0 30px 80px -10px rgba(0,0,0,.55)', hard: '8px 8px 0 ' + t.text, glow: '0 0 0 1px ' + hexA(t.accent, .35) + ',0 0 60px -6px ' + hexA(t.accent, .55) }[t.shadow || 'soft'];
    var r = +t.radius || 0, al = t.align === 'left' ? 'left' : 'center';
    return [
      '*,*::before,*::after{box-sizing:border-box}html,body{margin:0;min-height:100%}',
      '.tp{min-height:100vh;min-height:100dvh;font-family:' + F + ';color:' + t.text + ';background:' + overlay + base + ';position:relative;display:flex;align-items:center;justify-content:center;padding:28px 16px;-webkit-font-smoothing:antialiased;overflow-x:hidden}',
      pat ? '.tp::before{content:"";position:absolute;inset:0;background-image:' + pat + ';opacity:' + (bg.pattern_opacity == null ? .12 : bg.pattern_opacity) + ';pointer-events:none}' : '',
      '.tp-card{position:relative;width:100%;max-width:' + (t.width || 420) + 'px;background:' + surf + ';border-radius:' + r + 'px;padding:30px 26px;box-shadow:' + sh + ';text-align:' + al + (t.surface_opacity < 1 ? ';-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px)' : '') + '}',
      '.tp-card>*+*{margin-top:18px}',
      '.tp h1,.tp h2{font-family:' + HF + ';margin:0;line-height:1.08;letter-spacing:-.01em}',
      '.tp-h-sm h1{font-size:20px}.tp-h-md h1{font-size:26px}.tp-h-lg h1{font-size:32px}.tp-h-xl h1{font-size:42px}',
      '.tp-sub{margin:8px 0 0;color:' + t.muted + ';font-size:15px;line-height:1.45}',
      '.tp-logo{display:inline-grid;place-items:center;background:' + t.accent + ';color:' + t.accent_text + ';font-weight:800;overflow:hidden;font-family:' + HF + '}',
      '.tp-logo img{width:100%;height:100%;object-fit:contain}.tp-logo.img{display:inline-flex;box-sizing:border-box;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.12)}.tp-logo.img img{display:block;flex:1;min-width:0}',
      '.tp-label{display:block;font-size:13px;font-weight:600;color:' + t.muted + ';margin-bottom:8px;text-align:' + al + '}',
      '.tp-input{width:100%;font:inherit;font-size:20px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;padding:14px 16px;border-radius:' + Math.max(4, r * .55) + 'px;border:1.5px solid ' + t.border + ';background:' + t.input_bg + ';color:' + t.text + ';outline:none;text-align:center;transition:border-color .15s,box-shadow .15s}',
      '.tp-input::placeholder{color:' + hexA(isDark(t.surface) ? '#ffffff' : '#000000', .3) + ';letter-spacing:.06em;text-transform:none}',
      '.tp-input:focus{border-color:' + t.accent + ';box-shadow:0 0 0 4px ' + hexA(t.accent, .18) + '}',
      '.tp-boxes{position:relative;display:flex;gap:6px;justify-content:' + (al === 'left' ? 'flex-start' : 'center') + '}',
      '.tp-boxes span{flex:1 1 0;max-width:44px;height:54px;border-radius:' + Math.max(4, r * .4) + 'px;border:1.5px solid ' + t.border + ';background:' + t.input_bg + ';display:grid;place-items:center;font-size:22px;font-weight:800;text-transform:uppercase;transition:border-color .12s,transform .12s}',
      '.tp-boxes span.on{border-color:' + t.accent + ';transform:translateY(-2px)}',
      '.tp-boxes input{position:absolute;inset:0;opacity:0;width:100%;font-size:16px;text-transform:uppercase;caret-color:transparent}',
      '.tp-cs .tp-input,.tp-cs .tp-boxes span,.tp-cs .tp-boxes input{text-transform:none}',
      '.tp-btn{display:flex;gap:8px;align-items:center;justify-content:center;width:100%;margin-top:12px;border:0;cursor:pointer;font:inherit;font-weight:700;font-size:16px;padding:15px 18px;border-radius:' + Math.max(4, r * .55) + 'px;background:' + t.accent + ';color:' + t.accent_text + ';text-decoration:none;transition:transform .12s,filter .12s}',
      '.tp-btn:hover{filter:brightness(1.06)}.tp-btn:active{transform:scale(.98)}.tp-btn:focus-visible{outline:3px solid ' + hexA(t.accent, .45) + ';outline-offset:2px}',
      '.tp-btn.outline{background:transparent;color:' + t.text + ';border:1.5px solid ' + t.border + '}',
      '.tp-btn[disabled]{opacity:.6;cursor:wait}',
      '.tp-hint{font-size:12.5px;color:' + t.muted + ';margin:10px 0 0}',
      /* Scan the QR printed on the voucher (camera photo → decoded on the phone) */
      '.tp-scan{display:flex;width:100%;align-items:center;justify-content:center;gap:8px;margin-top:10px;padding:11px 14px;font:inherit;font-weight:700;font-size:14.5px;cursor:pointer;border-radius:' + Math.max(4, r * .55) + 'px;border:1.5px dashed ' + hexA(t.accent, .6) + ';background:' + hexA(t.accent, .07) + ';color:' + t.accent + '}',
      '.tp-scan:hover{background:' + hexA(t.accent, .13) + '}.tp-scan:focus-visible{outline:3px solid ' + hexA(t.accent, .45) + ';outline-offset:2px}.tp-scan[disabled]{opacity:.6;cursor:progress}',
      /* Voucher / Member login switch */
      '.tp-tabs{display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:4px;margin-bottom:14px;border-radius:' + Math.max(4, r * .55) + 'px;background:' + t.input_bg + ';border:1.5px solid ' + t.border + '}',
      '.tp-tabs button{border:0;background:transparent;font:inherit;font-weight:700;font-size:14px;padding:9px 8px;border-radius:' + Math.max(3, r * .45) + 'px;color:' + t.muted + ';cursor:pointer;transition:background .15s,color .15s}',
      '.tp-tabs button[aria-selected="true"]{background:' + (t.accent || '#1769e0') + ';color:' + (t.accent_text || '#fff') + '}',
      /* member fields: typed as is (the voucher code box is upper-case and centred) */
      '.tp-pane[data-pane="member"] .tp-input{font-size:17px;font-weight:600;letter-spacing:normal;text-transform:none;text-align:left}',
      '.tp-tabs button:focus-visible{outline:3px solid ' + hexA(t.accent, .45) + ';outline-offset:2px}',
      '.tp-pw{position:relative}.tp-pw .tp-input{padding-right:64px}',
      '.tp-pw button{position:absolute;right:6px;top:50%;transform:translateY(-50%);border:0;background:none;color:' + t.muted + ';font:inherit;font-size:13px;font-weight:700;padding:6px 8px;cursor:pointer}',
      '.tp-gap{margin-top:12px}',
      '.tp-msg{font-size:14px;padding:11px 14px;border-radius:' + Math.max(4, r * .45) + 'px;margin-top:12px;display:flex;gap:9px;align-items:flex-start;text-align:left;line-height:1.4}',
      '.tp-msg.err{background:#fde8e8;color:#9b1c1c}.tp-msg.ok{background:#e3f7ec;color:#11683f}',
      '.tp-bz{display:flex;align-items:center;gap:12px;text-decoration:none;color:' + t.accent_text + ';background:linear-gradient(135deg,' + t.accent + ',#f97316);border-radius:' + Math.max(8, r * .7) + 'px;padding:12px 14px;text-align:left;box-shadow:0 8px 20px rgba(0,0,0,.18)}',
      '.tp-bz b{display:block;font-size:17px}.tp-bz small{display:block;opacity:.85;font-size:12.5px}',
      '.tp-bz-w{flex:none;width:40px;height:40px;border-radius:50%;background:conic-gradient(#f59e0b 0 25%,#1769e0 0 50%,#18a66a 0 75%,#e5484d 0);border:3px solid #fff;animation:tpbz 6s linear infinite}',
      '@keyframes tpbz{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.tp-bz-w{animation:none}}',
      /* warning / paused page (frozen voucher) */
      '.tp-block{position:fixed;inset:0;z-index:9999;background:rgba(10,18,30,.72);display:flex;align-items:center;justify-content:center;padding:18px;font-family:inherit}',
      '.tp-block-card{background:#fff;color:#1d2735;max-width:420px;width:100%;border-radius:18px;padding:26px 22px;text-align:center;box-shadow:0 20px 60px rgba(0,0,0,.35)}',
      '.tp-block-ic{width:64px;height:64px;border-radius:50%;margin:0 auto 12px;display:flex;align-items:center;justify-content:center;background:#fdecc8;color:#a15c00}',
      '.tp-block-ic.freeze{background:#e0efff;color:#1a5fb4}.tp-block-ic svg{width:34px;height:34px}',
      '.tp-block h2{margin:0 0 10px;font-size:22px}.tp-block p{margin:0 0 10px;font-size:15px;line-height:1.5}.tp-block small{display:block;color:#5c6b7d;font-size:13px;margin-top:6px}',
      '.tp-block-code{font-family:monospace;font-weight:700;letter-spacing:.12em;background:#f1f4f8;border-radius:8px;padding:4px 10px;display:inline-block;margin-bottom:12px}',
      '.tp-block .tp-btn{margin-top:14px;width:100%}',
      '.tp-report{text-align:center;margin-top:4px}.tp-report .tp-rp-open{background:none;border:0;color:inherit;opacity:.85;font:inherit;font-weight:700;text-decoration:underline;cursor:pointer;padding:6px}' +
      '.tp-rp-form{text-align:left;margin-top:8px;padding:12px;border-radius:14px;background:rgba(127,127,127,.08)}.tp-rp-form .tp-input{margin-bottom:8px}.tp-rp-form textarea.tp-input{min-height:64px;resize:vertical}' +
      '.tp-rp-form p{font-size:13px;opacity:.8;margin:0 0 8px}' +
      '.tp-note{display:flex;gap:10px;align-items:flex-start;text-align:left;padding:13px 14px;border-radius:' + Math.max(4, r * .5) + 'px;font-size:14px;line-height:1.45;background:' + hexA(t.accent, .1) + ';color:' + t.text + '}',
      '.tp-note.promo{background:' + t.accent + ';color:' + t.accent_text + '}.tp-note.warning{background:#fff4d6;color:#7a5200}',
      '.tp-note .tp-ico{flex:none;margin-top:1px}',
      '.tp-print{display:flex;align-items:center;gap:12px;text-align:left;text-decoration:none;padding:13px 14px;border-radius:' + Math.max(6, r * .7) + 'px;background:' + hexA(t.accent, .1) + ';color:' + t.text + ';border:1px solid ' + hexA(t.accent, .28) + '}',
      '.tp-print-i{width:44px;height:44px;border-radius:13px;background:' + t.accent + ';color:#fff;display:grid;place-items:center;flex:none}',
      '.tp-print-t{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}.tp-print-t small{font-size:12.5px;opacity:.75;line-height:1.35}',
      '.tp-print-b{flex:none;background:' + t.accent + ';color:#fff;font-weight:700;font-size:13px;padding:8px 13px;border-radius:999px}',
      '.tp-section-t{font-size:13px;font-weight:700;color:' + t.muted + ';margin:0 0 10px}',
      '.tp-plans-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}',
      '.tp-plan{position:relative;border:1.5px solid ' + t.border + ';border-radius:' + Math.max(4, r * .5) + 'px;padding:14px 12px;text-align:left;background:' + hexA(t.input_bg, 1) + '}',
      '.tp-plan b{display:block;font-size:14px}.tp-plan strong{display:block;font-family:' + HF + ';font-size:22px;margin:4px 0 2px;color:' + t.accent + '}.tp-plan small{color:' + t.muted + ';font-size:12px}',
      '.tp-plan.hot{border-color:' + t.accent + '}.tp-plan .tag{position:absolute;top:-9px;right:10px;background:' + t.accent + ';color:' + t.accent_text + ';font-size:10.5px;font-weight:800;padding:2px 8px;border-radius:99px}',
      '.tp-plans-list{border-top:1.5px solid ' + t.border + '}.tp-plans-list div{display:flex;justify-content:space-between;align-items:baseline;gap:12px;padding:11px 2px;border-bottom:1.5px solid ' + t.border + ';font-size:15px;text-align:left}',
      '.tp-plans-list span{color:' + t.muted + ';font-size:13px;margin-left:6px}.tp-plans-list strong{font-family:' + HF + ';font-size:18px;white-space:nowrap}',
      '.tp-chips{display:flex;flex-wrap:wrap;gap:8px;justify-content:' + (al === 'left' ? 'flex-start' : 'center') + '}',
      '.tp-chips span{border:1.5px solid ' + t.border + ';border-radius:99px;padding:7px 12px;font-size:13.5px;font-weight:600}.tp-chips b{color:' + t.accent + '}',
      '.tp-steps{list-style:none;padding:0;margin:0;counter-reset:s;text-align:left}.tp-steps li{counter-increment:s;display:flex;gap:12px;align-items:center;padding:7px 0;font-size:14.5px}',
      '.tp-steps li::before{content:counter(s);flex:none;width:28px;height:28px;border-radius:50%;display:grid;place-items:center;font-weight:800;font-size:13px;background:' + hexA(t.accent, .14) + ';color:' + t.accent + '}',
      '.tp-pay{display:grid;gap:8px;text-align:left}.tp-pay div{display:flex;justify-content:space-between;gap:10px;padding:11px 13px;border-radius:' + Math.max(4, r * .45) + 'px;background:' + t.input_bg + ';font-size:14px}.tp-pay b{font-weight:800}.tp-pay span{color:' + t.muted + '}',
      '.tp-row{display:flex;flex-wrap:wrap;gap:10px 16px;justify-content:' + (al === 'left' ? 'flex-start' : 'center') + ';font-size:14px}.tp-row a,.tp-row span{display:inline-flex;gap:6px;align-items:center;color:inherit;text-decoration:none}',
      '.tp-social{display:flex;gap:10px;justify-content:' + (al === 'left' ? 'flex-start' : 'center') + '}.tp-social a{width:44px;height:44px;border-radius:50%;display:grid;place-items:center;border:1.5px solid ' + t.border + ';color:inherit}',
      '.tp-img{width:100%;display:block;object-fit:cover;max-height:220px}',
      '.tp-ph{border:2px dashed ' + t.border + ';border-radius:12px;padding:26px;font-size:13px;color:' + t.muted + ';text-align:center}',
      '.tp-terms{display:flex;gap:10px;align-items:flex-start;text-align:left;font-size:13px;color:' + t.muted + '}.tp-terms input{margin-top:2px;width:18px;height:18px;accent-color:' + t.accent + '}',
      '.tp-foot{font-size:12px;color:' + t.muted + ';opacity:.85;text-align:center}',
      '.tp-text{font-size:15px;line-height:1.55;white-space:pre-line}',
      '.tp-sess{display:grid;grid-template-columns:1fr 1fr;gap:8px;text-align:left}.tp-sess div{padding:12px;border-radius:' + Math.max(4, r * .45) + 'px;background:' + t.input_bg + '}.tp-sess small{display:block;font-size:11.5px;color:' + t.muted + '}.tp-sess b{font-size:17px;font-family:' + HF + '}',
      '.tp-cd{display:grid;justify-items:center;gap:12px}.tp-cd p{margin:0;color:' + t.muted + ';font-size:14px}',
      '.tp-ring{position:relative;width:132px;height:132px}.tp-ring svg{transform:rotate(-90deg)}.tp-ring b{position:absolute;inset:0;display:grid;place-items:center;font-size:44px;font-family:' + HF + '}',
      '.tp-bar{width:100%;height:6px;border-radius:9px;background:' + hexA(t.accent, .15) + ';overflow:hidden}.tp-bar i{display:block;height:100%;background:' + t.accent + ';width:0}',
      '.tp-num{font-size:56px;font-family:' + HF + ';line-height:1}',
      '.tp-spin{width:46px;height:46px;border-radius:50%;border:4px solid ' + hexA(t.accent, .18) + ';border-top-color:' + t.accent + ';animation:tpspin .8s linear infinite}@keyframes tpspin{to{transform:rotate(360deg)}}',
      /* layouts */
      '.tp.l-full .tp-card{box-shadow:none}',
      '.tp.l-poster{align-items:flex-start;padding-top:8vh}.tp.l-poster .tp-card{border:2.5px solid ' + t.text + '}',
      '.tp.l-ticket .tp-card{padding-top:26px}.tp.l-ticket .tp-card::before,.tp.l-ticket .tp-card::after{content:"";position:absolute;top:118px;width:26px;height:26px;border-radius:50%;background:' + (bg.color1 || '#000') + '}.tp.l-ticket .tp-card::before{left:-13px}.tp.l-ticket .tp-card::after{right:-13px}',
      '.tp.l-ticket .tp-card>.tp-b-heading{padding-bottom:22px;border-bottom:2px dashed ' + t.border + '}',
      '.tp.l-sheet{align-items:stretch;flex-direction:column;justify-content:flex-end;padding:0}.tp.l-sheet .tp-hero{padding:48px 24px 28px;color:' + (isDark(bg.color1) ? '#fff' : t.text) + ';text-align:center;position:relative}',
      '.tp.l-sheet .tp-hero .tp-sub{color:inherit;opacity:.85}.tp.l-sheet .tp-card{max-width:560px;margin:0 auto;border-radius:' + r + 'px ' + r + 'px 0 0;flex:1;box-shadow:0 -12px 40px rgba(0,0,0,.15)}',
      '.tp.l-split{padding:0;align-items:stretch}.tp.l-split .tp-wrap{display:grid;grid-template-columns:1fr 1fr;width:100%;min-height:100vh}',
      '.tp.l-split .tp-hero{position:relative;padding:8vh 6vw;display:flex;flex-direction:column;justify-content:flex-end;gap:18px;color:' + (isDark(bg.color1) ? '#fff' : t.text) + '}.tp.l-split .tp-hero .tp-sub{color:inherit;opacity:.8}.tp.l-split .tp-hero h1{font-size:clamp(34px,4.6vw,60px)}',
      '.tp.l-split .tp-side{background:' + t.surface + ';display:flex;align-items:center;justify-content:center;padding:6vh 5vw}.tp.l-split .tp-card{box-shadow:none;background:transparent;padding:0}',
      '.tp.l-bands{flex-direction:column;justify-content:flex-start;padding-top:0}.tp-bands{width:calc(100% + 32px);margin:0 -16px 34px;height:30px;background:linear-gradient(#ce1126 0 33%,#fff 33% 38%,#0c1c8c 38% 62%,#fff 62% 67%,#3a7728 67%)}',
      '@media(max-width:760px){.tp.l-split .tp-wrap{grid-template-columns:1fr}.tp.l-split .tp-hero{padding:44px 24px 26px;justify-content:flex-start}.tp.l-split .tp-side{padding:28px 20px;align-items:flex-start}}',
      '@media(max-width:420px){.tp-card{padding:24px 18px}.tp-h-xl h1{font-size:34px}.tp-h-lg h1{font-size:28px}.tp-boxes span{height:46px;font-size:18px}}',
      t.animation === 'rise' ? '.tp-card{animation:tprise .55s cubic-bezier(.2,.8,.2,1) both}@keyframes tprise{from{opacity:0;transform:translateY(18px)}}' : '',
      t.animation === 'fade' ? '.tp-card{animation:tpfade .5s ease both}@keyframes tpfade{from{opacity:0}}' : '',
      '@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}',
      /* floating call button + help card */
      '.tp-float{position:fixed!important;z-index:60;bottom:calc(18px + env(safe-area-inset-bottom,0px));font-family:inherit}.tp-float.right{right:calc(16px + env(safe-area-inset-right,0px))}.tp-float.left{left:calc(16px + env(safe-area-inset-left,0px))}',
      '.tp-call{display:inline-flex;align-items:center;gap:10px;height:58px;padding:0 22px 0 7px;border:0;border-radius:999px;background:' + t.accent + ';color:' + t.accent_text + '!important;text-decoration:none;font-weight:700;font-size:15px;line-height:1;font-family:inherit;white-space:nowrap;cursor:pointer;box-shadow:0 14px 30px -10px ' + hexA(t.accent, .75) + ',0 3px 8px rgba(0,0,0,.18);-webkit-tap-highlight-color:transparent;transition:transform .18s cubic-bezier(.3,1.6,.5,1)}',
      '.tp-call:hover{transform:translateY(-2px)}.tp-call:active{transform:scale(.93)}.tp-call:focus-visible{outline:3px solid ' + hexA(t.accent, .45) + ';outline-offset:3px}',
      '.tp-call-i{position:relative;display:flex;align-items:center;justify-content:center;width:44px;height:44px;border-radius:50%;background:' + t.accent_text + ';color:' + t.accent + ';flex:0 0 auto}',
      '.tp-call-i svg{position:relative;z-index:1}.tp-call-t{display:flex;flex-direction:column;gap:3px;text-align:left}.tp-call-t small{font-size:11px;font-weight:600;opacity:.8;letter-spacing:.02em}',
      '.tp-call.round{width:62px;height:62px;padding:0;justify-content:center}.tp-call.round .tp-call-i{width:62px;height:62px;background:transparent;color:inherit}',
      '.tp-call.pulse .tp-call-i svg{animation:tpRing 2.6s ease-in-out infinite}',
      '.tp-call.pulse .tp-call-i::before,.tp-call.pulse .tp-call-i::after{content:"";position:absolute;inset:0;border-radius:50%;border:2px solid ' + t.accent_text + ';opacity:0;animation:tpRipple 2.6s ease-out infinite}',
      '.tp-call.pulse .tp-call-i::after{animation-delay:.9s}.tp-call.round.pulse .tp-call-i::before,.tp-call.round.pulse .tp-call-i::after{border-color:' + t.accent + '}',
      '@keyframes tpRipple{0%{transform:scale(.85);opacity:.7}100%{transform:scale(1.9);opacity:0}}',
      '.tp-callw.open .tp-call{transform:scale(.92);box-shadow:0 6px 16px -8px ' + hexA(t.accent, .7) + '}.tp-callw.open .tp-call .tp-call-i svg{animation:none}',
      /* hint bubble */
      '.tp-call-hint{position:absolute;bottom:72px;width:max-content;max-width:min(240px,calc(100vw - 40px));background:' + t.surface + ';color:' + t.text + ';border:0;border-radius:16px;padding:10px 14px;font-weight:600;font-size:13.5px;line-height:1.35;font-family:inherit;text-align:left;box-shadow:0 14px 34px -12px rgba(0,0,0,.4);cursor:pointer;white-space:normal;animation:tpHintIn .45s cubic-bezier(.3,1.5,.5,1) both}',
      '.tp-float.right .tp-call-hint{right:4px;transform-origin:100% 100%}.tp-float.left .tp-call-hint{left:4px;transform-origin:0 100%}',
      '.tp-call-hint::after{content:"";position:absolute;bottom:-6px;width:14px;height:14px;background:inherit;transform:rotate(45deg);border-radius:0 0 4px 0}.tp-float.right .tp-call-hint::after{right:24px}.tp-float.left .tp-call-hint::after{left:24px}',
      '.tp-call-hint[hidden],.tp-call-pop[hidden]{display:none}@keyframes tpHintIn{from{opacity:0;transform:translateY(8px) scale(.8)}}',
      /* help card */
      '.tp-call-pop{position:absolute;bottom:74px;width:min(300px,calc(100vw - 32px));background:' + t.surface + ';color:' + t.text + ';border-radius:22px;padding:18px 18px 14px;text-align:left;box-shadow:0 26px 60px -18px rgba(0,0,0,.5),0 0 0 1px ' + hexA(t.text, .06) + ';animation:tpPopIn .32s cubic-bezier(.3,1.4,.5,1) both}',
      '.tp-float.right .tp-call-pop{right:0;transform-origin:calc(100% - 30px) 100%}.tp-float.left .tp-call-pop{left:0;transform-origin:30px 100%}@keyframes tpPopIn{from{opacity:0;transform:translateY(10px) scale(.6)}}',
      '.tp-call-pop::before{content:"";position:absolute;inset:0 0 auto;height:64px;border-radius:22px 22px 0 0;background:linear-gradient(135deg,' + hexA(t.accent, .16) + ',' + hexA(t.accent, .04) + ');pointer-events:none}',
      '.tp-call-x{position:absolute;top:10px;right:10px;width:30px;height:30px;border:0;border-radius:50%;background:' + hexA(t.text, .07) + ';color:inherit;font:400 20px/1 system-ui,sans-serif;cursor:pointer}',
      '.tp-call-who{position:relative;display:flex;align-items:center;gap:12px;padding-right:30px}.tp-call-who b{display:block;font-size:16px;line-height:1.25}.tp-call-who small{display:block;color:' + t.muted + ';font-size:12.5px;margin-top:2px}',
      '.tp-call-av{position:relative;flex:0 0 auto;width:48px;height:48px;border-radius:50%;background:' + t.accent + ';color:' + t.accent_text + ';display:flex;align-items:center;justify-content:center;font-weight:800;font-size:17px;box-shadow:0 0 0 3px ' + t.surface + ',0 0 0 5px ' + hexA(t.accent, .35) + '}',
      '.tp-call-av img{width:100%;height:100%;object-fit:contain;border-radius:50%;background:#fff;padding:5px}',
      '.tp-call-sub{margin:14px 0;font-size:13px;color:' + t.muted + '}',
      '.tp-call-go,.tp-call-wa{display:flex;align-items:center;justify-content:center;gap:9px;width:100%;padding:13px;border-radius:14px;font-weight:800;font-size:15px;line-height:1;font-family:inherit;text-decoration:none;transition:transform .12s}.tp-call-go:active,.tp-call-wa:active{transform:scale(.97)}',
      '.tp-call-go{background:' + t.accent + ';color:' + t.accent_text + '!important;box-shadow:0 10px 22px -10px ' + hexA(t.accent, .8) + '}',
      '.tp-call-wa{margin-top:8px;background:transparent;color:#128c4a!important;border:1.5px solid rgba(18,140,74,.35)}.tp-call-wa small{font-weight:600;opacity:.75}',
      '.tp-call-foot{display:block;margin-top:10px;text-align:center;font-size:11.5px;color:' + t.muted + '}',
      '.tp-call-go{border:0;cursor:pointer;font-family:inherit}.tp-call-go.app{justify-content:flex-start;gap:12px;padding:10px 14px 10px 10px}',
      '.tp-cg-i{display:flex;align-items:center;justify-content:center;width:40px;height:40px;border-radius:12px;background:' + hexA(t.accent_text, .2) + ';flex:0 0 auto}',
      '.tp-cg-t{display:flex;flex-direction:column;align-items:flex-start;gap:4px;text-align:left;min-width:0}.tp-cg-t b{font-size:15.5px;line-height:1.1}.tp-cg-t small{font-size:12px;font-weight:600;opacity:.85}',
      '.tp-call-go span,.tp-call-tel span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.tp-call-tel{display:flex;align-items:center;justify-content:center;gap:8px;margin-top:8px;padding:11px;min-width:0;border-radius:14px;font-weight:700;font-size:14px;text-decoration:none;color:' + t.text + '!important;border:1.5px solid ' + hexA(t.text, .14) + '}',
      '.tp-call-live{position:absolute;right:0;bottom:0;width:13px;height:13px;border-radius:50%;background:#22c55e;border:2px solid ' + t.surface + '}.tp-call-live[hidden]{display:none}',
      '.tp-callframe{position:fixed;inset:0;z-index:90;background:#0b1220;animation:tpPopIn .25s ease both}.tp-callframe iframe{width:100%;height:100%;border:0;display:block}',
      '.tp-pv .tp-float[data-bid]{outline-offset:4px;border-radius:999px}',
      '.tp.tp-has-float{padding-bottom:calc(100px + env(safe-area-inset-bottom,0px))}',   /* the last lines can scroll clear of the button */
      /* Emergency SOS: always emergency red, whatever the theme — people must know it at a glance */
      '.tp-sos{position:relative;text-align:left;border-radius:' + Math.max(12, r * .75) + 'px;padding:14px;background:' + hexA('#d61f1f', .06) + ';border:1.5px solid ' + hexA('#d61f1f', .3) + '}',
      '.tp-sos-top{display:flex;align-items:center;gap:14px}',
      '.tp-sos-btn{position:relative;flex:0 0 auto;width:66px;height:66px;border-radius:50%;background:radial-gradient(circle at 34% 28%,#ff6b5e,#d61f1f 58%,#9b1515);color:#fff!important;display:flex;align-items:center;justify-content:center;font:900 19px/1 system-ui,-apple-system,sans-serif;letter-spacing:1.5px;text-decoration:none;box-shadow:0 10px 24px -8px rgba(200,30,30,.8),inset 0 -3px 0 rgba(0,0,0,.2);transition:transform .12s}',
      '.tp-sos-btn::before,.tp-sos-btn::after{content:"";position:absolute;inset:0;border-radius:50%;border:2px solid #e02424;opacity:0;animation:tpSosRing 2.4s ease-out infinite;pointer-events:none}.tp-sos-btn::after{animation-delay:1.2s}',
      '@keyframes tpSosRing{0%{transform:scale(1);opacity:.65}100%{transform:scale(1.6);opacity:0}}.tp-sos-btn:active{transform:scale(.93)}',
      '.tp-sos-t{min-width:0}.tp-sos-t b{display:block;font-size:16px;line-height:1.25}.tp-sos-t small{display:block;font-size:12.5px;color:' + t.muted + ';margin-top:3px;line-height:1.4}',
      '.tp-sos-nums{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}.tp-sos-nums a{display:inline-flex;align-items:baseline;gap:5px;padding:7px 11px;border-radius:999px;background:' + t.surface + ';border:1px solid ' + t.border + ';color:' + t.text + '!important;text-decoration:none;font-size:12.5px}',
      '.tp-sos-nums b{font-size:15px;color:#c81e1e;letter-spacing:.02em}',
      '.tp-sos-acts{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}',
      '.tp-sos-app{flex:1 1 190px;display:flex;align-items:center;gap:10px;padding:9px 12px 9px 9px;border-radius:14px;background:#c81e1e;color:#fff!important;text-decoration:none;box-shadow:0 8px 18px -10px rgba(200,30,30,.9)}',
      '.tp-sos-app i{display:flex;align-items:center;justify-content:center;width:36px;height:36px;border-radius:10px;background:rgba(255,255,255,.18);flex:0 0 auto}.tp-sos-app b{display:block;font-size:14.5px;line-height:1.15}.tp-sos-app small{display:block;font-size:11.5px;opacity:.9;margin-top:2px}',
      '.tp-sos-web{flex:1 1 120px;display:flex;align-items:center;justify-content:center;padding:10px 12px;border-radius:14px;border:1.5px solid ' + hexA('#c81e1e', .45) + ';color:#b91c1c!important;font-weight:700;font-size:14px;text-decoration:none;text-align:center}',
      '.tp-sos-live{display:flex;align-items:center;gap:7px;margin:10px 0 0;font-size:12px;color:' + t.muted + '}.tp-sos-live i{flex:0 0 auto;width:8px;height:8px;border-radius:50%;background:#22c55e;animation:tpSosLive 2s infinite}',
      '@keyframes tpSosLive{0%{box-shadow:0 0 0 0 rgba(34,197,94,.55)}70%{box-shadow:0 0 0 7px rgba(34,197,94,0)}100%{box-shadow:0 0 0 0 rgba(34,197,94,0)}}',
      '.tp-sos-strip{display:flex;align-items:center;gap:10px;padding:7px 8px 7px 7px;border-radius:999px;background:' + hexA('#d61f1f', .08) + ';border:1px solid ' + hexA('#d61f1f', .28) + ';text-align:left}',
      '.tp-sos-strip .tp-sos-btn{width:42px;height:42px;font-size:12px;letter-spacing:.5px}.tp-sos-strip .tp-sos-btn::before,.tp-sos-strip .tp-sos-btn::after{display:none}',
      '.tp-sos-strip .tp-sos-t{flex:1}.tp-sos-strip .tp-sos-t b{font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tp-sos-strip .tp-sos-t small{font-size:11.5px;margin-top:1px}',
      '.tp-sos-get{flex:0 0 auto;display:inline-flex;align-items:center;gap:5px;padding:8px 13px;border-radius:999px;background:#c81e1e;color:#fff!important;font-weight:700;font-size:12.5px;text-decoration:none;white-space:nowrap}',
      '.tp-sos-fab{width:62px;height:62px;border:0;cursor:pointer;font-size:17px;padding:0}',
      '.tp-sos-pop{position:absolute;bottom:76px;width:min(320px,calc(100vw - 32px));background:' + t.surface + ';color:' + t.text + ';border-radius:22px;padding:16px;text-align:left;box-shadow:0 26px 60px -18px rgba(0,0,0,.5),0 0 0 1px ' + hexA(t.text, .06) + ';animation:tpPopIn .22s cubic-bezier(.2,.9,.3,1.2) both}',
      '.tp-float.right .tp-sos-pop{right:0;transform-origin:calc(100% - 30px) 100%}.tp-float.left .tp-sos-pop{left:0;transform-origin:30px 100%}.tp-sos-pop[hidden]{display:none}',
      '.tp-sos-pop .tp-sos{background:transparent;border:0;padding:0}.tp-sos-pop .tp-sos-top{padding-right:30px}.tp-sos-pop .tp-call-x{z-index:2}',
      '.tp-float.open{z-index:70}',                 /* the open card above the other floating button */
      '.tp-float.stack{bottom:calc(92px + env(safe-area-inset-bottom,0px))}',
      '.tp-sos-bar{position:fixed;left:0;right:0;top:0;z-index:95;display:block;padding:11px 16px;padding-top:calc(11px + env(safe-area-inset-top,0px));color:#fff!important;text-decoration:none;text-align:center;font:700 15.5px/1.3 system-ui,-apple-system,"Segoe UI",sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.3);animation:tpSosIn .35s ease both}',
      '.tp-sos-bar small{display:block;font-weight:500;font-size:12.5px;opacity:.92;margin-top:2px}.tp-sos-blink{display:inline-block;animation:tpSosBlink 1.1s ease-in-out infinite}',
      '@keyframes tpSosIn{from{transform:translateY(-100%)}}@keyframes tpSosBlink{50%{opacity:.25}}',
      '.tp.tp-has-sosbar{padding-top:calc(86px + env(safe-area-inset-top,0px))}',
      '.tp-sos-bar.pv{position:relative;z-index:auto;margin:0 0 12px;border-radius:12px;animation:none;padding:9px 12px;font-size:14px}.tp-sos-bar.pv em{display:block;font-style:normal;font-weight:500;font-size:11px;opacity:.85;margin-top:3px}',
      /* preview helpers */
      '.tp-pv [data-bid]{position:relative;cursor:pointer;border-radius:6px;outline:2px solid transparent;outline-offset:5px;transition:outline-color .12s}.tp-pv [data-bid]:hover{outline-color:' + hexA(t.accent, .45) + '}.tp-pv [data-bid].sel{outline-color:' + t.accent + '}'
    ].join('\n');
  }

  /* ---------- blocks ---------- */
  function initials(name) { return String(name || 'W').split(/\s+/).filter(Boolean).slice(0, 2).map(function (w) { return w.charAt(0); }).join('').toUpperCase(); }

  var B = {};
  B.logo = function (b, ctx) {
    var s = +b.size || 60, rad = b.shape === 'circle' ? '50%' : (b.shape === 'rounded' ? Math.round(s * .28) + 'px' : '0');
    var inner = (b.mode !== 'initials' && ctx.business.logo) ? '<img src="' + esc(ctx.business.logo) + '" alt="' + esc(ctx.business.name) + '">' : esc(initials(ctx.business.name));
    var img = !!(ctx.business.logo && b.mode !== 'initials');
    if (img) inner = '<img src="' + esc(ctx.business.logo) + '" alt="' + esc(ctx.business.name) + '">';
    return '<div class="tp-logo' + (img ? ' img' : '') + '" style="' + (img ? 'padding:' + Math.round(s * .08) + 'px;' : '') + 'width:' + s + 'px;height:' + s + 'px;border-radius:' + rad + ';font-size:' + Math.round(s * .38) + 'px">' + inner + '</div>';
  };
  /* Bonanza: a button to the live spin-the-wheel page (hidden when no Bonanza is live). */
  B.bonanza = function (b, ctx) {
    var bz = ctx.bonanza;
    if (!bz || !bz.url) return ctx.mode === 'preview' ? '<div class="tp-ph">Bonanza button — shows when a Bonanza is live (Vouchers → Bonanza)</div>' : '';
    return '<a class="tp-bz" href="' + esc(bz.url) + '" target="_blank" rel="noopener"><span class="tp-bz-w" aria-hidden="true"></span><span><b>' + esc(b.text || bz.headline || 'Spin & win') + '</b>' +
      (b.note ? '<small>' + esc(tok(b.note, ctx)) + '</small>' : '') + '</span></a>';
  };
  B.heading = function (b, ctx) { return '<div class="tp-h-' + (b.size || 'md') + '"><h1>' + esc(tok(b.title, ctx)) + '</h1>' + (b.subtitle ? '<p class="tp-sub">' + esc(tok(b.subtitle, ctx)) + '</p>' : '') + '</div>'; };
  B.text = function (b, ctx) { return '<p class="tp-text" style="text-align:' + (b.align || 'inherit') + ';margin:0">' + esc(tok(b.text, ctx)) + '</p>'; };

  /* ---------- adverts ---------- */
  function pickAds(ctx, max) {
    var list = ((ctx.ads || {})[ctx.kind] || []).slice(), out = [];
    while (list.length && out.length < (max || 6)) {   // weighted shuffle
      var total = list.reduce(function (a, x) { return a + (x.weight || 1); }, 0), r = Math.random() * total, i = 0;
      for (; i < list.length; i++) { r -= (list[i].weight || 1); if (r <= 0) break; }
      out.push(list.splice(Math.min(i, list.length - 1), 1)[0]);
    }
    return out;
  }
  function adInner(a, style) {
    var th = a.theme || {}, href = a.click || a.link || '';
    var img = a.image ? '<img class="tp-ad-img" src="' + esc(a.image) + '" alt="' + esc(a.headline || a.advertiser || 'Advert') + '" loading="lazy">' : '';
    var text = (a.headline ? '<b>' + esc(a.headline) + '</b>' : '') + (a.body && style !== 'banner' ? '<span>' + esc(a.body) + '</span>' : '');
    var cta = href && a.cta ? '<em class="tp-ad-cta">' + esc(a.cta) + '</em>' : '';
    var body = img + (text || cta ? '<div class="tp-ad-txt"' + (!a.image ? ' style="background:' + esc(th.bg || '#102033') + ';color:' + esc(th.fg || '#fff') + '"' : '') + '>' + text + cta + '</div>' : '');
    return (href ? '<a class="tp-ad-in" href="' + esc(href) + '" target="_blank" rel="noopener sponsored" data-ad="' + a.id + '">' : '<div class="tp-ad-in" data-ad="' + a.id + '">') + body + (href ? '</a>' : '</div>');
  }
  B.ads = function (b, ctx) {
    var style = b.style || 'card', ads = pickAds(ctx, style === 'carousel' ? 8 : 1);
    if (!ads.length) return ctx.mode === 'preview' ? '<div class="tp-ad-empty">' + icon('gift') + '<span>Your live adverts appear here. Create one under <b>Adverts</b> and tick “' + esc(ctx.kind === 'login' ? 'Login page' : ctx.kind === 'status' ? 'Status page' : 'After login') + '”.</span></div>' : '';
    var label = b.label ? '<small class="tp-ad-lab">' + esc(b.label) + '</small>' : '';
    if (style === 'interstitial') {
      return '<div class="tp-ad-over" data-skip="' + (+b.skip || 5) + '" role="dialog" aria-label="Advert"><div class="tp-ad-box">' + label + adInner(ads[0], 'card') +
        '<button type="button" class="tp-ad-skip" disabled>Skip in <span>' + (+b.skip || 5) + '</span></button></div></div>';
    }
    if (style === 'carousel' && ads.length > 1) {
      return label + '<div class="tp-ad-car" data-rotate="' + (+b.rotate || 6) + '">' + ads.map(function (a, i) { return '<div class="tp-ad tp-ad-card' + (i ? '' : ' on') + '">' + adInner(a, 'card') + '</div>'; }).join('') +
        '<div class="tp-ad-dots">' + ads.map(function (a, i) { return '<i' + (i ? '' : ' class="on"') + '></i>'; }).join('') + '</div></div>';
    }
    return label + '<div class="tp-ad tp-ad-' + (style === 'banner' ? 'banner' : 'card') + '">' + adInner(ads[0], style) + '</div>';
  };
  B.trial = function (b, ctx) {
    return '<div class="tp-trial"><button type="button" class="tp-btn outline tp-trial-btn">' + icon('clock') + '<span>' + esc(b.text || 'Try free for a few minutes') + '</span></button>' +
      (b.note ? '<p class="tp-hint">' + esc(tok(b.note, ctx)) + '</p>' : '') + '<div class="tp-trial-out" aria-live="polite"></div></div>';
  };
  B.faq = function (b) {
    return (b.title ? '<p class="tp-section-t">' + esc(b.title) + '</p>' : '') + '<div class="tp-faq">' + (b.items || []).map(function (x) {
      return '<details><summary>' + esc(x.name) + '</summary><p>' + esc(x.detail) + '</p></details>'; }).join('') + '</div>';
  };
  B.ticker = function (b, ctx) {
    var items = (b.items || []).filter(Boolean).map(function (x) { return esc(tok(x, ctx)); });
    if (!items.length) return '';
    var run = items.join('<i>•</i>');
    return '<div class="tp-ticker" style="--tk:' + Math.max(8, items.join(' ').length / 5) + 's">' + icon(b.icon || 'bell') + '<div class="tp-tk-w"><div class="tp-tk-r"><span>' + run + '</span><span aria-hidden="true">' + run + '</span></div></div></div>';
  };

  B.voucher = function (b, ctx) {
    var id = 'v' + b.id, n = +b.length || 8, field, cs = !!(ctx.settings && ctx.settings.case_sensitive),
        cap = cs ? 'autocapitalize="none" autocorrect="off"' : 'autocapitalize="characters"';
    if (b.style === 'boxes') {
      var cells = ''; for (var i = 0; i < n; i++) cells += '<span></span>';
      field = '<div class="tp-boxes" data-n="' + n + '">' + cells + '<input id="' + id + '" name="code" autocomplete="one-time-code" ' + cap + ' spellcheck="false" inputmode="text" maxlength="32" aria-label="' + esc(b.label || 'Voucher code') + '"></div>';
    } else {
      field = '<input class="tp-input" id="' + id + '" name="code" autocomplete="one-time-code" ' + cap + ' spellcheck="false" placeholder="' + esc(b.placeholder || '') + '" maxlength="32">';
    }
    var err = ctx.mt && ctx.mt.error ? '<div class="tp-msg err" role="alert">' + icon('warn') + '<span>' + esc(ctx.mt.error) + '</span></div>' : '';
    var hint = b.show_hint ? '<p class="tp-hint">' + (cs ? 'Type the code exactly as printed — small and CAPITAL letters matter. Spaces are ignored.' : 'Codes are not case-sensitive — spaces are ignored.') + '</p>' : '';
    var scan = b.scan === false ? '' : '<button type="button" class="tp-scan">' + icon('qr', 20) + '<span>' + esc(b.scan_label || 'Scan the QR on your voucher') + '</span></button>' +
      '<input type="file" accept="image/*" capture="environment" class="tp-scan-in" hidden aria-hidden="true" tabindex="-1">';
    var voucherPane = (b.label ? '<label class="tp-label" for="' + id + '">' + esc(b.label) + '</label>' : '') + field + hint + scan;
    var btn = '<button class="tp-btn" type="submit">' + icon('wifi') + '<span>' + esc(b.button || 'Connect') + '</span></button>' +
      '<div class="tp-out" aria-live="polite">' + err + '</div>';
    // Members log in with a username and a password. On by default; Voucher is always the first tab.
    if (b.members === false) return '<form class="tp-vform" data-mode="voucher" novalidate>' + voucherPane + btn + '</form>';
    return '<form class="tp-vform" data-mode="voucher" novalidate>' +
      '<div class="tp-tabs" role="tablist" aria-label="How do you log in?">' +
        '<button type="button" role="tab" id="' + id + 't1" aria-controls="' + id + 'p1" aria-selected="true" data-tab="voucher">' + esc(b.voucher_tab || 'Voucher') + '</button>' +
        '<button type="button" role="tab" id="' + id + 't2" aria-controls="' + id + 'p2" aria-selected="false" data-tab="member" tabindex="-1">' + esc(b.member_tab || 'Member') + '</button></div>' +
      '<div class="tp-pane" data-pane="voucher" role="tabpanel" id="' + id + 'p1" aria-labelledby="' + id + 't1">' + voucherPane + '</div>' +
      '<div class="tp-pane" data-pane="member" role="tabpanel" id="' + id + 'p2" aria-labelledby="' + id + 't2" hidden>' +
        '<label class="tp-label" for="' + id + 'u">Username</label>' +
        '<input class="tp-input" id="' + id + 'u" name="m_user" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" maxlength="64">' +
        '<label class="tp-label tp-gap" for="' + id + 'pw">Password</label>' +
        '<div class="tp-pw"><input class="tp-input" id="' + id + 'pw" name="m_pass" type="password" autocomplete="current-password" maxlength="64">' +
        '<button type="button" class="tp-show" aria-controls="' + id + 'pw">Show</button></div></div>' +
      btn + '</form>';
  };
  B.plans = function (b, ctx) {
    var ps = ctx.plans || [];
    if (Array.isArray(b.visible_plans)) {
      var visible = {};
      b.visible_plans.forEach(function (name) { visible[String(name)] = true; });
      ps = ps.filter(function (p) { return visible[String(p.name)]; });
    }
    if (!ps.length) {
      if (ctx.mode !== 'preview') return '';
      return '<div class="tp-ph">' + (Array.isArray(b.visible_plans) ? 'No plans selected for this block' : 'Your active plans appear here') + '</div>';
    }
    var t = b.title ? '<p class="tp-section-t">' + esc(b.title) + '</p>' : '', inner = '';
    ps.forEach(function (p) {
      var hot = b.highlight && p.name.toLowerCase() === String(b.highlight).toLowerCase();
      var dev = b.show_devices ? ' · ' + p.devices + (p.devices > 1 ? ' devices' : ' device') : '';
      if (b.style === 'list') inner += '<div><span style="margin:0;color:inherit;font-size:15px">' + esc(p.name) + '<span>' + dur(durOf(p)) + dev + '</span></span><strong>' + money(ctx, p.price, p.free) + '</strong></div>';
      else if (b.style === 'chips') inner += '<span>' + esc(p.name) + ' <b>' + money(ctx, p.price, p.free) + '</b></span>';
      else inner += '<div class="tp-plan' + (hot ? ' hot' : '') + '">' + (hot ? '<span class="tag">Popular</span>' : '') + '<b>' + esc(p.name) + '</b><strong>' + money(ctx, p.price, p.free) + '</strong><small>' + dur(durOf(p)) + dev + '</small></div>';
    });
    var cls = b.style === 'list' ? 'tp-plans-list' : (b.style === 'chips' ? 'tp-chips' : 'tp-plans-cards');
    return t + '<div class="' + cls + '">' + inner + '</div>';
  };
  /* "Problem with your voucher? Send it to us" — the customer sends the code to staff (TapTap → Customer reports). */
  B.report = function (b, ctx) {
    if (!ctx.reportUrl && ctx.mode !== 'preview' && ctx.mode !== 'thumb') return '';
    return '<div class="tp-report" data-report><button type="button" class="tp-rp-open">' + esc(b.title || 'Problem with your voucher? Send it to us') + '</button>' +
      '<div class="tp-rp-form" hidden><p>' + esc(b.intro || 'Our staff will check what is wrong and contact you.') + '</p>' +
      '<input class="tp-input" name="rp_code" maxlength="40" autocapitalize="characters" spellcheck="false" placeholder="Voucher code">' +
      '<input class="tp-input" name="rp_name" maxlength="80" autocomplete="name" placeholder="Your name">' +
      '<input class="tp-input" name="rp_phone" maxlength="40" inputmode="tel" autocomplete="tel" placeholder="Phone number">' +
      '<textarea class="tp-input" name="rp_msg" maxlength="500" placeholder="What happened? (optional)"></textarea>' +
      '<button type="button" class="tp-btn tp-rp-send">' + esc(b.button || 'Send to staff') + '</button><div class="tp-rp-out" aria-live="polite"></div></div></div>';
  };
  B.notice = function (b, ctx) { return '<div class="tp-note ' + (b.tone || 'info') + '">' + icon(b.icon || 'info') + '<span>' + esc(tok(b.text, ctx)) + '</span></div>'; };
  B.image = function (b, ctx) {
    if (!b.src) return ctx.mode === 'preview' ? '<div class="tp-ph">Add a promo image in the block settings</div>' : '';
    var img = '<img class="tp-img" src="' + esc(b.src) + '" alt="' + esc(b.alt || '') + '" style="border-radius:' + (+b.radius || 0) + 'px">';
    return b.link ? '<a href="' + esc(b.link) + '">' + img + '</a>' : img;
  };
  B.steps = function (b) { return (b.title ? '<p class="tp-section-t">' + esc(b.title) + '</p>' : '') + '<ol class="tp-steps">' + (b.items || []).map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ol>'; };
  B.payment = function (b) { return (b.title ? '<p class="tp-section-t">' + esc(b.title) + '</p>' : '') + '<div class="tp-pay">' + (b.methods || []).map(function (m) { return '<div><b>' + esc(m.name) + '</b><span>' + esc(m.detail) + '</span></div>'; }).join('') + '</div>' + (b.note ? '<p class="tp-hint">' + esc(b.note) + '</p>' : ''); };
  B.contact = function (b, ctx) {
    var ph = b.phone || ctx.business.phone, out = [];
    if (ph) out.push('<a href="tel:' + esc(ph) + '">' + icon('phone', 16) + esc(ph) + '</a>');
    if (b.whatsapp) out.push('<a href="https://wa.me/' + esc(String(b.whatsapp).replace(/\D/g, '')) + '">' + icon('whatsapp', 16) + 'WhatsApp</a>');
    if (b.email) out.push('<a href="mailto:' + esc(b.email) + '">' + icon('mail', 16) + esc(b.email) + '</a>');
    if (b.hours) out.push('<span>' + icon('clock', 16) + esc(b.hours) + '</span>');
    return out.length ? '<div class="tp-row">' + out.join('') + '</div>' : (ctx.mode === 'preview' ? '<div class="tp-ph">Add a phone, WhatsApp or opening hours</div>' : '');
  };
  /* Floating call button — sits in a corner over the page.
     In-app (the default): the customer talks to the business inside the browser, over the Wi-Fi, through TapTap's
     own call system — it rings the people the owner picked in Portal Studio (core/portal_call.py). Browsers only
     allow the microphone on https pages, so the router's own http:// login page opens TapTap's call page; the
     hosted page shows it in an overlay. A normal phone call (tel:) stays available as a fallback.
     "Help card" opens a small card first; "Start at once" goes straight to the call. */
  function telOf(v) { return String(v || '').replace(/[^\d+]/g, '').replace(/(?!^)\+/g, ''); }
  B.call = function (b, ctx) {
    var biz = ctx.business || {}, ph = String(b.phone || biz.phone || '').trim(), tel = telOf(ph);
    var pv = ctx.mode === 'preview' || ctx.mode === 'thumb';
    var app = !!ctx.callUrl || pv, offerTel = !!tel && b.phone_option !== false;
    if (!app && !tel && !pv) return '';
    var href = tel ? 'tel:' + esc(tel) : '#', direct = b.mode === 'direct';
    var label = String(b.label || 'Call us').trim() || 'Call us';
    var cls = 'tp-call' + (b.show_label === false ? ' round' : '') + (b.pulse === false ? '' : ' pulse');
    var face = '<span class="tp-call-i">' + icon('phone', 22) + '</span>' +
      (b.show_label === false ? '' : '<span class="tp-call-t">' + esc(label) + (b.sublabel ? '<small data-call-sub>' + esc(b.sublabel) + '</small>' : '') + '</span>');
    var aria = esc(label);
    var btn = direct
      ? (app ? '<button type="button" class="' + cls + '" data-call-app aria-label="' + aria + '">' + face + '</button>'
             : '<a class="' + cls + '" href="' + href + '" aria-label="' + aria + '">' + face + '</a>')
      : '<button type="button" class="' + cls + '" data-call-open aria-expanded="false" aria-label="' + aria + '">' + face + '</button>';
    var hint = String(b.hint == null ? 'Need help getting online? Talk to us — free over this Wi-Fi.' : b.hint).trim();
    var out = '<div class="tp-callw" data-callw' + (app ? ' data-app="1"' : '') + '>';
    if (hint && ctx.mode !== 'thumb') out += '<button type="button" class="tp-call-hint" data-call-hint hidden>' + esc(hint) + '</button>';
    if (!direct) {
      var who = String(b.title || biz.name || 'Our team').trim();
      var av = biz.logo ? '<img src="' + esc(biz.logo) + '" alt="">' : esc(initials(who));
      var wa = String(b.whatsapp || '').replace(/\D/g, '');
      out += '<div class="tp-call-pop" role="dialog" aria-label="' + esc('Call ' + who) + '" hidden>' +
        '<button type="button" class="tp-call-x" data-call-close aria-label="Close">&times;</button>' +
        '<div class="tp-call-who"><span class="tp-call-av">' + av + '<i class="tp-call-live" data-call-dot hidden></i></span><div><b>' + esc(who) + '</b><small data-call-who>' +
        esc(b.hours || 'We are happy to help') + '</small></div></div>' +
        '<p class="tp-call-sub">' + esc(b.note == null ? 'Voucher not working? Can’t connect? Talk to us.' : b.note) + '</p>' +
        (app ? '<button type="button" class="tp-call-go app" data-call-app><span class="tp-cg-i">' + icon('phone', 20) + '</span><span class="tp-cg-t"><b>Call us in the app</b><small>Free · uses this Wi-Fi</small></span></button>' : '') +
        (offerTel ? '<a class="' + (app ? 'tp-call-tel' : 'tp-call-go') + '" href="' + href + '">' + icon('phone', 16) + '<span>' + (app ? 'Phone call · ' : 'Call now · ') + esc(ph) + '</span></a>' : '') +
        (wa ? '<a class="tp-call-wa" href="https://wa.me/' + esc(wa) + '">' + icon('whatsapp', 18) + ' WhatsApp <small>· needs internet</small></a>' : '') +
        '<small class="tp-call-foot">' + (app ? 'Encrypted · uses this Wi-Fi, not your phone credit' : 'A normal phone call — works without Wi-Fi.') + '</small></div>';
    }
    return out + btn + '</div>';
  };
  var FLOATING = { call: 1 };      // blocks drawn over the page, outside the card
  function floating(b) { return !!FLOATING[b.type] || (b.type === 'sos' && b.style === 'float'); }

  /* Emergency SOS — for EasyHotSpot boxes with the Community emergency module (the box's apps/panic).
     The box gives the details in window.EHS_SOS before the page draws, and answers /sos/api/portal (also to a
     MikroTik page behind it, when "Box address" is set). The SOS button opens the box's emergency app (/sos/), the
     numbers call straight out (no Wi-Fi needed), the Android app downloads from the box itself. While an alert is on,
     it shows across the top of the page for everyone (wireSos). Where no box answers, nothing is drawn. */
  var SOS_RED = '#c81e1e', SOS_BLOCKS = [];
  var SOS_SAMPLE = { on: true, url: '/sos/', title: 'Community emergency', area: '', app: true, apk: '/sos/app.apk', mb: 9.6, listening: 38,
    contacts: [{ name: 'Police', number: '117' }, { name: 'Ambulance', number: '116' }, { name: 'Fire', number: '118' }], alert: null };
  var SOS_LEVELS = { emergency: '#c81e1e', warning: '#b45309', info: '#1d4ed8', drill: '#4b5563' };
  function sosBase(b) {                 // the block's own address, else where a box's router copy says the box is
    var u = String((b && b.url) || global.EHS_SOS_BASE || '').trim().replace(/\/+$/, '');
    if (u && !/^https?:\/\//i.test(u)) u = 'http://' + u;
    return /^https?:\/\/[^\s"'<>]+$/i.test(u) ? u : '';
  }
  function sosPv(ctx) { return ctx.mode === 'preview' || ctx.mode === 'thumb'; }
  /* "Police 117, Ambulance 116" → numbers to call where no box answers (a router without one): the block still
     helps — SOS calls the first number, the others are one tap away; a phone call needs no Wi-Fi. */
  function sosFallback(b) {
    return String((b && b.fallback) || '').split(/[,;\n]+/).map(function (x) {
      var m = String(x).trim().match(/^(.*?)[\s:\-–]*(\+?\d[\d\s\-]{1,18}\d|\d{2,4})$/);
      return m ? { name: m[1].trim() || 'Emergency', number: m[2].replace(/[\s\-]/g, '') } : null;
    }).filter(Boolean).slice(0, 6);
  }
  function sosPhoneOnly(b) {
    var fb = sosFallback(b);
    return fb.length ? { on: true, phone: true, url: 'tel:' + fb[0].number, title: '', area: '', app: false, contacts: fb, alert: null } : null;
  }
  function sosData(ctx) {
    if (sosPv(ctx)) { var s = JSON.parse(JSON.stringify(SOS_SAMPLE)); s.area = (ctx.business || {}).name || 'Your place'; return s; }
    var d = ctx.sos || global.EHS_SOS;
    return d && d.on ? d : null;
  }
  function sosIcon(name) {
    var n = String(name || '').toLowerCase();
    return /police|polis|gendarm/.test(n) ? '🚓' : /ambul|medic|hospital|doctor|clinic|nurse/.test(n) ? '🚑' : /fire|pompier/.test(n) ? '🚒' : '☎';
  }
  function sosHtml(b, d, ctx) {
    var pv = sosPv(ctx), base = sosBase(b);
    var link = function (p) { return pv ? '#' : esc(/^(https?|tel):/i.test(p) ? p : base + p); };
    var url = link(d.url || '/sos/'), style = b.style === 'strip' ? 'strip' : b.style === 'float' ? 'float' : 'card';
    var title = String(b.title || d.title || 'Community emergency').trim();
    var app = b.app !== false && d.app && d.apk, mb = +d.mb ? ' · ' + (+d.mb).toFixed(+d.mb < 10 ? 1 : 0) + ' MB' : '';
    var btn = '<a class="tp-sos-btn" href="' + url + '" aria-label="' + esc(title + ': get help') + '">SOS</a>';
    if (style === 'strip') {
      return '<div class="tp-sos-strip">' + btn + '<span class="tp-sos-t"><b>' + esc(title) + '</b><small>' +
        esc(d.phone ? 'Tap SOS to call ' + d.contacts[0].name + ' ' + d.contacts[0].number : d.area ? 'Get help fast · ' + d.area : 'Get help fast · no voucher needed') + '</small></span>' +
        (app ? '<a class="tp-sos-get" href="' + link(d.apk) + '" download="ehs-sos.apk">' + icon('download', 15) + ' App</a>' : '') + '</div>';
    }
    var nums = b.numbers !== false && (d.contacts || []).length ? '<div class="tp-sos-nums">' + d.contacts.slice(0, 6).map(function (c) {
      var tel = String(c.number || '').replace(/[^\d+*#]/g, '');
      return '<a href="' + (pv ? '#' : 'tel:' + esc(tel)) + '"><span aria-hidden="true">' + sosIcon(c.name) + '</span><b>' + esc(c.number) + '</b><span>' + esc(c.name) + '</span></a>';
    }).join('') + '</div>' : '';
    var acts = (app ? '<a class="tp-sos-app" href="' + link(d.apk) + '" download="ehs-sos.apk"><i>' + icon('download', 20) + '</i><span><b>Get the SOS app</b><small>Android' + mb + ' · rings even when the screen is off</small></span></a>' : '') +
      (b.web !== false && !d.phone ? '<a class="tp-sos-web" href="' + url + '">Open the web app</a>' : '');
    var live = +d.listening > 2 ? '<p class="tp-sos-live"><i></i><span><span data-sos-n>' + (+d.listening) + '</span> people nearby have the app</span></p>' : '';
    var example = pv && style === 'card' && b.alert !== false ? '<div class="tp-sos-bar pv" style="background:' + SOS_RED + '">🔥 Fire — Main gate<em>Example · while an alert is on, it shows across the top of the page</em></div>' : '';
    var small = d.phone ? 'Tap SOS to call ' + d.contacts[0].name + ' (' + d.contacts[0].number + ') — a call works even without the Wi-Fi.' : b.text ? tok(b.text, ctx) : '';
    var body = '<div class="tp-sos-top">' + btn + '<span class="tp-sos-t"><b>' + esc(title) + '</b>' + (small ? '<small>' + esc(small) + '</small>' : '') + '</span></div>' +
      nums + (acts ? '<div class="tp-sos-acts">' + acts + '</div>' : '') + live;
    if (style === 'card') return example + '<div class="tp-sos" data-sos-card>' + body + '</div>';
    // floating: a round SOS button; a tap opens the card (numbers, the app) — the card's own SOS opens the web app
    return '<div class="tp-sos-pop" role="dialog" aria-label="' + esc(title) + '" hidden><button type="button" class="tp-call-x" data-sos-close aria-label="Close">&times;</button>' +
      '<div class="tp-sos">' + body + '</div></div><button type="button" class="tp-sos-btn tp-sos-fab" data-sos-open aria-expanded="false" aria-label="' + esc(title) + '">SOS</button>';
  }
  B.sos = function (b, ctx) {
    var d = sosData(ctx);
    if (d) return sosHtml(b, d, ctx);
    if (ctx.mode === 'hosted' && !sosBase(b)) {                           // TapTap's own page: no box to send people to
      var ph = sosPhoneOnly(b);
      return ph ? sosHtml(b, ph, ctx) : '';
    }
    SOS_BLOCKS.push(b);                                                   // the box may still answer: wireSos asks
    return '<div data-sos-wait="' + (SOS_BLOCKS.length - 1) + '" hidden></div>';
  };

  B.social = function (b, ctx) {
    var map = [['facebook', 'facebook', 'https://facebook.com/'], ['instagram', 'instagram', 'https://instagram.com/'], ['tiktok', 'tiktok', 'https://tiktok.com/@'], ['whatsapp', 'whatsapp', 'https://wa.me/']], out = '';
    map.forEach(function (m) { var v = b[m[0]]; if (!v) return; var url = /^https?:/.test(v) ? v : m[2] + String(v).replace(/^@/, '').replace(m[0] === 'whatsapp' ? /\D/g : /$^/, ''); out += '<a href="' + esc(url) + '" aria-label="' + m[0] + '">' + icon(m[1], 19) + '</a>'; });
    return out ? '<div class="tp-social">' + out + '</div>' : (ctx.mode === 'preview' ? '<div class="tp-ph">Add your social handles</div>' : '');
  };
  // EasyHotSpot "Print near you": the box serves /print/find/ itself, so an empty address works on a box.
  B.print = function (b, ctx) {
    var url = tok(b.url || '', ctx) || '/print/find/', back = '';
    try { if (ctx.mode !== 'preview') back = (url.indexOf('?') < 0 ? '?' : '&') + 'back=' + encodeURIComponent(location.href.split('#')[0]); } catch (e) {}
    var href = ctx.mode === 'preview' ? '#' : esc(url + back);
    if (b.style === 'button') return '<a class="tp-btn outline" href="' + href + '">' + icon('printer') + ' ' + esc(b.button || b.title || 'Print') + '</a>';
    return '<a class="tp-print" href="' + href + '"><span class="tp-print-i">' + icon('printer', 24) + '</span><span class="tp-print-t"><b>' + esc(tok(b.title || 'Print near you', ctx)) + '</b>' +
      (b.text ? '<small>' + esc(tok(b.text, ctx)) + '</small>' : '') + '</span><span class="tp-print-b">' + esc(b.button || 'Print') + '</span></a>';
  };
  B.button = function (b, ctx) { var url = tok(b.url || '', ctx); if (!url && ctx.mode !== 'preview') url = ctx.dest || '#'; return '<a class="tp-btn ' + (b.style === 'outline' ? 'outline' : '') + '" href="' + esc(url || '#') + '">' + esc(b.text || 'Continue') + '</a>'; };
  B.terms = function (b) { return '<label class="tp-terms"><input type="checkbox" class="tp-terms-cb"' + (b.required ? ' data-req="1"' : '') + '><span>' + esc(b.text || 'I accept the terms of use.') + '</span></label>'; };
  B.spacer = function (b) { return '<div style="height:' + (+b.size || 12) + 'px"></div>'; };
  B.footer = function (b, ctx) { return '<div class="tp-foot">' + esc(tok(b.text, ctx)) + '</div>'; };
  B.session = function (b, ctx) {
    var m = ctx.mt || {}, S = ctx.mode === 'preview' || !m.uptime ? { plan: '24 Hours', time_left: '23h 41m', uptime: '19m 02s', ip: '10.5.50.23', mac: 'A4:83:E7:1C:0F:2B', data: '38.4 MiB' } : { plan: m.username || '', time_left: m.timeLeft || '—', uptime: m.uptime, ip: m.ip, mac: m.mac, data: (m.bytesIn || '0') + ' ↓ / ' + (m.bytesOut || '0') + ' ↑' };
    var L = { plan: 'Voucher', time_left: 'Time left', uptime: 'Online for', ip: 'IP address', mac: 'Device', data: 'Data used' };
    return '<div class="tp-sess">' + (b.show || []).map(function (k) { return '<div><small>' + L[k] + '</small><b>' + esc(S[k]) + '</b></div>'; }).join('') + '</div>';
  };
  B.countdown = function (b, ctx) {
    var s = +((ctx.settings || {}).redirect_delay) || 5, st = b.style || 'ring', v;
    if (st === 'ring') v = '<div class="tp-ring"><svg width="132" height="132"><circle cx="66" cy="66" r="58" fill="none" stroke="currentColor" stroke-opacity=".12" stroke-width="8"/><circle class="tp-ring-p" cx="66" cy="66" r="58" fill="none" stroke="' + ctx.theme.accent + '" stroke-width="8" stroke-linecap="round" stroke-dasharray="364.4" stroke-dashoffset="0"/></svg><b class="tp-cd-n">' + s + '</b></div>';
    else if (st === 'bar') v = '<div class="tp-bar"><i class="tp-bar-i"></i></div>';
    else if (st === 'number') v = '<div class="tp-num tp-cd-n">' + s + '</div>';
    else v = '<div class="tp-spin"></div>';
    return '<div class="tp-cd" data-secs="' + s + '"><p>' + esc(b.text || '') + (st === 'bar' ? ' <b class="tp-cd-n">' + s + '</b>s' : '') + '</p>' + v + '</div>';
  };

  function tok(s, ctx) { return String(s || '').replace(/\{business\}/g, ctx.business.name || '').replace(/\{ssid\}/g, ctx.business.ssid || 'our Wi-Fi').replace(/\{phone\}/g, ctx.business.phone || '').replace(/\{logout\}/g, (ctx.mt && ctx.mt.linkLogout) || '#'); }

  /* ---------- behaviour ---------- */
  // Case-sensitive portals (small / mixed-case codes) keep what the customer typed.
  var CASE_SENSITIVE = false;
  function normalize(v) { v = String(v || '').replace(/\s+/g, ''); return CASE_SENSITIVE ? v : v.toUpperCase(); }

  function loadQrLib(ctx, cb) {
    if (window.jsQR || window.BarcodeDetector) return cb();
    var inline = document.getElementById('tp-jsqr'), s = document.createElement('script');
    if (inline) { s.text = inline.textContent; document.head.appendChild(s); return cb(); }   // router pages carry it, switched off until needed
    if (!ctx.qrLib) return cb();
    s.src = ctx.qrLib; s.onload = s.onerror = function () { cb(); }; document.head.appendChild(s);
  }
  function readQr(file, ctx, done) {
    loadQrLib(ctx, function () {
      var url = URL.createObjectURL(file), img = new Image(), sizes = [1000, 640, 1500], i = 0;
      var finish = function (t) { URL.revokeObjectURL(url); done(t || ''); };
      img.onerror = function () { finish(''); };
      img.onload = function () {
        (function next() {
          if (i >= sizes.length) return finish('');
          var k = Math.min(1, sizes[i++] / Math.max(img.width, img.height)), c = document.createElement('canvas');
          c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k));
          var g = c.getContext('2d'); g.drawImage(img, 0, 0, c.width, c.height);
          var viaJs = function () {
            if (window.jsQR) { var d = g.getImageData(0, 0, c.width, c.height), q = window.jsQR(d.data, c.width, c.height, { inversionAttempts: 'attemptBoth' }); if (q && q.data) return finish(q.data); }
            next();
          };
          if (window.BarcodeDetector) {
            try { new window.BarcodeDetector({ formats: ['qr_code'] }).detect(c).then(function (r) { if (r && r[0] && r[0].rawValue) finish(r[0].rawValue); else viaJs(); }, viaJs); return; } catch (e) { /* not supported here */ }
          }
          viaJs();
        })();
      };
      img.src = url;
    });
  }
  // What a voucher QR can hold: the TapTap login link (…/login?username=CODE&password=CODE), a
  // member login link (different password), the bare code, or a "join Wi-Fi" QR (not a login).
  function parseVoucherQr(text) {
    var t = String(text || '').trim(); if (!t) return null;
    if (/^WIFI:/i.test(t)) return { wifi: true };
    var q = t.indexOf('?') >= 0 ? t.slice(t.indexOf('?') + 1).split('#')[0] : '', params = {};
    q.split('&').forEach(function (kv) { var p = kv.split('='); if (p[0]) { try { params[decodeURIComponent(p[0])] = decodeURIComponent((p[1] || '').replace(/\+/g, ' ')); } catch (e) { /* bad escape */ } } });
    var user = params.username || params.code || params.voucher || '';
    if (user) { var pass = params.password || user; return { user: user, pass: pass, member: pass !== user }; }
    if (/^[A-Za-z0-9][A-Za-z0-9 ._@-]{2,40}$/.test(t) && !/^https?:/i.test(t)) { var c = t.replace(/\s+/g, ''); return { user: c, pass: c, member: false }; }
    return null;
  }

  function wireBoxes(root) {
    [].forEach.call(root.querySelectorAll('.tp-boxes'), function (w) {
      var input = w.querySelector('input'), cells = w.querySelectorAll('span');
      function paint() {
        var v = normalize(input.value);
        [].forEach.call(cells, function (c, i) { c.textContent = v.charAt(i) || ''; c.classList.toggle('on', i === Math.min(v.length, cells.length - 1) && document.activeElement === input); });
      }
      input.addEventListener('input', paint); input.addEventListener('focus', paint); input.addEventListener('blur', paint); paint();
    });
  }

  function postForm(action, fields) {
    if (location.protocol === 'https:' && /^http:/i.test(action) && !fields.chap) {
      var q = []; for (var key in fields) q.push(encodeURIComponent(key) + '=' + encodeURIComponent(fields[key]));
      location.href = action + (action.indexOf('?') < 0 ? '?' : '&') + q.join('&'); return;
    }
    var f = document.createElement('form'); f.method = 'post'; f.action = action; f.style.display = 'none';
    for (var k in fields) { var i = document.createElement('input'); i.type = 'hidden'; i.name = k; i.value = fields[k]; f.appendChild(i); }
    document.body.appendChild(f); f.submit();
  }

  /* ---------- frozen / warned vouchers ---------- */
  function postJSON(url, data, done, fail, timeout) {
    try {
      var x = new XMLHttpRequest(); x.open('POST', url, true);
      x.setRequestHeader('Content-Type', 'text/plain');   // no CORS pre-flight from router-served pages
      if (timeout) x.timeout = timeout;
      x.onload = function () { var d = {}; try { d = JSON.parse(x.responseText); } catch (e) {} done(d, x.status); };
      x.onerror = x.ontimeout = function () { fail && fail(); };
      x.send(JSON.stringify(data));
    } catch (e) { fail && fail(); }
  }

  function showBlock(ctx, d, go) {
    var old = document.querySelector('.tp-block'); if (old) old.parentNode.removeChild(old);
    var w = document.createElement('div'); w.className = 'tp-block'; w.setAttribute('role', 'alertdialog'); w.setAttribute('aria-modal', 'true');
    var warn = d.kind === 'warning';
    w.innerHTML = '<div class="tp-block-card"><div class="tp-block-ic' + (warn ? '' : ' freeze') + '">' + icon(warn ? 'warn' : 'lock') + '</div>' +
      '<h2>' + esc(d.title || (warn ? 'Warning' : 'Voucher paused')) + '</h2>' +
      (d.code ? '<div class="tp-block-code">' + esc(d.code) + '</div>' : '') +
      '<p>' + esc(d.message || '') + '</p>' + (d.keep ? '<small>' + esc(d.keep) + '</small>' : '') +
      (d.contact ? '<small>Help: ' + esc(d.contact) + '</small>' : '') +
      (warn && d.can_accept ? '<button class="tp-btn" type="button">' + icon('check') + '<span>' + esc(d.button || 'I agree') + '</span></button>' : '<button class="tp-btn" type="button" data-close="1"><span>Close</span></button>') +
      (d.buy ? '<button class="tp-btn outline tp-block-buy" type="button" style="margin-top:8px">' + icon('wifi') + '<span>Use a voucher here</span></button>' : '') +
      (document.querySelector('[data-report]') ? '<button class="tp-btn outline tp-block-report" type="button" style="margin-top:8px"><span>Send this voucher to our staff</span></button>' : '') +
      '<div class="tp-block-out"></div></div>';
    document.body.appendChild(w);
    var btn = w.querySelector('button'), out = w.querySelector('.tp-block-out');
    var buy = w.querySelector('.tp-block-buy');
    if (buy) buy.addEventListener('click', function () {   // Home + Roam: roaming data used up away from home -> voucher tab
      w.parentNode.removeChild(w);
      var tab = document.querySelector('.tp-tabs [data-tab="voucher"]'); if (tab) tab.click();
      var code = document.querySelector('.tp-vform input[name=code]');
      if (code) { code.scrollIntoView({ behavior: 'smooth', block: 'center' }); try { code.focus(); } catch (e) {} }
    });
    var rpb = w.querySelector('.tp-block-report');
    if (rpb) rpb.addEventListener('click', function () {      // close the notice and go to "send it to us", code already in
      w.parentNode.removeChild(w);
      var r = document.querySelector('[data-report]'); if (!r) return;
      var f = r.querySelector('.tp-rp-form'); f.hidden = false;
      var c = r.querySelector('[name=rp_code]'); if (c && d.code && !c.value) c.value = d.code;
      r.scrollIntoView({ behavior: 'smooth', block: 'center' }); var n = r.querySelector('[name=rp_name]'); if (n) n.focus();
    });
    btn.focus();
    btn.addEventListener('click', function () {
      if (btn.getAttribute('data-close')) { w.parentNode.removeChild(w); return; }
      if (!ctx.acceptUrl) { out.innerHTML = '<small>Ask staff for help.</small>'; return; }
      btn.disabled = true; out.innerHTML = '<small>Please wait…</small>';
      var dv = deviceSignature();
      postJSON(ctx.acceptUrl, { code: d.code, fp: dv.fp || '' }, function (r) {
        if (!r.success) { btn.disabled = false; out.innerHTML = '<small>' + esc(r.message || 'Could not continue. Try again.') + '</small>'; return; }
        var secs = +r.wait || 0;
        out.innerHTML = '<small>' + esc(r.message || 'Thank you.') + (secs ? ' Connecting in <b class="tp-wait">' + secs + '</b> s…' : ' Connecting…') + '</small>';
        var t = setInterval(function () { secs--; var n = w.querySelector('.tp-wait'); if (n) n.textContent = Math.max(0, secs); if (secs <= 0) { clearInterval(t); go(r.code || d.code); } }, 1000);
        if (!secs) { clearInterval(t); go(r.code || d.code); }
      }, function () { btn.disabled = false; out.innerHTML = '<small>Could not reach the server. Try again.</small>'; });
    });
  }

  function wireVoucher(root, cfg, ctx) {
    [].forEach.call(root.querySelectorAll('.tp-vform'), function (form) {
      var out = form.querySelector('.tp-out'), btn = form.querySelector('button[type=submit]'), input = form.querySelector('input[name=code]');
      var mUser = form.querySelector('input[name=m_user]'), mPass = form.querySelector('input[name=m_pass]');
      var tabs = form.querySelectorAll('.tp-tabs button');
      function say(kind, msg) { out.innerHTML = '<div class="tp-msg ' + kind + '" role="' + (kind === 'err' ? 'alert' : 'status') + '">' + icon(kind === 'err' ? 'warn' : 'check') + '<span>' + msg + '</span></div>'; }
      // Voucher entry protection: wrong code (with tries left), strong warning, or a timed lock with a live countdown.
      function tries(n) { return (n === 0 || n) ? ' <b class="tp-tries">' + n + ' ' + (n === 1 ? 'try' : 'tries') + ' left</b>' : ''; }
      function security(st) {
        if (st.security_block) {
          var left = Math.max(1, +st.block_remaining_seconds || 60), fields = form.querySelectorAll('input,button');
          fields.forEach(function (f) { f.disabled = true; });
          var fmt = function (n) { var h = Math.floor(n / 3600), m = Math.floor(n % 3600 / 60), x = n % 60; return (h ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (x < 10 ? '0' : '') + x; };
          say('err', '<b>⛔ Locked</b> ' + esc(st.message || 'Too many wrong codes.') + '<br><b class="tp-left" style="font-size:1.4em">' + fmt(left) + '</b>');
          var tm = setInterval(function () { left--; var n = out.querySelector('.tp-left'); if (n) n.textContent = fmt(Math.max(0, left));
            if (left <= 0) { clearInterval(tm); fields.forEach(function (f) { f.disabled = false; }); say('ok', 'You can try again now. Type the code carefully.'); } }, 1000);
          return true;
        }
        if (st.invalid || st.security_warning) {
          btn.disabled = false;
          say('err', (st.security_warning ? '<b>⚠️</b> ' : '') + esc(st.message || 'That code was not recognised.') + (st.security_warning ? '' : tries(st.attempts_remaining)));
          if (input) { input.focus(); if (input.select) input.select(); }
          return true;
        }
        return false;
      }
      function setMode(m, focus) {
        form.setAttribute('data-mode', m);
        [].forEach.call(tabs, function (t) { var on = t.getAttribute('data-tab') === m; t.setAttribute('aria-selected', on ? 'true' : 'false'); t.tabIndex = on ? 0 : -1; });
        [].forEach.call(form.querySelectorAll('.tp-pane'), function (p) { p.hidden = p.getAttribute('data-pane') !== m; });
        if (focus) (m === 'member' ? mUser : input).focus();
      }
      [].forEach.call(tabs, function (t, i) {
        t.addEventListener('click', function () { out.innerHTML = ''; setMode(t.getAttribute('data-tab'), true); });
        t.addEventListener('keydown', function (e) {   // arrow keys move between the two tabs
          if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
          var next = tabs[(i + 1) % tabs.length]; next.focus(); next.click(); e.preventDefault();
        });
      });
      // ---- Scan the QR on the voucher: the phone camera takes a photo, the page reads the code and logs in.
      // A photo (not live video) works on http:// router pages too, where browsers block live camera access.
      var scanBtn = form.querySelector('.tp-scan'), scanIn = form.querySelector('.tp-scan-in');
      if (scanBtn && scanIn) {
        scanBtn.addEventListener('click', function () { out.innerHTML = ''; scanIn.value = ''; scanIn.click(); });
        scanIn.addEventListener('change', function () {
          var file = scanIn.files && scanIn.files[0]; if (!file) return;
          scanBtn.disabled = true; say('ok', 'Reading the QR code…');
          readQr(file, ctx, function (text) {
            scanBtn.disabled = false;
            var got = parseVoucherQr(text);
            if (!got) { say('err', text ? 'That QR code is not a voucher. Scan the QR printed on your voucher, or type the code.' : 'No QR code found in the photo. Hold the voucher flat, fill the screen with the QR and try again.'); return; }
            if (got.wifi) { say('err', 'That QR joins the Wi-Fi — you are already connected. Scan the other QR on the voucher, or type the code.'); return; }
            if (got.member && mUser) { setMode('member', false); mUser.value = got.user; mPass.value = got.pass; }
            else { if (mUser) setMode('voucher', false); input.value = got.user; input.dispatchEvent(new Event('input')); }
            if (form.requestSubmit) form.requestSubmit(); else form.dispatchEvent(new Event('submit', { cancelable: true }));
          });
        });
      }
      var show = form.querySelector('.tp-show');
      if (show) show.addEventListener('click', function () { var h = mPass.type === 'password'; mPass.type = h ? 'text' : 'password'; show.textContent = h ? 'Hide' : 'Show'; });
      // After a failed login the router shows this page again with its error: reopen the tab the customer used.
      var remembered = ''; try { remembered = sessionStorage.getItem('tp-mode') || ''; } catch (e) {}
      if (mUser && ctx.mt && ctx.mt.error && remembered === 'member') setMode('member', false);
      // ---- Login guarantee (core/voucher_ready.py): TapTap puts the voucher on the router first. The page logs in the
      // moment the router has it (it asks TapTap every 2 s) instead of failing on a router that has not got it yet.
      // Members: the password stays on this phone only for the automatic retry after a refusal (this tab only, 3 minutes
      // at most, erased the moment the page reads it). TapTap gets a salted proof of it (core/member_heal.py), never the
      // password itself.
      function keepPw(c, pw) { try { sessionStorage.setItem('tp-mpw', JSON.stringify({ c: c, p: pw, at: Date.now() })); } catch (e) {} }
      function takePw(c) {
        var s = null; try { s = JSON.parse(sessionStorage.getItem('tp-mpw') || 'null'); sessionStorage.removeItem('tp-mpw'); } catch (e) {}
        return (s && s.p && String(s.c).toUpperCase() === String(c).toUpperCase() && Date.now() - (s.at || 0) < 180000) ? String(s.p) : '';
      }
      function salt() {
        var a = '', i;
        try { var b = new Uint8Array(8); crypto.getRandomValues(b); for (i = 0; i < 8; i++) a += ('0' + b[i].toString(16)).slice(-2); }
        catch (e) { for (i = 0; i < 16; i++) a += Math.floor(Math.random() * 16).toString(16); }
        return a;
      }
      function remember(c, st, isMember, pw) {
        try {
          var prev = null, now = Date.now(); try { prev = JSON.parse(sessionStorage.getItem('tp-last') || 'null'); } catch (e) {}
          // A member's fixes count per account, not per tap: typing the password again must not start the loop again.
          var same = isMember && prev && prev.m && String(prev.c).toUpperCase() === String(c).toUpperCase() && now - (prev.w || prev.at || 0) < 180000;
          var rec = { c: c, t: (st && st.ready_token) || '', m: isMember ? 1 : 0, at: now, h: same ? (prev.h || 0) : 0, w: same ? (prev.w || prev.at) : now };
          if (isMember && pw) { var s = salt(); rec.k = { s: s, r: md5(s + pw) }; keepPw(c, pw); }
          sessionStorage.setItem('tp-last', JSON.stringify(rec));
        } catch (e) {}
      }
      function whenReady(st, go) {
        var left = Math.min(Math.max(0, +st.wait || 0), 45), token = st.ready_token, done = false, tm = null, pl = null;
        if (!left) { go(); return; }
        var fin = function () { if (done) return; done = true; clearInterval(tm); if (pl) clearInterval(pl); go(); };
        say('ok', esc(st.message || 'Getting your connection ready…') + ' <b class="tp-left">' + left + '</b> s');
        tm = setInterval(function () { left--; var n = out.querySelector('.tp-left'); if (n) n.textContent = Math.max(0, left); if (left <= 0) fin(); }, 1000);
        if (token && ctx.readyUrl && st.ready === false) {
          pl = setInterval(function () { postJSON(ctx.readyUrl, { t: token }, function (r) { if (r && r.ready) fin(); }, null, 3000); }, 2000);
        }
      }
      form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var member = form.getAttribute('data-mode') === 'member', code, mpw = '';
        if (member) {
          code = String(mUser.value || '').replace(/\s+/g, '').toLowerCase(); mpw = String(mPass.value || '');
          if (!code) { say('err', 'Type your username.'); mUser.focus(); return; }
          if (!mpw) { say('err', 'Type your password.'); mPass.focus(); return; }
        } else {
          var raw = String(input.value || '').replace(/\s+/g, '');
          code = (cfg.settings && cfg.settings.case_sensitive) ? raw : raw.toUpperCase();
          if (!code) { say('err', 'Type the code printed on your voucher.'); input.focus(); return; }
        }
        var req = root.querySelector('.tp-terms-cb[data-req]');
        if (req && !req.checked) { say('err', 'Tick the box to accept the terms first.'); return; }
        var dst = dstOf(cfg, ctx);
        if (ctx.mode === 'preview' || ctx.mode === 'thumb') { say('ok', member ? 'Preview: member <b>' + esc(code) + '</b> would be logged in now.' : 'Preview: a customer typing <b>' + esc(code) + '</b> would be logged in now.'); return; }
        try { sessionStorage.setItem('tp-mode', member ? 'member' : 'voucher'); } catch (e) {}
        // Vouchers: the code is username AND password. Members: username + their own password.
        var passFor = function (c) { return member ? mpw : c; };
        if (ctx.mode === 'mikrotik') {
          var login = function (c) {
            var pw = passFor(c);
            if (ctx.mt.chapId) pw = md5(ctx.mt.chapId + pw + ctx.mt.chapChallenge);
            btn.disabled = true; postForm(ctx.mt.linkLoginOnly, { username: c, password: pw, dst: dst, popup: 'true' });
          };
          if (!ctx.stateUrl) { sendDevice(ctx, code); login(code); return; }
          // Ask TapTap first: a frozen or warned voucher shows its page instead of logging in.
          btn.disabled = true; say('ok', member ? 'Checking your account…' : 'Checking your voucher…');
          var dv0 = (ctx.settings && ctx.settings.collect_device === false) ? {} : deviceSignature();
          postJSON(ctx.stateUrl, { code: code, fp: dv0.fp || '', c: dv0.c || {}, mac: ctx.mt.mac || '', ip: ctx.mt.ip || '' }, function (st) {
            if (security(st)) return;      // wrong code / warning / locked: answered here, nothing sent to the router
            if (st.blocked) { btn.disabled = false; out.innerHTML = ''; showBlock(ctx, st, login); return; }
            // The real username (letter case) in every case — also after waiting (it used to log in with what was typed).
            var real = st.code || code;
            remember(real, st, member, member ? mpw : '');
            // wait: TapTap is putting the voucher on the router, or clearing this voucher's old session there
            whenReady(st, function () { login(real); });
          }, function () { sendDevice(ctx, code); login(code); }, 4000);
          return;
        }
        // hosted
        btn.disabled = true; say('ok', member ? 'Checking your account…' : 'Checking your voucher…');
        var xhr = new XMLHttpRequest(); xhr.open('POST', ctx.checkUrl, true); xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.onload = function () {
          var d = {}; try { d = JSON.parse(xhr.responseText); } catch (e) {}
          if (!d.success) reportOffer(root, code, (d.title ? d.title + ': ' : '') + (d.message || ''));   // any refusal: offer "send it to us"
          if (d.blocked) {
            btn.disabled = false; out.innerHTML = '';
            showBlock(ctx, d, function (c) {
              if (ctx.mt && ctx.mt.linkLoginOnly) postForm(ctx.mt.linkLoginOnly, { username: c, password: passFor(c), dst: dst, popup: 'true' });
              else { var b = document.querySelector('.tp-block'); if (b) b.parentNode.removeChild(b); say('ok', 'Thank you — your voucher works again. Enter it on the Wi-Fi login page to go online.'); }
            });
            return;
          }
          if (!d.success && security(d)) return;
          if (!d.success) { btn.disabled = false; say('err', esc(d.message || (member ? 'Username or password is wrong.' : 'That code was not recognised. Check it and try again.'))); reportOffer(root, code, (d.title ? d.title + ': ' : '') + (d.message || '')); return; }
          var real = d.code || code;
          remember(real, d, member, member ? mpw : '');
          if (ctx.mt && ctx.mt.linkLoginOnly) {
            var go = function () { postForm(ctx.mt.linkLoginOnly, { username: real, password: passFor(real), dst: dst, popup: 'true' }); };
            say('ok', (member ? 'Welcome back, ' + esc(real) : 'Valid ' + esc(d.plan) + ' voucher') + ' — connecting…');
            whenReady(d, go);      // waits until the router has the voucher (or TapTap cleared an old session)
          }
          else if (member) { btn.disabled = false; say('ok', 'Your account is ready. Join <b>' + esc(ctx.business.ssid || 'our Wi-Fi') + '</b> and log in on the Wi-Fi page with your username and password.'); }
          else { btn.disabled = false; say('ok', '<b>' + esc(d.plan) + '</b> voucher is valid' + (d.duration ? ' (' + esc(d.duration) + ')' : '') + '. Join <b>' + esc(ctx.business.ssid || 'our Wi-Fi') + '</b> and enter it on the login page to go online.'); }
        };
        xhr.onerror = function () { btn.disabled = false; say('err', 'Could not reach the server. Check you are connected to ' + esc(ctx.business.ssid || 'the Wi-Fi') + '.'); };
        var dv = (ctx.settings && ctx.settings.collect_device === false) ? {} : deviceSignature();
        var body = { code: code, fp: dv.fp || '', c: dv.c || {}, mac: (ctx.mt && ctx.mt.mac) || '', ip: (ctx.mt && ctx.mt.ip) || '' };
        if (member) { body.member = true; body.password = mpw; }
        xhr.send(JSON.stringify(body));
      });
      // ---- Self-healing login: the router refused a code TapTap had allowed (its error is on this page). TapTap
      // fixes the cause (sends the voucher again, clears an old session or device pin) and the page tries once more by
      // itself — once per code every 3 minutes, so a real refusal is never retried in a loop.
      // Members (core/member_heal.py): TapTap checks a proof of the password first and says what really happened —
      // wrong password, all devices in use (with "sign out my other device"), or what it fixed. After a fix the page
      // logs in by itself with the password typed a moment ago; it never says "fixed" and asks to type it again.
      (function autoHeal() {
        var last = null; try { last = JSON.parse(sessionStorage.getItem('tp-last') || 'null'); } catch (e) {}
        var pw = takePw(last && last.m ? last.c : '');        // read once and erased at once, on every login page
        if (!ctx.healUrl || !ctx.mt || !ctx.mt.error || !ctx.mt.linkLoginOnly || (ctx.mode !== 'mikrotik' && ctx.mode !== 'hosted')) return;
        if (!last || !last.t || !last.c || Date.now() - (last.at || 0) > 180000) return;
        var u = String(ctx.mt.username || '');
        if (u && u.toUpperCase() !== String(last.c).toUpperCase()) return;
        var member = !!last.m;
        var showMember = function (c) { if (mUser) { setMode('member', false); mUser.value = c; } };
        var plainly = function () { btn.disabled = false; showMember(last.c); say('err', esc(plainError(ctx.mt.error))); if (mPass) mPass.focus(); };
        if ((last.h || 0) >= (member ? 2 : 1)) { if (member) plainly(); return; }     // fixed already, refused again: no loop
        last.h = (last.h || 0) + 1; try { sessionStorage.setItem('tp-last', JSON.stringify(last)); } catch (e) {}
        btn.disabled = true; say('ok', member ? 'The Wi-Fi did not take your login — checking why…' : 'The Wi-Fi did not take the login yet — fixing it for you…');
        var fp = '';
        if (member && !(ctx.settings && ctx.settings.collect_device === false)) { try { fp = deviceSignature().fp || ''; } catch (e) {} }
        var ask = function (extra) {
          var body = { t: last.t, error: ctx.mt.error, mac: ctx.mt.mac || '' };
          if (member) { body.fp = fp; if (last.k) body.k = last.k; }
          if (extra && extra.free) body.free = 1;
          postJSON(ctx.healUrl, body, answer, function () { if (member) plainly(); else { btn.disabled = false; out.innerHTML = ''; } }, 6000);
        };
        var answer = function (r) {
          if (!r || !r.retry) {
            btn.disabled = false;
            if (!member) { if (r && r.message) say('err', esc(r.message)); else out.innerHTML = ''; return; }
            showMember(last.c);
            say('err', esc((r && r.message) || plainError(ctx.mt.error)));
            if (r && r.full && r.can_free && pw) {
              out.insertAdjacentHTML('beforeend', '<button type="button" class="tp-btn outline tp-free"><span>Sign out my other device and connect here</span></button>');
              var fb = out.querySelector('.tp-free');
              fb.addEventListener('click', function () { fb.disabled = true; btn.disabled = true; say('ok', 'Signing out your other device…'); ask({ free: 1 }); });
            } else if (mPass) { mPass.value = ''; mPass.focus(); }
            return;
          }
          var real = r.code || last.c, msg = r.message || 'Fixing your connection…';
          var st = { wait: r.wait || 1, ready: r.ready === false ? false : undefined, ready_token: last.t, message: msg };
          if (member && !pw) {      // the password is not on this phone any more (another tab, or older than 3 minutes)
            whenReady(st, function () {
              btn.disabled = false; showMember(real); if (mPass) mPass.focus();
              say('ok', esc(msg.replace(/\s*—\s*connecting…$/, '')) + '. Type your password and tap the button.');
            });
            return;
          }
          whenReady(st, function () {
            var secret = member ? pw : real;
            if (member) keepPw(real, pw);        // one more automatic try if the router still refuses, then it is erased
            if (ctx.mt.chapId) secret = md5(ctx.mt.chapId + secret + ctx.mt.chapChallenge);
            postForm(ctx.mt.linkLoginOnly, { username: real, password: secret, dst: dstOf(cfg, ctx), popup: 'true' });
          });
        };
        ask();
      })();

      // ---- Happy hour (core/happy_hour.py): while a free-Wi-Fi happy hour is on, a card above the form — a
      // countdown, the places left, what each phone gets — and one tap: TapTap gives this phone its free code and the
      // page logs in with it the usual way (it waits for the router to have it). Before one, it says when it starts.
      (function happyHour() {
        if (!ctx.happyUrl || ctx.kind !== 'login' || (ctx.mode !== 'mikrotik' && ctx.mode !== 'hosted') || !input) return;
        var mt = ctx.mt || {}, dv = (ctx.settings && ctx.settings.collect_device === false) ? {} : deviceSignature();
        var ask = { mac: mt.mac || '', ip: mt.ip || '', fp: dv.fp || '' }, card = null, tick = null;
        var clock = function (n) { n = Math.max(0, n); var h = Math.floor(n / 3600), m = Math.floor(n % 3600 / 60), x = n % 60;
          return (h ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (x < 10 ? '0' : '') + x; };
        var show = function (st) {
          if (tick) clearInterval(tick);
          if (!st || (!st.live && !st.soon)) { if (card) card.parentNode.removeChild(card); card = null; return; }
          if (!card) { card = document.createElement('div'); form.parentNode.insertBefore(card, form); }
          card.className = 'tp-happy' + (st.live ? '' : ' soon');
          if (/^#[0-9a-f]{3,8}$/i.test(st.color || '')) card.style.setProperty('--hh', st.color);
          var secs = st.live ? st.ends_in : st.starts_in, t0 = Date.now();
          card.innerHTML = '<div class="tp-hh-top"><span class="tp-hh-badge">' + (st.live ? '🎉 Happy hour' : '⏰ Coming up') + '</span>' +
            (secs != null ? '<span class="tp-hh-clock">' + (st.live ? 'ends in ' : 'in ') + '<b>' + clock(secs) + '</b></span>' : '') + '</div>' +
            '<b class="tp-hh-title">' + esc(st.title || 'Happy hour') + '</b>' +
            '<p class="tp-hh-text">' + esc(st.live ? (st.facts || '') : (st.text || '')) + '</p>' +
            (st.live && st.text ? '<p class="tp-hh-note">' + esc(st.text) + '</p>' : '') +
            (st.live ? (st.full ? '<p class="tp-hh-note"><b>All the free places are taken.</b> Watch out for the next happy hour!</p>'
              : '<button type="button" class="tp-btn tp-hh-btn">' + icon('wifi') + '<span>' + esc(st.button || 'Get free Wi-Fi now') + '</span></button>') : '') +
            '<div class="tp-hh-out" aria-live="polite"></div>';
          if (secs != null) tick = setInterval(function () {
            var left = Math.round(secs - (Date.now() - t0) / 1000), b = card && card.querySelector('.tp-hh-clock b');
            if (b) b.textContent = clock(left);
            if (left <= 0) { clearInterval(tick); setTimeout(load, 1500); }
          }, 1000);
          var hb = card.querySelector('.tp-hh-btn');
          if (hb) hb.addEventListener('click', function () {
            var o = card.querySelector('.tp-hh-out');
            hb.disabled = true; o.innerHTML = '<p class="tp-hint">Getting your free Wi-Fi…</p>';
            postJSON(ctx.happyUrl, { a: 'claim', mac: ask.mac, ip: ask.ip, fp: ask.fp }, function (r) {
              if (!r || !r.ok || !r.code) { hb.disabled = false; o.innerHTML = '<p class="tp-hint tp-hh-err">' + esc((r && r.message) || 'Something went wrong. Try again.') + '</p>'; return; }
              o.innerHTML = '<p class="tp-hint">' + esc(r.message || 'Your free time — welcome!') + '</p>';
              // the free code goes in like any voucher: TapTap's check, the wait for the router, the login, the self-heal
              if (form.getAttribute('data-mode') === 'member') setMode('voucher', false);
              input.value = r.code;
              if (form.requestSubmit) form.requestSubmit(); else form.dispatchEvent(new Event('submit', { cancelable: true }));
            }, function () { hb.disabled = false; o.innerHTML = '<p class="tp-hint tp-hh-err">No answer — check you are on the Wi-Fi and try again.</p>'; }, 12000);
          });
        };
        function load() { postJSON(ctx.happyUrl, { a: 'status', mac: ask.mac, ip: ask.ip, fp: ask.fp }, show, null, 6000); }
        load();
      })();
    });
  }


  /* ---------- device signature (identifies a phone even when it randomises its MAC) ---------- */
  var DEV = null;
  function deviceSignature() {
    if (DEV) return DEV;
    var n = navigator || {}, sc = screen || {}, c = {};
    try { c.platform = n.platform || ''; c.lang = (n.languages || [n.language]).slice(0, 3).join(','); } catch (e) {}
    try { c.tz = Intl.DateTimeFormat().resolvedOptions().timeZone || String(new Date().getTimezoneOffset()); } catch (e) { c.tz = String(new Date().getTimezoneOffset()); }
    c.screen = [sc.width, sc.height].sort(function (a, b) { return b - a; }).join('x'); c.dpr = String(window.devicePixelRatio || 1); c.depth = String(sc.colorDepth || '');
    c.cores = String(n.hardwareConcurrency || ''); c.mem = String(n.deviceMemory || ''); c.touch = String(n.maxTouchPoints || 0);
    try { var cv = document.createElement('canvas'); cv.width = 220; cv.height = 40; var g = cv.getContext('2d'); g.textBaseline = 'top'; g.font = '14px Arial'; g.fillStyle = '#f60'; g.fillRect(100, 1, 62, 20);
      g.fillStyle = '#069'; g.fillText('TapTap ✓ Wi-Fi 🇬🇲', 2, 15); g.fillStyle = 'rgba(102,204,0,.7)'; g.fillText('TapTap ✓ Wi-Fi 🇬🇲', 4, 17); c.canvas = md5(cv.toDataURL()); } catch (e) { c.canvas = ''; }
    try { var gl = document.createElement('canvas').getContext('webgl'), ext = gl && gl.getExtension('WEBGL_debug_renderer_info');
      if (ext) { c.vendor = gl.getParameter(ext.UNMASKED_VENDOR_WEBGL); c.gpu = gl.getParameter(ext.UNMASKED_RENDERER_WEBGL); } } catch (e) {}
    var fp = md5([c.platform, c.tz, c.screen, c.dpr, c.depth, c.cores, c.mem, c.touch, c.canvas, c.gpu, c.vendor, (n.userAgent || '').replace(/[\d.]+/g, '')].join('|'));
    DEV = { fp: fp, c: c }; return DEV;
  }
  function sendDevice(ctx, code) {
    if (!ctx.deviceUrl || ctx.mode === 'preview' || ctx.mode === 'thumb' || (ctx.settings && ctx.settings.collect_device === false)) return;
    try {
      var d = deviceSignature(), body = JSON.stringify({ fp: d.fp, c: d.c, mac: (ctx.mt && ctx.mt.mac) || '', ip: (ctx.mt && ctx.mt.ip) || '', code: code || '' });
      // text/plain avoids a CORS pre-flight, so it also works from pages served by the router
      if (navigator.sendBeacon && navigator.sendBeacon(ctx.deviceUrl, new Blob([body], { type: 'text/plain' }))) return;
      var x = new XMLHttpRequest(); x.open('POST', ctx.deviceUrl, true); x.setRequestHeader('Content-Type', 'text/plain'); x.send(body);
    } catch (e) {}
  }

  function wireAds(root, ctx) {
    if (ctx.mode !== 'preview' && ctx.mode !== 'thumb') {
      var seen = {};
      [].forEach.call(root.querySelectorAll('[data-ad]'), function (el) {
        var id = el.getAttribute('data-ad'), ad = ((ctx.ads || {})[ctx.kind] || []).filter(function (a) { return String(a.id) === id; })[0];
        if (ad && ad.beacon && !seen[id]) { seen[id] = 1; try { new Image().src = ad.beacon + '?t=' + Date.now(); } catch (e) {} }
      });
    }
    [].forEach.call(root.querySelectorAll('.tp-ad-car'), function (car) {
      var slides = car.querySelectorAll('.tp-ad'), dots = car.querySelectorAll('.tp-ad-dots i'), i = 0, secs = +car.getAttribute('data-rotate') || 6;
      function show(n) { i = (n + slides.length) % slides.length; [].forEach.call(slides, function (s, k) { s.classList.toggle('on', k === i); }); [].forEach.call(dots, function (s, k) { s.classList.toggle('on', k === i); }); }
      [].forEach.call(dots, function (d, k) { d.addEventListener('click', function () { show(k); }); });
      if (!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches)) setInterval(function () { show(i + 1); }, secs * 1000);
    });
    var over = root.querySelector('.tp-ad-over');
    if (over && ctx.mode !== 'preview' && ctx.mode !== 'thumb') {
      // A transformed ancestor (entrance animation) would trap position:fixed, so lift it to <body>.
      var old = document.querySelectorAll('body > .tp-ad-over'); [].forEach.call(old, function (o) { o.remove(); });
      over.style.fontFamily = getComputedStyle(root).fontFamily;
      document.body.appendChild(over);
    }
    if (over) {
      var left = +over.getAttribute('data-skip') || 5, btn = over.querySelector('.tp-ad-skip'), span = btn.querySelector('span');
      var t = setInterval(function () { left--; if (left <= 0) { clearInterval(t); btn.disabled = false; btn.textContent = 'Close ✕'; } else span.textContent = left; }, 1000);
      btn.addEventListener('click', function () { over.remove(); });
    }
  }
  function wireTrial(root, ctx) {
    [].forEach.call(root.querySelectorAll('.tp-trial-btn'), function (btn) {
      var out = btn.parentNode.querySelector('.tp-trial-out');
      btn.addEventListener('click', function () {
        var mac = ctx.mt && ctx.mt.mac, login = ctx.mt && ctx.mt.linkLoginOnly;
        if (ctx.mode === 'preview' || ctx.mode === 'thumb') { out.innerHTML = '<p class="tp-hint">Preview: the router would start a free trial for this phone.</p>'; return; }
        if (!login || !mac) { out.innerHTML = '<p class="tp-hint">Free trial is only available on the hotspot login page.</p>'; return; }
        sendDevice(ctx, 'TRIAL');
        btn.disabled = true;
        // RouterOS HotSpot trial: username "T-<mac>" with an empty password (enable trial on the server profile).
        postForm(login, { username: 'T-' + mac, password: '', dst: dstOf(cfg || {}, ctx), popup: 'true' });
      });
    });
  }

  function wireCountdown(root, cfg, ctx) {
    var box = root.querySelector('.tp-cd'); if (!box) return;
    var total = +box.getAttribute('data-secs') || 5, left = total, t0 = Date.now();
    var nums = box.querySelectorAll('.tp-cd-n'), ring = box.querySelector('.tp-ring-p'), bar = box.querySelector('.tp-bar-i');
    var dest = ctx.dest;
    function frame() {
      var el = (Date.now() - t0) / 1000, p = Math.min(1, el / total); left = Math.max(0, Math.ceil(total - el));
      [].forEach.call(nums, function (n) { n.textContent = left; });
      if (ring) ring.setAttribute('stroke-dashoffset', String(364.4 * p)); if (bar) bar.style.width = (p * 100) + '%';
      if (p < 1) { requestAnimationFrame(frame); return; }
      if (ctx.mode === 'preview' || ctx.mode === 'thumb') { setTimeout(function () { t0 = Date.now(); requestAnimationFrame(frame); }, 1200); return; }
      if (dest && !(ctx.clockState && ctx.clockState.level === 'date')) location.href = dest;
    }
    requestAnimationFrame(frame);
  }

  /* ---------- the phone's own connection test ----------
   * A phone that comes back (screen on again, back in range, router restarted) is logged in again by its MAC
   * cookie on its first request — usually the phone's own "is there internet?" test. The router then answers
   * that test with this after-login page instead of the reply the phone expects, so the phone says "Sign in to
   * Wi-Fi" and its sign-in window showed only this page (a countdown, then another website), and stayed open.
   * Now this page sends the phone straight back to its test: the test passes, the phone sees it is online and
   * the sign-in window closes by itself. */
  var PROBE_HOSTS = /^(connectivitycheck\.(gstatic|android)\.com|clients[0-9]\.google\.com|captive\.apple\.com|(www\.|ipv6\.)?msftconnecttest\.com|www\.msftncsi\.com|detectportal\.firefox\.com|connectivity-check\.ubuntu\.com|nmcheck\.gnome\.org|network-test\.debian\.org|connect\.rom\.miui\.com|connectivitycheck\.platform\.hicloud\.com|conn[0-9]\.oppomobile\.com|wifi\.vivo\.com\.cn|cp\.cloudflare\.com)$/i;
  var PROBE_PATHS = /^\/(generate_204|gen_204|hotspot-detect\.html|library\/test\/success\.html|connecttest\.txt|ncsi\.txt)(\?|$)/i;
  function probeUrl(u) {
    var m = /^http:\/\/([^\/:?#]+)(:[0-9]+)?(\/[^#\s]*)?/i.exec(String(u || '').replace(/^\s+|\s+$/g, ''));
    if (!m) return '';
    return (PROBE_HOSTS.test(m[1]) || PROBE_PATHS.test(m[3] || '/')) ? m[0] : '';
  }
  function secsOf(t) {     // RouterOS time like 1d2h3m4s / 59m58s → seconds (0 when empty or unknown)
    var n = 0, m, re = /([0-9]+)([wdhms])/g, k = { w: 604800, d: 86400, h: 3600, m: 60, s: 1 };
    while ((m = re.exec(String(t || '')))) n += +m[1] * k[m[2]];
    return n;
  }

  /* ---------- floating call: help card + hint bubble ---------- */
  var callTimers = [];
  function wireCall(root, ctx) {
    callTimers.forEach(clearTimeout); callTimers = [];
    var w = root.querySelector('[data-callw]'); if (!w) return;
    var pop = w.querySelector('.tp-call-pop'), open = w.querySelector('[data-call-open]'), hint = w.querySelector('[data-call-hint]');
    function hideHint() { if (hint) hint.hidden = true; }
    function setOpen(on) {
      if (!pop) return;
      pop.hidden = !on; w.classList.toggle('open', on); if (open) open.setAttribute('aria-expanded', on ? 'true' : 'false');
      if (on) { hideHint(); var go = pop.querySelector('.tp-call-go'); if (go && ctx.mode !== 'preview') try { go.focus({ preventScroll: true }); } catch (e) { } }
    }
    if (open) open.addEventListener('click', function (e) { e.stopPropagation(); setOpen(pop.hidden); });
    var x = w.querySelector('[data-call-close]'); if (x) x.addEventListener('click', function (e) { e.stopPropagation(); setOpen(false); if (open) open.focus(); });
    if (hint) hint.addEventListener('click', function (e) { e.stopPropagation(); hideHint(); if (pop) setOpen(true); else { var a = w.querySelector('.tp-call'); if (a && ctx.mode !== 'preview') a.click(); } });
    if (pop) pop.addEventListener('click', function (e) { e.stopPropagation(); if (ctx.mode === 'preview' && e.target.closest('a')) e.preventDefault(); });   // the preview never dials
    // In-app call buttons (the floating one in "start at once" mode, and "Call in the app" in the card)
    [].forEach.call(w.querySelectorAll('[data-call-app]'), function (btn) {
      btn.addEventListener('click', function (e) { e.stopPropagation(); e.preventDefault(); setOpen(false); openAppCall(ctx); });
    });
    // Is anybody there? (the people the owner picked, core/portal_call.py) — a green dot, or fall back to the phone
    if (ctx.callApi && w.getAttribute('data-app') && ctx.mode !== 'preview') { callStatus(w, ctx); callInbox(ctx); }
    if (ctx.mode === 'preview') { var dt = w.querySelector('[data-call-dot]'); if (dt) dt.hidden = false; }
    // Once per visit, a little after the page settles; it goes away by itself. The preview shows it at once.
    if (hint) {
      var seen = false; try { seen = ctx.mode !== 'preview' && sessionStorage.getItem('tp-call-hint') === '1'; } catch (e) { }
      if (!seen) {
        callTimers.push(setTimeout(function () { if (pop && !pop.hidden) return; hint.hidden = false; try { sessionStorage.setItem('tp-call-hint', '1'); } catch (e) { } }, ctx.mode === 'preview' ? 400 : 3500));
        if (ctx.mode !== 'preview') callTimers.push(setTimeout(hideHint, 11500));
      }
    }
    if (!global.__tpCallDoc) {        // one listener for the page, whatever re-renders happen
      global.__tpCallDoc = true;
      document.addEventListener('click', function () { [].forEach.call(document.querySelectorAll('[data-callw].open'), function (el) { el.classList.remove('open'); var p = el.querySelector('.tp-call-pop'); if (p) p.hidden = true; var o = el.querySelector('[data-call-open]'); if (o) o.setAttribute('aria-expanded', 'false'); }); });
      document.addEventListener('keydown', function (e) { if (e.key === 'Escape') document.body.click(); });
    }
  }

  function callStatus(w, ctx) {
    try {
      var x = new XMLHttpRequest(); x.open('POST', ctx.callApi, true); x.setRequestHeader('Content-Type', 'text/plain'); x.timeout = 6000;
      x.onload = function () {
        var d; try { d = JSON.parse(x.responseText); } catch (e) { return; }
        if (!d || !d.ok) return;
        if (!d.open) {                      // calls switched off / nobody set up: keep only the phone option
          [].forEach.call(w.querySelectorAll('.tp-call-go[data-call-app]'), function (el) { el.remove(); });
          var tel = w.querySelector('.tp-call-tel'); if (tel) tel.className = 'tp-call-go';
          var fl = w.querySelector('.tp-call[data-call-app]'); if (fl) { var a = w.querySelector('a[href^="tel:"]'); if (a) fl.onclick = function (e) { e.stopImmediatePropagation(); location.href = a.href; }; else w.parentNode.style.display = 'none'; }
          return;
        }
        var dot = w.querySelector('[data-call-dot]'), who = w.querySelector('[data-call-who]');
        if (dot) dot.hidden = !(d.online > 0);
        if (who && d.online > 0 && !w.getAttribute('data-hours')) { w.setAttribute('data-hours', who.textContent); who.textContent = d.busy ? 'On another call — try in a minute' : 'Online now · ready to help'; }
      };
      x.send(JSON.stringify({ action: 'status' }));
    } catch (e) { }
  }
  /* Which phone this is, for the staff who answer: the router's login page knows the MAC address, the IP and the
     voucher it is signed in with (core/portal_call.py shows them with the call). */
  function callWho(ctx) {
    var m = ctx.mt || {}, out = '';
    if (m.mac && m.mac.charAt(0) !== '$') out += '&mac=' + encodeURIComponent(m.mac);
    if (m.ip && m.ip.charAt(0) !== '$') out += '&ip=' + encodeURIComponent(m.ip);
    if (m.username && m.username.charAt(0) !== '$') out += '&user=' + encodeURIComponent(m.username);
    return out;
  }
  /* The business calls back: once this phone has called (or left its number / a voice message), its Wi-Fi page asks
     TapTap every few seconds whether someone is calling it, and shows "… is calling you · Answer". A missed
     call-back stays as "we tried to call you" for a while. Phones that never called do not ask at all. */
  var inboxT = 0;
  function callInbox(ctx) {
    clearTimeout(inboxT);
    if (!ctx.callApi || ctx.mode === 'preview' || ctx.mode === 'thumb') return;
    var mac = ctx.mt && ctx.mt.mac && ctx.mt.mac.charAt(0) !== '$' ? ctx.mt.mac : '', dk = '', called = 0;
    try { called = +localStorage.getItem('tp-called') || 0; if (ctx.mode === 'hosted') dk = localStorage.getItem('tp-call-dk') || ''; } catch (e) { }
    if ((!mac && !dk) || Date.now() - called > 86400000) return;
    var ask = function () {
      if (document.hidden) { inboxT = setTimeout(ask, 6000); return; }
      try {
        var x = new XMLHttpRequest(); x.open('POST', ctx.callApi, true); x.setRequestHeader('Content-Type', 'text/plain'); x.timeout = 6000;
        x.onloadend = function () {
          var d = {}; try { d = JSON.parse(x.responseText) || {}; } catch (e) { }
          showInbox(ctx, d);
          inboxT = setTimeout(ask, d.ring ? 3000 : 9000);
        };
        x.send(JSON.stringify({ action: 'inbox', mac: mac, dk: dk }));
      } catch (e) { }
    };
    inboxT = setTimeout(ask, 1500);
  }
  function showInbox(ctx, d) {
    var old = document.querySelector('.tp-inbox'), key = d.ring ? 'r' + d.ring.id : d.tried ? 'tried' : '';
    if (old && old.getAttribute('data-k') === key) return;
    if (old) old.remove();
    if (!key) return;
    try { if (key === 'tried' && sessionStorage.getItem('tp-tried-x') === '1') return; } catch (e) { }
    var t = ctx.theme || {}, biz = (ctx.business && ctx.business.name) || 'We';
    var box = h('div', { 'class': 'tp-inbox', 'data-k': key, role: 'alertdialog', style: 'position:fixed;left:12px;right:12px;bottom:12px;z-index:95;max-width:420px;margin:0 auto;background:#0b1220;color:#fff;border-radius:18px;padding:14px 14px 12px;box-shadow:0 18px 50px -12px rgba(0,0,0,.6);font:600 14px/1.35 system-ui,sans-serif' });
    box.innerHTML = '<div style="display:flex;gap:10px;align-items:center"><span style="font-size:26px">' + (d.ring ? '📞' : '📵') + '</span><div style="flex:1;min-width:0"><b style="display:block;font-size:15px">' +
      esc(d.ring ? ((d.ring.from || biz) + ' is calling you') : 'We tried to call you back') + '</b><small style="opacity:.75;font-weight:500">' +
      (d.ring ? 'Free · over this Wi-Fi' : 'Sorry we missed you — call us again now') + '</small></div></div>' +
      '<div style="display:flex;gap:8px;margin-top:10px"><button type="button" data-in="go" style="flex:1;border:0;border-radius:12px;padding:12px;font:800 15px system-ui,sans-serif;background:#22c55e;color:#fff;cursor:pointer">' +
      (d.ring ? 'Answer' : 'Call us') + '</button><button type="button" data-in="x" style="border:0;border-radius:12px;padding:12px 16px;font:700 14px system-ui,sans-serif;background:rgba(255,255,255,.14);color:#fff;cursor:pointer">' + (d.ring ? 'Not now' : 'Close') + '</button></div>';
    box.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('[data-in]') : null; if (!b) return;
      box.remove();
      if (b.getAttribute('data-in') === 'go') { answerId = d.ring ? d.ring.id : ''; openAppCall(ctx); answerId = ''; }
      else if (!d.ring) { try { sessionStorage.setItem('tp-tried-x', '1'); } catch (x) { } }
      else box.setAttribute('data-k', key), document.body.appendChild(h('span', { 'class': 'tp-inbox', 'data-k': key, hidden: 'hidden' }));   // "Not now": keep quiet for this call
    });
    document.body.appendChild(box);
    try { if (d.ring && navigator.vibrate) navigator.vibrate([300, 150, 300]); } catch (e) { }
  }
  var answerId = '';
  function openAppCall(ctx) {
    if (ctx.mode !== 'preview' && ctx.mode !== 'thumb') { try { localStorage.setItem('tp-called', String(Date.now())); } catch (e) { } }
    if (ctx.mode === 'preview' || ctx.mode === 'thumb') {
      var cw = document.querySelector('[data-callw]'), hint = cw && cw.querySelector('[data-call-hint]');     // not "h": that is the element helper
      if (hint) { hint.textContent = 'Preview: on the live page this opens the call screen and rings the people you picked in Portal Studio.'; hint.hidden = false; }
      return;
    }
    if (!ctx.callUrl) return;
    if (ctx.mode === 'hosted' && window.isSecureContext) {         // same site, https: the call screen in an overlay
      var old = document.querySelector('.tp-callframe'); if (old) old.remove();
      var box = h('div', { 'class': 'tp-callframe', role: 'dialog', 'aria-label': 'Call' });
      var f = h('iframe', { src: ctx.callUrl + '?embed=1' + callWho(ctx) + (answerId ? '&answer=' + encodeURIComponent(answerId) : ''), allow: 'microphone; autoplay', title: 'Call' });
      box.appendChild(f); document.body.appendChild(box);
      if (!global.__tpCallMsg) {
        global.__tpCallMsg = true;
        addEventListener('message', function (e) { var d = e.data || {}; if (d.tpCall === 'close') { var b = document.querySelector('.tp-callframe'); if (b) b.remove(); } });
      }
      return;
    }
    // The router's own page is http:// — browsers refuse the microphone there, so open TapTap's https call page.
    var url = ctx.callUrl + '?back=' + encodeURIComponent(location.href) + callWho(ctx) + (answerId ? '&answer=' + encodeURIComponent(answerId) : '');
    var win = null; try { win = window.open(url, '_blank'); } catch (e) { }
    if (!win) location.href = url;
  }

  /* Emergency SOS, live: the floating card opens and closes; the page tells the box its SOS block is here (the box
     then leaves out its own button and banner); a block waiting for the box asks it; while an alert is on, a bar
     across the top shows it to everyone — the box's tiny pulse file says when something changed. */
  function wireSos(root, blocks, ctx) {
    var mine = blocks.filter(function (b) { return b.type === 'sos'; });
    if (!mine.length) return;
    root.addEventListener('click', function (e) {
      var t = e.target.closest ? e.target.closest('[data-sos-open],[data-sos-close]') : null; if (!t) return;
      var w = t.closest('.tp-float'), pop = w && w.querySelector('.tp-sos-pop'), opn = w && w.querySelector('[data-sos-open]'); if (!pop) return;
      e.preventDefault(); e.stopPropagation();
      var show = t.hasAttribute('data-sos-open') ? pop.hidden : false;
      pop.hidden = !show; w.classList.toggle('open', show); if (opn) opn.setAttribute('aria-expanded', show ? 'true' : 'false');
    });
    if (sosPv(ctx)) return;
    var withAlert = mine.some(function (b) { return b.alert !== false; });
    var b0 = mine[0], base = sosBase(b0), d = sosData(ctx), v = d ? d.v : null, busy = false, started = false;
    function start() {                // the box answered: it leaves out its own button and banner; watch for alerts
      try { document.documentElement.setAttribute('data-ehs-sos', 'button' + (withAlert ? ' alert' : '')); } catch (e) { }
      if (started || !withAlert) return; started = true; setTimeout(tick, 12000);
    }
    function getJson(u, cb) {
      try {
        var x = new XMLHttpRequest(); x.open('GET', u, true); x.timeout = 6000;
        x.onload = function () { var j = null; if (x.status === 200) { try { j = JSON.parse(x.responseText); } catch (e) { } } cb(j); };
        x.onerror = x.ontimeout = function () { cb(null); };
        x.send();
      } catch (e) { cb(null); }
    }
    function bar(a) {
      var old = document.querySelector('.tp-sos-bar:not(.pv)');
      if (!withAlert || !a) { if (old) old.remove(); root.classList.remove('tp-has-sosbar'); return; }
      var href = sosBase(b0) + ((d && d.url) || '/sos/');
      var el = old || h('a', { 'class': 'tp-sos-bar', role: 'alert' });
      el.setAttribute('href', href); el.style.background = SOS_LEVELS[a.level] || SOS_RED;
      el.innerHTML = '<span class="tp-sos-blink">' + esc(a.icon || '🆘') + '</span> ' + (a.level === 'drill' ? 'DRILL — ' : '') + esc(a.title || 'Emergency') +
        (a.where ? '<small>' + esc(a.where) + '</small>' : '') + '<small>Tap for details and to answer ›</small>';
      if (!old) document.body.appendChild(el);
      root.classList.add('tp-has-sosbar');
    }
    function fill(nd) {
      d = nd; v = nd.v;
      [].forEach.call(root.querySelectorAll('[data-sos-wait]'), function (el) {
        var b = SOS_BLOCKS[+el.getAttribute('data-sos-wait')]; if (!b) return;
        var tmp = document.createElement('div'); tmp.innerHTML = sosHtml(b, nd, ctx);
        var p = el.parentNode; while (tmp.firstChild) p.insertBefore(tmp.firstChild, el); p.removeChild(el);
      });
      [].forEach.call(root.querySelectorAll('[data-sos-n]'), function (el) { el.textContent = String(+nd.listening || 0); });
      bar(nd.alert); start();
    }
    function portal(cb) {
      getJson(base + '/sos/api/portal', function (j) {
        if (j && j.on) fill(j);
        else if (j && j.on === false) bar(null);                     // the box's owner switched it off
        else if (!d) phoneOnly();                                    // no box answers: the numbers, if the block has them
        if (cb) cb(j);
      });
    }
    function phoneOnly() {
      [].forEach.call(root.querySelectorAll('[data-sos-wait]'), function (el) {
        var b = SOS_BLOCKS[+el.getAttribute('data-sos-wait')], ph = b && sosPhoneOnly(b); if (!ph) return;
        var tmp = document.createElement('div'); tmp.innerHTML = sosHtml(b, ph, ctx);
        var p = el.parentNode; while (tmp.firstChild) p.insertBefore(tmp.firstChild, el); p.removeChild(el);
      });
    }
    if (d) { bar(d.alert); start(); }
    else if (root.querySelector('[data-sos-wait]')) portal();         // no details in the page: ask the box
    function tick() {
      if (busy) return; busy = true;
      getJson(base + '/sos/pulse', function (p) {
        if (p && p.v != null && p.v !== v) portal(function () { busy = false; });
        else busy = false;
        setTimeout(tick, p ? (document.hidden ? 30000 : 12000) : 30000);
      });
    }
    setTimeout(tick, 12000);
  }

  /* ---------- main ---------- */
  function render(root, cfg, ctx) {
    var t = cfg.theme || {}; ctx.theme = t; ctx.settings = cfg.settings || {}; ctx.mt = ctx.mt || {};
    if (ctx.mode === 'mikrotik' && ctx.kind === 'redirect') {
      var probe = probeUrl(ctx.mt.linkOrig) || probeUrl(ctx.mt.linkRedirect);
      if (probe) {
        root.innerHTML = '<div style="font:600 18px system-ui,sans-serif;text-align:center;padding:40px 16px">&#10003; Connected</div>';
        try { location.replace(probe); } catch (e) { location.href = probe; }
        return;
      }
    }
    if (ctx.mode === 'mikrotik' && ctx.kind === 'status') {
      // When the time runs out the router signs the phone out: reload then, so the login page shows at once.
      var left = secsOf(ctx.mt.timeLeft);
      if (left > 0 && left < 7 * 86400) setTimeout(function () { location.reload(); }, (left + 3) * 1000);
    }
    CASE_SENSITIVE = !!ctx.settings.case_sensitive;
    if (!ctx.dest) ctx.dest = ctx.settings.redirect_url || ctx.mt.linkRedirect || ctx.mt.linkOrig || '';
    var q = [];
    [t.font, t.heading_font].forEach(function (f) { if (FONT_QUERY[f] && q.indexOf(FONT_QUERY[f]) < 0) q.push(FONT_QUERY[f]); });
    var fl = document.getElementById('tp-fonts');
    if (q.length) { if (!fl) { fl = h('link', { id: 'tp-fonts', rel: 'stylesheet' }); document.head.appendChild(fl); } fl.href = 'https://fonts.googleapis.com/css2?family=' + q.join('&family=') + '&display=swap'; }
    var st = document.getElementById('tp-style'); if (!st) { st = h('style', { id: 'tp-style' }); document.head.appendChild(st); } st.textContent = css(t) + EXTRA_CSS + CLOCK_CSS + MAC_CSS;

    SOS_BLOCKS = [];
    var blocks = (cfg.blocks || []).filter(function (b) { return !b.hidden && B[b.type]; });
    // Your uploaded logo shows on every page: pages without a Logo block get a small one on top.
    if (ctx.business && ctx.business.logo && ctx.settings.auto_logo !== false && !blocks.some(function (b) { return b.type === 'logo'; }))
      blocks.unshift({ id: 'auto-logo', type: 'logo', mode: 'image', size: 56, shape: 'rounded' });
    function html(b) { var inner = B[b.type](b, ctx); if (!inner) return ''; return '<div class="tp-b tp-b-' + b.type + '"' + (ctx.mode === 'preview' ? ' data-bid="' + esc(b.id) + '"' : '') + '>' + inner + '</div>'; }
    // Floating blocks (the call button) sit over the page, outside the card — a card with a blur or an entrance
    // animation would otherwise pin them inside it. Only the first one of each kind is drawn.
    var floats = [], seenF = {};
    blocks = blocks.filter(function (b) { if (!floating(b)) return true; if (!seenF[b.type]) { seenF[b.type] = 1; floats.push(b); } return false; });
    var corners = {};                // two floating buttons in one corner: the second sits above the first
    function floatHtml(b) {
      var inner = B[b.type](b, ctx); if (!inner) return '';
      var c = b.corner === 'left' ? 'left' : 'right', stack = corners[c] ? ' stack' : ''; corners[c] = 1;
      return '<div class="tp-float tp-b-' + b.type + ' ' + c + stack + '"' + (ctx.mode === 'preview' ? ' data-bid="' + esc(b.id) + '"' : '') + '>' + inner + '</div>';
    }
    var layout = t.layout || 'card', hero = [], rest = blocks;
    if (layout === 'split' || layout === 'sheet') { var i = 0; while (i < blocks.length && (blocks[i].type === 'logo' || blocks[i].type === 'heading')) i++; hero = blocks.slice(0, i); rest = blocks.slice(i); }
    var body;
    if (layout === 'split') body = '<div class="tp-wrap"><div class="tp-hero">' + hero.map(html).join('') + '</div><div class="tp-side"><div class="tp-card">' + rest.map(html).join('') + '</div></div></div>';
    else if (layout === 'sheet') body = '<div class="tp-hero">' + hero.map(html).join('') + '</div><div class="tp-card">' + rest.map(html).join('') + '</div>';
    else body = (layout === 'bands' ? '<div class="tp-bands"></div>' : '') + '<main class="tp-card">' + rest.map(html).join('') + '</main>';
    body += floats.map(floatHtml).join('');
    root.className = 'tp l-' + layout + (ctx.mode === 'preview' ? ' tp-pv' : '') + (CASE_SENSITIVE ? ' tp-cs' : '') + (body.indexOf('tp-float') >= 0 && layout !== 'split' ? ' tp-has-float' : '');
    root.innerHTML = body;

    if (ctx.kind === 'login' && ctx.settings.collect_device !== false && ctx.settings.device_notice !== '' && root.querySelector('.tp-vform')) {
      root.querySelector('.tp-vform').insertAdjacentHTML('beforeend', '<p class="tp-privacy">' + esc(ctx.settings.device_notice || 'We note basic details of your device to keep your voucher safe from misuse.') + '</p>');
    }
    wireBoxes(root); wireVoucher(root, cfg, ctx); wireCountdown(root, cfg, ctx); wireAds(root, ctx); wireTrial(root, ctx); wireReport(root, ctx); wireClock(root, ctx); wireMacHelp(root, ctx); wireCall(root, ctx); wireSos(root, blocks.concat(floats), ctx);
    if (ctx.mt && ctx.mt.error && ctx.mode === 'mikrotik') reportOffer(root, ctx.mt.username || '', ctx.mt.error, true);
    if (ctx.autoLogin && ctx.autoLogin.code && ctx.mode === 'hosted') autoLogin(root, ctx.autoLogin);
    if (ctx.kind === 'login') sendDevice(ctx, '');
    else { try { sessionStorage.removeItem('tp-mpw'); } catch (e) {} }    // logged in (or logged out): no kept password
    if (ctx.mode === 'preview') {
      root.addEventListener('click', function (e) {
        var el = e.target.closest('[data-bid]'); if (!el) return;
        if (e.target.closest('input,button,label')) return;
        e.preventDefault(); parent.postMessage({ tp: 'select', id: el.getAttribute('data-bid') }, '*');
      });
    }
  }


  /* ---------- phone clock check ----------
   * A phone with the wrong time has trouble signing in: secure (https) pages and the phone's own
   * "is there internet?" test fail when the date is off, and apps refuse to work. The page compares the
   * phone's clock with TapTap's (ctx.clock.url, half the round trip added) and, when TapTap cannot be
   * reached (a router page before sign-in, or a date so wrong that https fails), with the moment the page
   * was built (ctx.clock.built): a phone dated before that is certainly wrong. It then explains the fix in
   * plain words — on Android a button opens Date & time settings — and checks again when the customer
   * comes back. Sign-in itself still works (the router login is plain http); with a wrong date the phone
   * lands on the router's own page afterwards instead of a secure site that would not open.
   */
  function dstOf(cfg, ctx) {
    if (ctx.clockState && ctx.clockState.level === 'date') return '';   // the router's own (http) page opens instead
    return (cfg.settings && cfg.settings.redirect_url) || (ctx.mt && ctx.mt.linkOrig) || '';
  }
  var MIN = 60000, HOUR = 60 * MIN, DAY = 24 * HOUR;
  function span(ms) {
    ms = Math.abs(ms); var d = Math.floor(ms / DAY), hh = Math.floor(ms % DAY / HOUR), mm = Math.round(ms % HOUR / MIN);
    if (mm === 60) { hh++; mm = 0; }
    if (d >= 365) { var y = Math.round(d / 365.25 * 10) / 10; return y + (y === 1 ? ' year' : ' years'); }
    if (ms >= 2 * DAY) return Math.round(ms / DAY) + ' days';
    return [d ? d + ' day' : '', hh ? hh + ' h' : '', mm && !d ? mm + ' min' : ''].filter(Boolean).join(' ') || 'a moment';
  }
  function two(n) { return (n < 10 ? '0' : '') + n; }
  var MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' '), DAYS = 'Sun Mon Tue Wed Thu Fri Sat'.split(' ');
  // Show a moment as the business's local time (tz = its UTC offset in minutes), whatever the phone's zone is.
  function at(ms, tz) { var d = new Date(ms + tz * MIN); return { hm: two(d.getUTCHours()) + ':' + two(d.getUTCMinutes()), sec: two(d.getUTCSeconds()),
    day: DAYS[d.getUTCDay()] + ' ' + d.getUTCDate() + ' ' + MONTHS[d.getUTCMonth()] + ' ' + d.getUTCFullYear() }; }
  function phoneKind() { var u = navigator.userAgent || ''; if (/android/i.test(u)) return 'android';
    if (/iphone|ipad|ipod/i.test(u) || (/macintosh/i.test(u) && 'ontouchend' in document)) return 'ios'; return 'other'; }
  function gmt(min) { if (!min) return 'GMT'; var s = min > 0 ? '+' : '-', a = Math.abs(min); return 'GMT' + s + Math.floor(a / 60) + (a % 60 ? ':' + two(a % 60) : ''); }

  function measureClock(c, done) {
    // done(offset in ms: phone − real, source) — source 'server' (exact) or 'built' (only "at least this far behind").
    var settled = false, finish = function (off, src) { if (!settled) { settled = true; done(off, src); } };
    var fallback = function () {
      if (c.server && c.loadedAt) { finish(c.loadedAt - c.server, 'page'); return; }
      if (c.built && Date.now() < c.built - 10 * MIN) { finish(Date.now() - c.built, 'built'); return; }
      if (c.built && Date.now() > c.built + 400 * DAY) { finish(Date.now() - c.built, 'built'); return; }
      finish(null, '');
    };
    if (!c.url || !window.XMLHttpRequest) { fallback(); return; }
    var x = new XMLHttpRequest(), t0 = Date.now();
    try { x.open('GET', c.url + (c.url.indexOf('?') < 0 ? '?' : '&') + 't=' + t0, true); } catch (e) { fallback(); return; }
    x.timeout = 4500;
    x.onload = function () { var t1 = Date.now(), d = null; try { d = JSON.parse(x.responseText); } catch (e) {}
      if (d && d.now) finish((t0 + t1) / 2 - d.now, 'server'); else fallback(); };
    x.onerror = x.ontimeout = fallback;
    try { x.send(); } catch (e) { fallback(); }
  }

  function clockState(off, src, c) {
    var tz = +c.tz || 0, phoneTz = -new Date().getTimezoneOffset();
    if (off === null) return { level: 'unknown' };
    var a = Math.abs(off), st = { off: off, src: src, tz: tz, phoneTz: phoneTz };
    st.level = a <= 3 * MIN ? 'ok' : a <= HOUR ? 'minor' : a < DAY ? 'bad' : 'date';
    // Right time on the screen, wrong time zone: the phone is off by exactly the difference between the zones.
    st.zone = st.level !== 'ok' && src === 'server' && phoneTz !== tz && Math.abs(off - (tz - phoneTz) * MIN) <= 3 * MIN;
    st.summary = (src === 'built' ? 'at least ' : '') + span(off) + (off < 0 ? ' behind' : ' ahead') +
      (st.zone ? ' (time zone set to ' + gmt(phoneTz) + ', should be ' + gmt(tz) + ')' : '');
    return st;
  }

  function wireClock(root, ctx) {
    var c = ctx.clock; if (!c || ctx.mode === 'preview' || ctx.mode === 'thumb') return;
    if (c.server && !c.loadedAt) c.loadedAt = Date.now() - (window.performance && performance.now ? performance.now() : 0);
    var host = root.querySelector('.tp-card') || root, box = h('section', { 'class': 'tp-clk', role: 'status', 'aria-live': 'polite', hidden: '' });
    host.insertBefore(box, host.firstChild);
    var ticker = null, kind = phoneKind(), connected = ctx.kind !== 'login', wasBad = false;

    function show(st) {
      ctx.clockState = st; clearInterval(ticker);
      if (st.level === 'unknown') { box.hidden = true; return; }
      if (st.level === 'ok') {
        if (wasBad) { box.hidden = false; box.className = 'tp-clk good'; box.innerHTML = '<b>✓ Fixed — your phone’s time is right now.</b>' + (connected ? '' : ' Sign in below.'); setTimeout(function () { box.hidden = true; }, 6000); }
        else box.hidden = true;
        return;
      }
      wasBad = true; box.hidden = false;
      var place = c.place || 'here', zoneName = c.zone ? ' (' + esc(c.zone) + ')' : '';
      if (st.level === 'minor') {
        box.className = 'tp-clk minor';
        box.innerHTML = '<span class="tp-clk-i">⏰</span><div><b>Your phone’s clock is ' + esc(st.summary) + '.</b> If signing in or some apps act strangely, ' +
          'turn on <b>automatic date &amp; time</b>' + (st.zone ? ' and set the time zone to <b>' + gmt(st.tz) + zoneName + '</b>' : '') + '.</div>';
        return;
      }
      var real = function () { return Date.now() - st.off; };
      var known = st.src !== 'built';   // 'built': TapTap not reachable — only "this page is newer than your phone's date" is certain
      var steps = kind === 'android'
        ? '<a class="tp-clk-go" href="intent:#Intent;action=android.settings.DATE_SETTINGS;end">⚙️ Open Date &amp; time settings</a>' +
          '<ol><li>Turn on <b>Set time automatically</b> (or <b>Automatic date and time</b>).</li><li>Turn on <b>Set time zone automatically</b>' + (st.zone ? ' — or choose <b>' + gmt(st.tz) + zoneName + '</b>' : '') + '.</li></ol>' +
          '<small>No button? Settings → System (Samsung: General management) → Date &amp; time.</small>'
        : kind === 'ios'
        ? '<ol><li>Open <b>Settings</b> → <b>General</b> → <b>Date &amp; Time</b>.</li><li>Turn on <b>Set Automatically</b>' + (st.zone ? ' and choose the time zone <b>' + gmt(st.tz) + zoneName + '</b>' : '') + '.</li><li>Come back to this page.</li></ol>'
        : '<ol><li>Open your device’s <b>Date &amp; time</b> settings.</li><li>Turn on <b>automatic</b> date, time and time zone' + (st.zone ? ' (' + gmt(st.tz) + zoneName + ')' : '') + '.</li></ol>';
      var why = st.level === 'date'
        ? 'With the wrong date, secure websites and apps will not open — even after you sign in.'
        : 'A wrong time can stop the sign-in page and some apps from working.';
      var auto = connected
        ? '<p class="tp-clk-note">You are online now, so <b>automatic time</b> can correct your phone by itself.</p>'
        : '<p class="tp-clk-note">Automatic time needs internet: <b>sign in first</b>, then turn it on — your phone corrects itself.' +
          (known ? ' Or set it by hand to the real time above.' : ' Or set today’s date and time by hand.') + '</p>';
      box.className = 'tp-clk ' + st.level;
      box.innerHTML =
        '<div class="tp-clk-h"><span class="tp-clk-i">⏰</span><div><b>' + (st.zone ? 'Your phone’s time zone is wrong' : st.level === 'date' ? 'Your phone’s date is wrong' : 'Your phone’s time is wrong') + '</b>' +
        '<small>' + esc(why) + '</small></div></div>' +
        '<div class="tp-clk-cmp"><div class="ph"><small>Your phone</small><b data-ph></b><em data-phd></em></div>' +
        '<div class="vs">' + (st.off < 0 ? '◀' : '▶') + '<small>' + (known ? '' : 'at least<br>') + esc(span(st.off)) + '<br>' + (st.off < 0 ? 'behind' : 'ahead') + '</small></div>' +
        (known ? '<div class="ok"><small>Real time ' + esc(place) + '</small><b data-rl></b><em data-rld></em></div></div>'
               : '<div class="ok"><small>This page was made</small><b>' + esc(at(c.built, st.tz).day.replace(/^\w+ /, '')) + '</b><em>so today is later than that</em></div></div>') +
        (st.zone ? '<p class="tp-clk-note">Your phone is set to <b>' + gmt(st.phoneTz) + '</b>; ' + esc(place) + ' is <b>' + gmt(st.tz) + zoneName + '</b>.</p>' : '') +
        steps + auto +
        '<div class="tp-clk-acts"><button type="button" data-recheck>I fixed it — check again</button>' + (connected ? '' : '<button type="button" class="ghost" data-later>Sign in anyway</button>') + '</div>';
      var ph = box.querySelector('[data-ph]'), phd = box.querySelector('[data-phd]'), rl = box.querySelector('[data-rl]'), rld = box.querySelector('[data-rld]');
      var tick = function () {
        var p = at(Date.now(), st.phoneTz);
        ph.innerHTML = esc(p.hm) + '<i>:' + p.sec + '</i>'; phd.textContent = p.day;
        if (!known) { phd.className = 'diff'; return; }
        var r = at(real(), st.tz);
        rl.innerHTML = esc(r.hm) + '<i>:' + r.sec + '</i>'; rld.textContent = r.day;
        phd.className = p.day !== r.day ? 'diff' : ''; ph.className = p.hm !== r.hm ? 'diff' : '';
      };
      tick(); ticker = setInterval(tick, 1000);
      box.querySelector('[data-recheck]').addEventListener('click', function () { this.textContent = 'Checking…'; run(); });
      var later = box.querySelector('[data-later]');
      if (later) later.addEventListener('click', function () {
        clearInterval(ticker); box.className = 'tp-clk minor';
        box.innerHTML = '<span class="tp-clk-i">⏰</span><div>Phone clock ' + esc(st.summary) + '. Remember to turn on <b>automatic time</b> after you sign in.</div>';
      });
      // Tell the report form, so staff see the cause straight away.
      var rp = root.querySelector('[data-report]'); if (rp && !rp.getAttribute('data-error')) rp.setAttribute('data-error', 'Phone clock ' + st.summary);
    }
    function run() { measureClock(c, function (off, src) { show(clockState(off, src, c)); }); }
    run();
    // Back from Settings: check again by itself.
    document.addEventListener('visibilitychange', function () { if (!document.hidden && wasBad) setTimeout(run, 600); });
  }

  /* ---------- random Wi-Fi address ("private MAC") help ----------
   * Phones hide their real Wi-Fi address behind a random one. The router then sees "a new phone" — the customer is
   * signed out, asked for the code again, and their voucher may say "already used on another device".
   * The router hands the page the phone's address (the mac variable): a random one has the "locally administered"
   * bit set (2nd hex digit 2, 6, A or E). When it is set, a friendly warning asks the customer to take the "mask" off;
   * a Help button always opens a step-by-step guide for THEIR phone (iPhone, Samsung, Tecno/Infinix/itel, Xiaomi,
   * Oppo/realme, Huawei/Honor, vivo, other Android): one big step at a time, a drawing of the screen with the thing
   * to tap highlighted, few words, and a "Read it to me" button for customers who don't read easily.
   * Settings (Portal Studio → Page): settings.mac_help = 'auto' (default: warn when detected, Help link always),
   * 'always' (also show the warning when it cannot be detected) or 'off'.
   */
  var MAC_CSS = '.tp-mh{margin:0 0 14px;border-radius:18px;padding:14px;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#3b1d63;background:linear-gradient(135deg,#f5efff,#fff);border:2px solid #c4b5fd;text-align:left;animation:tpClk .35s ease}' +
    '.tp-mh.good{background:#ecfdf5;border-color:#6ee7b7;color:#065f46}.tp-mh-h{display:flex;gap:12px;align-items:center}' +
    '.tp-mh-mask{font-size:38px;line-height:1;animation:tpMask 2.6s ease-in-out infinite}@keyframes tpMask{0%,70%,100%{transform:rotate(0)}78%{transform:rotate(-10deg) translateY(-2px)}86%{transform:rotate(8deg)}}' +
    '.tp-mh-h b{display:block;font-size:17px}.tp-mh-h small{display:block;opacity:.85;font-size:13.5px}' +
    '.tp-mh-acts{display:flex;gap:8px;margin-top:12px}.tp-mh-acts button{flex:1;border:0;border-radius:12px;padding:13px 10px;font:800 16px system-ui,sans-serif;cursor:pointer;background:#6d28d9;color:#fff}' +
    '.tp-mh-acts .ghost{flex:0 0 auto;background:rgba(0,0,0,.06);color:inherit;font-weight:700}' +
    '.tp-mh-link{display:block;text-align:center;width:100%;margin:10px 0 0;border:1px dashed #c4b5fd;background:#faf7ff;color:#5b21b6;border-radius:12px;padding:9px;font:700 13.5px system-ui,sans-serif;cursor:pointer}' +
    '.tp-mhx{position:fixed;inset:0;z-index:99999;background:rgba(15,10,30,.55);display:flex;align-items:flex-end;justify-content:center;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#1e1b2e}' +
    '.tp-mhx-s{background:#fff;width:100%;max-width:480px;max-height:94vh;overflow:auto;border-radius:24px 24px 0 0;padding:16px 16px 22px;animation:tpUp .3s ease}@keyframes tpUp{from{transform:translateY(40px);opacity:0}}' +
    '@media(min-width:560px){.tp-mhx{align-items:center}.tp-mhx-s{border-radius:24px}}' +
    '.tp-mhx-top{display:flex;align-items:center;gap:8px;margin-bottom:8px}.tp-mhx-top b{flex:1;font-size:17px}.tp-mhx-x{border:0;background:#f1f0f5;border-radius:50%;width:38px;height:38px;font-size:20px;cursor:pointer}' +
    '.tp-mhx-ph{display:flex;align-items:center;gap:8px;background:#f5f3ff;border-radius:14px;padding:8px 10px;font-size:14px}.tp-mhx-ph span{font-size:24px}.tp-mhx-ph em{font-style:normal;flex:1}.tp-mhx-ph button{border:0;background:#fff;border-radius:10px;padding:7px 10px;font-weight:700;color:#5b21b6;cursor:pointer}' +
    '.tp-mhx-brands{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px}.tp-mhx-brands button{border:2px solid #e9e5f5;background:#fff;border-radius:14px;padding:12px 8px;font:700 14px system-ui,sans-serif;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:4px}' +
    '.tp-mhx-brands button i{font-style:normal;font-size:26px}.tp-mhx-brands button.on{border-color:#6d28d9;background:#f5f3ff}' +
    '.tp-mhx-dots{display:flex;gap:6px;justify-content:center;margin:12px 0 8px}.tp-mhx-dots i{width:9px;height:9px;border-radius:50%;background:#ddd6fe}.tp-mhx-dots i.on{background:#6d28d9;width:24px;border-radius:9px}' +
    '.tp-mhx-step{display:flex;gap:12px;align-items:flex-start}.tp-mhx-n{flex:0 0 46px;height:46px;border-radius:50%;background:#6d28d9;color:#fff;display:grid;place-items:center;font:900 22px system-ui,sans-serif}' +
    '.tp-mhx-step p{margin:4px 0 0;font-size:17px}.tp-mhx-step p b{background:#fef08a;padding:0 3px;border-radius:4px}.tp-mhx-step .ic{font-size:22px;margin-right:4px}' +
    '.tp-mhx-scr{margin:14px auto 4px;max-width:280px;border:3px solid #1e1b2e;border-radius:26px;padding:12px 10px 16px;background:#f7f7fa;box-shadow:0 10px 24px rgba(0,0,0,.12)}' +
    '.tp-mhx-scr h6{margin:0 0 8px;font:800 15px system-ui,sans-serif;text-align:center}.tp-mhx-row{display:flex;align-items:center;gap:8px;background:#fff;border-radius:10px;padding:10px;margin:5px 0;font-size:14px;border:2px solid transparent}' +
    '.tp-mhx-row span{flex:1}.tp-mhx-row.hl{border-color:#f59e0b;background:#fffbeb;box-shadow:0 0 0 4px rgba(245,158,11,.25);animation:tpHl 1.4s ease-in-out infinite}@keyframes tpHl{50%{box-shadow:0 0 0 8px rgba(245,158,11,.12)}}' +
    '.tp-mhx-row .tg{width:38px;height:22px;border-radius:11px;background:#d1d5db;position:relative}.tp-mhx-row .tg:after{content:"";position:absolute;left:3px;top:3px;width:16px;height:16px;border-radius:50%;background:#fff}' +
    '.tp-mhx-row .tg.on{background:#22c55e}.tp-mhx-row .tg.on:after{left:19px}.tp-mhx-row .rd{width:18px;height:18px;border-radius:50%;border:2px solid #9ca3af}.tp-mhx-row .rd.on{border:6px solid #2563eb}' +
    '.tp-mhx-row .fing{font-size:20px;animation:tpTap 1.2s ease-in-out infinite}@keyframes tpTap{50%{transform:translate(-3px,-3px) scale(.9)}}' +
    '.tp-mhx-go{display:block;text-align:center;margin:12px 0 0;padding:13px;border-radius:14px;background:#0f172a;color:#fff!important;font-weight:800;text-decoration:none}' +
    '.tp-mhx-nav{display:flex;gap:8px;margin-top:14px}.tp-mhx-nav button{flex:1;border:0;border-radius:14px;padding:14px;font:800 17px system-ui,sans-serif;cursor:pointer;background:#6d28d9;color:#fff}' +
    '.tp-mhx-nav .ghost{background:#f1f0f5;color:#1e1b2e}.tp-mhx-say{border:0;background:#fef3c7;color:#92400e;border-radius:12px;padding:9px 12px;font:800 14px system-ui,sans-serif;cursor:pointer;margin-top:10px;width:100%}' +
    '.tp-mhx-say.on{background:#f59e0b;color:#fff}.tp-mhx-why{font-size:14px;background:#faf7ff;border-radius:14px;padding:10px 12px;margin:10px 0 0;color:#4c1d95}' +
    '.tp-mhx-help{margin-top:12px;text-align:center;font-size:14px}.tp-mhx-help a{color:#5b21b6;font-weight:800}';

  function macRandom(mac) {
    if (!mac || mac.charAt(0) === '$') return null;
    var m = /^([0-9a-f]{2})[:\-]?/i.exec(String(mac).replace(/^\s+/, ''));
    return m ? (parseInt(m[1], 16) & 2) === 2 : null;
  }

  function phoneGuess() {
    var u = navigator.userAgent || '', v;
    if (/iphone|ipad|ipod/i.test(u) || (/macintosh/i.test(u) && 'ontouchend' in document)) {
      v = /OS (\d+)[_.]/.exec(u); return { key: 'ios', ver: v ? +v[1] : 0, label: 'iPhone' + (v ? ' (iOS ' + v[1] + ')' : '') };
    }
    if (!/android/i.test(u)) return { key: '', ver: 0, label: '' };
    v = /Android (\d+)/i.exec(u); var ver = v ? +v[1] : 0, tail = ver ? ' (Android ' + ver + ')' : '';
    var rules = [['samsung', /SM-|SAMSUNG|Galaxy/i, 'Samsung'], ['transsion', /TECNO|Infinix|\bitel\b/i, 'Tecno / Infinix / itel'],
      ['xiaomi', /Redmi|POCO|Xiaomi|MIUI|HyperOS/i, 'Xiaomi / Redmi'], ['oppo', /OPPO|CPH\d{4}|realme|RMX\d{4}/i, 'Oppo / realme'],
      ['huawei', /HUAWEI|HONOR/i, 'Huawei / Honor'], ['vivo', /\bvivo\b/i, 'vivo']];
    for (var i = 0; i < rules.length; i++) if (rules[i][1].test(u)) return { key: rules[i][0], ver: ver, label: rules[i][2] + tail };
    return { key: 'android', ver: ver, label: 'Android phone' + tail, unsure: true };
  }

  var MH_BRANDS = [['ios', '🍏', 'iPhone'], ['samsung', '📱', 'Samsung'], ['transsion', '📱', 'Tecno · Infinix · itel'], ['xiaomi', '📱', 'Xiaomi · Redmi'],
    ['oppo', '📱', 'Oppo · realme'], ['huawei', '📱', 'Huawei · Honor'], ['vivo', '📱', 'vivo'], ['android', '🤖', 'Other Android']];

  // One screen drawing: title + rows [label, right-hand thing, highlighted?]. Right: '>' chevron, 'i' info,
  // 'gear', 'off' / 'on' switch, 'radio' / 'radio-on', 'tap' (a finger), or plain text.
  function mhScreen(title, rows) {
    var right = function (r) {
      return r === '>' ? '<b style="color:#9ca3af">›</b>' : r === 'i' ? '<b style="color:#2563eb;font-size:18px">ⓘ</b>' : r === 'gear' ? '<span style="font-size:18px">⚙️</span>'
        : r === 'off' ? '<i class="tg"></i>' : r === 'on' ? '<i class="tg on"></i>' : r === 'radio' ? '<i class="rd"></i>' : r === 'radio-on' ? '<i class="rd on"></i>'
        : r ? '<small style="color:#6b7280">' + esc(r) + '</small>' : '';
    };
    return '<div class="tp-mhx-scr" aria-hidden="true"><h6>' + esc(title) + '</h6>' + rows.map(function (r) {
      return '<div class="tp-mhx-row' + (r[2] ? ' hl' : '') + '"><span>' + esc(r[0]) + '</span>' + right(r[1]) + (r[2] ? '<span class="fing">👆</span>' : '') + '</div>';
    }).join('') + '</div>';
  }

  function mhGuide(key, ver, ssid) {
    var W = ssid || 'our Wi-Fi';
    var droid = function (a) {   // the usual Android shape: Settings → Wi-Fi → the network → Privacy → device MAC
      return [
        { icon: '⚙️', say: 'Open Settings, then Wi-Fi.', text: 'Open <b>Settings</b> ⚙️, then <b>' + esc(a.wifi || 'Wi-Fi') + '</b>.', scr: mhScreen('Settings', a.s1 || [['📶 ' + (a.wifi || 'Wi-Fi'), '>', 1], ['🔵 Bluetooth', '>'], ['🔋 Battery', '>']]), wifiBtn: 1 },
        { icon: '📶', say: 'Find ' + W + '. Tap ' + a.tapSay + ' next to it.', text: 'Find <b>' + esc(W) + '</b>. Tap ' + a.tap + ' next to it.', scr: mhScreen(a.wifi || 'Wi-Fi', [['✓ ' + W, a.tapIcon, 1], ['Other network', '']]) },
        { icon: '🔒', say: a.privSay, text: a.priv, scr: mhScreen(W, a.s3) },
        { icon: '✅', say: 'Choose ' + a.choiceSay + '.', text: 'Choose <b>' + esc(a.choice) + '</b>.', scr: mhScreen(a.s4t || 'Privacy', a.s4) },
        { icon: '🔁', say: 'Your phone reconnects by itself. Come back to this page and press: I did it, check.', text: 'Your phone reconnects by itself. Come back here and press <b>I did it — check</b>.', scr: '' }
      ];
    };
    var std = { wifi: 'Wi-Fi', tap: 'the ⚙️', tapSay: 'the gear', tapIcon: 'gear', priv: 'Tap <b>Privacy</b>.', privSay: 'Tap Privacy.',
      s3: [['Signal', 'Strong'], ['🔒 Privacy', 'Random MAC', 1], ['Advanced', '>']], choice: 'Use device MAC', choiceSay: 'Use device MAC',
      s4: [['Use randomised MAC', 'radio'], ['Use device MAC', 'radio-on', 1]] };
    var g = {
      ios: [
        { icon: '⚙️', say: 'Open Settings. Tap Wi-Fi.', text: 'Open <b>Settings</b> ⚙️ and tap <b>Wi-Fi</b>.', scr: mhScreen('Settings', [['✈️ Airplane Mode', 'off'], ['📶 Wi-Fi', '>', 1], ['🔵 Bluetooth', '>']]) },
        { icon: 'ⓘ', say: 'Tap the blue i next to ' + W + '.', text: 'Tap the blue <b>ⓘ</b> next to <b>' + esc(W) + '</b>.', scr: mhScreen('Wi-Fi', [['✓ ' + W, 'i', 1], ['Other network', 'i']]) },
        ver >= 18
          ? { icon: '🔒', say: 'Tap Private Wi-Fi Address and choose Off.', text: 'Tap <b>Private Wi-Fi Address</b> and choose <b>Off</b>.', scr: mhScreen('Private Wi-Fi Address', [['Off', 'radio-on', 1], ['Fixed', 'radio'], ['Rotating', 'radio']]) }
          : { icon: '🔒', say: 'Turn off Private Wi-Fi Address. The switch becomes grey.', text: 'Turn <b>off</b> <b>Private Wi-Fi Address</b> (the switch turns grey).', scr: mhScreen(W, [['Auto-Join', 'on'], ['Private Wi-Fi Address', 'off', 1], ['Limit IP Address Tracking', 'on']]) },
        { icon: '🔁', say: 'If asked, tap Rejoin. Then come back to this page and press: I did it, check.', text: 'If asked, tap <b>Rejoin</b>. Then come back here and press <b>I did it — check</b>.', scr: mhScreen(W, [['Rejoin', '', 1], ['Cancel', '']]) }
      ],
      samsung: droid({ wifi: 'Connections', s1: [['📶 Connections', '>', 1], ['🔊 Sounds and vibration', '>'], ['🔔 Notifications', '>']],
        tap: '<b>Wi-Fi</b>, then the ⚙️', tapSay: 'Wi-Fi, then the gear', tapIcon: 'gear', priv: 'Tap <b>View more</b>, then <b>MAC address type</b>.',
        privSay: 'Tap View more. Then tap MAC address type.', s3: [['View more', '>'], ['MAC address type', 'Randomised MAC', 1]],
        choice: 'Phone MAC', choiceSay: 'Phone MAC', s4t: 'MAC address type', s4: [['Randomised MAC', 'radio'], ['Phone MAC', 'radio-on', 1]] }),
      transsion: droid({ wifi: 'Wi-Fi', tap: 'the network (or its ⚙️ / ›)', tapSay: 'the network', tapIcon: '>',
        priv: 'Tap <b>Privacy</b> (some phones: <b>MAC address type</b>).', privSay: 'Tap Privacy.', s3: std.s3, choice: 'Use device MAC', choiceSay: 'Use device MAC', s4: std.s4 }),
      xiaomi: droid({ wifi: 'Wi-Fi', tap: 'the network or its <b>›</b>', tapSay: 'the network', tapIcon: '>', priv: 'Scroll down. Tap <b>Privacy</b>.', privSay: 'Scroll down and tap Privacy.',
        s3: [['IP settings', 'DHCP'], ['🔒 Privacy', 'Random MAC', 1]], choice: 'Use device MAC', choiceSay: 'Use device MAC', s4: std.s4 }),
      oppo: droid({ wifi: 'Wi-Fi', tap: 'the <b>ⓘ</b>', tapSay: 'the i', tapIcon: 'i',
        priv: 'Tap <b>Privacy</b> — or turn off <b>Random MAC address</b>.', privSay: 'Tap Privacy, or turn off Random MAC address.',
        s3: [['Random MAC address', 'on', 1], ['Auto-connect', 'on']], choice: 'Use device MAC', choiceSay: 'Use device MAC, or make the switch grey', s4: std.s4 }),
      huawei: droid({ wifi: 'Wi-Fi', tap: '<b>and hold</b> the network, then <b>Modify network</b>', tapSay: 'and hold the network, then Modify network', tapIcon: '',
        priv: 'Tap <b>Show advanced options</b>, then <b>Privacy</b> (or <b>MAC address type</b>).', privSay: 'Tap Show advanced options, then Privacy.',
        s3: [['Show advanced options', 'on'], ['Privacy', 'Random MAC', 1]], choice: 'Device MAC', choiceSay: 'Device MAC', s4: [['Random MAC', 'radio'], ['Device MAC', 'radio-on', 1]] }),
      vivo: droid({ wifi: 'Wi-Fi', tap: 'the <b>ⓘ</b> or <b>!</b>', tapSay: 'the i', tapIcon: 'i', priv: 'Tap <b>Privacy</b> (or <b>Random MAC address</b>).', privSay: 'Tap Privacy.',
        s3: std.s3, choice: 'Use device MAC', choiceSay: 'Use device MAC', s4: std.s4 }),
      android: droid({ wifi: 'Network & internet', s1: [['📶 Network & internet', '>', 1], ['📱 Connected devices', '>'], ['🔋 Battery', '>']],
        tap: '<b>Internet</b> or <b>Wi-Fi</b>, then the ⚙️ next to it', tapSay: 'Internet or Wi-Fi, then the gear', tapIcon: 'gear',
        priv: std.priv, privSay: std.privSay, s3: std.s3, choice: 'Use device MAC', choiceSay: 'Use device MAC', s4: std.s4 })
    };
    return g[key] || g.android;
  }

  function wireMacHelp(root, ctx) {
    var mode = (ctx.settings && ctx.settings.mac_help) || 'auto';
    if (mode === 'off' || ctx.mode === 'thumb') return;
    var rand = macRandom(ctx.mt && ctx.mt.mac), store = null, ssid = (ctx.business && ctx.business.ssid) || '';
    try { store = window.localStorage; } catch (e) { store = null; }
    var get = function (k) { try { return store && store.getItem(k); } catch (e) { return null; } };
    var put = function (k, v) { try { if (store) { if (v) store.setItem(k, v); else store.removeItem(k); } } catch (e) {} };
    var host = root.querySelector('.tp-card') || root, login = ctx.kind === 'login';
    if (rand === false && get('tp-mac-rand')) {          // they had a mask before and took it off
      put('tp-mac-rand', ''); put('tp-mac-chk', '');
      var ok = h('section', { 'class': 'tp-mh good', role: 'status' }, '<div class="tp-mh-h"><span class="tp-mh-mask">😃</span><div><b>Mask off — well done!</b><small>Your phone now shows its real Wi-Fi address, so you stay connected.' + (login ? ' Type your code below.' : '') + '</small></div></div>');
      host.insertBefore(ok, host.firstChild); setTimeout(function () { ok.hidden = true; }, 9000);
    }
    var showWarn = rand === true || (mode === 'always' && rand === null && login) || (ctx.mode === 'preview' && mode === 'always');
    if (rand === true) {
      put('tp-mac-rand', '1');
      var rp = root.querySelector('[data-report]'); if (rp && !rp.getAttribute('data-error')) rp.setAttribute('data-error', 'Phone uses a random (private) Wi-Fi address');
    }
    if (showWarn && (login || rand === true)) {
      var again = rand === true && get('tp-mac-chk');
      var box = h('section', { 'class': 'tp-mh', role: 'alert' },
        '<div class="tp-mh-h"><span class="tp-mh-mask">🎭</span><div><b>' + (again ? 'Your phone is still wearing a mask' : 'Your phone is wearing a mask') + '</b>' +
        '<small>' + (again ? 'Check you changed it for <b>' + esc(ssid || 'our Wi-Fi') + '</b>, not another network.' :
          'It hides its real Wi-Fi name, so our Wi-Fi forgets you: you get signed out and your code may say “already used”. Take the mask off — 1 minute.') + '</small></div></div>' +
        '<div class="tp-mh-acts"><button type="button" data-mh-open>🙋 Show me how</button>' + (login ? '<button type="button" class="ghost" data-mh-later>Later</button>' : '') + '</div>');
      // the clock warning, if any, stays first
      var clk = host.querySelector('.tp-clk');
      host.insertBefore(box, clk ? clk.nextSibling : host.firstChild);
      box.querySelector('[data-mh-open]').addEventListener('click', function () { openMacHelp(ctx, rand); });
      var later = box.querySelector('[data-mh-later]'); if (later) later.addEventListener('click', function () { box.hidden = true; });
    }
    if (login) {
      var form = root.querySelector('.tp-vform'), link = h('button', { type: 'button', 'class': 'tp-mh-link' },
        '🎭 Keeps signing you out? <u>Turn off “random Wi-Fi address”</u>');
      link.addEventListener('click', function () { openMacHelp(ctx, rand); });
      if (form) form.parentNode.insertBefore(link, form.nextSibling); else host.appendChild(link);
    }
  }

  function openMacHelp(ctx, rand) {
    var old = document.querySelector('.tp-mhx'); if (old) old.parentNode.removeChild(old);
    var ph = phoneGuess(), key = ph.key || '', step = 0, ssid = (ctx.business && ctx.business.ssid) || '', speaking = false;
    var canSpeak = !!(window.speechSynthesis && window.SpeechSynthesisUtterance);
    var wrap = h('div', { 'class': 'tp-mhx', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Turn off random Wi-Fi address' }), sheet = h('div', { 'class': 'tp-mhx-s' });
    wrap.appendChild(sheet); document.body.appendChild(wrap);
    var stopTalk = function () { if (canSpeak) try { window.speechSynthesis.cancel(); } catch (e) {} };
    var close = function () { stopTalk(); if (wrap.parentNode) wrap.parentNode.removeChild(wrap); };
    wrap.addEventListener('click', function (e) { if (e.target === wrap) close(); });
    var talk = function (text) {
      if (!canSpeak) return; stopTalk();
      try { var u = new SpeechSynthesisUtterance(text); u.rate = 0.9; u.lang = 'en'; window.speechSynthesis.speak(u); } catch (e) {}
    };
    function brands() {
      return '<p style="margin:6px 0 0;font-weight:700">Which phone do you have?</p><div class="tp-mhx-brands">' + MH_BRANDS.map(function (b) {
        return '<button type="button" data-brand="' + b[0] + '" class="' + (b[0] === key ? 'on' : '') + '"><i>' + b[1] + '</i>' + esc(b[2]) + '</button>';
      }).join('') + '</div>';
    }
    function draw() {
      var top = '<div class="tp-mhx-top"><b>🎭 Take the mask off</b><button type="button" class="tp-mhx-x" aria-label="Close">×</button></div>';
      if (!key) {
        sheet.innerHTML = top + '<div class="tp-mhx-why">Your phone uses a <b>random Wi-Fi address</b> (a “mask”). Our Wi-Fi then thinks you are a new phone each time. Let’s switch it off.</div>' + brands();
      } else {
        var steps = mhGuide(key, ph.ver, ssid), s = steps[step], last = step === steps.length - 1;
        var nameOf = (MH_BRANDS.filter(function (b) { return b[0] === key; })[0] || ['', '', 'Android'])[2];
        sheet.innerHTML = top +
          '<div class="tp-mhx-ph"><span>' + (key === 'ios' ? '🍏' : '📱') + '</span><em>' + (ph.key === key ? 'Your phone: <b>' + esc(ph.label) + '</b>' : 'Steps for <b>' + esc(nameOf) + '</b>') + '</em><button type="button" data-change>Not my phone?</button></div>' +
          (step === 0 ? '<div class="tp-mhx-why">Why? Your phone hides its real Wi-Fi name. Our Wi-Fi then forgets you and asks for your code again. This is safe to change, and only for <b>' + esc(ssid || 'our Wi-Fi') + '</b>.</div>' : '') +
          '<div class="tp-mhx-dots">' + steps.map(function (x, i) { return '<i class="' + (i === step ? 'on' : '') + '"></i>'; }).join('') + '</div>' +
          '<div class="tp-mhx-step"><div class="tp-mhx-n">' + (step + 1) + '</div><div><p><span class="ic">' + s.icon + '</span>' + s.text + '</p></div></div>' + s.scr +
          (s.wifiBtn && key !== 'ios' ? '<a class="tp-mhx-go" href="intent:#Intent;action=android.settings.WIFI_SETTINGS;end">📶 Open Wi-Fi settings for me</a>' : '') +
          (canSpeak ? '<button type="button" class="tp-mhx-say' + (speaking ? ' on' : '') + '" data-say>' + (speaking ? '🔊 Reading aloud — tap to stop' : '🔊 Read it to me') + '</button>' : '') +
          '<div class="tp-mhx-nav">' + (step ? '<button type="button" class="ghost" data-prev>◀ Back</button>' : '') +
          (last ? '<button type="button" data-check>✅ I did it — check</button>' : '<button type="button" data-next>Next ▶</button>') + '</div>' +
          ((ctx.business && ctx.business.phone) ? '<div class="tp-mhx-help">Stuck? Ask us: <a href="tel:' + esc(ctx.business.phone) + '">📞 ' + esc(ctx.business.phone) + '</a></div>' : '');
        if (speaking) talk('Step ' + (step + 1) + '. ' + s.say);
      }
      sheet.querySelector('.tp-mhx-x').onclick = close;
      [].forEach.call(sheet.querySelectorAll('[data-brand]'), function (b) { b.onclick = function () { key = b.getAttribute('data-brand'); step = 0; draw(); }; });
      var q = function (sel, fn) { var e = sheet.querySelector(sel); if (e) e.onclick = fn; };
      q('[data-change]', function () { key = ''; stopTalk(); draw(); });
      q('[data-next]', function () { step++; draw(); });
      q('[data-prev]', function () { step--; draw(); });
      q('[data-say]', function () { speaking = !speaking; if (!speaking) stopTalk(); draw(); });
      q('[data-check]', function () {
        stopTalk();
        if (ctx.mode === 'mikrotik') { try { localStorage.setItem('tp-mac-chk', '1'); } catch (e) {} location.reload(); return; }
        close();
      });
    }
    draw();
  }

  function reportOffer(root, code, error, quiet) {
    var r = root.querySelector('[data-report]'); if (!r) return;
    r.setAttribute('data-error', String(error || '').slice(0, 300));
    var c = r.querySelector('[name=rp_code]'); if (c && code && !c.value) c.value = code;
    if (!quiet) { r.querySelector('.tp-rp-form').hidden = false; r.querySelector('.tp-rp-open').textContent = 'Send this voucher to our staff'; }
  }
  function wireReport(root, ctx) {
    var r = root.querySelector('[data-report]'); if (!r) return;
    var form = r.querySelector('.tp-rp-form'), out = r.querySelector('.tp-rp-out');
    r.querySelector('.tp-rp-open').addEventListener('click', function () {
      form.hidden = !form.hidden;
      var c = form.querySelector('[name=rp_code]'), typed = root.querySelector('.tp-vform [name=code]');
      if (c && !c.value && typed && typed.value) c.value = normalize(typed.value);
    });
    r.querySelector('.tp-rp-send').addEventListener('click', function () {
      var get = function (n) { var e = form.querySelector('[name=' + n + ']'); return e ? String(e.value || '').trim() : ''; };
      var say2 = function (k, t) { out.innerHTML = '<div class="tp-msg ' + k + '">' + t + '</div>'; };
      if (!get('rp_code')) { say2('err', 'Type the voucher code.'); return; }
      if (!get('rp_phone')) { say2('err', 'Add a phone number so our staff can reach you.'); return; }
      if (ctx.mode === 'preview' || ctx.mode === 'thumb') { say2('ok', 'Preview: this goes to TapTap → Customer reports, with what TapTap finds about the voucher.'); return; }
      var btn = this; btn.disabled = true;
      var xhr = new XMLHttpRequest(); xhr.open('POST', ctx.reportUrl, true); xhr.setRequestHeader('Content-Type', 'text/plain');   // no CORS pre-check from the router page
      xhr.onload = function () {
        btn.disabled = false; var d = {}; try { d = JSON.parse(xhr.responseText); } catch (e) {}
        if (!d.ok) { say2('err', esc(d.message || 'Could not send. Try again in a moment.')); return; }
        say2('ok', '<b>Sent to our staff ✓</b><br>' + (d.title ? 'We see: ' + esc(d.title) + '. ' : '') + esc(d.message || '') + ' We will contact you.');
      };
      xhr.onerror = function () { btn.disabled = false; say2('err', 'Could not reach our server. Check you are connected to the Wi-Fi.'); };
      xhr.send(JSON.stringify({ code: get('rp_code'), name: get('rp_name'), phone: get('rp_phone'), message: get('rp_msg'),
                                error: r.getAttribute('data-error') || '', mac: (ctx.mt && ctx.mt.mac) || '',
                                clock: (ctx.clockState && ctx.clockState.level !== 'ok') ? ctx.clockState.summary : '' }));
    });
  }
  // Opened from a voucher QR / "Quick login" link: fill the code in and sign in straight away.
  function autoLogin(root, a) {
    var form = root.querySelector('.tp-vform'); if (!form) return;
    if (a.member) {
      var tab = form.querySelector('[data-tab=member]'); if (tab) tab.click();
      var u = form.querySelector('[name=m_user]'), p = form.querySelector('[name=m_pass]'); if (u) u.value = a.code; if (p) p.value = a.password || '';
    } else {
      var i = form.querySelector('[name=code]'); if (i) { i.value = a.code; i.dispatchEvent(new Event('input', { bubbles: true })); }
    }
    var terms = root.querySelector('.tp-terms-cb[data-req]'); if (terms && !terms.checked) return;   // the customer must tick it themselves
    setTimeout(function () { if (form.requestSubmit) form.requestSubmit(); else form.dispatchEvent(new Event('submit', { cancelable: true })); }, 350);
  }

  function select(root, id) { [].forEach.call(root.querySelectorAll('[data-bid]'), function (e) { e.classList.toggle('sel', e.getAttribute('data-bid') === id); }); }

  global.TapPortal = { render: render, select: select, md5: md5, dur: dur, parseQr: parseVoucherQr };
})(window);
