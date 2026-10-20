#!/bin/bash
# CHECKPOINT 1 (deployment). Run as root on the VPS from the unpacked release:
#   bash deploy/vps/install.sh
# Installs Relay and the isolated worker next to production without restarting anything.
# Ends by asking Jame to create the dedicated device login (interactive).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); SRC=$(cd "$HERE/../.." && pwd)
source "$HERE/common.sh"
need_root
cd /
ID=$(basename "$SRC")   # the release folder name, e.g. metricer-relay-20261020-0123456789ab
[[ "$ID" =~ ^metricer-relay-[0-9]{8}-[0-9a-f]{12}$ ]] || die "run from an unpacked release folder (got $ID)"
[[ -f "$SRC/pyproject.toml" && -f "$SRC/deploy/vps/relay-worker-run" ]] || die "not a Relay release tree"
mkdir -p /root/metricer-relay-deploy; LOGDIR=/root/metricer-relay-deploy/$ID-$(date -u +%Y%m%dT%H%M%SZ); mkdir -p "$LOGDIR"
exec > >(tee -a "$LOGDIR/install.log") 2>&1
log "release $ID, log $LOGDIR"

log "preflight"
[[ "$(uname -m)" == x86_64 ]] || die "expected x86_64"
command -v docker >/dev/null || die "docker missing"
docker info --format '{{.InitBinary}}' | grep -q . || die "docker-init (for --init) not available"
iptables -S DOCKER-USER >/dev/null || die "DOCKER-USER chain missing"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "python3 >= 3.11 required"
for n in $(docker network ls -q); do
  s=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$n")
  name=$(docker network inspect -f '{{.Name}}' "$n")
  [[ "$name" == relay-worker ]] && continue
  [[ " $s " == *" $SUBNET "* ]] && die "subnet $SUBNET already used by network $name"
done
ip link show br-relay >/dev/null 2>&1 && ! docker network inspect relay-worker >/dev/null 2>&1 && die "br-relay exists but is not relay-worker"
prod_state > "$LOGDIR/production-before.txt"; cat "$LOGDIR/production-before.txt"

log "1. relay user and folders"
getent passwd relay >/dev/null || useradd --system --user-group --home-dir "$SRV" --no-create-home --shell /usr/sbin/nologin relay
# The internet-facing integration endpoint (install-it.sh) runs as its own user: no access to /srv/metricer-relay.
getent passwd relay-it >/dev/null || useradd --system --user-group --home-dir /srv/metricer-relay-it --no-create-home --shell /usr/sbin/nologin relay-it
install -d -m 0755 -o root -g root "$OPT" "$OPT/releases" "$ETC"
install -d -m 0750 -o root -g relay "$SRV"
install -d -m 0700 -o relay -g relay "$SRV/data" "$SRV/data/tasks" "$SRV/credentials" "$SRV/credentials/codex-home" \
  "$SRV/credentials/claude-home"

log "2. code at $OPT/releases/$ID (root-owned, read-only to relay)"
if [[ ! -d "$OPT/releases/$ID" ]]; then
  cp -a "$SRC" "$OPT/releases/$ID.tmp" && chown -R root:root "$OPT/releases/$ID.tmp" && chmod -R go-w "$OPT/releases/$ID.tmp"
  mv "$OPT/releases/$ID.tmp" "$OPT/releases/$ID"
fi
ln -sfn "$OPT/releases/$ID" "$APP"

log "3. python environment"
python3 -c 'import ensurepip' 2>/dev/null || { apt-get update -q && apt-get install -y -q python3-venv; }
[[ -x "$PY" ]] || python3 -m venv "$OPT/venv"
"$PY" -m pip install -q --disable-pip-version-check -r "$APP/requirements.lock"
"$PY" -m pip install -q --disable-pip-version-check --no-deps --no-build-isolation "$APP" 2>/dev/null \
  || "$PY" -m pip install -q --disable-pip-version-check --no-deps "$APP"
"$PY" -m pip install -q --disable-pip-version-check -r "$APP/requirements-image.lock"
"$PY" -c 'import metricer_relay, fastmcp; print("metricer_relay ok, fastmcp", fastmcp.__version__)'

log "4. worker images (pinned base, verified Codex and Claude Code)"
docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target codex -t metricer-relay-worker:codex-0.162.0-alpha.17.2 "$APP"
docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target fake -t metricer-relay-worker:fake "$APP"
docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target claude -t metricer-relay-worker:claude-2.1.303 "$APP"
docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target claude-fake -t metricer-relay-worker:claude-fake "$APP"
docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target egress-proxy -t metricer-relay-worker:egress-proxy "$APP"
CODEX_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:codex-0.162.0-alpha.17.2)
FAKE_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:fake)
CLAUDE_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:claude-2.1.303)
CLAUDE_FAKE_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:claude-fake)
EGRESS_PROXY_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:egress-proxy)
echo "codex image $CODEX_ID"; echo "fake image  $FAKE_ID"
echo "claude image $CLAUDE_ID"; echo "claude-fake image $CLAUDE_FAKE_ID"; echo "egress-proxy image $EGRESS_PROXY_ID"

