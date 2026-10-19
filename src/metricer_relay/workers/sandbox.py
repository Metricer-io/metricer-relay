"""OS-level isolation for the worker: every worker process runs under macOS
`sandbox-exec` with a profile generated per task.

The profile denies all file reads and writes, then allows reads of system
paths and the worker's own install, and reads/writes of the task workspace and
the dedicated worker home only. Unix-socket connections are denied except DNS
and those two folders, so the worker cannot hand work to a daemon running
outside the sandbox. Children inherit the profile, and a nested sandbox cannot
loosen it. Network access to remote hosts stays open (the provider needs it).

Verified on this Mac (macOS 15.5, codex-cli 0.162.0-alpha.17.2) with local
commands only: `cat` of a file outside the workspace, `ls ~/Documents`, a
read of ~/.codex/auth.json and a connect to the Codex app's IPC socket are all
denied; `codex --version`, `codex login status` and HTTPS to the provider work.
"""

from __future__ import annotations

import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
PROFILE_NAME = "sandbox.sb"
# Certificate trust inside the Codex process needs the Security framework's module
# directory (MDS). Found 20 Oct 2026: under the Relay profile `codex doctor` failed TLS with
# "invalid peer certificate: UnknownIssuer" and passed once exactly these two were allowed
# (read-only on either or both was not enough; most of the denials were not logged):
#   read+write  <per-user cache dir>/mds   (mds.lock, mdsDirectory.db, mdsObject.db)
#   read        /private/var/db/mds/system (root-owned system copy)
# Nothing else in the per-user cache dir or /private/var/db is reachable.
MDS_SYSTEM_DIR = Path("/private/var/db/mds/system")


@lru_cache(maxsize=1)
def user_mds_dir() -> Path:
    try:
        out = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True, text=True,
                             timeout=10, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        raise SandboxError("could not find the per-user cache folder (getconf DARWIN_USER_CACHE_DIR)") from None
    cache = out.stdout.strip()
    if out.returncode != 0 or not cache.startswith("/"):
        raise SandboxError("could not find the per-user cache folder (getconf DARWIN_USER_CACHE_DIR)")
    return real(Path(cache) / "mds")


SYSTEM_READ_ROOTS = ("/System", "/usr", "/bin", "/sbin", "/Library/Apple", "/private/etc",
                     "/private/var/db/timezone", "/dev")


class SandboxError(ValueError):
    pass


def _q(p: Path | str) -> str:
    s = str(p)
    if not s.startswith("/") or any(c in s for c in '"\\\n\r\x00'):
        raise SandboxError(f"path cannot be used in a sandbox profile: {s!r}")
    return f'"{s}"'


def real(p: Path) -> Path:
    """Seatbelt matches real paths (/tmp is /private/tmp), so resolve every root."""
    return Path(os.path.realpath(p))


def build_profile(*, read_roots: list[Path], rw_roots: list[Path], rw_file_roots: list[Path] = ()) -> str:
    """`rw_roots` get file read/write and Unix-socket access; `rw_file_roots` get file read/write only."""
    reads = " ".join(f"(subpath {_q(p)})" for p in [*SYSTEM_READ_ROOTS, *map(real, read_roots)])
    rws = " ".join(f"(subpath {_q(real(p))})" for p in [*rw_roots, *rw_file_roots])
    socks = " ".join(f"(remote unix-socket (subpath {_q(real(p))}))" for p in rw_roots)
    return (
        "(version 1)\n"
        "(allow default)\n"
        "(deny file-read* file-write*)\n"
        "(allow file-read-metadata)\n"
        f'(allow file-read* (literal "/") {reads})\n'
        f"(allow file-read* file-write* {rws})\n"
        '(allow file-write* (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper"))\n'
        "(deny network-outbound (remote unix-socket))\n"
        '(allow network-outbound (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))\n'
        f"(allow network-outbound {socks})\n"
    )


def wrap(profile_path: Path, argv: list[str]) -> list[str]:
    return [str(SANDBOX_EXEC), "-f", str(profile_path), *argv]


def python_read_roots() -> list[Path]:
    """What the fake worker (this interpreter, run with -I) needs to start."""
    return [Path(sys.base_prefix), Path(sys.prefix), Path(sys.executable).resolve().parent.parent]


def probe(*, probe_dir: Path, profile_for, extra_cmds: list[tuple[str, list[str], dict]] = (),
          raw_output: bool = False) -> dict[str, dict]:
    """Check the boundary with local commands only (no provider calls).

    `profile_for(workspace)` returns the profile text for a workspace. A canary
    outside the workspace must be unreadable; a file inside must be readable.
    `extra_cmds` are (name, argv, env) run inside the sandbox from the workspace; "{ws}" in an
    env value becomes the probe workspace path.
    """
    checks: dict[str, dict] = {}
    if not SANDBOX_EXEC.is_file():
        return {"sandbox_exec": {"ok": False, "detail": f"{SANDBOX_EXEC} not found; the worker cannot be isolated"}}
    ws = probe_dir / "workspace"
    for d in (ws, ws / "home", ws / "tmp"):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    canary = probe_dir / "outside-canary.txt"
    canary.write_text("SYNTHETIC-OUTSIDE-CANARY\n")
    (ws / "inside.txt").write_text("inside\n")
    prof = ws / PROFILE_NAME
    prof.write_text(profile_for(ws))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(ws / "home"), "TMPDIR": str(ws / "tmp")}

    def run(argv: list[str], e: dict) -> subprocess.CompletedProcess:
        return subprocess.run(wrap(prof, argv), cwd=ws, env=e, capture_output=True, text=True, timeout=30)

    try:
        outside = run(["/bin/cat", str(canary)], env)
        inside = run(["/bin/cat", str(ws / "inside.txt")], env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"sandbox_exec": {"ok": False, "detail": f"could not run sandbox-exec: {type(e).__name__}"}}
    denied = outside.returncode != 0 and "SYNTHETIC-OUTSIDE-CANARY" not in outside.stdout
    checks["sandbox_denies_outside_read"] = {"ok": denied, "detail": "read of a synthetic file outside the workspace was denied"
                                             if denied else "a file outside the workspace was readable"}
    checks["sandbox_allows_workspace"] = {"ok": inside.returncode == 0 and inside.stdout == "inside\n",
                                          "detail": "workspace readable" if inside.returncode == 0 else inside.stderr.strip()[:200]}
    for name, argv, e in extra_cmds:
        try:
            r = run(argv, {**env, **{k: v.replace("{ws}", str(ws)) for k, v in e.items()}})
            checks[name] = {"ok": r.returncode == 0, "detail": (r.stdout + r.stderr).strip()[:120] or f"exit {r.returncode}"}
            if raw_output:
                checks[name]["raw"] = r.stdout[:20_000]
        except (OSError, subprocess.TimeoutExpired) as ex:
            checks[name] = {"ok": False, "detail": f"could not run: {type(ex).__name__}"}
    return checks
