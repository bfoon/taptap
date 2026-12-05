# Wave for every business · one-tap checkout · ready vouchers · hotspot leases

**Server only. One migration (`0147_wave_pay_pool_lease`), one new Celery beat entry, no new settings.**
Nothing changes on deploy: payouts start only after the platform owner saves **Platform › Wave** with
"Pay businesses out automatically" ticked. Until the page is saved TapTap keeps using the `TAPTAP_WAVE_*` server
settings exactly as before.

```bash
python manage.py migrate core            # 0147: PlatformWave, PayoutNumber, PoolTicket, LeaseListing, HotspotLease (+ a few fields)
# restart web + celery worker (vouchers queue) + celery beat — the beat runs core.tasks.online_pool_tick every 3 minutes
```

Do **not** run `makemigrations`: it would also write the old, unrelated `memberpaymentintent` / `memberportalevent`
choices drift (that existed before this change).

## 1. Platform › Wave (superuser)

One Wave Business account — TapTap's — takes every business's online payments, Market payments and hotspot leases.

* Checkout key, webhook secret, optional request-signing secret, optional separate payout key + its signing secret.
  Stored encrypted (same as router passwords), never shown again; an empty box keeps what is saved, "clear" removes it.
  Each key shows where it comes from: *saved* / *from server settings* / *missing*.
* Currency, **TapTap fee %** (0–20, kept back from every payout), **TapTap's own business** (never paid out — its
  money stays in the account), "Only the number the customer typed may pay".
* **Pay businesses out automatically** — the switch that starts everything.
* Status, the webhook address to give Wave (same as before: `/api/online-buy/webhook/wave/`), **Test the keys**
  (asks Wave for the balance — nothing is paid), the latest payouts with **Send ticked again**.

## 2. Each business: Online sales › Where your money goes

One Wave number, or two with a share each (70 % / 30 %…). Validated: full international numbers, two different
numbers, shares adding up to 100. After every confirmed Wave payment the business is paid out at once (the Market's
payout engine: recorded first, one idempotency key per payout so a timeout can never pay twice, followed until Wave
says it succeeded, retried, "stuck" after 5 tries). Amounts are whole units; any rounding goes to the first number.

* While payouts are on, a business **without** a Wave number cannot take Wave on its shop ("Add the Wave number your
  money is paid to") — a customer's money never waits for someone who cannot receive it.
* Money that came in while a business had no number waits as "stuck"; the moment the owner saves a number it is sent.
* Market payouts (batches, customer orders, partner top-ups) now go to the same numbers and shares; a business that
  has none keeps being paid to its Market wallet number, as before. A Market batch buyer therefore receives the online
  payments of the seller's hotspot to their own Wave number(s).

## 3. One-tap checkout (the public shop and the order page)

* Big plan tiles (price, length, devices; "Only 3 left" / "Sold out" in a limited shop), the phone number remembered on
  the customer's phone, name/email folded away, **one button: "Pay D25 with Wave"** (provider chips only when there
  are several). Light and dark, works without JavaScript.
* `?r=<router id>` (the hotspot's login page / login address passes it): the customer buys for that hotspot. A router of
  another business is ignored.
* Order page: "Confirming your payment…" updates by itself (no reload); then the **code**, **Connect now** (TapTap's
  online sign-in when the business has a published login page, else the router's own login address with the code)
  and **Copy code**. Back from Wave without paying: "The payment was not finished — Try again".

## 4. Where online vouchers come from (Online sales › same form)

* **Open — always ready** (default): TapTap keeps *N* (200) vouchers ready **on each hotspot that sells online**,
  split across the plans by the last 30 days of online sales there (at least 5 each). They are `PoolTicket` rows — not
  vouchers: not on the Vouchers list, not in reports or Finance, skipped by every router read (live, API sync, Link
  inventory). When Wave confirms a payment, the oldest ready one becomes the customer's voucher on the spot (the router
  already has that user — nothing is sent, the code works at once) and another one is made in the background.
  * One indexed read with `SKIP LOCKED` takes a ticket: two payments in the same second never wait or share a code.
  * Refills go in small chunks (the router's safe batch size), at most once a minute per hotspot, and **only when no
    customer voucher is waiting for that router** — customers always first.
  * Plan changed (time, devices, speed): its ready vouchers are sent again with the new values. Plan deleted or
    switched off: its ready vouchers are taken off the router. Router reset (a full read no longer shows them): sent
    again.
  * Shelf empty (new hotspot, router offline for days): the sale makes a fresh voucher, exactly as before.
* **Limited — only the batches I choose**: tick batches (unsold, not given to an agent) or **Make batch & sell only it
  online** (plan, hotspot, how many). Online sales take the oldest unsold voucher of those batches on that hotspot; the
  plan shows "Sold out" when they are used up (and no checkout starts). A payment that races the last voucher still
  gets a fresh one.
* The **Ready vouchers** card shows each hotspot's shelf per plan, with **Top up now**.

## 5. Market › Hotspots for lease

* A **vetted** owner leases out a hotspot: price per period (e.g. 30 days), max periods at once (1–12), area, title,
  pitch, show the name or not. Needs payouts on, the owner's Wave number, Online sales switched on. Not possible on a
  hotspot that still runs Market batches; no new Market batch on a hotspot listed for lease.
* Buyers browse with the hotspot's **online sales of the last 30 days** (count, value, per day) and what that makes
  per period. **Lease & pay with Wave** (choose 1…max periods) → Wave → the lease starts at once. The owner is paid at
  once (to their numbers), books: the owner's sale "Hotspot lease…", the lessee's expense (Rent & site fees).
* **While the lease runs, every online sale on that hotspot is the lessee's**: paid out to the lessee's Wave number(s);
  the owner's books show the sale at 0 with a note, the lessee's books show the money. Cash and agent sales cannot be
  redirected and stay the owner's (the pages say so).
* The lessee can **extend** (it starts when the current lease ends). Unpaid reservations are released after 2 hours;
  leases end on time (owner and lessee are told), the listing goes back on the market; a reminder 3 days before the end.
  A payment that arrives after a reservation was released still starts the lease if the hotspot is free, otherwise it
  is flagged for a refund.
* Lease page: time left, online sales during the lease, what was paid out to you.

## Files

* New: `core/wave_pay.py`, `core/online_pool.py`, `core/market_lease.py`, `core/models_wave_pay.py`,
  `core/migrations/0147_wave_pay_pool_lease.py`, `templates/core/platform/wave.html`,
  `templates/core/market_hotspots.html`, `templates/core/market_hotspot.html`, `core/tests/test_wave_pay.py` (30 tests).
* Changed: `core/online_buy.py` (keys from Platform › Wave, Wave needs a number, `?r=`, stock, lease, payouts, order
  JSON, admin), `core/market_wave.py` (keys/fee from Platform › Wave, payouts through the numbers),
  `core/market_owner.py` (no Market routing on a leased hotspot or a batch of another hotspot when `?r=` is given),
  `core/models.py`, `core/models_market.py`, `core/models_collaboration_buy.py`, `core/agent.py` (refill ack),
  `core/live.py`, `core/sync.py`, `core/agent_inventory.py` (ready vouchers never imported), `core/utils.py`,
  `core/voucher_codes.py` (their codes are never given twice), `core/tasks.py`, `config/settings.py` (beat),
  `core/apps.py`, templates `online_buy_store.html`, `online_buy_order.html`, `online_buy_admin.html`, `market.html`,
  `platform/base.html`.
