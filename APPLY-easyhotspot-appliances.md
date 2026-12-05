# TapTap update — EasyHotSpot appliances: "Connect to TapTap" with email, password and an emailed code

One migration (`0149_easyhotspot_appliances`). Built on the current `main` (b92a4af).

    cd /opt/taptap
    unzip -o ~/taptap-easyhotspot-appliances.zip -d /tmp && cp -r /tmp/taptap/* /opt/taptap/
    docker compose build web worker
    docker compose up -d --force-recreate web worker
    docker compose exec web python manage.py migrate

(or in a git checkout: `git apply taptap-easyhotspot-appliances.patch && python manage.py migrate`)

Email must work (the same SMTP settings as the sign-in codes) and `SITE_URL` must be set: approval links in
emails point to it.

## What changes

**An EasyHotSpot box connects itself.** On the appliance: *TapTap Network › Connect to TapTap* → TapTap email +
password → TapTap emails a 6-digit code → the appliance is created as a TapTap Link router in that account
(and gets its token, heartbeat, tunnel). Nothing to copy or paste. The owner receives a "appliance connected"
email with the appliance id, host name and IP.

**One appliance, one account, one router.** Each appliance has a hardware id (`EHS-XXXX-XXXX-XXXX-XXXX`). A
database constraint allows one active connection per id. Connecting it again — to the same account or another —
is refused until it is disconnected:
* from the appliance (*Disconnect* releases it on TapTap),
* in TapTap: *Routers › (router) › TapTap Link › Release appliance*,
* by deleting the router in TapTap,
* or by the owner approving a **release request**.

Reconnecting to the account that had it before re-uses the same router (history kept, never duplicated).

**Release requests.** When someone else signs in on an appliance that belongs to another account, the appliance
can send a release request. The owner gets an email with an *approve / deny* link (valid 72 h). The link only
shows a page — approving needs a click (mail scanners cannot approve). Approving revokes the old Link token and
frees the appliance; the requester is emailed the result and connects again. Three requests per appliance per day.

## API (used by EasyHotSpot)

    POST /api/appliance/v1/login            {email, password, appliance_id, router_name, hostname, version}
    POST /api/appliance/v1/resend           {challenge}
    POST /api/appliance/v1/verify           {challenge, code, appliance_id}   → {token, router_id, router_name, business}
    POST /api/appliance/v1/release-request  {release_ticket, note}
    GET  /api/appliance/v1/status?appliance_id=…&request=…
    POST /api/appliance/v1/disconnect       Authorization: Bearer ttl_…  {appliance_id}

409 answers carry `code` = `claimed_same_account` / `claimed_other_account`, the masked owner email and a
30-minute `release_ticket`. Sign-ins are limited per IP and per email; codes use the existing email-OTP rules
(6 digits, 10 minutes, 5 tries, 60 s between resends). Team members can connect appliances only if their role can
add routers.

## Files
* new: `core/appliance.py`, `core/models_appliance.py`, `core/migrations/0149_easyhotspot_appliances.py`,
  `templates/core/appliance_release.html`, `templates/core/email/appliance_{connected,release,release_result}.{txt,html}`,
  `core/tests/test_appliance.py`
* changed: `core/models.py` (EmailOTP purpose "appliance"), `core/auth_security.py` (code email wording),
  `core/urls.py`, `core/views_link.py` + `templates/core/router_link.html` (appliance card, *Release appliance*),
  `core/middleware.py` + `core/permissions.py` (the approval page is reachable for everyone)

Tests: `python manage.py test core.tests.test_appliance` (6 tests). Also exercised end-to-end with a real
EasyHotSpot appliance against a local TapTap: connect, refuse a second connect, disconnect → reconnect (same router),
another account → release request → owner approves by email link → new owner connects.
