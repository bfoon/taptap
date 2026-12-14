"""Public "Buy Wi-Fi Online" storefront with verified mobile-money settlement.

Wave is built in, but stays OFF until server-side credentials and an explicit
ISO currency are configured. Other providers can be added as adapter classes
without changing the storefront or voucher-settlement logic.

Security rule: browser return/success URLs NEVER issue a voucher. Only a
provider adapter that verifies its webhook may call settle_provider_event().
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from functools import wraps
import hashlib
import hmac
import importlib
import json
import logging
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import PAYMENT_METHODS, Voucher, VoucherPlan, VoucherSale
from .models_collaboration_buy import OnlineStorefront, OnlineVoucherPurchase

logger = logging.getLogger("taptap.online_buy")
_INSTALLED = False

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _business(request):
    return getattr(request, "tt_business", None) or request.user.business


def _actual_owner(request, business=None):
    business = business or _business(request)
    return bool(
        business
        and request.user.is_authenticated
        and business.user_id == request.user.pk
        and not getattr(request, "tt_view_as", None)
    )


def _site_url(request=None):
    value = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    if value:
        return value
    return request.build_absolute_uri("/").rstrip("/") if request else ""


def _as_decimal(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Invalid payment amount.")


def _payment_method(provider_code):
    keys = {key for key, _ in PAYMENT_METHODS}
    return provider_code if provider_code in keys else "other"


class PaymentProvider:
    code = ""
    name = ""
    currencies = ()

    def configured_for(self, business):
        return False, "Provider is not configured."

    def create_checkout(self, purchase, request):
        raise NotImplementedError

    def verify_webhook(self, request):
        """Return normalized event:
        {reference, amount, currency, transaction_id, provider_session_id, paid, raw}
        """
        raise NotImplementedError


class WaveProvider(PaymentProvider):
    code = "wave"
    name = "Wave"

    # TapTap's own Wave Business account: Platform › Wave, else the TAPTAP_WAVE_* environment (core/wave_pay.py).
    @property
    def api_key(self):
        from .wave_pay import conf
        return conf()["api_key"]

    @property
    def request_signing_secret(self):
        from .wave_pay import conf
        return conf()["signing_secret"]

    @property
    def webhook_secret(self):
        from .wave_pay import conf
        return conf()["webhook_secret"]

    @property
    def iso_currency(self):
        # Deliberately explicit. Business.currency is a display symbol (e.g. D),
        # not an ISO-4217 code.
        from .wave_pay import conf
        return conf()["currency"]

    @property
    def restrict_payer(self):
        from .wave_pay import conf
        return conf()["restrict_payer"]

    @property
    def currencies(self):
        return (self.iso_currency,) if self.iso_currency else ()

    def configured_for(self, business):
        if not self.api_key:
            return False, "Wave API key is not configured."
        if not self.webhook_secret:
            return False, "Wave webhook signing secret is not configured."
        if not self.iso_currency:
            return (
                False,
                "Wave ISO currency is not configured. Confirm the currency enabled on your Wave Business API account first.",
            )
        return True, ""

    @staticmethod
    def _wave_signature(body, secret):
        ts = str(int(time.time()))
        digest = hmac.new(
            secret.encode("utf-8"),
            ts.encode("ascii") + body,
            hashlib.sha256,
        ).hexdigest()
        return f"t={ts},v1={digest}"

    def return_urls(self, purchase, request):
        """Where Wave sends the payer back after paying (success) or giving up (error)."""
        page = _site_url(request) + reverse("online_buy_order", args=[purchase.reference, purchase.access_token])
        return page, page + "?payment=error"

    def create_checkout(self, purchase, request):
        ok, reason = self.configured_for(purchase.business)
        if not ok:
            raise ValueError(reason)

        success_url, error_url = self.return_urls(purchase, request)
        body_obj = {
            "amount": format(purchase.amount, ".2f").rstrip("0").rstrip("."),
            "currency": purchase.currency,
            "client_reference": purchase.reference,
            "success_url": success_url,
            "error_url": error_url,
        }

        # Optional payer locking. Wave requires E.164 for this parameter.
        if getattr(self, "restrict_payer", False) and str(getattr(purchase, "customer_phone", "") or "").startswith("+"):
            body_obj["restrict_payer_mobile"] = purchase.customer_phone

        body = json.dumps(body_obj, separators=(",", ":")).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.request_signing_secret:
            headers["Wave-Signature"] = self._wave_signature(
                body,
                self.request_signing_secret,
            )

        req = Request(
            "https://api.wave.com/v1/checkout/sessions",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(req, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise ValueError(f"Wave checkout rejected the request: {detail or exc.code}")
        except (URLError, TimeoutError) as exc:
            raise ValueError(f"Wave checkout is temporarily unavailable: {exc}")
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"Wave returned an invalid checkout response: {exc}")

        launch = str(payload.get("wave_launch_url") or "").strip()
        session_id = str(payload.get("id") or "").strip()
        if not launch.startswith("https://") or not session_id:
            raise ValueError("Wave did not return a valid checkout session.")

        purchase.provider_session_id = session_id[:120]
        purchase.provider_payload = {
            "checkout_status": payload.get("checkout_status"),
            "payment_status": payload.get("payment_status"),
        }
        purchase.save(
            update_fields=[
                "provider_session_id",
                "provider_payload",
                "updated_at",
            ]
        )
        return launch

    def _verify_signature(self, raw, header):
        secret = self.webhook_secret
        if not secret or not header:
            return False

        timestamp = None
        signatures = []
        for part in str(header).split(","):
            part = part.strip()
            if part.startswith("t="):
                timestamp = part[2:]
            elif part.startswith("v1="):
                signatures.append(part[3:])

        if not timestamp or not signatures:
            return False
        try:
            ts = int(timestamp)
        except ValueError:
            return False

        now = int(time.time())
        # Wave recommends rejecting old signed webhook requests.
        if ts < now - 300 or ts > now + 30:
            return False

        expected = hmac.new(
            secret.encode("utf-8"),
            timestamp.encode("ascii") + raw,
            hashlib.sha256,
        ).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in signatures)

    def verify_webhook(self, request):
        raw = request.body
        signature = request.headers.get("Wave-Signature", "")
        if not self._verify_signature(raw, signature):
            raise PermissionError("Invalid Wave webhook signature.")

        try:
            event = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("Invalid Wave webhook JSON.")

        data = event.get("data") or {}
        event_type = str(event.get("type") or "")
        paid = (
            event_type == "checkout.session.completed"
            and str(data.get("payment_status") or "").lower() == "succeeded"
            and str(data.get("checkout_status") or "").lower() == "complete"
        )

        return {
            "reference": str(data.get("client_reference") or "").strip(),
            "amount": str(data.get("amount") or ""),
            "currency": str(data.get("currency") or "").strip().upper(),
            "transaction_id": str(data.get("transaction_id") or "")[:120],
            "provider_session_id": str(data.get("id") or "")[:120],
            "paid": paid,
            "raw": {
                "event_id": event.get("id"),
                "type": event_type,
                "checkout_status": data.get("checkout_status"),
                "payment_status": data.get("payment_status"),
                "last_payment_error": data.get("last_payment_error"),
            },
        }


def _custom_provider_classes():
    configured = getattr(settings, "TAPTAP_ONLINE_PAYMENT_ADAPTERS", []) or []
    out = []
    for dotted in configured:
        try:
            module, cls = str(dotted).rsplit(".", 1)
            obj = getattr(importlib.import_module(module), cls)()
            if getattr(obj, "code", "") and callable(getattr(obj, "create_checkout", None)):
                out.append(obj)
        except Exception:
            logger.exception("Could not load online payment adapter %s", dotted)
    return out


def all_providers():
    providers = [WaveProvider()]
    providers.extend(_custom_provider_classes())
    # First code wins; prevents a custom adapter accidentally shadowing Wave.
    result = {}
    for provider in providers:
        result.setdefault(provider.code, provider)
    return list(result.values())


def provider_by_code(code):
    code = str(code or "").strip().lower()
    return next((p for p in all_providers() if p.code == code), None)


def active_providers(business):
    rows = []
    for provider in all_providers():
        try:
            ok, reason = provider.configured_for(business)
            if ok and provider.code == "wave":
                # TapTap's own Wave account: the business must say where its money goes (core/wave_pay.py)
                from .wave_pay import can_take
                ok, reason = can_take(business)
        except Exception as exc:
            ok, reason = False, str(exc)
        rows.append(
            {
                "provider": provider,
                "code": provider.code,
                "name": provider.name or provider.code.title(),
                "active": bool(ok),
                "reason": reason,
                "currencies": list(getattr(provider, "currencies", ()) or ()),
            }
        )
    return rows


def _store_plans(store):
    qs = (
        store.business.plans
        .filter(active=True, price__gt=0)
        .exclude(name__startswith="*")
        .order_by("price", "name")
    )
    ids = [int(x) for x in (store.plan_ids or []) if str(x).isdigit()]
    if ids:
        qs = qs.filter(pk__in=ids)
    from .voucher_plan_lock import open_plans      # a plan the owner locked is not sold online
    return open_plans(qs)


def _new_voucher_code(business):
    from .voucher_codes import code_taken
    from .utils import portal_code_length

    try:
        length = max(4, min(12, int(portal_code_length(business))))
    except Exception:
        length = 8

    for _ in range(100):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))
        if not code_taken(code):
            return code
    raise RuntimeError("Could not allocate a unique voucher code.")


@transaction.atomic
def issue_paid_purchase(purchase):
    """Issue exactly one voucher and exactly one Finance sale."""
    row = (
        OnlineVoucherPurchase.objects
        .select_for_update(of=("self",))
        .select_related("business", "plan", "router", "storefront")
        .get(pk=purchase.pk)
    )

    if row.status == "issued" and row.voucher_id:
        return row.voucher
    if row.status != "paid":
        raise ValueError("This purchase is not in a paid state.")
    if not row.plan_id:
        row.status = "review"
        row.error = "The purchased plan was deleted."
        row.save(update_fields=["status", "error", "updated_at"])
        raise ValueError(row.error)
    if not row.router_id or row.router.business_id != row.business_id:
        row.status = "review"
        row.error = "The online shop router is missing or no longer belongs to this business."
        row.save(update_fields=["status", "error", "updated_at"])
        raise ValueError(row.error)

    # Re-check the immutable charged amount against the plan snapshot expected
    # for this purchase. A price change after checkout does not increase or
    # decrease what has already been paid.
    plan = row.plan
    now = timezone.now()

    # A voucher already on the router (Online sales' ready vouchers, or the owner's chosen batches — core/online_pool.py);
    # none left: a fresh one, as always.
    voucher = None
    try:
        from .online_pool import take
        voucher = take(row, now)
    except Exception:
        logger.exception("Online purchase %s: ready voucher not used — making a new one", row.reference)
        voucher = None
    if voucher is None:
        row.from_pool = False
        voucher = Voucher.objects.create(
            business=row.business,
            router=row.router,
            code=_new_voucher_code(row.business),
            plan_name=plan.name,
            price=row.amount,
            duration_minutes=plan.duration_minutes,
            max_devices=plan.max_devices,
            source="taptap",
            status="active",
            sold_at=now,
            customer_name=row.customer_name[:120],
            customer_phone=row.customer_phone[:60],
        )

    lease = row.lease if row.lease_id else None
    VoucherSale.objects.create(
        business=row.business,
        voucher=voucher,
        router=row.router,
        plan_name=plan.name,
        voucher_code=voucher.code,
        # a leased hotspot: the money belongs to the lessee (core/market_lease.py) — recorded there, not here
        amount=0 if lease else row.amount,
        payment_method=_payment_method(row.provider),
        customer_name=row.customer_name[:120],
        customer_phone=row.customer_phone[:60],
        reference=(row.provider_transaction_id or row.reference)[:120],
        notes=(f"Online purchase {row.reference} via {row.provider} — hotspot leased to {lease.lessee.business_name} ({lease.reference}): "
               f"{row.business.currency}{row.amount:,.2f} paid to them" if lease else
               f"Online purchase {row.reference} via {row.provider}")[:255],
        sold_at=now,
    )
    if lease:
        from .market_lease import book_sale
        book_sale(lease, row, voucher, now)

    row.voucher = voucher
    row.status = "issued"
    row.issued_at = now
    row.error = ""
    row.save(
        update_fields=[
            "voucher",
            "status",
            "issued_at",
            "error",
            "from_pool",
            "updated_at",
        ]
    )

    # TapTap's Wave took the money: the owner (or the hotspot's lessee) is paid out to their Wave number(s).
    if row.provider == "wave":
        from .wave_pay import conf, payout
        if lease or conf()["payouts_on"]:
            payout(lease.lessee if lease else row.business, row.amount, row.currency, purchase=row, lease=lease,
                   reason="TapTap Wi-Fi sales")

    from .utils import log
    log(
        row.business,
        "Online Voucher Sale",
        (
            f"{voucher.code}: {plan.name} sold online for "
            f"{row.business.currency}{row.amount:,.2f} via {row.provider}"
        ),
    )

    transaction.on_commit(lambda: _after_issue(row.pk))
    return voucher


def _after_issue(purchase_id):
    purchase = (
        OnlineVoucherPurchase.objects
        .select_related("voucher", "router", "business", "plan")
        .filter(pk=purchase_id)
        .first()
    )
    if not purchase or not purchase.voucher_id:
        return

    # Router delivery is best-effort; the normal router sync remains the safety net.
    # A ready voucher (core/online_pool.py) is on the router already: nothing to send.
    try:
        from .voucher_push import push_vouchers
        if not purchase.from_pool:
            push_vouchers([purchase.voucher], None)
    except Exception as exc:
        logger.exception("Online voucher %s could not be pushed immediately", purchase.voucher.code)
        Voucher.objects.filter(pk=purchase.voucher_id).update(
            mikrotik_sync_status="Pending",
            mikrotik_sync_error=str(exc)[:255],
        )

    if purchase.customer_email:
        try:
            send_mail(
                f"[{purchase.business.business_name}] Your Wi-Fi voucher",
                (
                    f"Payment received.\n\n"
                    f"Plan: {purchase.plan.name if purchase.plan else purchase.voucher.plan_name}\n"
                    f"Voucher code: {purchase.voucher.code}\n"
                    f"Amount: {purchase.business.currency}{purchase.amount:,.2f}\n"
                    f"Reference: {purchase.reference}\n\n"
                    "Keep this voucher until your package has ended."
                ),
                getattr(settings, "DEFAULT_FROM_EMAIL", None),
                [purchase.customer_email],
                fail_silently=True,
            )
        except Exception:
            logger.exception("Could not email online voucher %s", purchase.voucher.code)


@transaction.atomic
def settle_provider_event(provider_code, event):
    reference = str(event.get("reference") or "").strip()
    if not reference:
        raise ValueError("Payment event has no client reference.")

    purchase = (
        OnlineVoucherPurchase.objects
        .select_for_update(of=("self",))
        .select_related("business", "plan", "router", "storefront")
        .filter(reference=reference, provider=provider_code)
        .first()
    )
    if not purchase:
        raise ValueError("Unknown online purchase reference.")

    # Idempotent webhook delivery: Wave/providers may retry.
    if purchase.status == "issued" and purchase.voucher_id:
        return purchase
    if purchase.status == "paid":
        issue_paid_purchase(purchase)
        purchase.refresh_from_db()
        return purchase

    if event.get("provider_session_id"):
        session_id = str(event["provider_session_id"])[:120]
        if purchase.provider_session_id and purchase.provider_session_id != session_id:
            purchase.status = "review"
            purchase.error = "Provider session does not match this purchase."
            purchase.save(update_fields=["status", "error", "updated_at"])
            raise ValueError(purchase.error)
        purchase.provider_session_id = session_id

    purchase.provider_payload = event.get("raw") or {}
    if not event.get("paid"):
        purchase.status = "failed"
        purchase.error = "Payment was not completed successfully."
        purchase.save(
            update_fields=[
                "status",
                "provider_session_id",
                "provider_payload",
                "error",
                "updated_at",
            ]
        )
        return purchase

    event_amount = _as_decimal(event.get("amount"))
    if event_amount != purchase.amount:
        purchase.status = "review"
        purchase.error = (
            f"Payment amount mismatch: expected {purchase.amount}, "
            f"provider reported {event_amount}."
        )
        purchase.save(
            update_fields=[
                "status",
                "provider_session_id",
                "provider_payload",
                "error",
                "updated_at",
            ]
        )
        raise ValueError(purchase.error)

    if str(event.get("currency") or "").upper() != purchase.currency.upper():
        purchase.status = "review"
        purchase.error = "Payment currency does not match this purchase."
        purchase.save(
            update_fields=[
                "status",
                "provider_session_id",
                "provider_payload",
                "error",
                "updated_at",
            ]
        )
        raise ValueError(purchase.error)

    purchase.status = "paid"
    purchase.paid_at = timezone.now()
    purchase.provider_transaction_id = str(event.get("transaction_id") or "")[:120]
    purchase.error = ""
    purchase.save(
        update_fields=[
            "status",
            "paid_at",
            "provider_session_id",
            "provider_transaction_id",
            "provider_payload",
            "error",
            "updated_at",
        ]
    )

    issue_paid_purchase(purchase)
    purchase.refresh_from_db()
    return purchase


@login_required
def online_buy_admin(request):
    business = _business(request)
    if not _actual_owner(request, business):
        messages.error(request, "Only the actual business owner can configure the public online shop.")
        return redirect("dashboard")

    store, _ = OnlineStorefront.objects.get_or_create(business=business)
    plans = (
        business.plans.filter(active=True, price__gt=0)
        .exclude(name__startswith="*")
        .order_by("price", "name")
    )
    providers = active_providers(business)

    if request.method == "POST" and request.POST.get("action") in ("make_batch", "refill"):
        return _stock_action(request, business, store, plans)

    if request.method == "POST":
        store.enabled = request.POST.get("enabled") == "1"
        router_id = str(request.POST.get("router") or "")
        store.router = business.routers.filter(pk=router_id).first() if router_id.isdigit() else None
        store.heading = (request.POST.get("heading") or "Buy Wi-Fi online").strip()[:120]
        store.note = (request.POST.get("note") or "").strip()[:255]
        store.require_phone = request.POST.get("require_phone") == "1"
        store.require_email = request.POST.get("require_email") == "1"
        store.plan_ids = [
            int(x)
            for x in request.POST.getlist("plan")
            if str(x).isdigit() and plans.filter(pk=int(x)).exists()
        ]
        # where online vouchers come from (core/online_pool.py)
        if "stock_mode" in request.POST:
            store.stock_mode = "batch" if request.POST.get("stock_mode") == "batch" else "open"
            try:
                store.pool_size = max(20, min(1000, int(request.POST.get("pool_size") or store.pool_size or 200)))
            except ValueError:
                pass
            picked = [int(x) for x in request.POST.getlist("batch") if str(x).isdigit()][:50]
            mine = set(business.batches.filter(pk__in=picked).values_list("pk", flat=True))
            store.batch_ids = [x for x in picked if x in mine]

        if store.enabled and not store.router:
            messages.error(request, "Choose the MikroTik router that receives online vouchers before enabling the shop.")
        elif store.enabled and not any(p["active"] for p in providers):
            messages.error(
                request,
                "No verified mobile-money provider is active yet. The settings were saved, but the shop remains disabled.",
            )
            store.enabled = False
        else:
            messages.success(request, "Online shop settings saved.")

        if store.enabled and store.stock_mode == "batch" and not store.batch_ids:
            messages.warning(request, "Limited stock is on but no batch is chosen: every plan shows Sold out until you pick one.")
        store.save()
        if store.enabled and store.stock_mode == "open":
            from .online_pool import later, store_routers
            for r in store_routers(store):
                transaction.on_commit(lambda pk=r.pk: later(pk))
        return redirect("online_buy_admin")

    url = _site_url(request) + reverse("online_buy_store", args=[store.public_slug])
    return render(
        request,
        "core/online_buy_admin.html",
        {
            "business": business,
            "store": store,
            "plans": plans,
            "selected_plan_ids": {int(x) for x in (store.plan_ids or []) if str(x).isdigit()},
            "routers": business.routers.all().order_by("name"),
            "providers": providers,
            "public_url": url,
            "purchases": business.online_purchases.select_related("plan", "voucher", "router")[:30],
            **_money_and_stock_ctx(business, store),
        },
    )


def _money_and_stock_ctx(business, store):
    """Online sales › Where your money goes + Where online vouchers come from."""
    from django.db.models import Count
    from .wave_pay import business_payouts, conf, is_house, numbers
    c = conf()
    ctx = {"wave": {"numbers": numbers(business), "payouts_on": c["payouts_on"], "house": is_house(business), "fee": c["fee"],
                    "payouts": business_payouts(business, 10)}}
    nums = ctx["wave"]["numbers"]
    ctx["wave"]["rows"] = [nums[0] if len(nums) > 0 else None, nums[1] if len(nums) > 1 else None]
    pool = []
    if store.stock_mode == "open":
        try:
            from .online_pool import status
            pool = status(store)
        except Exception:
            logger.exception("pool status for %s", business)
    chosen = {int(x) for x in (store.batch_ids or []) if str(x).isdigit()}
    # only recent batches (and the chosen ones): a light read
    recent = set(business.batches.order_by("-pk").values_list("pk", flat=True)[:60]) | chosen
    batches = list(
        Voucher.objects.filter(business=business, batch_id__in=recent, source="taptap", status="active", sold_at__isnull=True,
                               used_at__isnull=True, frozen_at__isnull=True, agent__isnull=True)
        .values("batch", "batch__name", "plan_name", "router__name").annotate(n=Count("id")).order_by("-batch")[:40]
    )
    for b in batches:
        b["chosen"] = b["batch"] in chosen
    ctx.update(pool=pool, batches=batches, chosen_batches=chosen)
    return ctx


def _stock_action(request, business, store, plans):
    from .online_pool import refill, store_routers
    if request.POST.get("action") == "refill":
        made = 0
        for r in store_routers(store):
            try:
                res = refill(store, r, force=True)
                made += res.get("made", 0) + res.get("sent", 0)
            except Exception:
                logger.exception("pool refill %s", r)
        messages.success(request, "Ready vouchers topped up." if made else "The shelves are full — nothing to do.")
        return redirect(reverse("online_buy_admin") + "#stock")
    plan = plans.filter(pk=request.POST.get("batch_plan")).first()
    router = business.routers.filter(pk=request.POST.get("batch_router")).first() or store.router
    try:
        qty = int(request.POST.get("batch_qty") or 0)
    except ValueError:
        qty = 0
    if not plan or not router or not 1 <= qty <= 2000:
        messages.error(request, "Choose a plan, a hotspot and how many vouchers (1–2000).")
        return redirect(reverse("online_buy_admin") + "#stock")
    from .utils import code_format
    from .voucher_make import make_batch
    try:
        batch, notes = make_batch(business, plan, qty, code_format(business=business), router=router,
                                  name=f"Online sales · {plan.name} · {timezone.localtime():%d %b %H:%M}", user=request.user)
    except Exception as exc:          # code format, locked plan, serials: say why
        messages.error(request, f"The batch was not made: {exc}")
        return redirect(reverse("online_buy_admin") + "#stock")
    store.stock_mode = "batch"
    store.batch_ids = list(dict.fromkeys([*(int(x) for x in (store.batch_ids or []) if str(x).isdigit()), batch.pk]))[:50]
    store.save(update_fields=["stock_mode", "batch_ids", "updated_at"])
    messages.success(request, f"{qty} voucher(s) of {plan.name} are now sold online from {router.name} — limited to this batch.")
    return redirect(reverse("online_buy_admin") + "#stock")


def _store_router(store, request):
    """The hotspot the customer buys for: ``?r=<router>`` from that hotspot's login page (one of the business's own
    routers), else the shop's router."""
    rid = str(request.POST.get("r") or request.GET.get("r") or "").strip()
    if rid.isdigit():
        router = store.business.routers.filter(pk=int(rid)).first()
        if router:
            return router
    return store.router


