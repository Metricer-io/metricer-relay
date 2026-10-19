#!/bin/bash
# Rollback: removes only what install.sh added. Production containers and networks are not touched.
# Keeps /srv/metricer-relay (task evidence and the dedicated login) unless --purge is given.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); source "$HERE/common.sh"
need_root
cd /
for t in $(/usr/local/sbin/relay-worker-run list 2>/dev/null); do /usr/local/sbin/relay-worker-run kill "$t"; done
rm -f /etc/sudoers.d/metricer-relay && visudo -c >/dev/null
systemctl disable --now relay-firewall 2>/dev/null || true
rm -f /etc/systemd/system/relay-firewall.service /usr/local/sbin/relay-firewall /usr/local/sbin/relay-worker-run; systemctl daemon-reload
docker network rm relay-worker 2>/dev/null || true
docker image rm metricer-relay-worker:codex-0.162.0-alpha.17.2 metricer-relay-worker:fake \
  metricer-relay-worker:claude-2.1.303 metricer-relay-worker:claude-fake 2>/dev/null || true
rm -rf "$ETC" "$OPT"
if [[ "${1:-}" == --purge ]]; then rm -rf "$SRV"; userdel relay 2>/dev/null || true; fi
echo "removed (production untouched)"
