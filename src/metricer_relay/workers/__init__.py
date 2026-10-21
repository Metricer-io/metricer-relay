"""Worker command construction. Callers never supply executables or arguments.

Each task names its worker ("codex" or "claude"); the config decides the backend
for each (real CLI or deterministic fake). Every backend runs under the same sandbox.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ..config import RelayConfig
from ..content import GUSTEN_CONTRACT
from ..output import CONTRACT_ID
from .claude import ClaudeParser, claude_argv, claude_env
from .codex import EventParser, codex_argv, worker_env
from .container import WORK, container_command, container_policy
from .jsonl import JsonlStream
from .sandbox import MDS_SYSTEM_DIR, PROFILE_NAME, build_profile, python_read_roots, real, user_mds_dir, wrap

FAKE_SCRIPT = Path(__file__).with_name("fake_codex.py")
FAKE_CLAUDE_SCRIPT = Path(__file__).with_name("fake_claude.py")


def backend(cfg: RelayConfig, worker: str) -> str:
    """'codex' / 'claude' for a real CLI, 'fake' for the stand-in, 'off' when disabled."""
    if worker == "claude":
        return cfg.claude_backend
    return "codex" if cfg.worker == "codex" else "fake"


def worker_command(cfg: RelayConfig, workspace: Path, worker: str = "codex",
                   contract: str = CONTRACT_ID) -> tuple[list[str], dict[str, str]]:
    """The unwrapped worker argv and environment. The contract picks the Claude schema (and Gusten's tools)."""
    b = backend(cfg, worker)
    if worker == "claude":
        if b == "off":
            raise ValueError("the claude worker is not enabled in this relay's config")
        env = claude_env(cfg, workspace)
        if b == "claude":
            return claude_argv(cfg, contract, workspace), env
        env.pop("CLAUDE_CONFIG_DIR", None)
        script = FAKE_CLAUDE_SCRIPT
    else:
        env = worker_env(cfg, workspace)
        if b == "codex":
            return codex_argv(cfg, workspace), env
        env.pop("CODEX_HOME", None)
        script = FAKE_SCRIPT
    argv = [
        sys.executable, "-I", str(script),
        "--mode", cfg.fake_mode,
        "--output-last-message", str(workspace / "out" / "last_message.json"),
    ]
    return argv, env


def worker_profile(cfg: RelayConfig, workspace: Path, worker: str = "codex") -> str:
    """Sandbox profile for one task: only this workspace (and the dedicated worker home) is reachable."""
    b = backend(cfg, worker)
    if b == "codex":
        assert cfg.codex_bin is not None and cfg.codex_home is not None
        install = real(cfg.codex_bin).parent.parent
        return build_profile(read_roots=[install, MDS_SYSTEM_DIR], rw_roots=[workspace, cfg.codex_home],
                             rw_file_roots=[user_mds_dir()])  # MDS: needed for TLS certificate trust
    if b == "claude":
        assert cfg.claude_bin is not None and cfg.claude_config_dir is not None
        return build_profile(read_roots=[real(cfg.claude_bin).parent], rw_roots=[workspace, cfg.claude_config_dir])
    return build_profile(read_roots=[*python_read_roots(), FAKE_SCRIPT.parent], rw_roots=[workspace])


def sandboxed_command(cfg: RelayConfig, workspace: Path, worker: str = "codex",
                      contract: str = CONTRACT_ID) -> tuple[list[str], dict[str, str], str]:
    """(isolated argv, env, isolation policy text). Every worker, fake or real, runs this way:
    under sandbox-exec on macOS, or in a hardened container via the helper on Linux."""
    if cfg.isolation == "linux-container":
        argv, env = container_command(cfg, workspace, worker, contract)
        return argv, env, container_policy(cfg, worker, contract)
    argv, env = worker_command(cfg, workspace, worker, contract)
    return wrap(workspace / PROFILE_NAME, argv), env, worker_profile(cfg, workspace, worker)


def preview_command(cfg: RelayConfig, workspace: Path) -> tuple[list[str], dict[str, str]]:
    """Relay's own step after a Gusten worker exits: a fixed argv that renders out/build/index.html into
    out/preview/desktop.png (1440x900) and mobile.png (390x844). Nothing in it comes from the worker.
    Linux: the helper runs relay-build-preview in the claude image, network none, no credentials.
    macOS: only the fake stand-in (synthetic PNGs) under the task's sandbox profile; there is no browser."""
    if cfg.isolation == "linux-container":
        from .container import preview_command as container_preview
        return container_preview(cfg, workspace)
    if backend(cfg, "claude") != "fake":
        raise ValueError("the build preview runs only in the claude image (linux-container isolation)")
    argv = [sys.executable, "-I", str(FAKE_CLAUDE_SCRIPT), "--build-preview", "--mode", cfg.fake_mode]
    return wrap(workspace / PROFILE_NAME, argv), {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}


def event_parser(worker: str, max_line: int, contract: str = CONTRACT_ID, workdir: Path | None = None) -> JsonlStream:
    """`workdir`: the job folder as the worker sees it (/work in a container); used for Gusten's file rules."""
    if worker != "claude":
        return EventParser(max_line)
    return ClaudeParser(max_line, workdir if contract == GUSTEN_CONTRACT else None)


def worker_workdir(cfg: RelayConfig, workspace: Path) -> Path:
    return WORK if cfg.isolation == "linux-container" else workspace
