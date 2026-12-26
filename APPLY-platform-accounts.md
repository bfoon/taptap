# Platform accounts

Logins that open the TapTap platform and nothing else, for support people. Migration `0170_platform_staff`.

    unzip -o taptap-platform-accounts.zip -d /opt        # the zip holds taptap/…
    cd /opt/taptap
    docker compose build
    docker compose run --rm web python manage.py migrate
    docker compose up -d

* **Platform › Platform accounts** (superusers only): make, change, pause or remove an account. The person gets a link and
  chooses their own password; the link works once, for three days.
* Roles: Support, Senior support, Billing, Network, Marketing, Viewer, or your own choice of areas.
* Only superusers: prices, Wave, platform accounts, owners' passwords and emails, unlimited access, and changing the server.
* Opening an owner's portal still needs that owner's approval every time, and support cannot add team logins there.
* **My account** and **Support inbox** stay on the platform, also for a superuser who has a business.
* An email that already works in a business is refused: use another one for the platform account.
