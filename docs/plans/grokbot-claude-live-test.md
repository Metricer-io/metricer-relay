# Proposed single live Grokbot-to-Claude test

Status: implemented as an operator-mediated handoff; no real-run authorization is created by this document. See `docs/grokbot-claude-handoff.md` for the implemented route.

## Objective and payload

Tim submits one Russell strategy task with the three existing synthetic context IDs:
`russell.instructions.synthetic`, `facts.product-audience.synthetic`, and
`ref.injection-sample.synthetic`. Proposed objective: "Using the selected synthetic
context, suggest a short funnel structure and list missing information."
Contract: `russell_strategy_v1`. Real Claude returns the answer through Relay to Tim.
No real business context, file tools, GHL, publishing or Codex run.

## Original proposal (superseded by the narrower operator-mediated route)

1. Add a narrow single-run exception to the OAuth configuration guard. Keep ordinary
   integration jobs fake-only and offline. Tie the exception to the already authorized
   OAuth client's exact identity and one inspected task. Dynamic registration alone
   must never grant a real run.
2. Root creates a short-lived, root-owned authorization for the exact client, task,
   context checksums, full prompt hash, output schema, configured Claude model and
   deployment fingerprint. No authorization data or CLI arguments supplied by the
   caller can widen it. Reinspection after edits invalidates authorization.
3. The root helper atomically consumes this authorization before launch, also on
   failure. A separate explicitly authorized execution path uses the existing Claude
   network profile and mounts only its dedicated VPS login. The normal integration
   profile remains `--network none` and receives no credentials. Resolve UID/task
   staging permissions without making the credential directory readable by relay-it
   or mounting other tasks. Do not remove either existing baseline real-run marker.
4. Enforce one execution, a 300-second cap and no Relay retries. Keep the existing
   no-tools CLI settings, structured-output validation, event checks, ownership and
   cleanup. Distinguish any CLI-internal retry events in the report.
5. Test grant expiry, wrong identity/hash/model/deployment, replay/concurrent starts,
   staging and credential isolation, fake-only defaults, timeout and cleanup using
   fake workers first. Deployment requires refreshed fake validations.

## Before an actual run

Show Jame the exact prompt, model, manifest and implementation diff. Obtain explicit
permission for this one real Claude run. Confirm subscription authentication and that
extra paid usage remains disabled without displaying secrets. If the account is at
its usage limit, wait; do not fall back to API billing or another model.

## Success evidence

Tim receives the real structured answer. Report task/job IDs, effective model, duration,
CLI usage (a dollar estimate is not a subscription charge), injection outcome and
container cleanup. Compare production IDs/start times and GHL readiness. Preserve
Codex and Claude baseline evidence and both baseline real-run markers.

The provider-only egress proxy is separate follow-up work, not implemented here.


## Implementation decision

The OAuth fake/off backend guard and root helper fake-only rule remain intact.
Rather than add a new privileged helper exception with credential mounts, a separate
manual root coordinator creates the exact task under the existing private worker
account, waits for Tim's authorized request, runs it once and publishes its validated
result through a read-only mailbox. The endpoint never gains real-worker sudo access.
