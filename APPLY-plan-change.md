# TapTap update — change the plan of a whole batch, or of one voucher

**One migration (`0165_plan_swaps`). Works with the EasyHotSpot update of the same day (its plan change); with an
older box everything works too, except that the box keeps its own price for its codes in use.**

## The fix

The batch page's **Swap profile → Another plan's profile** moved only the router profile:

- the vouchers kept the old plan in TapTap, with its time, its devices and its price;
- the router got the new profile with the **old time limit**, so customers got the new plan's speed for the old
  plan's time;
- on an EasyHotSpot box, where a profile *is* a plan, the box moved the codes to the new plan while TapTap still
  showed the old one.

Choosing another plan there now really moves the vouchers to it, by the rules below. **Swap profile** is still there
for the router profile alone, as before.

## What you get

- **Batch page → Change plan.** The whole batch moves to another plan.
- **Voucher page → Plan & limits → Change plan.** Only that voucher moves.
- **A preview before you press it.** Pick a plan and TapTap shows exactly what will happen, before anything changes:
  - how many vouchers move;
  - how many take the new price;
  - the unsold stock value before and after;
  - for each voucher in use, the time it has left now and after;
  - which routers get it;
  - what is left alone, and why.
- **Undo**, for 30 days. It is in the batch's new **Plan changes** card, and on a voucher's page. Vouchers that changed
  since stay as they are, and one sold since keeps its price. Only the latest change of a batch can be undone.
- The voucher's own profile picker ("Voucher plans — the voucher moves to this plan") uses the same rules. That
  includes taking the new plan's price when the voucher is not sold yet.

## The rules (the same on the EasyHotSpot box)

- **Not used yet**: the new plan fully, with its length, devices and profile. It also takes the new price while it is
  not sold, unless you untick **Vouchers not sold yet take the new plan's price**. A sold voucher keeps the price it
  was sold at.
- **In use**, your choice:
  - **Leave them**: the default for a batch. They finish on their plan, as sold.
  - **Move, keep their time**: the time left stays. They get the new plan's devices (never fewer) and its profile.
  - **Move, new plan's time**: the new plan counts from the first login.

  A voucher that the new plan would leave with no time stays on its plan. A plan change never cuts anyone off.
- **Never moved**: expired, archived, deleted and paused vouchers, members, and vouchers of a sealed plan. A locked
  plan takes no vouchers.
- **Who may do it**: the *vouchers.manage* permission (Owner and Admin by default). Prices change, so this is not part
  of voucher support.

## On the routers

- **TapTap's own vouchers** are sent again with the new profile and time. A send of them still waiting in the TapTap
  Link queue is given the new plan too. TapTap holds new sends back while one waits, so before this the router could
  get the old plan last.
- **Vouchers made on the router (Mikhmon, Winbox) or on an EasyHotSpot box** move onto the new plan's profile. A new
  Link command, `hotspot_users_plan`, carries 20 codes each, and the profile is made if it is missing.
  - On a MikroTik, a voucher not used yet also gets the plan's time.
  - On an EasyHotSpot box, the box's own plan decides the time. The box is told the price (`ehs-price`) and how a
    code in use moves (`ehs-plan-mode`).
  - Over the API or the tunnel, the same changes happen in one connection.

## When the box changes a plan

When a batch or a code changes plan on the box, its rows carry the new profile, `ehs-batch-plan` and
`ehs-plan-moved`:

- every import already follows a box-made voucher's profile;
- the TapTap batch now follows the box batch's plan;
- a voucher not sold yet takes the box's new price, once per change. The voucher's history says so, and a later
  TapTap reprice is not overwritten.

## Files

`core/plan_swap.py`, `core/views_plan_swap.py`, `core/models_plan_swaps.py`, `core/migrations/0165_plan_swaps.py`,
`templates/core/partials/plan_swap.html`, `core/tests/test_plan_swap.py`, and changes to `core/agent.py`,
`core/batch_health.py`, `core/ehs_brain.py`, `core/ehs_sync.py`, `core/models.py`, `core/permissions.py`,
`core/urls.py`, `core/views.py`, `core/views_bin.py`, `core/views_detail.py`, `templates/core/batch_detail.html`,
`templates/core/voucher_detail.html`.

    python manage.py migrate
