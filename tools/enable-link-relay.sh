#!/usr/bin/env bash
# Turns on the EasyHotSpot Link relay on this TapTap server (see APPLY-link-relay.md).
#
#   sudo bash tools/enable-link-relay.sh                    # finds this server's public IP by itself
#   sudo bash tools/enable-link-relay.sh relay.example.com  # or give the IP / DNS name phones should use
#
# Options:
#   --ports 40000-40999   UDP range for phones (default 40000-40999)
#   --kbps 20000          speed limit per phone in kbit/s (0 = none; default 20000)
#   --no-start            only write .env (and the firewall), don't restart the containers
#   --no-firewall         don't touch ufw / firewalld
#
# What it does:
#   1. backs up .env, then sets TAPTAP_RELAY_ENABLED=1, TAPTAP_RELAY_HOST, TAPTAP_RELAY_PORTS, TAPTAP_RELAY_KBPS
#      (existing lines are updated, nothing else in .env changes; safe to run again)
#   2. opens the UDP range in ufw or firewalld when one is active
#   3. starts TapTap with the relay overlay (and the tunnel overlay when this server uses the tunnel);
#      the web container runs the database migration by itself
#   4. checks the relay is listening
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)
ENV_FILE="$ROOT/.env"

HOST=""
PORTS="40000-40999"
KBPS="20000"
START=1
FIREWALL=1
while [ $# -gt 0 ]; do
  case "$1" in
    --ports) PORTS="${2:?--ports needs a range like 40000-40999}"; shift 2 ;;
    --kbps) KBPS="${2:?--kbps needs a number}"; shift 2 ;;
    --no-start) START=0; shift ;;
    --no-firewall) FIREWALL=0; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    -*) echo "Unknown option $1 (see --help)"; exit 1 ;;
    *) HOST="$1"; shift ;;
  esac
done

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗\033[0m %s\n' "$*"; exit 1; }

echo "EasyHotSpot Link relay — $ROOT"

[ -f "$ENV_FILE" ] || die ".env not found in $ROOT (run this from the TapTap folder)"
[ -f "$ROOT/docker-compose.relay.yml" ] || die "docker-compose.relay.yml missing: unzip taptap-link-relay.zip here first"
[[ "$PORTS" =~ ^([0-9]{4,5})-([0-9]{4,5})$ ]] || die "--ports must look like 40000-40999"
LO=${BASH_REMATCH[1]}; HI=${BASH_REMATCH[2]}
{ [ "$LO" -ge 1024 ] && [ "$HI" -le 65535 ] && [ "$LO" -lt "$HI" ]; } || die "--ports: use a range between 1024 and 65535"
[ $(( (HI - LO + 1) % 2 )) -eq 0 ] || warn "odd number of ports: the last one stays unused (each phone takes 2)"
[[ "$KBPS" =~ ^[0-9]+$ ]] || die "--kbps must be a number"

env_get() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | tr -d '"'"'"'\r' || true; }