def _back(slug, router):
    url = reverse("online_buy_store", args=[slug])
    return redirect(url + (f"?r={router.pk}" if router is not None and router.pk else ""))


def _plan_cards(store, plans, router):
    """Plans with what the page shows: devices, length, and in a limited shop how many are left."""
    left = None
    if store.stock_mode == "batch":
        from .online_pool import batch_stock
        left = batch_stock(store, router)
    out = []
    for p in plans:
        n = None if left is None else left.get(p.name.lower(), 0)
        try:
            length = p.duration_text            # "1 day", "3 hours" (core/durations.py)
        except Exception:
            length = ""
        out.append({"plan": p, "id": p.pk, "name": p.name, "price": p.price, "devices": p.max_devices, "length": length,
                    "left": n, "sold_out": n is not None and n <= 0, "few": n is not None and 0 < n <= 5})
    return out


def online_buy_store(request, slug):
    store = get_object_or_404(
        OnlineStorefront.objects.select_related("business", "router"),
        public_slug=slug,
    )
    business = store.business
    plans = _store_plans(store)
    providers = [p for p in active_providers(business) if p["active"]]
    providers.sort(key=lambda p: p["code"] != "wave")          # Wave first: one tap for most customers
    router = _store_router(store, request)

    if request.method == "POST":
        if not store.enabled:
            messages.error(request, "Online sales are not active for this business.")
            return _back(slug, router)
        if router is None:
            messages.error(request, "This online shop is not connected to a sales router yet.")
            return _back(slug, router)

        plan = plans.filter(pk=request.POST.get("plan")).first()
        if not plan:
            messages.error(request, "Choose an available Wi-Fi plan.")
            return _back(slug, router)
        if store.stock_mode == "batch":
            from .online_pool import batch_stock
            if batch_stock(store, router).get(plan.name.lower(), 0) <= 0:
                messages.error(request, f"{plan.name} is sold out online right now. Please choose another plan.")
                return _back(slug, router)

        provider = provider_by_code(request.POST.get("provider") or (providers[0]["code"] if len(providers) == 1 else ""))
        provider_row = next((p for p in providers if p["code"] == getattr(provider, "code", "")), None)
        if not provider or not provider_row:
            messages.error(request, "That payment provider is not currently available.")
            return _back(slug, router)

        phone = (request.POST.get("phone") or "").strip()[:60]
        email = (request.POST.get("email") or "").strip().lower()[:254]
        name = (request.POST.get("name") or "").strip()[:120]
        if store.require_phone and not phone:
            messages.error(request, "Enter the mobile number used for the purchase.")
            return _back(slug, router)
        if store.require_email and not email:
            messages.error(request, "Enter your email address.")
            return _back(slug, router)

        # The provider adapter explicitly defines the ISO currency to charge.
        provider_currency = (
            provider.iso_currency
            if hasattr(provider, "iso_currency")
            else next(iter(getattr(provider, "currencies", ()) or ()), "")
        )
        if not provider_currency:
            messages.error(request, "The payment provider currency is not configured.")
            return _back(slug, router)

        lease = None
        try:          # a hotspot leased out on the Market: its online sales are the lessee's (core/market_lease.py)
            from .market_lease import active_lease
            lease = active_lease(router)
        except Exception:
            logger.exception("lease check for %s", router)

        purchase = OnlineVoucherPurchase.objects.create(
            business=business,
            storefront=store,
            plan=plan,
            router=router,
            lease=lease,
            provider=provider.code,
            amount=plan.price,
            currency=provider_currency,
            customer_name=name,
            customer_phone=phone,
            customer_email=email,
        )
        try:
            launch_url = provider.create_checkout(purchase, request)
        except Exception as exc:
            purchase.status = "failed"
            purchase.error = str(exc)[:255]
            purchase.save(update_fields=["status", "error", "updated_at"])
            messages.error(request, str(exc))
            return _back(slug, router)

        # Must be a normal browser redirect. Wave explicitly requires the
        # wave_launch_url to open in the browser rather than an embedded webview.
        return redirect(launch_url)

    cards = _plan_cards(store, plans, router)
    return render(
        request,
        "core/online_buy_store.html",
        {
            "store": store,
            "business": business,
            "plans": plans,
            "cards": cards,
            "providers": providers,
            "router": router,
            "r": router.pk if router is not None and router.pk != store.router_id else "",
            "pay_name": providers[0]["name"] if len(providers) == 1 else "",
        },
    )


