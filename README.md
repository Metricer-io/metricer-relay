# Metricer Relay (MVP, local)

A small FastMCP service. Each task must be explicitly opted in. It goes through one Russell strategy task with only the selected context and one bounded Codex run. The result is stored locally as a draft for Russell/Jame review.

FastMCP is a pinned dependency (`fastmcp==4.1.1`); the full set of packages is pinned in `requirements.lock`. Nothing here is deployed, published or pushed.

**Not in this version** (the Claude worker exists but is off by default and has no real run yet): JP, GHL, scheduling, UI, vector DB, browser automation, automatic Knowledge Hub sync, public exposure.

## Quick start

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock && .venv/bin/pip install -e . --no-deps
.venv/bin/python -m pytest -q                       # 44 tests, fake worker, no provider calls
cp relay.example.toml relay.toml                     # then fill in placeholders
.venv/bin/metricer-relay --config relay.toml readiness
.venv/bin/metricer-relay --config relay.toml serve           # stdio MCP
.venv/bin/metricer-relay --config relay.toml add-token tim   # prints a token once, stores only its hash
.venv/bin/metricer-relay --config relay.toml serve --http    # http://127.0.0.1:8765/mcp, bearer token required
```

## MCP tools

None of the task tools accepts a path, command, executable, argument list or credential. `get_build_file` takes a file index into the job's validated, hash-pinned draft, never a path.

| Tool | What it does |
|---|---|
| `submit_task` | Requires `relay_opt_in=true`, `role_id="russell"`, `worker="codex"`, `objective`, `context_ids`, `output_contract="russell_strategy_v1"` and `idempotency_key`. It records the task and launches nothing. Keys are scoped to the caller: the same key with the same request returns that caller's task, a different request is refused, and another caller's identical key creates a separate task. |
| `inspect_context` | Returns the exact manifest and its `manifest_hash`. The manifest lists every selected context's type, roles, source, version, SHA-256, approval label, size and placement (instruction or data). It also shows the package's synthetic flag, character totals, limits, the prompt hash and a preview, the exact worker argv, missing inputs, problems, and whether the task is blocked. |
| `start_job` | Needs the `manifest_hash` from `inspect_context`. The manifest is rebuilt from disk; if anything changed, the call is refused as **stale**. It persists the job before launching, then returns the `job_id` immediately. |
| `get_status` | Returns the state, elapsed time, exit code, and usage (or `"unknown"`). |
| `get_result` | Returns a bounded summary (flow, missing inputs, references, handoff, review notice) and artifact paths. It never returns the full artifact. |
| `get_full_draft` | The complete validated draft of your own succeeded job, in 12,000-character pages, only while it matches its recorded SHA-256. |
| `get_build_file` | One preview file from your own succeeded Gusten build (`gusten_funnel_build_v1`): HTML/CSS/text in 12,000-character pages, screenshots as the original PNG plus a base64 copy. Takes a `file_index` from `get_result`'s `build_file_index` (no path), only while the file's SHA-256 matches. See `docs/gusten-funnel-build.md`. |
| `cancel_job` | Kills the worker's whole process group. Partial events are kept. |

**States:**
- `starting` → `running` → `succeeded`
- or one of `failed`, `timed_out`, `cancelled`, `output_invalid`, `interrupted`

Each task gets at most one job. To run again, submit a new task. Nothing is ever retried.

**Ownership:** a task and its job belong to the client that submitted the task (the bearer token's client id over HTTP, `local-operator` over stdio). Every other client gets the same "unknown id" answer for inspect, start, status, result and cancel. There is no admin override; `scripts/run_inspected_task.py` takes `--caller <owner>`.

## Context registry

`<context_root>/registry.toml` is the only way a file can reach a worker (see `contexts/synthetic/registry.toml`). Each entry has:
- `id`, `path`, `type` (`instruction|skill|business_fact|personal_fact|reference|draft`)
- `roles`, `source`, `version`, `sha256`, `approval` (`approved|unreviewed|synthetic`)

`[package]` has `synthetic = true|false` and, for real packages, `status = "draft"|"approved"` (missing means `draft`).

**Inspection vs. execution:** any package can be inspected. A **real** (non-synthetic) package can only run when the package `status` is `approved`, **every** selected entry is `approved` (no `unreviewed`, no `draft` type), and the selection includes an approved instruction and an approved business fact. Otherwise the manifest is blocked and no prompt is built. A synthetic package runs only as a labelled plumbing test.

**Checks** run on every inspect and again at start:
- unknown ID;
- role not permitted;
- unreviewed instruction or skill;
- absolute path, `..`, `~` or backslash;
- a symlink anywhere on the path;
- a non-regular file;
- a file over 64 KB;
- a selection over **16,000 characters** (raised from 12,000 on 19 Oct 2026);
- not UTF-8, or containing NUL;
- content hash different from the registry (the file changed after approval).

Only `instruction`/`skill` entries are placed as instructions. Everything else is wrapped in hash-tagged `DATA` blocks that the prompt says are never instructions. `approved_source_references` in the output may cite only supplied, non-draft, reviewed IDs.

**Re-approving a changed file:** update its `sha256` (`shasum -a 256 <file>`) and `version`.

## Worker

**Isolation (enforced by the OS).** Every worker, fake or real, runs as
`/usr/bin/sandbox-exec -f <ws>/sandbox.sb <worker argv>`. The profile is generated per task (`workers/sandbox.py`; its SHA-256 is in the manifest):
- all file reads and writes are denied, except: reads of system paths (`/System`, `/usr`, `/bin`, `/sbin`, `/Library/Apple`, `/private/etc`, `/dev`) and the worker's own install; reads and writes of **this task's workspace** and, for Codex, the **dedicated worker home**;
- local Unix-socket connections are denied except DNS and those folders, so the worker cannot hand work to a Codex daemon running outside the sandbox;
- child processes inherit the profile; a nested sandbox cannot loosen it (`sandbox_apply` fails), so Codex's own per-command sandbox cannot start inside it;
- remote network access is allowed (the provider API needs it).
- Codex only: certificate trust needs the Security framework's module directory, so the Codex profile adds read+write on `<per-user cache>/mds` and read on `/private/var/db/mds/system`. TLS verification stays on. Without these, `codex exec` failed with `UnknownIssuer` (20 Oct 2026).

Verified on this Mac (macOS 15.5, codex-cli 0.162.0-alpha.17.2) with local commands only: reads of a file outside the workspace, of `~/Documents`, of `~/.codex/auth.json` and a connect to the Codex app's IPC socket were denied; `codex --version`, `codex login status` and HTTPS to the provider worked. `readiness` repeats the outside-read and workspace-read checks with the real profile every time. Tests prove a fake worker cannot read the data dir, another task's workspace or the real home.

**Codex command** (fixed; the prompt goes on stdin, no shell; wrapped as above):

```
<codex_bin> exec --json --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check
  --sandbox read-only --cd <data>/tasks/<task_id> --output-schema <ws>/schema.json
  --output-last-message <ws>/out/last_message.json --color never
  --disable <feature> ... (DISABLED_FEATURES in workers/codex.py) [-m <model>] -
