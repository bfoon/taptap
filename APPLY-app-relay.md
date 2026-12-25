# Public web apps of EasyHotSpot boxes (app relay)

A box's owner can give a web app a public address with one click. The box calls out to TapTap over one encrypted line;
no port is opened on the box.

## 1. Start it

Needs the relay overlay you already use for the phone app (`TAPTAP_RELAY_ENABLED=1` and `TAPTAP_RELAY_HOST` in `.env`).

    docker compose -f docker-compose.yml -f docker-compose.relay.yml up -d --build

Add `-f docker-compose.tunnel.yml` if you use the tunnel. Migration `0169` runs by itself. Open in the cloud firewall:

| Port | For |
|---|---|
| TCP 42100 | the boxes' lines |
| TCP 42000-42099 | the apps, one port each (not needed with your own apps domain, step 2) |

Check: **Platform › Public web apps** says *Running*.

Each app now has `http://RELAY-HOST:420xx`. Its **API** also has `https://YOUR-TAPTAP/gw/APP-xxxxxx/`, over TapTap's own https:
nothing more to set up for phone apps. `SITE_URL` must be set in `.env`.

## 2. https addresses for whole apps (recommended)

Use a **separate domain** (say `myapps.example`), not a part of TapTap's own: a box's app could otherwise set cookies for
TapTap in a visitor's browser.

1. DNS: `*.myapps.example` → this server.
2. A wildcard certificate: `certbot certonly --manual --preferred-challenges dns -d '*.myapps.example'`, or your DNS
   provider's certbot plugin, so that it renews by itself.
3. In `.env`: `TAPTAP_APPS_DOMAIN=myapps.example`, then the command of step 1 again.
4. In this server's nginx:

```nginx
map $http_upgrade $apps_upgrade { default upgrade; '' close; }
server {
    listen 443 ssl;
    server_name *.myapps.example;
    ssl_certificate     /etc/letsencrypt/live/myapps.example/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/myapps.example/privkey.pem;
    client_max_body_size 256m;
    location / {
        proxy_pass http://127.0.0.1:8091;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $apps_upgrade;
        proxy_buffering off;
        proxy_read_timeout 900s;
    }
}
```

## Stop an app

**Platform › Public web apps › Block**, with a reason the owner sees. Its visitors are cut off within seconds.

## Optional settings (.env)

`TAPTAP_APPS_PORTS` (42000-42099) · `TAPTAP_APPS_TUNNEL_PORT` (42100) · `TAPTAP_APPS_HTTP_PORT` (8091, this server only) ·
`APP_RELAY_MEM_LIMIT` (320m) · `TAPTAP_GW_THREADS` (4: API calls at once per web worker over TapTap's https).

`core/ehs_mux.py` is the same file as the box's `apps/docker/share/mux.py`: change both or neither.
