"""Linux isolation: every worker runs in a hardened container started by a root-owned helper.

Relay itself is unprivileged and has no access to the Docker socket. It may only run
`sudo -n <helper> run|preview|kill|list|check ...` (see deploy/vps/sudoers). The helper owns
everything that matters for isolation: the pinned image, the container flags, the
network, the mounts (this task's folder and the dedicated credentials only) and the
container environment. Relay passes the task id, the worker name and the worker's
argv; that argv runs only inside the container and cannot change its flags.

Paths inside the container are fixed: the task folder is /work (read-only, with
/work/out writable). The dedicated Codex login is /codex-home; the dedicated Claude login is
/claude-home. Each container gets only its own family's login.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path

from ..config import RelayConfig
from ..content import GUSTEN_CONTRACT
from ..output import CONTRACT_ID
from .claude import BUILD_PREVIEW_CMD, claude_argv
from .codex import codex_argv

WORK = Path("/work")
CONTAINER_CODEX = Path("/usr/local/bin/codex")
CONTAINER_CLAUDE = Path("/usr/local/bin/claude")
CONTAINER_FAKE = "/opt/relay-fake/fake_codex.py"
CONTAINER_FAKE_CLAUDE = "/opt/relay-fake/fake_claude.py"
TASK_ID_RE = re.compile(r"^task_[0-9a-f]{20}$")


def helper_backend(cfg: RelayConfig, worker: str) -> str:
    """The helper's backend name, which picks the pinned image and the credential family."""
    if worker == "claude":
        if cfg.claude_backend == "off":
            raise ValueError("the claude worker is not enabled in this relay's config")
        return "claude" if cfg.claude_backend == "claude" else "claude-fake"
    return "codex" if cfg.worker == "codex" else "fake"


def inner_argv(cfg: RelayConfig, worker: str, contract: str = CONTRACT_ID) -> list[str]:
    """The worker argv as it runs inside the container (container paths only)."""
    b = helper_backend(cfg, worker)
    if b == "codex":
        return codex_argv(replace(cfg, codex_bin=CONTAINER_CODEX), WORK)
    if b == "claude":
        return claude_argv(replace(cfg, claude_bin=CONTAINER_CLAUDE), contract, WORK)
    script = CONTAINER_FAKE_CLAUDE if b == "claude-fake" else CONTAINER_FAKE
    return ["/usr/bin/python3", "-I", script, "--mode", cfg.fake_mode,
            "--output-last-message", str(WORK / "out" / "last_message.json")]


def _helper(cfg: RelayConfig, *args: str) -> list[str]:
    return [str(cfg.container_sudo), "-n", str(cfg.container_helper), *args]


def container_command(cfg: RelayConfig, workspace: Path, worker: str, contract: str = CONTRACT_ID) -> tuple[list[str], dict[str, str]]:
    task_id = workspace.name
    if not TASK_ID_RE.match(task_id):
        raise ValueError("unexpected task id for the container helper")
    return (_helper(cfg, "run", task_id, helper_backend(cfg, worker), "--", *inner_argv(cfg, worker, contract)),
            {"PATH": "/usr/bin:/bin"})


def preview_command(cfg: RelayConfig, workspace: Path) -> tuple[list[str], dict[str, str]]:
    """Gusten only, after the worker has exited: the helper runs the image's fixed relay-build-preview
    (no arguments, network none, no credentials) on this task folder. Nothing here comes from the worker."""
    task_id = workspace.name
    if not TASK_ID_RE.match(task_id):
        raise ValueError("unexpected task id for the container helper")
    return _helper(cfg, "preview", task_id, helper_backend(cfg, "claude")), {"PATH": "/usr/bin:/bin"}


def _sha256(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def container_policy(cfg: RelayConfig, worker: str, contract: str = CONTRACT_ID) -> str:
    """Deterministic description recorded in the manifest. If the helper or its config
    changes (image, mounts, network), the hash changes and inspected manifests go stale."""
    policy = {
        "mechanism": "linux container via root-owned helper",
        "helper": str(cfg.container_helper), "helper_sha256": _sha256(cfg.container_helper),
        "helper_conf": str(cfg.container_helper_conf), "helper_conf_sha256": _sha256(cfg.container_helper_conf),
        "inner_argv": inner_argv(cfg, worker, contract),
    }
    if contract == GUSTEN_CONTRACT:
        policy["build_preview"] = {"helper_args": ["preview", "<task_id>", helper_backend(cfg, "claude")],
                                   "inner_argv": [BUILD_PREVIEW_CMD], "network": "none", "credentials": "none"}
    return json.dumps(policy, sort_keys=True, indent=2)


def helper_call(cfg: RelayConfig, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(_helper(cfg, *args), capture_output=True, text=True, timeout=timeout,
                          env={"PATH": "/usr/bin:/bin"})


def kill_task_container(cfg: RelayConfig, task_id: str) -> None:
    """Stop this task's container. Killing the local sudo/helper process alone may leave it running."""
    try:
        helper_call(cfg, "kill", task_id, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass


def running_containers(cfg: RelayConfig) -> list[str] | None:
    """Task ids with a running worker container, or None if the helper could not answer."""
    try:
        r = helper_call(cfg, "list", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return [line.strip() for line in r.stdout.splitlines() if TASK_ID_RE.match(line.strip())]


def helper_check(cfg: RelayConfig, family: str = "codex") -> dict[str, dict]:
    """Run the helper's own readiness checks for one worker family (no model call).
    Claude results come back prefixed claude_."""
    try:
        r = helper_call(cfg, "check", *(() if family == "codex" else (family,)), timeout=180)
        data = json.loads(r.stdout)
        return {f"container_{k}": {"ok": bool(v.get("ok")), "detail": str(v.get("detail", ""))[:200]}
                for k, v in data.items()}
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as e:
        return {"container_helper": {"ok": False, "detail": f"helper check failed: {type(e).__name__}"}}