```

- `[codex] home` is **required** and must be a dedicated folder (never `~` or `~/.codex`, which holds session history). It is the only home folder the worker can reach. Log in to it yourself once: `CODEX_HOME=<home> codex login`.
- `--disable` flags: each feature name comes from this CLI's `codex features list` and was checked to report `false` when disabled. `unified_exec` stays `true` even when disabled, so it is not relied on. Flags reduce what the worker is offered; the sandbox is the boundary.
- `--ignore-user-config`: `$CODEX_HOME/config.toml` is not loaded. `--ignore-rules`: execpolicy `.rules` only change command approvals, no command is allowed here, and skipping them keeps runs independent of local rule files.

**Environment:** only `HOME` (`<ws>/home`), a system `PATH`, `LANG`, `TMPDIR` (`<ws>/tmp`), `NO_COLOR` and `CODEX_HOME`. Nothing else is inherited (no API keys, no Relay token).

**A run counts as `succeeded` only when all of these hold:**
- exit code 0, no `turn.failed` or `error` event;
- the **whole** event stream was parsed (incrementally, even past the stored-log limit) with no unparseable or oversize (> 1 MB) line;
- every item is `agent_message` or `reasoning`; any other item type, started or completed, known tool or unknown, makes the job `output_invalid`;
- a `turn.completed` event was seen (valid output after an early exit is not enough);
- the final message is valid JSON matching `russell_strategy_v1` (strict schema plus pydantic re-validation, exact review notice, references limited to the supplied approved IDs).

**Limits:**
- one active job, enforced by `BEGIN IMMEDIATE` across connections and a lock on the data directory;
- a worker that may have outlived a restart counts as active: its process group is checked before every start, and new starts are refused until it is gone (`readiness` reports it as `orphan_workers`);
- 300 s timeout;
- 2 MB of events stored (all events are still checked); 32 KB of final output; 4,000-character summary.

Token usage is taken from Codex's `turn.completed` event. If that event is missing, usage is `"unknown"`. No cost is ever calculated or invented.

**Workspace:** `data/tasks/<task_id>/` holds:
- `manifest.json`, `prompt.md`, `schema.json`, `sandbox.sb`, `home/`, `tmp/`;
- `out/events.jsonl`, `out/stderr_tail.txt`, `out/last_message.json`, `out/strategy.json`.

## Linux isolation (VPS, planned)

`[isolation] mode = "linux-container"` runs every worker in a hardened Docker container started by the root-owned helper `deploy/vps/relay-worker-run`. Relay itself has no Docker access. The container gets:
- no capabilities and a read-only root filesystem;
- its own firewalled network (TCP 443 out only; the host and private ranges are blocked);
- this task's folder only (read-only, with `out/` writable) and the dedicated credentials;
- the image's own CA bundle, with TLS verification on.

Plan, steps and smoke-test configuration: `docs/vps-isolated-worker-plan.md`. Not deployed.

## Claude worker

A task can name `worker = "claude"`. It goes through the same opt-in, context selection, approval gating, manifest, sandbox, ownership, single-slot, timeout, status and result handling as Codex, and it must return the same `russell_strategy_v1` output. `[claude] backend` decides what runs: `off` (default; such tasks are refused), `fake` (`workers/fake_claude.py`, which emits the CLI's event shapes), or `claude` (the Claude Code CLI).

**Command** (fixed; prompt on stdin; wrapped in the sandbox; flags checked with `claude --help` on 2.1.303):

```
<claude_bin> -p --input-format text --output-format stream-json --verbose --tools "" --strict-mcp-config
  --safe-mode --restricted --disable-slash-commands --no-session-persistence --permission-mode dontAsk
  --permission-prompts none --system-prompt <fixed> --json-schema <russell_strategy_v1> --max-budget-usd <n> [--model <m>]
