#!/bin/bash
# Activate privately reviewed Hub exports and bounded policies AFTER install.sh.
# Usage: activate-content.sh /root/metricer-relay-private-import
# The folder contains contexts/, assets/, content-dispatch.json, image-dispatch.json, REVIEW.json.
# Operator-only. No model calls, token display, GHL writes or baseline lock changes.
set -euo pipefail
[[ $EUID -eq 0 && -z ${SUDO_USER:-} ]] || { echo 'root only'; exit 1; }
IMPORT=${1:?private reviewed import folder required}
[[ $IMPORT == /root/metricer-relay-private-import && -d $IMPORT && ! -L $IMPORT ]] || exit 1
APP=/opt/metricer-relay/app; PY=/opt/metricer-relay/venv/bin/python
# Validate reviewed content, limits, asset registry and pinned code before copying anything.
"$PY" - "$IMPORT" <<'PY'
import sys,json,hashlib
from pathlib import Path
from metricer_relay.registry import load_registry
from metricer_relay.images.render import Assets
p=Path(sys.argv[1]);reg=load_registry(p/'contexts')
assert reg.status=='approved' and reg.synthetic is False
policy=json.loads((p/'content-dispatch.json').read_text());image=json.loads((p/'image-dispatch.json').read_text())
assert policy['endpoint_uid']==994 and policy['dispatcher_uid']==997
assert policy['caller']==image['caller'] and policy['codex_model']==image['model']
assert policy['max_runs_total']<=6 and image['max_runs_total']<=3
for role,r in policy['roles'].items():
 total=0
 for x in r['context']:
  c=reg.load(x['id'],role,64000)
  assert c.entry.approval=='approved' and c.entry.sha256==x['sha256'] and c.entry.type==x['type']
  assert len(c.text)==x['chars'];total+=len(c.text)
 assert total<=16000
assets=Assets.load(p/'assets/assets.json')
assert set(image['asset_ids'])==set(assets.entries)
sha=lambda f:hashlib.sha256(f.read_bytes()).hexdigest()
assert sha(p/'assets/assets.json')==image['asset_registry_sha256']
from metricer_relay.images import provider,render
assert sha(Path(provider.__file__))==image['provider_sha256']
assert sha(Path(render.__file__))==image['renderer_sha256']
print('private import: source hashes, role privacy, limits and original assets verified')
PY
getent group relay-exchange >/dev/null || groupadd --system relay-exchange
usermod -a -G relay-exchange relay; usermod -a -G relay-exchange relay-it
install -d -m 0750 -o root -g relay /srv/metricer-relay/private
[[ ! -e /srv/metricer-relay/private/contexts && ! -e /srv/metricer-relay/private/assets ]] || { echo 'private import already exists; never overwrite silently'; exit 1; }
cp -a "$IMPORT/contexts" /srv/metricer-relay/private/contexts
cp -a "$IMPORT/assets" /srv/metricer-relay/private/assets
chown -R root:relay /srv/metricer-relay/private
find /srv/metricer-relay/private -type d -exec chmod 0750 {} +
find /srv/metricer-relay/private -type f -exec chmod 0640 {} +
install -m 0644 -o root -g root "$IMPORT/content-dispatch.json" /etc/metricer-relay/content-dispatch.json
install -m 0644 -o root -g root "$IMPORT/image-dispatch.json" /etc/metricer-relay/image-dispatch.json
install -d -m 0750 -o root -g relay-exchange /var/lib/metricer-relay/content-dispatch /var/lib/metricer-relay/image-dispatch
install -d -m 2750 -o relay-it -g relay-exchange /var/lib/metricer-relay/content-dispatch/inbox /var/lib/metricer-relay/image-dispatch/inbox
install -d -m 2750 -o relay -g relay-exchange /var/lib/metricer-relay/content-dispatch/outbox /var/lib/metricer-relay/image-dispatch/results
install -d -m 0700 -o relay -g relay /var/lib/metricer-relay/content-dispatch/state /var/lib/metricer-relay/image-dispatch/state
cat > /srv/metricer-relay/relay.content.toml <<'TOML'
[relay]
data_dir = "/srv/metricer-relay/data"
context_root = "/srv/metricer-relay/private/contexts"
worker = "codex"
[isolation]
mode = "linux-container"
[codex]
model = "gpt-6.1-sol"
[claude]
backend = "off"
[dispatch]
mailbox = "/var/lib/metricer-relay/content-dispatch"
policy = "/etc/metricer-relay/content-dispatch.json"
[images]
policy = "/etc/metricer-relay/image-dispatch.json"
TOML
chown root:relay /srv/metricer-relay/relay.content.toml; chmod 0640 /srv/metricer-relay/relay.content.toml
# The public service remains fake/off. Preserve its existing OAuth owner, DB, tokens and handoff.
cp -a /srv/metricer-relay-it/relay.it.toml "$IMPORT/relay.it.before.toml"
cat >> /srv/metricer-relay-it/relay.it.toml <<'TOML'

[dispatch]
mailbox = "/var/lib/metricer-relay/content-dispatch"
policy = "/etc/metricer-relay/content-dispatch.json"
[images]
policy = "/etc/metricer-relay/image-dispatch.json"
TOML
"$PY" - <<'PY'
from pathlib import Path
from metricer_relay.config import load_config
from metricer_relay import dispatch
from metricer_relay.images.jobs import policy
for file in ('/srv/metricer-relay-it/relay.it.toml','/srv/metricer-relay/relay.content.toml'):load_config(Path(file))
dispatch.load_policy(Path('/etc/metricer-relay/content-dispatch.json'));policy(Path('/etc/metricer-relay/image-dispatch.json'))
PY
install -m 0644 -o root -g root "$APP/deploy/vps/metricer-relay-content.service" /etc/systemd/system/metricer-relay-content.service
systemctl daemon-reload
systemctl restart metricer-relay-it
systemctl enable --now metricer-relay-content
printf 'Content services activated. Policies bound to reviewed hashes and expiring allowances. No model run started.\n'
