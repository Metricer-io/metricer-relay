#!/bin/bash
# CHECKPOINT 2 (fake-worker validation). Run as root on the VPS after checkpoint 1 and the login:
#   bash /opt/metricer-relay/app/deploy/vps/validate-fake.sh            # Codex family
#   bash /opt/metricer-relay/app/deploy/vps/validate-fake.sh claude     # Claude family (C2): claude-fake image,
#        Claude flags and /claude-home; readiness checks the claude image, login and api.anthropic.com TLS
# Full readiness (isolation probes, egress blocks, codex login, `codex doctor`: GET /models and a
# WebSocket handshake, no inference), then one synthetic task through the fake image: no provider call.
# On success it records a root-owned checkpoint (common.sh: record_checkpoint2) that checkpoint 3 requires.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); source "$HERE/common.sh"
need_root
cd /
FAMILY=${1:-codex}
case "$FAMILY" in
  codex)  CFG=$SRV/relay.fake.toml; WORKER=codex; SHA=$SMOKE_PROMPT_SHA; REC=$CKPT2; TAG=checkpoint2 ;;
  claude) CFG=$SRV/relay.claude-fake.toml; WORKER=claude; SHA=$SMOKE_PROMPT_SHA_CLAUDE; REC=$CKPT2_CLAUDE; TAG=checkpoint2-claude ;;
  *) die "usage: validate-fake.sh [codex|claude]" ;;
esac
OUT=$SRV/data/$TAG-$(date -u +%Y%m%dT%H%M%SZ)
as_relay mkdir -p "$OUT"

log "readiness ($CFG)"
as_relay "$PY" -m metricer_relay --config "$CFG" readiness | tee /dev/stderr | as_relay tee "$OUT/readiness.json" >/dev/null || true
"$PY" -c 'import json,sys; r=json.load(open(sys.argv[1])); bad=[k for k,v in r["checks"].items() if not v["ok"]]; print("ready", r["ready"], "failing:", bad or "none"); sys.exit(0 if r["ready"] else 1)' "$OUT/readiness.json" \
  || die "readiness failed; nothing was run"

log "fake synthetic task: submit + inspect"
as_relay "$PY" "$APP/scripts/submit_and_inspect.py" --config "$CFG" --caller local-operator --worker "$WORKER" --key "vps-fake-$WORKER-$(date -u +%s)" \
  --ids "$SMOKE_IDS" --objective "$(cat "$HERE/smoke-objective.txt")" --expect-prompt-sha "$SHA" --out-dir "$OUT" > "$OUT/inspect.json" \
  || { cat "$OUT/inspect.json"; die "inspect failed or prompt differs from the reviewed one"; }
TASK=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["task_id"])' "$OUT/inspect.json")
HASH=$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifest_hash"])' "$OUT/inspect.json")
cat "$OUT/inspect.json"

log "fake run (no provider)"
as_relay "$PY" "$APP/scripts/run_inspected_task.py" --config "$CFG" --caller local-operator "$TASK" "$HASH" | as_relay tee "$OUT/result.txt"
grep -q '"state": "succeeded"' "$OUT/result.txt" || die "fake run did not succeed (see $OUT/result.txt)"
[[ -z "$(/usr/local/sbin/relay-worker-run list)" ]] || die "a worker container is still running"
record_checkpoint2 "$TASK" "$OUT" "$REC"
cat "$REC"
log "CHECKPOINT 2 ($FAMILY) PASSED: readiness ok, fake run succeeded in the isolated container, nothing left running.
Recorded $REC (the $FAMILY real run requires it and an unchanged deployment). Evidence: $OUT"