def connect_url(purchase):
    """Where "Connect now" signs the phone in with the new code: TapTap's online sign-in page when the business has a
    published login page (it checks the voucher and finds the router's login address), else the router's own login."""
    from urllib.parse import urlencode
    v = purchase.voucher
    if v is None:
        return ""
    creds = {"username": v.code, "password": v.login_password}
    try:
        from .portal_deploy import default_pages
        page = default_pages(purchase.business).get("login")
        if page and page.is_published and page.slug:
            return reverse("portal_online_login", args=[page.slug]) + "?" + urlencode({**creds, "r": purchase.router_id or ""})
    except Exception:
        logger.debug("connect url via portal", exc_info=True)
    host = ""
    try:
        from .online_portal import hotspot_ips
        ips = hotspot_ips(purchase.router) if purchase.router_id else []
        host = ips[0] if len(ips) == 1 else ""
    except Exception:
        host = ""
    host = host or (getattr(purchase.business, "hotspot_dns_name", "") or "login.wifi").strip()
    return f"http://{host}/login?" + urlencode(creds)


def online_buy_order(request, reference, token):
    purchase = get_object_or_404(
        OnlineVoucherPurchase.objects.select_related("business", "plan", "voucher", "router", "storefront"),
        reference=reference,
        access_token=token,
    )
    issued = purchase.status == "issued" and purchase.voucher_id
    if request.GET.get("format") == "json":           # the page asks every few seconds while Wave confirms
        return JsonResponse({"status": purchase.status, "code": purchase.voucher.code if issued else "",
                             "connect": connect_url(purchase) if issued else "", "error": purchase.error if purchase.status in ("failed", "review") else ""})
    back = ""
    if purchase.storefront_id:
        back = reverse("online_buy_store", args=[purchase.storefront.public_slug]) + (
            f"?r={purchase.router_id}" if purchase.router_id and purchase.router_id != purchase.storefront.router_id else "")
    return render(
        request,
        "core/online_buy_order.html",
        {
            "purchase": purchase,
            "business": purchase.business,
            "connect": connect_url(purchase) if issued else "",
            "gave_up": request.GET.get("payment") == "error" and purchase.status == "pending",
            "back": back,
        },
    )


