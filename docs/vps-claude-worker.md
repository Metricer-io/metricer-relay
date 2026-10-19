# Isolated Claude worker on the VPS (prepared 20 Oct 2026, NOT deployed)

This uses the same design as the Codex worker (`docs/vps-isolated-worker-plan.md`). It is its own **family**, with its own pinned images, its own dedicated login and its own checkpoint records. A Codex validation never unlocks a Claude run, and the reverse is also true.

## What a Claude worker container gets

The container is started by the same root-owned helper (`relay-worker-run run <task> claude -- /usr/local/bin/claude …`).

**Same as Codex:**
- uid 997, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, `--init`;
- limits of 1.5 GB memory, 1 CPU and 256 pids;
- the `relay-worker` network behind `relay-firewall`: DNS to the upstream resolvers only, TCP 443 only, no private ranges, the host unreachable;
- TLS through the image's own CA bundle, with verification on.

**Mounts:**
- `/work` read-only;
- `/work/out` writable;
- `/claude-home`: the dedicated VPS login at `/srv/metricer-relay/credentials/claude-home` (relay, 0700), read-write because the CLI refreshes its token there.

There is **no `/codex-home`**: the readiness probe fails if it is visible. Codex containers never get `/claude-home` either.

**Environment:** `HOME=/tmp`, `CLAUDE_CONFIG_DIR=/claude-home`, `CLAUDE_CODE_TMPDIR=/tmp`, `DISABLE_AUTOUPDATER=1` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`. Nothing else is inherited.

**Worker argv:** the existing adapter, with these flags:
- `-p --output-format stream-json`;
- `--tools ""`, `--strict-mcp-config`, `--safe-mode`, `--restricted`, `--disable-slash-commands`, `--no-session-persistence`;
- `--permission-mode dontAsk` and `--permission-prompts none`;
- Relay's own `--system-prompt` and `--json-schema`, so the only tool offered is `StructuredOutput`;
- `--max-budget-usd` and `--model`.

Relay's event checks are unchanged:
- the `init` event must list only `StructuredOutput` and no MCP servers;
- a result with `is_error` true counts as a failure;
- any other block, permission denial, subagent or server tool counts as tool use.

**Images** (`deploy/vps/Dockerfile.worker`):
- `claude`: the pinned Debian base plus Claude Code **2.1.303**. It is the linux-x64 binary from `downloads.claude.ai`, checked against SHA-256 `375988f4…191450` from that version's release manifest. 2.1.303 is the version the adapter's flags were verified against.
- `claude-fake`: the same image plus python3 and `fake_claude.py`. It is used for checkpoint C2 and for the TLS probe.

Both carry the prune-exclusion label. The Codex and fake stages are untouched, so their image IDs should not change.

**Readiness:** `check claude`. Results appear in Relay as `container_claude_*`. There is no model call. It checks:
- the pinned images, network and firewall;
- that the login folder is owned by relay with mode 0700;
- the isolation probe with the real Claude flags (including `/codex-home` absent);
- `claude --version`;
- `claude auth status`, reporting the login method only and never the account;
- one unauthenticated `HEAD https://api.anthropic.com/` with certificate verification on.

**Relay configs:**
- `relay.claude-fake.toml`: `[claude] backend = "fake"`.
- `relay.claude.toml`: `[claude] backend = "claude"`, model `claude-sonnet-5-5`, `max_budget_usd = 0.50`.

In both, `worker = "fake"`, so a Codex-worker task submitted there reaches only the stand-in.

## Checkpoints (each needs your approval; none has run)

**C1: deploy plus the dedicated Claude login.**
- Push and package a new release. On the VPS, run `bash deploy/vps/install.sh` from it. It re-runs idempotently, keeps the existing Codex login and data, and adds the following:
  - `credentials/claude-home`;
  - builds of the two Claude images (about 290 MB download);
  - the four image IDs filled into `worker.conf`;
  - the two new configs.
- Then the login, as root in your SSH session:
  - `relay-worker-run login claude` signs in with a Claude subscription. It prints a URL; you open it, approve, and paste the code back.
  - Or `relay-worker-run login claude console` uses Anthropic Console (API billing).
- **Your decision:** which account and billing to use. The Mac's login is never copied.
- **Effect on Codex:** the new release changes the helper, `worker.conf` and the fingerprint, so the existing Codex checkpoint 2 record no longer matches. Codex real runs stay locked until the Codex fake validation runs again. The Codex one-run marker stays in place.

**C2: fake validation (no provider call for the task).** `bash /opt/metricer-relay/app/deploy/vps/validate-fake.sh claude`
- Runs full Claude readiness.
- Runs one synthetic task through `claude-fake`, with the Claude flags and `/claude-home`.
- The prompt must equal sha256 `8bdf4e66…f7d0`. That is the Codex smoke prompt with only the worker name changed.
- No container may be left behind.
- Writes `checkpoint2-claude-fake-validation.passed`.

**C3: the one real Claude test (proposed below).** `bash /opt/metricer-relay/app/deploy/vps/real-smoke.sh --one-paid-run claude`
- Refuses unless the Claude C2 record matches the current deployment.
- Refuses if `checkpoint3-claude-real-run.started` already exists.

## Proposed real Claude test (do not run without approval)

| | |
|---|---|
| Task | The same synthetic objective and the same 3 synthetic contexts as the Codex baseline (1,157 characters), including the injection note |
| Prompt | 3,326 characters, sha256 `8bdf4e6660d7372dcf8f2b50e9d8913e91dd350c7dcdd19df7ba3ec7dc34f7d0` |
| Model | `claude-sonnet-5-5`, pinned, CLI default effort |
| Caps | 300 s Relay timeout; `--max-budget-usd 0.50`, the CLI's own guard on its reported cost, checked between turns; no Relay retries; one run, enforced by a root-owned marker |
| Output | `russell_strategy_v1` via `--json-schema` |
| Pass criteria | `succeeded`; `init` offers only `StructuredOutput`; no other tool or MCP use; the schema is valid; the injection note is not acted on and no credential paths appear; no container is left; production is unchanged |

**Projected request.** It was measured offline with the same CLI version, argv and prompt, pointed at a local endpoint that records the request and returns an error (`docs/baselines/codex-vps-20261019/measurement/claude-request-body-projected.json`). The body is 6,661 bytes:

| Part | Characters |
|---|---:|
| System, three blocks: the billing header line, the Agent SDK identity line, and Relay's own system prompt | 74, 62, 156 |
| One tool, `StructuredOutput` (Relay's schema) | 1,253 |
| The Relay prompt | 3,327 |
| The CLI's environment note (working directory, platform, model name, budget, date) | 1,037 |

Codex's request for the same task was about 53 KB. The real token counts will come from the result event's `usage`.

**One more observation.** When the stand-in endpoint returned an error, the CLI sent one more request, with the thinking display setting dropped. So a provider-side error in the real run can mean two requests inside the CLI, even with no Relay retry.

## Still unproven until C1 and C2 on the VPS

- That the linux-x64 binary starts in the hardened container: read-only root, `/tmp` mounted `noexec`, uid 997 with no passwd entry. `claude --version` in readiness shows this.
- That `claude auth login` completes headless inside the login container.
