# Shared settings for the VPS checkpoint scripts (sourced; not executable on its own).
OPT=/opt/metricer-relay
SRV=/srv/metricer-relay
ETC=/etc/metricer-relay
PY="$OPT/venv/bin/python"
APP="$OPT/app"
SUBNET=172.30.0.0/24
SMOKE_IDS=russell.instructions.synthetic,facts.product-audience.synthetic,ref.injection-sample.synthetic
SMOKE_PROMPT_SHA=490325c7a353b04dda2daa66584fd956b205ee21f9820db6b37868be9ab384f6   # same prompt as reviewed on the Mac
log() { printf '\n== %s\n' "$*"; }
die() { echo "STOPPED: $*" >&2; exit 1; }
as_relay() { (cd / && sudo -u relay -H "$@"); }
need_root() { [[ $EUID -eq 0 && -z "${SUDO_USER:-}" ]] || die "run as root directly (ssh root@vps), not through sudo"; }
# Every running container except Relay workers: full id, name, start time (a restart changes it).
prod_state() { docker ps -q --no-trunc | xargs -r docker inspect -f '{{.Id}} {{.Name}} {{.State.StartedAt}}' | grep -v ' /relay-task_' | sort; }
