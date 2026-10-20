#!/bin/bash
# Integration endpoint for Grokbot (fake workers only). Run as root on the VPS AFTER install.sh:
#   bash /opt/metricer-relay/app/deploy/vps/install-it.sh
# Adds: /srv/metricer-relay-it (own data dir + DB), metricer-relay-it.service (relay-it user, 127.0.0.1:8766),
# operator test tokens (hashes on the server; clear tokens only in root-only files under /root/metricer-relay-it/),
# the OAuth folder, and ONE Traefik file /etc/traefik/dynamic/metricer-relay.yml. The service starts only
# once the owner sign-in exists: the owner runs `oauth owner-setup` (printed below) and re-runs this. No other Traefik file, router or container
# is touched and nothing is restarted except this new service. Re-run after the DNS record exists to switch
# the route to a Let's Encrypt certificate.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); source "$HERE/common.sh"
need_root
cd /
IT=/srv/metricer-relay-it; HOST=relay.metricer.io; DYN=/etc/traefik/dynamic; SECRETS=/root/metricer-relay-it
getent passwd relay-it >/dev/null || die "relay-it user missing; run install.sh from this release first"
grep -q "^IT_UID=$(id -u relay-it)$" "$ETC/worker.conf" || die "worker.conf has no integration profile for relay-it; run install.sh first"
[[ -d $DYN ]] || die "$DYN (Traefik file provider) not found"
prod_state > /tmp/relay-it-prod-before.txt

log "1. folders and config"
install -d -m 0750 -o root -g relay-it "$IT"
install -d -m 0700 -o relay-it -g relay-it "$IT/data" "$IT/data/tasks"
install -m 0640 -o root -g relay-it "$APP/deploy/vps/relay.it.toml" "$IT/relay.it.toml"
install -d -m 0700 -o relay-it -g relay-it "$IT/oauth"
# Public service can read operator approvals/results, but cannot create or arm them.
install -d -m 0755 -o root -g root /var/lib/metricer-relay /var/lib/metricer-relay/handoffs
install -d -m 0700 -o root -g root "$SECRETS"
# Token hashes: written by root (add-token below), only readable by the service, which cannot add tokens.
[[ -f $IT/tokens ]] || install -m 0640 -o root -g relay-it /dev/null "$IT/tokens"
chown root:relay-it "$IT/tokens"; chmod 0640 "$IT/tokens"

log "2. operator test tokens (created once; the clear token goes only to a root-only file)"
for client in it-operator it-ownership-probe; do
  if [[ -f "$SECRETS/$client.token" ]]; then echo "$client: token exists (kept)"; continue; fi
  (umask 077; "$PY" -m metricer_relay --config "$IT/relay.it.toml" add-token "$client" 2> "$SECRETS/$client.out" >/dev/null) \
    || { rm -f "$SECRETS/$client.out"; die "add-token failed for $client"; }
  tail -1 "$SECRETS/$client.out" > "$SECRETS/$client.token"; rm -f "$SECRETS/$client.out"; chmod 0600 "$SECRETS/$client.token"
  echo "$client: token created -> $SECRETS/$client.token (root only)"
done
ls -l "$IT/tokens"; cut -d' ' -f1 "$IT/tokens"

log "3. owner sign-in (OAuth)"
OWNER="$IT/oauth/owner.json"
if [[ ! -f $OWNER ]]; then
  echo "No owner sign-in yet. Run this yourself in your SSH session (it asks for a passphrase and shows an"
  echo "authenticator secret only in your terminal), then re-run install-it.sh:"
  echo "  runuser -u relay-it -- $PY -m metricer_relay --config $IT/relay.it.toml oauth owner-setup"
  log "STOPPED BEFORE STARTING THE SERVICE (no owner sign-in). Nothing is routed yet."
  exit 0
fi
[[ $(stat -c '%U %a' "$OWNER") == "relay-it 600" ]] || die "$OWNER must be owned by relay-it with mode 600"
echo "owner sign-in present ($(stat -c '%U %a' "$OWNER"))"

log "4. service"
install -m 0644 -o root -g root "$APP/deploy/vps/metricer-relay-it.service" /etc/systemd/system/metricer-relay-it.service
systemctl daemon-reload && systemctl enable metricer-relay-it >/dev/null && systemctl restart metricer-relay-it
for _ in $(seq 1 30); do ss -ltn | grep -q '127.0.0.1:8766 ' && break; sleep 1; done
ss -ltnp | grep ':8766 ' || die "metricer-relay-it is not listening on 127.0.0.1:8766"
ss -ltn | grep -q '0.0.0.0:8766 \|\[::\]:8766 ' && die "8766 must listen on loopback only"

log "5. Traefik route (one new file, written atomically)"
ip=$(getent ahostsv4 "$HOST" | awk 'NR==1{print $1}')
if [[ -n "$ip" ]] && ip -4 addr | grep -q "inet $ip/"; then tls='{certResolver: letsencrypt}'; echo "$HOST -> $ip (this host): Let's Encrypt certificate"
else tls='{}'; echo "$HOST has no DNS record pointing here yet: route served with Traefik's default certificate (not trusted) until you re-run this after adding DNS"; fi
sed "s/__TLS__/$tls/" "$APP/deploy/vps/traefik-metricer-relay.yml.template" > /tmp/metricer-relay.yml.new
python3 -c 'import sys,yaml; yaml.safe_load(open(sys.argv[1]))' /tmp/metricer-relay.yml.new 2>/dev/null \
  || grep -q "rule:" /tmp/metricer-relay.yml.new || die "rendered Traefik file is invalid"
install -m 0644 -o root -g root /tmp/metricer-relay.yml.new "$DYN/.metricer-relay.yml.tmp" && mv -f "$DYN/.metricer-relay.yml.tmp" "$DYN/metricer-relay.yml"
rm -f /tmp/metricer-relay.yml.new; sleep 3

log "6. production unchanged?"
prod_state > /tmp/relay-it-prod-after.txt
diff -u /tmp/relay-it-prod-before.txt /tmp/relay-it-prod-after.txt && echo "production containers: same ids, none restarted"
log "INTEGRATION ENDPOINT INSTALLED: https://$HOST/mcp (OAuth; owner approval required). Server-side test: $APP/scripts/it_handoff_test.py"
