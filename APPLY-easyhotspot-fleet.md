# TapTap update — EasyHotSpot fleet: every box on one map, up to date or not, and "Ask TapTap support"

One migration (`core.0156_ehs_fleet`). No new packages. Built on the current `master` (d074d8d). Needs EasyHotSpot with
the matching update (its fleet check-in, `apps/taptap/fleet.py`); an older box simply never appears.

    cd /opt/taptap
    git apply taptap-easyhotspot-fleet.patch       # or copy the files listed below over your install
    docker compose build web worker beat
    docker compose up -d --force-recreate web worker beat     # the entrypoint runs the migration

## What changes

**Platform › EasyHotSpot boxes** (superusers and support agents). Every EasyHotSpot box checks in every 10 minutes —
connected to a TapTap account or not — so the page shows:

* a **map of every working box**, coloured by update state (up to date, behind/updating, failed, updates off), offline
  boxes hollow, and a pulsing ring on boxes that are asking for help. Boxes of one town are spread on a small ring so
  each can be clicked. The page refreshes itself every minute;
* the **fleet pulse**: how many boxes work right now, the share that is up to date, behind, failed or offline, the
  newest EasyHotSpot commit, and which versions run in the field;
* each **box's page**: where it is (drag the pin to its real place — a router mapped in *Topology › Map a router* wins
  too), what it runs and what its updater says, its health (customers online — a number only — uptime, load, memory,
  disk, internet links), staff notes, **Ask it to check for updates now**, and its help requests.

**Where a box is** comes from the internet address it checks in from, looked up once per address (`core/ip_geo.py`):

1. `GEOIP_CITY_DB=/path/GeoLite2-City.mmdb` + `pip install maxminddb` — offline, no limits (recommended);
2. `IPINFO_TOKEN=…` — IPinfo (city level on a paid plan, the country on the free Lite plan);
3. otherwise ipwho.is (HTTPS, no key; the free tier allows 1 000 lookups a day — a fleet asked once per address stays far
   below; `IP_GEO_ONLINE=0` turns online lookups off);
4. always, as the last resort, the offline country table shipped in `core/data/ipgeo` (the box's own, CC BY 4.0): the
   country's centre.

**Up to date** is judged against the newest commit of the EasyHotSpot branch, asked from GitHub every 10 minutes
(`EHS_FLEET_REPO`, default `bfoon/EasyHotSpot_Network`; `EHS_FLEET_BRANCH`, default `master`; `GITHUB_TOKEN` optional,
for GitHub's higher limit). Commits tagged `[skip update]` are ignored, as the boxes ignore them.

**Help from boxes.** Anyone on a box writes from *Help › Ask TapTap support*. The request arrives at once with the box's
health report and contact details (name, phone/WhatsApp, email), under **Platform › EasyHotSpot boxes › Help**
(reference `H-XXXXX`, urgent ones first). Every support agent with an email address gets an email; a box connected to
an account also gets a note in that business's TapTap **support chat**, with a link to the request. Support answers on
the request's page: the answer reaches the box within a minute (a box with an open request checks in every minute),
shows on its Help page and as a notification, and is sent again until the box confirms it. The box can answer back and
close it; support can take it, answer, close or reopen it. Support agents who are not superusers may open these pages
(only these platform pages).

**Trust.** Every check-in is signed with the box's own Ed25519 key; TapTap pins the key to the appliance id at the first
check-in. A box that comes back with a new key (reinstalled) is accepted when it shows its router's Link token, or once
the old key has been silent for 3 days. Check-ins are limited to 8 a minute per box and 50 new boxes a day per address.
A box whose owner switched the check-in off sends only its help requests and stays off the map.

## API

    POST /api/fleet/v1/checkin          X-EHS-Signature: Ed25519(sha256(body)), hex
                                        Authorization: Bearer ttl_…   (boxes on an account)
    {v: 1, aid, pub, ts, box: {...}, upd: {...}, private?, help: [...], msgs: [...], got: [...]}
    → {ok, now, next, box: {name, place, status}, check_updates, acked: {help, msgs}, help: [{id, ref, status, messages}]}

Details in `core/ehs_fleet.py`.

## Files
* new: `core/ehs_fleet.py`, `core/ip_geo.py`, `core/models_fleet.py`, `core/views_fleet.py`,
  `core/migrations/0156_ehs_fleet.py`, `core/data/ipgeo/` (country table + README),
  `templates/core/platform/boxes.html`, `box_detail.html`, `box_help_list.html`, `box_help.html`,
  `core/tests/test_ehs_fleet.py`
* changed: `core/models.py` (imports the fleet models), `core/urls.py`, `core/tasks.py` (`fleet_geolocate`,
  `fleet_housekeeping`), `config/settings.py` (5-minute housekeeping), `core/team.py` (support agents may open the
  fleet pages), `core/templatetags/taptap_extras.py` (`ehs_box_help_open`, `|iso`),
  `templates/core/platform/base.html` (the menu entry with the help badge)

Tests: `python manage.py test core.tests.test_ehs_fleet` (14 tests). Also run end-to-end against a real EasyHotSpot
box: the box checks in and appears; a help request written on the box arrives with its health report; support's answer
reaches the box at its next check-in and is not sent again once confirmed; the box's last word and "solved" in one
check-in end solved.