docker build -q -f "$APP/deploy/vps/Dockerfile.worker" --target codex-image -t metricer-relay-worker:codex-image "$APP"
CODEX_IMAGE_ID=$(docker image inspect -f '{{.Id}}' metricer-relay-worker:codex-image)

log "5. worker network"
docker network inspect relay-worker >/dev/null 2>&1 || docker network create --driver bridge --subnet "$SUBNET" \
  -o com.docker.network.bridge.name=br-relay -o com.docker.network.bridge.enable_icc=false relay-worker

log "6. helper config and firewall config"
sed -e "s/^IMAGE_CODEX_ID=.*/IMAGE_CODEX_ID=$CODEX_ID/" -e "s/^IMAGE_FAKE_ID=.*/IMAGE_FAKE_ID=$FAKE_ID/" \
    -e "s/^IMAGE_CLAUDE_ID=.*/IMAGE_CLAUDE_ID=$CLAUDE_ID/" -e "s/^IMAGE_CLAUDE_FAKE_ID=.*/IMAGE_CLAUDE_FAKE_ID=$CLAUDE_FAKE_ID/" \
    -e "s/^IMAGE_EGRESS_PROXY_ID=.*/IMAGE_EGRESS_PROXY_ID=$EGRESS_PROXY_ID/" \
    -e "s/^IMAGE_CODEX_IMAGE_ID=.*/IMAGE_CODEX_IMAGE_ID=$CODEX_IMAGE_ID/" \
    -e "s/^RUN_UID=.*/RUN_UID=$(id -u relay)/" -e "s/^RUN_GID=.*/RUN_GID=$(id -g relay)/" \
    -e "s/^IT_UID=.*/IT_UID=$(id -u relay-it)/" -e "s/^IT_GID=.*/IT_GID=$(id -g relay-it)/" \
    "$APP/deploy/vps/worker.conf.example" > "$ETC/worker.conf.new"
grep -v '^#' "$ETC/worker.conf.new" | grep -q '<' && die "worker.conf still has placeholders"   # comments may contain <...>
install -m 0644 -o root -g root "$ETC/worker.conf.new" "$ETC/worker.conf" && rm -f "$ETC/worker.conf.new"
RES=/run/systemd/resolve/resolv.conf; [[ -f $RES ]] || RES=/etc/resolv.conf
DNS=$(awk '/^nameserver/ && $2 ~ /^[0-9.]+$/ && $2 !~ /^127\./ {print $2}' "$RES" | tr '\n' ' ')
[[ -n "$DNS" ]] || die "no upstream IPv4 DNS servers found in $RES"
printf 'DNS_SERVERS=%s\n' "${DNS% }" > "$ETC/firewall.conf"; chmod 0644 "$ETC/firewall.conf"; cat "$ETC/firewall.conf"

log "7. helper, firewall service, sudo rule"
install -m 0755 -o root -g root "$APP/deploy/vps/relay-worker-run" /usr/local/sbin/relay-worker-run
install -m 0755 -o root -g root "$APP/deploy/vps/relay-firewall" /usr/local/sbin/relay-firewall
install -m 0644 -o root -g root "$APP/deploy/vps/relay-firewall.service" /etc/systemd/system/relay-firewall.service
systemctl daemon-reload && systemctl enable --now relay-firewall && systemctl restart relay-firewall
/usr/local/sbin/relay-firewall show
visudo -cf "$APP/deploy/vps/sudoers.relay" && install -m 0440 -o root -g root "$APP/deploy/vps/sudoers.relay" /etc/sudoers.d/metricer-relay
visudo -c >/dev/null

log "8. relay configs"
for f in relay.fake.toml relay.codex.toml relay.claude-fake.toml relay.claude.toml; do install -m 0640 -o root -g relay "$APP/deploy/vps/$f" "$SRV/$f"; done

log "9. production unchanged?"
prod_state > "$LOGDIR/production-after.txt"
diff -u "$LOGDIR/production-before.txt" "$LOGDIR/production-after.txt" && echo "production containers: same ids, none restarted"

log "DEPLOYED $ID. Next (still checkpoint 1), the dedicated logins (only those not yet created):"
echo "  /usr/local/sbin/relay-worker-run login device      # Codex: shows a code; approve it in your browser"
echo "  /usr/local/sbin/relay-worker-run login claude      # Claude: shows a URL; paste the code back (add 'console' for API billing)"
echo "Then checkpoint 2: bash $APP/deploy/vps/validate-fake.sh [codex|claude]"
