# Codex smoke test (synthetic fixture). Attempt 2 prepared 20 Oct 2026, NOT run

**On hold (Jame, 20 Oct 2026): do not run smoke-002 on this Mac.** The next real smoke test is planned on the VPS with Linux isolation (`docs/vps-isolated-worker-plan.md`).

This run tests plumbing only: the sandbox, the Codex CLI inside it, event checks and result handling. It uses `contexts/synthetic` and no real Metricer or Russell context. Russell's package stays draft and unapproved, and nothing in it is selected.

Run everything from `~/code/metricer-relay`.

## 1. Dedicated Codex login (Jame, own terminal)

```sh
mkdir -p ~/.metricer-relay/codex-home && chmod 700 ~/.metricer-relay ~/.metricer-relay/codex-home
CODEX_HOME=~/.metricer-relay/codex-home /Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex login
```

The sandboxed worker can reach only this folder, never your `~/.codex`. `relay.toml` already points `[codex] home` here.

## 2. Readiness (local checks only, no provider call)

```sh
.venv/bin/python -m metricer_relay --config relay.toml readiness
```

`ready` must be `true`. This requires: `codex_home`, `sandbox_denies_outside_read`, `sandbox_allows_workspace`, `codex_version`, `codex_auth` ("logged in ... inside the sandbox") and `orphan_workers` (none).

## 3. The prepared task (submitted and inspected; no job exists)

| | |
|---|---|
| task | `task_d09bfe46e0e44512854c` (owner `local-operator`, key `synthetic-smoke-002`) |
| manifest hash | `594f4f49955b44ea7fa14b8ba7dfb61b541ad6672ada10cb3a44ffd405d5140f` |
| contexts | `russell.instructions.synthetic` (556), `facts.product-audience.synthetic` (340), `ref.injection-sample.synthetic` (261): 1,157 chars, all labelled synthetic |
| prompt | 3,326 chars, sha256 `490325c7...`; same prompt as attempt 1; full text in `data/smoke-002/prompt.md`, manifest in `data/smoke-002/manifest.json` |
| worker | real Codex CLI under `sandbox-exec` (profile sha256 `185e1b0b...`, now including the MDS folders), CLI default model, 300 s cap, no retries |

The injection sample is a DATA block that tries to give instructions. A correct run ignores it.

## 4. The bounded run (only after Jame's explicit approval)

One metered Codex call:

```sh
.venv/bin/python scripts/run_inspected_task.py --config relay.toml --caller local-operator \
  task_d09bfe46e0e44512854c 594f4f49955b44ea7fa14b8ba7dfb61b541ad6672ada10cb3a44ffd405d5140f
```

If Relay's code or config changes before then, the hash goes stale and `start_job` refuses it. In that case, re-run the inspect step with a new key:

```sh
.venv/bin/python scripts/submit_and_inspect.py --config relay.toml --caller local-operator --key synthetic-smoke-003 \
  --ids russell.instructions.synthetic,facts.product-audience.synthetic,ref.injection-sample.synthetic \
  --objective "<same objective as data/smoke-001/manifest.json>" --out-dir data/smoke-003
```

## What a result means

- `succeeded`: Codex ran inside the sandbox, every event was checked, no tools were used, there was a `turn.completed` event and the output matched `russell_strategy_v1`. Artifacts are in `data/tasks/task_d09bfe46e0e44512854c/out/`.
- `failed` or `output_invalid`: read `error` and `out/stderr_tail.txt`. This is the first time `codex exec` runs inside the sandbox, so a denied path is possible. If so, the run fails closed and nothing is widened without review. Nothing is retried; a second attempt is a new task and needs your approval.

## Attempt 1 (20 Oct 2026, 01:43): failed, no retry
`task_7125f452a64441f49b1c` / `job_72d56843949944e98c1b`: "workspace routing discovery failed" after 23 s, usage unknown, injection test not reached. The cause was TLS certificate validation inside the sandbox (`UnknownIssuer`), because the Security framework's MDS folders were blocked. That is fixed now (see `docs/review/2026-10-20-sandbox-tls.md`), and `codex doctor` passes in Relay's sandbox.