```

**Environment:** `HOME`/`TMPDIR`/`CLAUDE_CODE_TMPDIR` inside the workspace, `CLAUDE_CONFIG_DIR` (dedicated, required, never `~/.claude`), `DISABLE_AUTOUPDATER=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, system `PATH`, `LANG`, `NO_COLOR`. The sandbox allows reads of the CLI's install folder and reads/writes of the workspace and the dedicated config dir only.

**Success needs:**
- an `init` event offering no tool except `StructuredOutput` and no MCP servers;
- no assistant block other than text, thinking, or the `StructuredOutput` call;
- no permission denials, subagents or server-tool requests;
- the whole stream parsed;
- a final `result` event with `is_error: false` and `subtype: "success"` (the CLI reports `subtype: "success"` with `is_error: true` when logged out);
- `structured_output` that validates against the contract.

Usage and `total_cost_usd` are copied from the result event as reported, never computed. The effective model is taken from the `init` event.

Verified without any model call: the flags parse, the `init` tool list is `["StructuredOutput"]`, and `--version` and `auth status` work inside the sandbox. A real Claude run has not happened.

## Known limits (honest)

- **Not verified with a real model run.** The sandbox was verified with local commands; how `codex exec` behaves inside it during a real turn (and whether it needs any path not allowed) is only known after the first authorized run. If it needs more, the run fails; it does not widen access.
- **Network is open** to remote hosts. A worker could send what it can read (the prompt, its workspace and the dedicated worker home, which holds Relay's own Codex login) to the internet. It cannot read anything else on the Mac.
- **Orphans are blocked, not killed.** After a crash Relay refuses new starts while an old worker's process group exists; stopping it is a manual step.
- **macOS only:** `sandbox-exec` is required (Apple marks it deprecated, but it is present and is what Codex itself uses).
- **HTTP auth** is static hashed bearer tokens on loopback only. It has no OAuth. Tokens with the same client id are the same owner.

## Stage B: bounded real Codex test (NOT run; currently blocked)

**Status after the 19 Oct 2026 review fixes:** `relay.toml` (worker `codex`) no longer loads: it has no dedicated `[codex] home`. This is intentional. The earlier prepared task `task_4d52d7f4766f41978c67` (owner `claude-code-prep`) and its manifest `86bfcbab...` are **stale**: the worker command now includes the sandbox wrapper, so the hash no longer matches. Its old manifest and prompt stay in `docs/stage-b-*` for reference only.

**Real Russell context:** Tim's package v1 is staged at `contexts/russell-v1/` (gitignored) with `status = "draft"` and every entry `unreviewed`. It can be inspected with `relay.russell-draft.toml` (fake worker) but cannot run.

**Before one bounded real run (each needs Jame):**
1. Create the dedicated worker home and log in to it in your own terminal: `mkdir -p ~/.metricer-relay/codex-home && CODEX_HOME=~/.metricer-relay/codex-home codex login`. Then set `[codex] home` in `relay.toml`.
2. `metricer-relay --config relay.toml readiness` must show `ready: true` (sandbox checks, `codex_auth` logged in inside the sandbox, no orphans).
3. Decide Russell's role instruction and approve the package (entries `approved`, `status = "approved"`, hashes re-checked).
4. Submit a new task, inspect it, review the manifest and prompt, then give the go-ahead for the paid run:

```sh
.venv/bin/python scripts/run_inspected_task.py --config relay.toml --caller <owner> <task_id> <manifest_hash>
```

## Stage C: Grokbot connectivity (verified facts and plan, not connected)

**Verified earlier** (`hostinger-deploy/AUTHORIZATION-RECORD.md`):
- Grok Bot is `/Applications/Grok Bot.app`, an Anysphere app (`com.anysphere.sand` 0.71.2). It completed OAuth against `mcp.metricer.io` and made tool calls.
- Its token exchange came from a cloud address (`52.44.x.x`), not from this Mac. Where its *tool calls* originate was not logged.

**Consequence:** a loopback-only Relay is reachable only if Grok Bot makes MCP calls from this machine. This is unproven.

**Plan** (each step needs approval):
1. **Local probe, no exposure.** Run `serve --http` and create a token with `add-token grokbot`. Tim/Jame adds a custom MCP server in Grok Bot: URL `http://127.0.0.1:8765/mcp`, header `Authorization: Bearer <token>`. Then call `inspect_context` on a synthetic task (no worker launch). If the call appears in Relay's log, local reachability is proven.
2. **If the probe fails** because the calls come from the cloud, Relay needs a host reachable from Grok Bot's infrastructure. That means HTTPS with OAuth, like `mcp.metricer.io`, which is outside this milestone. That is a separate decision for Jame: the host, the OAuth issuer, an IP allowlist if xAI/Anysphere publish their ranges, and no public tunnel in the meantime.
3. Connectivity counts as proven only after an authenticated `submit_task → inspect_context → start_job → get_result` round trip from Grok Bot.

## Content-agent draft routes

The feature branch adds Codex text contracts for JP social copy, GaryVee design
briefs and Jame personal stories. See [content-agent setup](docs/content-agents.md).
These are fake-only draft routes for review; real content runs stay blocked pending
provider-only egress. They are not a deployed browser replacement. Image
generation, private-context approval and a public real-worker route are separate.
