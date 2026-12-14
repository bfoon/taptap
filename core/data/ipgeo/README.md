# Offline IP → country table (core/ip_geo.py)

Copied unchanged from EasyHotSpot (`apps/analytics/data/`), where `build/build_geo.py` makes it:

* `ipv4-country.bin` — IPv4 ranges → country, from the Regional Internet Registries' delegation files (NRO, via
  ip-location-db), licensed **CC BY 4.0**.
* `countries.json` — each country's name and centre (Natural Earth, public domain).

TapTap uses it only when no online lookup answers: a box is then placed at its country's centre.
