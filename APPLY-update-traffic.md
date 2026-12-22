# TapTap update — how update traffic travelled: what a cache can keep, what no cache can

**One migration (`core 0166_app_usage_transport`). Goes with the EasyHotSpot update of 22 Dec 2026.**

## Why

TapTap K showed 46.8 GB of *Google Play & Android* (gvt1.com) on Google Cloud CDN, and the EasyHotSpot box gave
almost none of it from its cache. Two reasons:

- **Most of it can't be cached by anyone.** Google Play and App Store apps come encrypted — secure web (TCP 443) and
  QUIC (UDP 443). A cache can only keep plain web (TCP 80): Windows, iPhone/iPad/Mac system updates, Chrome, phone
  makers' firmware and games.
- **The plain-web part was kept once per Google server** (`r3---sn-….gvt1.com`), so almost nothing was given twice
  (fixed on the box).

TapTap can now show which is which: the router's connection table gives the protocol and port of every connection.

## What changed in TapTap

- `AppUsage` and `DeviceAppUsage` count bytes by how they travelled: `plain` (TCP 80), `secure` (TCP 443), `quic`
  (UDP 443). Hours before this update stay 0/0/0 and are shown as *not measured*, never guessed.
- **Traffic › Delivered by CDNs** (the business's traffic page, a device's page, and Platform › Traffic) opens with
  **Apps & updates**: how much came over plain web (an EasyHotSpot box keeps it once for every phone), how much came
  encrypted (no cache can keep it), and what saves the rest — the box's *Tell phones it is metered*. Every CDN card
  says *Plain web N% · encrypted N%*; the popup shows *How it travelled* and the plain-web share of each service.
- The CDN JSON (`/traffic/cdn/`, Platform › Traffic `?format=cdn`) has `plain`, `secure`, `quic` per CDN and service,
  and `updates`.

## Files

- `core/models.py`, `core/migrations/0166_app_usage_transport.py`
- `core/traffic.py` (`transport()`, counted in `ingest_connections` and `_store_per_device`)
- `core/cdn_report.py` (`updates()`, transport in `cdns()`)
- `core/views_traffic.py`, `core/platform_traffic.py`, `core/views_platform.py`
- `static/js/cdn-spread.js`; `templates/core/traffic.html`, `device_detail.html`, `platform/traffic.html` (script v2)
- `core/tests/test_update_transport.py`

## After pulling

```bash
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py test core.tests.test_update_transport
```

The split fills in from the next connection samples (once a minute per router).