# ── 1. which address phones use
public_ip() {
  local ip=""
  for u in https://api.ipify.org https://ifconfig.me https://icanhazip.com; do
    ip=$(curl -4 -fsS --max-time 6 "$u" 2>/dev/null | tr -d '[:space:]') || true
    [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && { echo "$ip"; return; }
  done
}
MY_IP=$(public_ip || true)

if [ -z "$HOST" ]; then
  HOST=$(env_get TAPTAP_RELAY_HOST)
  [ -n "$HOST" ] || HOST=$(env_get TAPTAP_WG_ENDPOINT | sed -E 's/:[0-9]+$//')
  [ -n "$HOST" ] || HOST="$MY_IP"
fi
[ -n "$HOST" ] || die "could not find this server's public IP: run again with it, e.g. bash $0 203.0.113.10"
HOST=${HOST#http://}; HOST=${HOST#https://}; HOST=${HOST%%/*}; HOST=${HOST%%:*}

# a DNS name behind Cloudflare's orange cloud (or any proxy) can't carry UDP: phones would never get through
if ! [[ "$HOST" =~ ^[0-9.]+$ ]]; then
  RESOLVED=$(getent ahostsv4 "$HOST" 2>/dev/null | awk 'NR==1{print $1}' || true)
  if [ -z "$RESOLVED" ]; then
    warn "$HOST does not resolve yet — phones need it to point at this server"
  elif [ -n "$MY_IP" ] && [ "$RESOLVED" != "$MY_IP" ]; then
    warn "$HOST points to $RESOLVED, but this server is $MY_IP."
    warn "If it is behind Cloudflare's proxy (orange cloud), use a grey-cloud name or the IP: UDP can't pass the proxy."
  elif [ -n "$MY_IP" ]; then
    ok "$HOST points to this server ($RESOLVED)"
  else
    ok "$HOST resolves to $RESOLVED (could not look up this server's own public IP to compare)"
  fi
fi

# ── 2. .env
BACKUP="$ENV_FILE.bak-$(date +%Y%m%d-%H%M%S)"
cp -p "$ENV_FILE" "$BACKUP"

env_set() {  # update KEY=… in place, or add it at the end; keeps the file's owner and mode
  local tmp
  tmp=$(mktemp)
  awk -v k="$1" -v v="$2" '
    BEGIN { done = 0 }
    $0 ~ "^[[:space:]]*(export[[:space:]]+)?" k "=" { if (!done) print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

# a final newline, so an added line never sticks to the last one
[ -z "$(tail -c1 "$ENV_FILE")" ] || echo >> "$ENV_FILE"
grep -q "EasyHotSpot Link relay" "$ENV_FILE" || printf '\n# EasyHotSpot Link relay (tools/enable-link-relay.sh)\n' >> "$ENV_FILE"
env_set TAPTAP_RELAY_ENABLED 1
env_set TAPTAP_RELAY_HOST "$HOST"
env_set TAPTAP_RELAY_PORTS "$PORTS"
env_set TAPTAP_RELAY_KBPS "$KBPS"
ok ".env: TAPTAP_RELAY_ENABLED=1, TAPTAP_RELAY_HOST=$HOST, TAPTAP_RELAY_PORTS=$PORTS, TAPTAP_RELAY_KBPS=$KBPS"
ok "backup of the old .env: $(basename "$BACKUP")"

# ── 3. firewall on this machine
if [ "$FIREWALL" = 1 ]; then
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep "Status: active" >/dev/null; then
    ufw allow "$LO:$HI/udp" comment 'EasyHotSpot Link relay' >/dev/null && ok "ufw: UDP $LO-$HI open"
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd --permanent --add-port="$LO-$HI/udp" >/dev/null && firewall-cmd --reload >/dev/null \
      && ok "firewalld: UDP $LO-$HI open"
  else
    ok "no local firewall active (ufw / firewalld)"
  fi
fi

# ── 4. start
if [ "$START" = 1 ]; then
  if docker compose version >/dev/null 2>&1; then DC=(docker compose)
  elif command -v docker-compose >/dev/null 2>&1; then DC=(docker-compose)
  else die "docker compose not found (or run with --no-start)"; fi

  FILES=(-f docker-compose.yml)
  # keep the tunnel overlay if this server uses TapTap Tunnel
  if [ -f docker-compose.tunnel.yml ] && { [ -n "$(env_get TAPTAP_WG_ENDPOINT)" ] || docker ps --format '{{.Names}}' | grep -- '-tunnel-' >/dev/null; }; then
    FILES+=(-f docker-compose.tunnel.yml)
  fi
  FILES+=(-f docker-compose.relay.yml)
  echo "  … ${DC[*]} ${FILES[*]} up -d --build   (a few minutes)"
  "${DC[@]}" "${FILES[@]}" up -d --build
  ok "containers started"

  # the relay waits for the web container's migration, then opens its ports
  printf '  … waiting for the relay'
  READY=0
  for _ in $(seq 1 60); do
    if "${DC[@]}" "${FILES[@]}" logs --tail 50 link-relay 2>/dev/null | grep "TapTap Link relay on UDP" >/dev/null; then READY=1; break; fi
    printf '.'; sleep 3
  done
  echo
  if [ "$READY" = 1 ]; then
    ok "relay running on UDP $LO-$HI"
    PAIRS=$(ss -lun 2>/dev/null | awk -v lo="$LO" -v hi="$HI" '{n=split($4,a,":"); p=a[n]} p>=lo && p<=hi' | wc -l || true)
    ok "$PAIRS UDP port(s) open for phones now (2 per paired phone; 0 is normal before the first pairing)"
  else
    warn "the relay did not report ready in 3 minutes. Look at: ${DC[*]} ${FILES[*]} logs link-relay"
  fi
fi

cat <<EOF

Done. Still to do:
  • Cloud firewall / security group (AWS, Hetzner, DigitalOcean…): allow UDP $LO-$HI from anywhere.
    This machine's own firewall is handled above; the provider's is not.
  • On each EasyHotSpot box: System → Phone app & tunnel → Relay: "TapTap Network relay" → Save,
    then pair the phone again (Pair a phone → scan) so it learns the relay path.
EOF