@csrf_exempt
@require_POST
def online_buy_webhook(request, provider_code):
    provider = provider_by_code(provider_code)
    if not provider:
        return JsonResponse({"ok": False, "error": "unknown provider"}, status=404)
    try:
        event = provider.verify_webhook(request)
        from . import ehs_store
        if provider.code == "wave" and ehs_store.is_order_ref(event.get("reference")):
            order = ehs_store.settle_wave(event)            # an EasyHotSpot module subscription
            return JsonResponse({"ok": True, "reference": order.ref, "status": order.status})
        purchase = settle_provider_event(provider.code, event)
    except PermissionError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=401)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except Exception as exc:
        logger.exception("Online payment webhook failed")
        return JsonResponse({"ok": False, "error": "payment processing failed"}, status=500)

    return JsonResponse(
        {
            "ok": True,
            "reference": purchase.reference,
            "status": purchase.status,
        }
    )


def _install_permissions():
    from . import permissions
    permissions.URL_PERMS["online_buy_admin"] = "settings.manage"


NAV_DESKTOP = '<a href="/online-sales/"><i class="bi bi-phone"></i> Online sales</a>'
NAV_MOBILE = '<a href="/online-sales/">Online sales</a>'


def _inject_nav(request, response):
    business = getattr(request, "tt_business", None)
    if (
        not business
        or not _actual_owner(request, business)
        or getattr(response, "streaming", False)
        or response.status_code != 200
        or "text/html" not in response.get("Content-Type", "").lower()
    ):
        return response

    body = response.content.decode(response.charset or "utf-8")
    if 'href="/online-sales/"' in body:
        return response

    finance_anchor = '<a href="/finance/"><i class="bi bi-cash-stack"></i> Finance</a>'
    support_anchor = '<a href="/support/"><i class="bi bi-headset"></i> Support</a>'
    if finance_anchor in body:
        body = body.replace(finance_anchor, finance_anchor + NAV_DESKTOP, 1)
    elif support_anchor in body:
        body = body.replace(support_anchor, NAV_DESKTOP + support_anchor, 1)

    mobile_finance = '<a href="/finance/">Finance</a>'
    mobile_support = '<a href="/support/">Support</a>'
    if mobile_finance in body:
        body = body.replace(mobile_finance, mobile_finance + NAV_MOBILE, 1)
    elif mobile_support in body:
        body = body.replace(mobile_support, NAV_MOBILE + mobile_support, 1)

    output = body.encode(response.charset or "utf-8")
    response.content = output
    if response.has_header("Content-Length"):
        response["Content-Length"] = str(len(output))
    return response


def _install_nav():
    from .team import TeamAccessMiddleware
    original = TeamAccessMiddleware.__call__
    if getattr(original, "_taptap_online_buy_nav", False):
        return

    @wraps(original)
    def wrapped(self, request):
        return _inject_nav(request, original(self, request))

    wrapped._taptap_online_buy_nav = True
    TeamAccessMiddleware.__call__ = wrapped


def _install_urls():
    from . import urls
    names = {getattr(p, "name", None) for p in urls.urlpatterns}
    routes = [
        ("online_buy_admin", "online-sales/", online_buy_admin),
        # /p/ is already excluded from TeamAccessMiddleware so this remains a
        # truly public storefront even if the visitor happens to be logged in.
        ("online_buy_store", "p/buy/<str:slug>/", online_buy_store),
        ("online_buy_order", "p/buy/order/<str:reference>/<str:token>/", online_buy_order),
        ("online_buy_webhook", "api/online-buy/webhook/<str:provider_code>/", online_buy_webhook),
    ]
    for name, route, view in routes:
        if name not in names:
            urls.urlpatterns.append(path(route, view, name=name))


def install():
    global _INSTALLED
    if _INSTALLED:
        return
    _install_permissions()
    _install_urls()
    _install_nav()
    _INSTALLED = True
