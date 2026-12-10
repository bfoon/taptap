"""GPS helper for EasyHotSpot's "Print near you".

A phone only shares its GPS position with a SECURE page.  The customer portal on an EasyHotSpot box is a plain
http page on the hotspot, so its "Use my GPS" button comes here (https), the phone asks its owner once, and the
customer is sent straight back to the box with ``#gps=<lat>,<lng>,<accuracy m>``.  The position is in the URL
fragment: it never reaches TapTap (fragments are not sent to servers) and nothing is stored.

``back`` may only point to a private address — a box on the customer's own Wi-Fi — so this page can't be used to
send people anywhere else.
"""
import ipaddress
from urllib.parse import urlsplit

from django.http import HttpResponse, HttpResponseBadRequest
from django.utils.html import escape
from django.views.decorators.http import require_GET

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Find printers near you</title><style>body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f4f1ea;color:#1b1f1c;display:grid;place-items:center;min-height:100vh}
.c{background:#fff;border-radius:20px;padding:26px 22px;width:min(420px,92vw);text-align:center;box-shadow:0 8px 26px rgba(0,0,0,.08)}.i{font-size:44px}h1{font-size:1.2rem;margin:8px 0}
p{color:#6b6f68;margin:6px 0 16px}a,button{display:block;width:100%%;padding:14px;border:0;border-radius:14px;background:#1f4e79;color:#fff;font-size:1.05rem;font-weight:700;text-decoration:none;cursor:pointer;box-sizing:border-box}
a.alt{background:#fff;color:#1f4e79;border:2px solid #1f4e79;margin-top:10px}</style></head><body><div class="c"><div class="i">📍</div>
<h1 id="t">Finding printers near you…</h1><p id="m">Allow location when your phone asks. It is only used to sort the printers by distance and is not stored.</p>
<button id="go" hidden>Try again</button><a class="alt" id="skip" href="%(back)s">Continue without GPS</a></div>
<script>(function(){var back=%(back_js)s,t=document.getElementById("t"),m=document.getElementById("m"),go=document.getElementById("go");
function ask(){go.hidden=true;if(!navigator.geolocation){t.textContent="This phone can't share its location";return;}
navigator.geolocation.getCurrentPosition(function(p){location.replace(back+"#gps="+p.coords.latitude.toFixed(6)+","+p.coords.longitude.toFixed(6)+","+Math.round(p.coords.accuracy));},
function(e){t.textContent=e.code===1?"Location is switched off for this page":"Could not find your location";m.textContent=e.code===1?"You can still print: distances are then measured from the Wi-Fi spot.":"Go outside or near a window and try again.";go.hidden=false;},
{enableHighAccuracy:true,timeout:15000,maximumAge:20000});}go.onclick=ask;ask();})();</script></body></html>"""


def _private_http(url):
    try:
        u = urlsplit(url)
        if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.fragment:
            return False
        return ipaddress.ip_address(u.hostname).is_private
    except ValueError:
        return False


@require_GET
def gps_helper(request):
    back = request.GET.get('back', '')[:300]
    if not _private_http(back):
        return HttpResponseBadRequest('This page is opened from the Print button on a hotspot.')
    import json
    resp = HttpResponse(PAGE % {'back': escape(back), 'back_js': json.dumps(back).replace('<', '\\u003c')})
    resp['Cache-Control'] = 'no-store'
    resp['Referrer-Policy'] = 'no-referrer'
    return resp
