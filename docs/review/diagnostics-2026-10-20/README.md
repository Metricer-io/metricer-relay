# Diagnostics, 20 Oct 2026 (preserved; nothing here was modified afterwards)

| File | What it is |
|---|---|
| `smoke-001-events.jsonl`, `smoke-001-stderr_tail.txt` | Smoke attempt 1 (`task_7125f452a64441f49b1c`, `job_72d56843949944e98c1b`), failed after 23 s |
| `doctor-network-denied.json` | `codex doctor` with all outbound network denied, used to list its checks without contacting anything |
| `doctor-relay-profile-with-plists.json` | doctor under the Relay profile with only the two plists allowed: TLS `UnknownIssuer` |
| `doctor-unsandboxed-minimal-env.json` | doctor with no sandbox and the worker's minimal env: ok |
| `doctor-scratch-user-mds-only.json` | last scratch variant (read+write of the user MDS folder only): still failing |
| `doctor-unsandboxed-after-scratch-tests.json` | doctor with no sandbox after the scratch tests: ok (trust still works) |
| `sandbox-denials-during-doctor.log` | `log stream` of sandbox denials during one sandboxed doctor run (most trust-related denials were not logged) |
| `user-mds-folder-listing.txt` | metadata (names, sizes, times) of the per-user MDS folder; contents not read |

Doctor reports redact provider URLs. A scan for tokens, keys and emails found none.

## Observed change to the per-user MDS cache (`/private/var/folders/ph/…/C/mds`)

- **Before the scratch tests:** a listing taken at the start of the scratch command showed `mds.lock` (0 B, Apr 2025), `mdsDirectory.db` (48,908 B, 01:52) and `mdsObject.db` (4,404 B, 01:52). The 01:52 times mean these were already rewritten just before, most likely by the unsandboxed `codex doctor` runs at about that time. That is normal macOS behaviour. The state before 01:52 was not recorded.
- **01:53:13:** `mdsObject.db` disappeared and an empty `mdsObject.db_` appeared. This matches the scratch profile that allowed read+write on this folder but not reads of `/private/var/db/mds/system`, so a rebuild probably started and could not finish.
- **Now:** `mds.lock`, `mdsDirectory.db` (48,908 B, born 01:52:55) and `mdsObject.db_` (0 B, born 01:53:13). No `mdsObject.db`.
- **Effect seen so far:** none outside the sandbox. Unsandboxed doctor passes, `security find-certificate` works, and curl to chatgpt.com completes TLS.
- **Decision (Jame, 20 Oct 2026):** do not delete or rebuild the cache. Do not run smoke-002 (`task_d09bfe46e0e44512854c`); it stays prepared and unrun.
- **Implication:** on macOS, the Codex worker's MDS write access means any job can change this cache. That is one reason for the Linux-isolated worker (`docs/vps-isolated-worker-plan.md`).
