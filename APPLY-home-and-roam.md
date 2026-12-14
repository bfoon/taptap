# TapTap update — Home + Roam family plans (roaming data anywhere, home without limits)

**Built on update 12 and the Wi-Fi router lock (`0154_member_wifi_lock`). One migration: `0155_family_roam`.**

    cd /opt/taptap
    unzip -o ~/taptap-home-and-roam.zip -d /tmp && cp -r /tmp/taptap/* /opt/taptap/
    #   (or in a git checkout: git apply taptap-home-and-roam.patch)
    docker compose build web worker vouchers live
    docker compose up -d --force-recreate web worker vouchers live
    docker compose exec web python manage.py migrate
    docker compose exec web python manage.py showmigrations core | tail -2     # 0155_family_roam [X]

Tests: `python manage.py test core.tests.test_family_roam core.tests.test_member_wifi_lock` (38).

## Why

Members share their username and password, and the login is then used everywhere your Wi-Fi reaches. The Wi-Fi
router lock stops that, but it also stops the family itself when they leave the house. Home + Roam gives the family a
**roaming data allowance** for away from home and keeps the house **unlimited**. When the roaming data is used up,
whoever has the login away from home buys a voucher like everybody else.

## Set it up (2 minutes)

1. **Members › Wi-Fi router lock › Home + Roam family plans.** On the family plan: switch **On**, then set
   * **Roaming data**, e.g. `2 GB`, and its **period**: each paid period (recommended), calendar month, week or day;
   * **% home**: share of the plan's devices that keep working **at home** once the roaming data is used up (50 %);
   * **away**: devices allowed online away from home **at the same time** (0 = no limit; the form suggests half);
   * **% warn**: when the member's history notes "almost used" (80 %).
2. Save. Current members of the plan get a **learning Wi-Fi lock**: their home router is learned at the next login
   from a router. A phone's random MAC is never taken for home, because that phone would then count as "home" wherever it goes.
   If a member's home is not learned yet, open the member › **Wi-Fi router lock** › *Lock to this* on their house.

## What happens

| Situation | What TapTap does |
|---|---|
| At home (through their own router) | Unlimited, nothing is counted against roaming |
| Away, roaming data left | Allowed; the data is counted from the router's own session counters |
| Away, more devices than **away at once** | The newcomer is refused on the login page ("Your family is already out and about") and disconnected after two readings; the devices that were out first stay |
| Roaming data used up, away | Disconnected with its login cookie after two readings. The login page shows **"Roaming data used up"** with a **Use a voucher here** button that opens the voucher tab |
| Roaming data used up, at home | The **home share** of devices stays on: the ones ticked on the member page, or else the ones online first |
| Staff switch the member's Wi-Fi router lock **off** | The member is left out of Home + Roam (no roaming limit) |
| New period | Roaming data comes back. A paid period starts at the renewal, or where the old period ended for an early renewal. A pause never resets it |

**Member page › Home + Roam:** used and left this period, home usage (free), when it comes back, who is online at home
or away right now, **Add roaming data** (with the amount collected, which is booked in Finance as "Roaming data 1 GB"),
**Devices kept at home**, and earlier periods.
**Member portal:** a *Roaming data* card with what is left and when it comes back.

Nothing changes on your routers: it works on Direct API, Tunnel and TapTap Link routers alike, like the Wi-Fi router lock.

**Router-served login pages:** the new **Use a voucher here** button appears once you export or deploy the login page
again (Portal Studio). Until then the block still shows, with only *Close*.

### One thing to know about home routers

A home router that does NAT shows the whole house as **one** connection. After the roaming data is used up, everybody
at home keeps internet through that router, and only phones away from home are cut. The **% home** device limit bites
where homes are *bridged*: phones are seen one by one and home is recognised by an IP range. To limit the devices
inside a NAT home, use the plan's speed, or the Internet-sharing protection (TTL / several operating systems behind one MAC).

## Files

New: `core/family_roam.py`, `core/models_family_roam.py`, `core/migrations/0155_family_roam.py`,
`core/tests/test_family_roam.py`, `APPLY-home-and-roam.md`.
Changed: `core/models.py` (import), `core/member_wifi_lock.py` (roaming members are handed to Home + Roam; plan learning),
`core/live.py`, `core/agent.py` (one hook each), `core/views_wifi_lock.py`, `core/views_member_detail.py`,
`core/views_member_portal.py`, `templates/core/member_wifi_lock.html`, `templates/core/member_detail.html`,
`templates/core/member_portal_dashboard.html`, `static/studio/portal-render.js` (Use a voucher here), `README.md`.
