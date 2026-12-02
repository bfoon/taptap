# Hotfix — "Server Error (500)" when saving a plan (and other saves)

**No migration. Built on the plan-editor update.**

Saving on PostgreSQL failed with *FOR UPDATE cannot be applied to the nullable side of an outer join*. Some
saves lock their row with `select_for_update()` while also loading a related row that may be empty (a plan's
business, a voucher's router…). PostgreSQL refuses that; the test database (SQLite) ignores row locks, so the tests
did not see it. Every such save now locks only its own row (`select_for_update(of=('self',))`) — the same
protection, because each one only checks and changes that row.

Fixed (all answered 500 on PostgreSQL):

| Where | What failed |
|---|---|
| Plan page → Edit → Save (`/plans/<id>/edit/`) | every save — and the Plans list's Edit |
| Member → Change to a normal voucher / Restore as member | every change |
| Online voucher purchase (`issue_paid_purchase`, `settle_provider_event`) | issuing the voucher after an online payment |
| Market: confirm a deal, pay an order | confirming / paying |
| Partners: accept an agent, top-up request, approve / settle a top-up | those steps |
| Free drop: claim, gift | claims and gifts |

A new test (`core/tests/test_postgres_row_locks.py`) reads the code and fails on any such lock, so this is caught
on SQLite too. Full test run on PostgreSQL: 51 failures before → 15 (the rest are unrelated and were there before).

## Install

    cd /opt/taptap
    git apply taptap-hotfix-postgres-locks.patch      # or copy the files from the zip
    docker compose build web worker vouchers live
    docker compose up -d

**Online voucher sales:** while this was broken, a payment notice from the provider was refused as a whole (nothing
was recorded), so the purchase stayed *pending*. Providers usually send the notice again; after this fix it goes
through and the voucher is issued. If a customer says they paid and their purchase is still pending, check that
payment in the provider's dashboard.
