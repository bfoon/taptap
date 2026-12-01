"""What the router has for one voucher or member right now — the live badge on the voucher, member and card pages
(static/js/router-live.js polls it while a change is on its way; core/instant.py)."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET


@login_required
@require_GET
def voucher_live(request, pk):
    from . import instant
    business = getattr(request, 'tt_business', None) or request.user.business
    v = get_object_or_404(business.vouchers.select_related('router'), pk=pk)
    resp = JsonResponse(instant.state(v))
    resp['Cache-Control'] = 'no-store'
    return resp
