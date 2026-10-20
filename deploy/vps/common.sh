# Shared settings for the VPS checkpoint scripts (sourced; not executable on its own).
: "${OPT:=/opt/metricer-relay}"
: "${SRV:=/srv/metricer-relay}"
: "${ETC:=/etc/metricer-relay}"
PY="$OPT/venv/bin/python"
APP="$OPT/app"
SUBNET=172.30.0.0/24
SMOKE_IDS=russell.instructions.synthetic,facts.product-audience.synthetic,ref.injection-sample.synthetic
SMOKE_PROMPT_SHA=490325c7a353b04dda2daa66584fd956b205ee21f9820db6b37868be9ab384f6   # same prompt as reviewed on the Mac
# The Claude task's prompt differs only in naming the worker ("You are the Claude worker ...").
SMOKE_PROMPT_SHA_CLAUDE=8bdf4e6660d7372dcf8f2b50e9d8913e91dd350c7dcdd19df7ba3ec7dc34f7d0
log() { printf '\n== %s\n' "$*"; }
die() { echo "STOPPED: $*" >&2; exit 1; }
as_relay() { (cd / && sudo -u relay -H "$@"); }
need_root() { [[ $EUID -eq 0 && -z "${SUDO_USER:-}" ]] || die "run as root directly (ssh root@vps), not through sudo"; }
# Every running container except Relay workers: full id, name, start time (a restart changes it).
prod_state() { docker ps -q --no-trunc | xargs -r docker inspect -f '{{.Id}} {{.Name}} {{.State.StartedAt}}' | grep -v ' /relay-task_' | sort; }

# --- checkpoint record (checkpoint 2 writes it; checkpoint 3 requires it) ----------------
# Root-owned, outside anything the relay user can write. It pins the exact deployment that
# passed the fake validation; any change to the release, helper, configs, sudo rule,
# firewall or pinned images afterwards invalidates it.
: "${CKPT_DIR:=/var/lib/metricer-relay/checkpoints}"
: "${CKPT_OWNER_UID:=0}"
: "${HELPER_BIN:=/usr/local/sbin/relay-worker-run}"
: "${FIREWALL_BIN:=/usr/local/sbin/relay-firewall}"
: "${SUDOERS_FILE:=/etc/sudoers.d/metricer-relay}"
: "${DOCKER_BIN:=docker}"
CKPT2="$CKPT_DIR/checkpoint2-fake-validation.passed"
CKPT3="$CKPT_DIR/checkpoint3-real-run.started"
# The Claude worker has its own pair (C2/C3): a Codex validation never unlocks a Claude run.
CKPT2_CLAUDE="$CKPT_DIR/checkpoint2-claude-fake-validation.passed"
CKPT3_CLAUDE="$CKPT_DIR/checkpoint3-claude-real-run.started"
# Claimed once by handoff_operator for the single live Grokbot-to-Claude handoff; never removed by scripts.
CKPT3_HANDOFF_CLAUDE="$CKPT_DIR/checkpoint3-grokbot-claude-handoff.started"

sha_of() { if [[ -f "$1" ]]; then sha256sum "$1" | cut -d' ' -f1; else echo missing; fi; }
conf_val() { grep -E "^$1=" "$ETC/worker.conf" 2>/dev/null | cut -d= -f2-; }
image_id() { "$DOCKER_BIN" image inspect -f '{{.Id}}' "$1" 2>/dev/null || echo missing; }

fingerprint() {
  echo "release=$(basename "$(readlink -f "$APP")")"
  echo "helper_sha256=$(sha_of "$HELPER_BIN")"
  echo "firewall_sha256=$(sha_of "$FIREWALL_BIN")"
  echo "worker_conf_sha256=$(sha_of "$ETC/worker.conf")"
  echo "firewall_conf_sha256=$(sha_of "$ETC/firewall.conf")"
  echo "sudoers_sha256=$(sha_of "$SUDOERS_FILE")"
  echo "relay_codex_toml_sha256=$(sha_of "$SRV/relay.codex.toml")"
  echo "relay_claude_toml_sha256=$(sha_of "$SRV/relay.claude.toml")"
  echo "image_codex=$(image_id "$(conf_val IMAGE_CODEX)")"
  echo "image_fake=$(image_id "$(conf_val IMAGE_FAKE)")"
  echo "image_claude=$(image_id "$(conf_val IMAGE_CLAUDE)")"
  echo "image_claude_fake=$(image_id "$(conf_val IMAGE_CLAUDE_FAKE)")"
  echo "image_codex_image=$(image_id "$(conf_val IMAGE_CODEX_IMAGE)")"
  echo "image_egress_proxy=$(image_id "$(conf_val IMAGE_EGRESS_PROXY)")"
}

record_checkpoint2() {  # <task_id> <evidence dir> [record file; default: the Codex one]
  local rec=${3:-$CKPT2}
  install -d -m 0755 -o "$CKPT_OWNER_UID" "$CKPT_DIR" 2>/dev/null || mkdir -p "$CKPT_DIR"
  local tmp="$rec.tmp.$$"
  { echo "status=passed"; echo "passed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "fake_task=$1"; echo "evidence=$2"; fingerprint; } > "$tmp"
  chmod 0644 "$tmp" && mv -f "$tmp" "$rec"
}

require_checkpoint2() {  # [record file; default: the Codex one]
  local CKPT2=${1:-$CKPT2}
  [[ -f "$CKPT2" && ! -L "$CKPT2" ]] || die "no successful fake-validation checkpoint recorded ($CKPT2); run checkpoint 2 first"
  [[ -n "$(find "$CKPT2" -maxdepth 0 -user "$CKPT_OWNER_UID" ! -perm -0022 2>/dev/null)" ]] \
    || die "checkpoint record $CKPT2 is not root-owned or is writable by others"
  grep -qx 'status=passed' "$CKPT2" || die "checkpoint 2 record does not say passed"
  local want got
  want=$(grep -vE '^(status|passed_at|fake_task|evidence)=' "$CKPT2")
  got=$(fingerprint)
  if [[ "$want" != "$got" ]]; then
    echo "deployment changed since checkpoint 2 passed:" >&2
    diff <(echo "$want") <(echo "$got") >&2 || true
    die "re-run checkpoint 2 (fake validation) for the current deployment first"
  fi
  echo "checkpoint 2 record ok: $(grep -E '^(passed_at|fake_task)=' "$CKPT2" | tr '\n' ' ')"
}
