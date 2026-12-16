# EasyHotSpot package hotfixes & stuck-install lifeline

Boxes now install every system package every way they can (release → other names → backports → a .deb → a recipe)
and **skip** what still fails instead of stopping. The skipped list reaches TapTap:

* with the box's normal fleet check-in (`pkg` in the body) → **Platform › EasyHotSpot boxes › a box › Packages & hotfixes**
* from an install that could not finish at all (a core package failed) over its **lifeline**
  (`POST /api/fleet/v1/lifeline`, every 5 min) → **Platform › EasyHotSpot boxes › Installs**

Support answers with a **hotfix**: declared operations only (repository + pinned key, components, backports, pin,
other name, .deb + sha256, recipe, installer answers, switch off a broken source, mirror, retry, re-run installer,
skip). TapTap signs it with its Ed25519 hotfix key; the box checks the signature, that it names this box, that it has
not expired or been applied, and every operation again — then applies it and reports back
(applied / failed / refused, with its steps).

The playbook suggests fixes from the failure (e.g. *asterisk on Debian 12 → build from Asterisk's source*) — one
click. With `EHS_HOTFIX_AUTOPILOT=1` the safe ones go by themselves (once per package per 6 h).

## Files

| file | what |
|---|---|
| `core/ehs_hotfix.py` | new — signing, operation checks, playbook, autopilot, lifeline endpoint |
| `core/models_fleet.py` | `EhsBox.packages/packages_at`, new `EhsInstall`, `EhsHotfix`, `EhsHotfixKey` |
| `core/models.py` | exports the new models |
| `core/migrations/0162_ehs_packages_hotfixes.py` | new |
| `core/ehs_fleet.py` | check-in takes `pkg`, answers `hotfixes`, `hotfix_pub`, `acked.hotfix` |
| `core/views_fleet.py` | hotfix actions on the box page, Installs list + page |
| `core/urls.py` | `api/fleet/v1/lifeline`, `platform/boxes/installs/…` |
| `templates/core/platform/_ehs_packages.html` | new — the panel |
| `templates/core/platform/box_installs.html`, `box_install.html` | new |
| `templates/core/platform/box_detail.html`, `_ehs_tabs.html` | panel + Installs tab |
| `core/tests/test_ehs_hotfix.py` | new |

## Deploy

```bash
cd /opt/taptap
git pull
docker compose build web worker live
docker compose up -d web worker live
docker compose exec web python manage.py migrate
```

## The signing key (do this once)

TapTap makes a key by itself on first use and boxes pin the public half at their next check-in. To keep it in your
own hands instead (recommended — it survives a database restore), generate one, put it in `.env`, and ship the public
half with EasyHotSpot so boxes never have to trust a first answer:

```bash
docker compose exec web python -c "from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as K; k=K.generate(); print('EHS_HOTFIX_SIGNING_KEY=' + k.private_bytes_raw().hex()); print('public:', k.public_key().public_bytes_raw().hex())"
```

* add the `EHS_HOTFIX_SIGNING_KEY=…` line to `/opt/taptap/.env`, then `docker compose up -d web worker live`
* put the **public** hex in the EasyHotSpot repository as `packaging/taptap-hotfix.pub` and push

Optional: `EHS_HOTFIX_AUTOPILOT=1` in `.env` lets the playbook send its safe fixes without a person.
