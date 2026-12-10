# TapTap update — the Link voucher queue never piles up

Built on top of `APPLY-vouchers-go-first.md` and `APPLY-second-line-and-login-page.md` (same package).
**No migration.** No new Python or app packages.

## What was wrong

On 10 Dec the server had these commands waiting to be sent to routers:

* 518 `hotspot_users_limit` on Hap Ax3;
* 177 on TapTap K;
* 51 on Main Office.

A `hotspot_users_limit` command is a time correction: it sets a user's `limit-uptime`. Only the newest one per user
matters.

* **Why they piled up.** On a slow router the same users were corrected again before the last correction had left.
  Two things do this: plan times for router-made users (every minute) and router-time repairs (after every
  inventory). The router's copy of the value is only updated once the command has run, so each new inventory
  queued the same corrections again.
* **Why that stopped new vouchers.** These are voucher-lane commands, and voucher commands leave oldest first. Every
  new voucher, and every customer typing a code at the login page, waited behind hundreds of them.
* **What the router log showed.** "TapTap Link: previous check-in is still running" every ~20 s: the router could
  not keep up.

## Fix (`core/agent.py`)

* **Newest wins.** A new time correction, or a voucher push, takes its users out of any correction still waiting.
  A correction left empty is cancelled ("Replaced by a newer change").
* **Folded at check-in.** At most once a minute, when more than 3 corrections wait, TapTap keeps the newest row per
  user and cancels the rest. The existing backlog clears by itself at the next check-ins.
* **New vouchers first.** Corrections now ride behind the other voucher work, up to 20 per check-in. Because a newer
  write already removed its users from them, an old limit can never overwrite a newer one.

## Apply

    cd /opt/taptap && git pull && docker compose up -d --build web worker live

To clear the backlog at once instead of at the next check-ins:

    docker compose exec web python manage.py shell -c "from core.agent import compact_time; from core.models import Router; [print(r.name, compact_time(r, force=True)) for r in Router.objects.filter(connection_mode='agent')]"

## Tests

`core/tests/test_login_queue.py` has 5 new tests (18 in the file). The full suite (1419 tests) passes except the 2
failures that already fail on master.
