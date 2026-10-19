# 20 Oct 2026: smoke-run follow-up (no further paid run)

## Applied, as approved
- The Codex profile now allows reading exactly two files: `/Library/Preferences/com.apple.networkd.plist` and `com.apple.security.plist`. These are `(literal ...)` rules for Codex only. Tests show neighbouring and user preference files stay denied, and other workers don't get them.
- Codex `error` items, such as "Code Mode is unavailable...", are now notes rather than tool use. Top-level `error` events and `turn.failed` still fail a run, and a tool item next to a diagnostic still fails it.
- 91 tests pass, and the 5 new mutation checks were all caught (`sandbox-diagnostic-mutation-checks.txt`).

## `codex doctor`: does it run the model?
The binary's own strings show two network checks:
- the HTTP check is a route probe, `GET /models` ("GET /models returns 2xx, 401, or 403");
- the WebSocket check is a handshake ("Responses WebSocket handshake succeeded").

No request carries a prompt. It was first run with all outbound network denied, to list its checks without contacting anything.

## Connectivity results (doctor, `GET /models` + handshake only)

| Sandbox | HTTP | WebSocket |
|---|---|---|
| none (same minimal env) | ok (HTTP 405) | ok |
| Relay profile + the two plists (applied) | fail: TLS certificate validation | fail: `UnknownIssuer` |
| scratch: allow-all sandbox | ok | ok |
| scratch: + rw `<user cache>/mds` + read `/private/var/db/mds/system` | ok | ok |
| scratch: same, **without** the two plists | ok | ok |

Cause: macOS certificate trust evaluation inside the Codex process uses the Security framework's module directory (MDS). That is a per-user cache at `$(getconf DARWIN_USER_CACHE_DIR)mds` (a lock file plus two small `.db` files) and the system copy `/private/var/db/mds/system`. Read-only access is not enough; the per-user folder needs write. Most of these denials are not logged by the sandbox.

The two plists turned out not to matter.

## Applied after approval (20 Oct 2026)
- The two plist allowances are removed. The Codex profile now adds exactly:
  - `(allow file-read* file-write* (subpath "<per-user cache>/mds"))`, file access only with no Unix sockets;
  - `(allow file-read* (subpath "/private/var/db/mds/system"))`.
  Other workers don't get either. 91 tests pass, and 6 of 6 scope mutations were caught (`mds-mutation-checks.txt`).
- Still blocked, checked with sandbox-exec: both plists, `/private/var/db/mds/messages`, other folders in the per-user cache, the per-user `T` folder, `.GlobalPreferences.plist`, `~/.CFUserTextEncoding` and `~/Library/Keychains`. Writes elsewhere in the per-user cache are also blocked.
- `codex doctor` inside Relay's generated profile and worker environment: HTTP reachable (HTTP 405), WebSocket handshake succeeded. TLS verification is unchanged, with no CA overrides.

## Side effect of the scratch testing
In the per-user MDS folder, `mdsObject.db` (4,404 bytes, 01:52) was replaced by an empty `mdsObject.db_` at 01:53. This matches the scratch test that allowed writing there without reading the system copy. Certificate trust outside the sandbox still works: unsandboxed `codex doctor` ok/ok, `security find-certificate` ok, and curl to chatgpt.com completes TLS. The folder was left as is. It is a cache that macOS rebuilds itself. Any job that gets this write access can likewise change this cache.
