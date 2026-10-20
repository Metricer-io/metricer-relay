# One supervised Grokbot-to-Claude test

This is a single operator-mediated test, not unattended general-purpose model access.
The public endpoint never runs a real CLI, sees provider credentials or gets another
sudo command. Its normal fake containers keep `--network none`. Claude's private
worker uses the already validated main account, container policy and dedicated VPS
subscription login. No credentials are copied from the Mac.

## Data flow

Tim -> OAuth MCP submit/inspect -> exact synthetic task.
Operator prepare -> root-owned review pack + private inspected Claude task (no run).
Jame reviews and approves -> operator arms the exact task for 10 minutes.
Tim start -> endpoint waits -> operator consumes approval and runs private worker once.
Validated result -> root-owned read-only mailbox -> endpoint validates again -> Tim.

Only the three known synthetic IDs, fixed objective, Russell role and strategy JSON
contract are accepted. The preparation binds the OAuth identity, endpoint manifest,
private task/manifest, full prompt hash, model, helper/image/config deployment and
mode. An edit or deployment change requires a newly prepared task and new review.

## Prepare, never run

Tim submits `worker: "claude"`, `role_id: "russell"`, `relay_opt_in: true`,
`output_contract: "russell_strategy_v1"` and these IDs in order:

- `russell.instructions.synthetic`
- `facts.product-audience.synthetic`
- `ref.injection-sample.synthetic`

Exact objective:

> Using the selected synthetic context, suggest a short funnel structure and list missing information.

Tim calls `inspect_context` and reports the task ID and full manifest hash. He does
not call `start_job` yet. The manifest labels this an operator-mediated route.

In root's own SSH session (not an MCP tool), prepare a real review pack without inference:

```sh
/opt/metricer-relay/venv/bin/python -I -m metricer_relay.handoff_operator prepare \
  --task-id TASK_ID --caller oauth:CLIENT_ID --manifest-hash FULL_HASH --mode claude
```

The operator checks the caller against the previously approved OAuth connection.
Preparation prints the review location and approval SHA. Review full `prompt.md`,
`manifest.json`, configured model and private worker inspection. `--mode fake` is
available for plumbing validation and does not call a model. The private worker
account must be idle; its existing lock and single-job rules remain in effect.

## After allowance reset and Jame's explicit approval only

Confirm the Claude subscription allowance is available and paid extra usage is off.
A model limit error fails this run: no retry, alternate model, API key or billing fallback.
The runner checks the CLI's subscription login method before arming a real run.
No real allowance is spent during prepare or login/readiness checks.

```sh
/opt/metricer-relay/venv/bin/python -I -m metricer_relay.handoff_operator run \
  --task-id TASK_ID --approval-sha REVIEWED_SHA --approve-one-real-run
```

Keep this command running in a private operator session. Once it prints ARMED, Tim
calls `start_job` with his inspected manifest hash, then status/result. Authorization
is spent before launch, even on failure. Expired, armed or consumed approvals are not
re-armed. Preparing a fresh task requires a new review/approval. One global operator
lock prevents concurrent coordinators. The private task also has at most one job.

The endpoint and private worker both have a maximum 300-second timeout. Cancellation
is observed by the operator, which stops its child and container. The existing
process/event/schema validation stays active; the actual reported model must match
the approved model. The private runner's no-tools settings remain unchanged.

## Evidence and safety

The root-owned mailbox is `/var/lib/metricer-relay/handoffs`. Endpoint service access
is read-only; no credential directory is mounted into that service. Artifacts from
private execution stay under the main worker data folder; Tim receives only the
validated strategy, usage, model and references in his own task's result.

For success, report both task/job identities, prompt hashes, duration, model, actual
CLI usage if available (dollar estimates are not subscription charges), injection
handling and cleanup. Confirm production IDs/start times, GHL readiness and both
baseline run-lock checksums. These baseline locks must never be removed or rewritten.

Abrupt loss of the operator session fails closed: no automatic restart or retry.
The private child still has its own timeout/cleanup. Before another preparation,
check for orphan processes/containers using the existing readiness checks.

Deploy with the normal release scripts and refresh both fake validations. For fake
handoff validation, test the public flow with mode fake only. Do not create/arm a real
authorization as part of deployment.

## One live handoff, ever (global guard)

A real (`--mode claude`) run needs two more checks, in addition to the per-task approval:

- **Deployment-matched Claude fake validation.** Before checking the child and again just
  before consuming the approval, the operator runs the deployment's own
  `require_checkpoint2 "$CKPT2_CLAUDE"` check. If the helper, images, configs, sudoers or
  release changed since the last `validate-fake.sh claude`, the run is refused and nothing
  launches.
- **Global one-time lock.** Just before launch the operator creates
  `/var/lib/metricer-relay/checkpoints/checkpoint3-grokbot-claude-handoff.started`
  (exclusive create, no symlinks, root-owned folder only) recording the task and approval
  SHA. If that file exists, every later real handoff is refused, for any task. Nothing in
  the code removes it; a second live test needs a deliberate root decision.

This lock is separate from the two baseline run locks (`checkpoint3-real-run.started`,
`checkpoint3-claude-real-run.started`), which the handoff neither reads as permission nor
changes. `--mode fake` needs neither check and never creates the lock.

Provider-only egress (`EGRESS_MODE`, see `docs/review/integration-network-egress.md`)
applies to the private Claude worker when enabled; with `EGRESS_MODE=off` it keeps the
validated direct bridge.
