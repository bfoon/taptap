# TapTap update — Router twins: "Copy only when I switch"

**Migration: 0164** adds two fields to `RouterTwin` (`copy_when`, `to_clean`) and new event kinds. No new packages.
Built on `main` (5a789dc).

    cd /opt/taptap
    unzip -o ~/taptap-twin-copy-when-i-switch.zip -d /tmp && cp -r /tmp/taptap/* /opt/taptap/
    docker compose build web worker
    docker compose up -d --force-recreate web worker
    docker compose exec web python manage.py migrate

Existing twins keep working exactly as before ("Copy all the time").

## What changes

Each twin now has a choice, when pairing and under **Keep in step** on the twin page:

| | Copy all the time (as before) | Copy only when I switch (new) |
|---|---|---|
| The standby holds | the main router's vouchers, members, profiles, bindings — kept up to date | only its own vouchers |
| Making vouchers, batches for it | yes | yes — like any router |
| Main router goes down | customers carry on on the standby by themselves | you are told; nothing moves until you press **Switch** |
| **Switch** | roles swap; the old main becomes the standby and gets copies | the main router's vouchers and members move to the standby, are sent there with the time they have left, and come off the old main; roles swap |

**No mix-ups:**

* Router lists for vouchers, batches, the online store and "Put on router" say which router is which, for example
  *Spare — TapTap Link · standby of Main — only its own vouchers until you switch*. The phone app's router picker shows
  the same note (new app build; older apps just show the name).
* At a switch, the moved codes are taken off the old main router so a code never works on both. Over TapTap Link the
  removal waits in the router's queue; over the API it happens at once, or when the router answers again. A code
  moved back meanwhile is left alone. The twin page shows codes still waiting, with **Take them off now**.
* Choosing "Copy only when I switch" on a twin that copied all the time takes the twin's copies off the standby (they
  would go stale), and **Mirror now** is no longer offered.
* The standby's own vouchers never move and are never removed.
* While the main router is down, the login page never tells a customer the standby has a code it doesn't have.

## Files

* `core/models_router_twin.py`, `core/migrations/0164_router_twin_copy_when.py`
* `core/router_twin.py`, `core/views_router_twin.py`, `core/views_mobile_vouchers.py`
* `core/templatetags/router_twin_tags.py` (new `{% twin_note router %}`)
* `templates/core/router_twins.html`, `templates/core/router_twin_detail.html`
* `templates/core/generate_vouchers.html`, `templates/core/single_voucher.html`, `templates/core/_put_on_router.html`,
  `templates/core/vouchers_to_router.html`, `templates/core/online_buy_admin.html`
* `mobile/lib/screens/new_vouchers_screen.dart` (the note under each router — rebuild the app to see it)
* `core/tests/test_router_twin.py` (6 new tests)
