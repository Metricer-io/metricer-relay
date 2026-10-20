# Continuous Relay operation

Relay's run allowances are operator-configured application limits, separate from the
connected subscription. The version-1 policies used for acceptance cap total/daily
launches and expire at a timestamp. They remain supported and enforce their existing
ceilings (50 text launches, 30 image launches).

## Explicit production authorization

For a root-owned version-2 policy, these fields can be JSON `null`:

```json
{
  "version": 2,
  "max_runs_total": null,
  "max_runs_per_day": null,
  "expires_at": null
}
```

This is a patch to an existing complete policy, not a standalone policy. All identity,
model, context, assets, private-storage and code pins must be retained. `null` means
no corresponding Relay run-count cap or policy deadline. It is not a zero allowance,
a reset of historical use, an unlimited subscription, or a fallback to paid API usage.
Finite positive integer counts and a finite expiry may still be used in version 2.
Missing/unknown fields, booleans, invalid counts and non-finite timestamps are refused.
If both counts are `null`, admission skips scanning launch history; records are retained.

Production access is ongoing until explicitly revoked by replacing the root policy or
stopping the dispatcher. The policy is reloaded for each request, and policy hashes bind
the inspected/submitted request. A policy change invalidates earlier prepared requests;
it does not retry them or alter completed results. Use a fresh request after approval.

## Controls that remain

- Same OAuth caller and existing grant; no new identity or permission scope.
- Same dedicated included-subscription account/model, provider-only network and isolation.
- Same source/context budget, original-asset checks, code pins and output validation.
- Sequential dispatcher, bounded per-job runtime and one generated image per request.
- Idempotency, spent markers and no automatic retry or credit/API fallback.
- Private storage, existing artifacts and usage/provenance records.
- Human approval for external communication, GHL uploads, scheduling and publishing.

The model provider's availability and subscription limits still apply. Long-running
operation also requires adequate disk capacity for retained artifacts and logs, ordinary
server maintenance, and review when model accounts, source context or code change.
Removing the acceptance gates does not certify every future design format or workload.

## Migration and rollback

With no active requests, back up both policies and the current release. Install the
version-2-capable code, then update only `version` and the three usage fields.
Preserve the provider, renderer and asset-registry pins. Restart only Relay services as needed.
Verify policy loading and unchanged protected settings without launching model jobs.
Do not delete/reset historical counters. Stop on an unexpected queued request or drift.

Rollback restores the previous policies and code together. Earlier bounded policies
will show the same spent allowance after rollback; that is intentional.
