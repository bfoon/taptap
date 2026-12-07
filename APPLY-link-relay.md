# EasyHotSpot Link relay on TapTap

Lets the EasyHotSpot phone app reach EasyHotSpot boxes that sit behind carrier NAT. Boxes connected to
TapTap use their TapTap token; nothing else is set up on the box (System → Phone app & tunnel →
Relay: TapTap Network relay).

The relay copies WireGuard packets between the phone and the box and cannot read them. It forwards only
packets shaped like WireGuard, and it limits speed per phone.

## Apply — one command

```
sudo bash tools/enable-link-relay.sh            # or: … enable-link-relay.sh relay.example.com
```

It backs up `.env` and sets the relay lines in it, opens UDP 40000-40999 in ufw / firewalld, starts TapTap
with the relay (and the tunnel overlay if you use it), and checks the relay is listening. You still open
the UDP range in your cloud provider's firewall. Options: `--ports`, `--kbps`, `--no-start`, `--no-firewall`.

## Apply — by hand

1. `python manage.py migrate` (adds `core_linkrelaypair`).
2. In `.env`:
   ```
   TAPTAP_RELAY_ENABLED=1
   TAPTAP_RELAY_HOST=<public IP or UNPROXIED DNS name of this server>
   # optional: TAPTAP_RELAY_PORTS=40000-40999  TAPTAP_RELAY_KBPS=20000
   ```
3. Start: `docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build`
   (add `-f docker-compose.tunnel.yml` too if you use the tunnel).
4. Open **UDP 40000-40999** in the cloud firewall.

## API (box → TapTap, `Authorization: Bearer ttl_…`)

- `POST /api/appliance/v1/link-relay/alloc` with `{"device": "phone-…"}` → `{host, phone_port, box_port}` (the ports stay the same for a phone)
- `POST /api/appliance/v1/link-relay/release` with `{"device": …}`
- `POST /api/appliance/v1/link-relay/health`

Tests: `core/tests/test_link_relay.py`. `core/ehs_relay.py` is the same file as `relay/ehs_relay.py` in
EasyHotSpot; keep the two in step.
