#!/bin/sh
# TapTap server hardening for a small Debian VPS (run as root). Safe to run again: every step checks first.
#
#   sh tools/server-hardening.sh                 # swap, earlyoom, fail2ban, persistent journal
#   sh tools/server-hardening.sh 77.239.124.153  # ... and block these addresses in ufw
#
# What it does, and why (Platform › Server › Overview › Server checklist shows the result):
#   1. 2 GB swap + swappiness 10   a memory spike slows the server down instead of freezing it
#   2. earlyoom                    stops the biggest process (a Celery child, never Postgres) before memory runs out
#   3. fail2ban for sshd           bans addresses that keep guessing SSH passwords (1 hour after 4 failures,
#                                  doubling each time it comes back, up to 4 weeks; 1 week after 3 bans a day)
#   4. persistent journal          crash causes (OOM kills, stalls) are still there after the reboot
# It never changes how you log in: switching SSH to keys only is the next step, done by hand (see the end).
set -eu

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
[ "$(id -u)" = 0 ] || { echo "Run as root."; exit 1; }
export DEBIAN_FRONTEND=noninteractive

say "1/4 Swap"
if [ "$(awk '/^SwapTotal/ {print $2}' /proc/meminfo)" -gt 0 ]; then
  echo "Swap already on: $(free -h | awk '/^Swap/ {print $2}')"
else
  [ -f /swapfile ] || { fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048; }
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "Swap on: 2 GB"
fi
echo 'vm.swappiness=10' > /etc/sysctl.d/99-taptap-swap.conf
sysctl -q --system

say "2/4 earlyoom and fail2ban"
apt-get update -qq
apt-get install -y -qq earlyoom fail2ban >/dev/null
# Prefer Celery and gunicorn children (restarted in a second, their task retried); never Postgres, Redis or Docker.
cat > /etc/default/earlyoom <<'EOF'
EARLYOOM_ARGS="-r 3600 --prefer ^(celery|gunicorn) --avoid ^(postgres|redis-server|dockerd|containerd|sshd|systemd)"
EOF
# Bans grow for addresses that come back (1 h, 2 h, 4 h … up to 4 weeks), and the recidive jail bans for a week
# any address banned 3 times in a day — a short fixed ban only made the same bots wait and try again.
if [ ! -f /etc/fail2ban/jail.local ] || ! grep -q 'bantime.increment' /etc/fail2ban/jail.local; then
  [ -f /etc/fail2ban/jail.local ] && cp /etc/fail2ban/jail.local /etc/fail2ban/jail.local.before-taptap
  printf '[DEFAULT]\nbantime.increment = true\nbantime.maxtime = 4w\n\n[sshd]\nenabled = true\nbackend = systemd\nmaxretry = 4\nfindtime = 1h\nbantime = 1h\n\n[recidive]\nenabled = true\nbackend = auto\nlogpath = /var/log/fail2ban.log\nbantime = 1w\nfindtime = 1d\nmaxretry = 3\n' > /etc/fail2ban/jail.local
fi
systemctl enable --now earlyoom fail2ban >/dev/null 2>&1
systemctl restart earlyoom fail2ban

say "3/4 Persistent journal"
if [ ! -d /var/log/journal ]; then
  mkdir -p /var/log/journal
  systemd-tmpfiles --create --prefix /var/log/journal 2>/dev/null || true
  systemctl restart systemd-journald
  echo "The journal is now kept across reboots."
else
  echo "Already persistent."
fi
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=300M\n' > /etc/systemd/journald.conf.d/taptap.conf
systemctl restart systemd-journald

say "4/4 Blocked addresses"
if [ "$#" -gt 0 ]; then
  if command -v ufw >/dev/null 2>&1; then
    for ip in "$@"; do ufw insert 1 deny from "$ip" >/dev/null && echo "Blocked $ip"; done
  else
    echo "ufw is not installed: apt install ufw, allow OpenSSH/80/443, then ufw enable"
  fi
else
  echo "None given."
fi

say "Done"
free -h
systemctl is-active earlyoom fail2ban | paste -sd' ' | sed 's/^/earlyoom, fail2ban: /'
cat <<'EOF'

Next, by hand (do not skip the test in step 2, or you can lock yourself out):
  1. On your computer: ssh-copy-id root@<server>
  2. Open a SECOND terminal and check you get in without a password: ssh root@<server>
  3. On the server:
       printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n' > /etc/ssh/sshd_config.d/10-taptap.conf
       sshd -t && systemctl reload ssh
EOF
