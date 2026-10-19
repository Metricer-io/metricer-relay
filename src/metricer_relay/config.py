"""Relay configuration, loaded from a local TOML file (see relay.example.toml)."""

from __future__ import annotations

import ipaddress
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

WorkerKind = Literal["fake", "codex"]
ClaudeBackend = Literal["off", "fake", "claude"]
FAKE_CLAUDE_EXTRA_MODES = ("init_tools", "permission_denied", "is_error", "no_init")
FAKE_MODES = ("success", "fail", "malformed", "contract_violation", "hang", "exit0_no_output", "flood", "env_probe", "tool_use",
              "flood_then_tool", "exit0_valid_no_completion", "giant_line", "read_outside", "diagnostic_item")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    """Hard limits for this milestone. Not exposed to callers as parameters."""

    max_active_jobs: int = 1
    timeout_s: float = 300.0
    max_context_chars: int = 16_000  # raised from 12,000 by Jame (19 Oct 2026) to fit Russell package v1
    max_file_bytes: int = 64_000
    max_objective_chars: int = 2_000
    max_stdout_bytes: int = 2_000_000
    max_stderr_bytes: int = 64_000
    max_output_bytes: int = 32_000
    max_summary_chars: int = 4_000
    max_event_line_bytes: int = 1_000_000  # one event line larger than this cannot be checked: the run fails
    cancel_grace_s: float = 5.0

    def as_dict(self) -> dict:
        return {
            "max_active_jobs": self.max_active_jobs,
            "retries": 0,
            "timeout_s": self.timeout_s,
            "max_context_chars": self.max_context_chars,
            "max_file_bytes": self.max_file_bytes,
            "max_stdout_bytes": self.max_stdout_bytes,
            "max_output_bytes": self.max_output_bytes,
            "max_summary_chars": self.max_summary_chars,
            "max_event_line_bytes": self.max_event_line_bytes,
        }


@dataclass(frozen=True)
class RelayConfig:
    data_dir: Path
    context_root: Path
    worker: WorkerKind = "fake"
    fake_mode: str = "success"
    codex_bin: Path | None = None
    codex_model: str | None = None
    codex_home: Path | None = None
    # Claude worker (tasks with worker="claude"). "off" refuses such tasks; "fake" uses the
    # deterministic stand-in; "claude" runs the Claude Code CLI under the same isolation.
    claude_backend: ClaudeBackend = "off"
    claude_bin: Path | None = None
    claude_config_dir: Path | None = None
    claude_model: str | None = None
    claude_max_budget_usd: float = 1.0
    # Where workers run. "macos-sandbox": sandbox-exec on this Mac (sandbox.py).
    # "linux-container": a hardened container started by a root-owned helper (container.py);
    # the helper's own config decides image, mounts, network and credentials.
    isolation: str = "macos-sandbox"
    container_helper: Path = Path("/usr/local/sbin/relay-worker-run")
    container_sudo: Path = Path("/usr/bin/sudo")
    container_helper_conf: Path = Path("/etc/metricer-relay/worker.conf")
    token_file: Path | None = None
    http_host: str = "127.0.0.1"
    http_port: int = 8765
    limits: Limits = field(default_factory=Limits)

    def __post_init__(self) -> None:
        if self.worker not in ("fake", "codex"):
            raise ConfigError("worker must be 'fake' or 'codex'")
        if self.fake_mode not in FAKE_MODES + FAKE_CLAUDE_EXTRA_MODES:
            raise ConfigError(f"fake_mode must be one of {', '.join(FAKE_MODES)}")
        if self.isolation not in ("macos-sandbox", "linux-container"):
            raise ConfigError("[isolation] mode must be 'macos-sandbox' or 'linux-container'")
        if self.isolation == "linux-container":
            for name in ("container_helper", "container_sudo", "container_helper_conf"):
                if not getattr(self, name).is_absolute():
                    raise ConfigError(f"[isolation] {name} must be an absolute path")
        if self.worker == "codex" and self.isolation == "macos-sandbox":
            if self.codex_bin is None or not self.codex_bin.is_absolute():
                raise ConfigError("worker=codex needs an absolute codex_bin path")
            # The worker home is inside the sandbox, so it must hold only Relay's own login,
            # never the user's ~/.codex (session history, other projects' state).
            if self.codex_home is None or not self.codex_home.is_absolute():
                raise ConfigError("worker=codex needs [codex] home: a dedicated, absolute CODEX_HOME for Relay")
            home = Path.home().resolve()
            if self.codex_home.resolve() in (home, home / ".codex") or home / ".codex" in self.codex_home.resolve().parents:
                raise ConfigError("[codex] home must be a dedicated folder, not ~ or ~/.codex")
        if self.claude_backend not in ("off", "fake", "claude"):
            raise ConfigError("[claude] backend must be 'off', 'fake' or 'claude'")
        # In linux-container mode the helper owns the Claude binary and its dedicated login
        # (/usr/local/bin/claude and /claude-home inside the container), so neither is configured here.
        if self.claude_backend == "claude" and self.isolation == "macos-sandbox":
            if self.claude_bin is None or not self.claude_bin.is_absolute():
                raise ConfigError("[claude] backend = 'claude' needs an absolute bin path")
            # Like CODEX_HOME: the config dir is inside the sandbox, so it must hold only Relay's own login.
            if self.claude_config_dir is None or not self.claude_config_dir.is_absolute():
                raise ConfigError("[claude] backend = 'claude' needs config_dir: a dedicated, absolute CLAUDE_CONFIG_DIR")
            home = Path.home().resolve()
            cd = self.claude_config_dir.resolve()
            if cd in (home, home / ".claude") or home / ".claude" in cd.parents:
                raise ConfigError("[claude] config_dir must be a dedicated folder, not ~ or ~/.claude")
        if not 0 < self.claude_max_budget_usd <= 100:
            raise ConfigError("[claude] max_budget_usd must be between 0 and 100")
        if self.claude_model is not None and not _safe_token(self.claude_model):
            raise ConfigError("claude model may contain only letters, digits, '.', '-' and '_'")
        if self.codex_model is not None and not _safe_token(self.codex_model):
            raise ConfigError("codex_model may contain only letters, digits, '.', '-' and '_'")
        if not _is_loopback(self.http_host):
            # No public exposure in this milestone.
            raise ConfigError("http_host must be a loopback address (127.0.0.1 or ::1)")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "relay.sqlite3"


def _safe_token(s: str) -> bool:
    return 0 < len(s) <= 64 and all(c.isalnum() or c in ".-_" for c in s)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def load_config(path: Path) -> RelayConfig:
    path = path.expanduser().resolve()
    with path.open("rb") as f:
        raw = tomllib.load(f)
    base = path.parent

    def p(key: str, section: dict = raw) -> Path | None:
        v = section.get(key)
        if v in (None, ""):
            return None
        q = Path(str(v)).expanduser()
        return q if q.is_absolute() else (base / q).resolve()

    relay = raw.get("relay", {})
    codex = raw.get("codex", {})
    claude = raw.get("claude", {})
    iso = raw.get("isolation", {})
    http = raw.get("http", {})
    data_dir = p("data_dir", relay)
    context_root = p("context_root", relay)
    if data_dir is None or context_root is None:
        raise ConfigError("[relay] data_dir and context_root are required")
    for k in ("<", ">"):
        if k in str(codex.get("bin", "")):
            raise ConfigError("codex.bin still holds a placeholder")
    return RelayConfig(
        data_dir=data_dir,
        context_root=context_root,
        worker=relay.get("worker", "fake"),
        fake_mode=relay.get("fake_mode", "success"),
        codex_bin=p("bin", codex),
        codex_model=codex.get("model") or None,
        codex_home=p("home", codex),
        claude_backend=claude.get("backend", "off"),
        claude_bin=p("bin", claude),
        claude_config_dir=p("config_dir", claude),
        claude_model=claude.get("model") or None,
        claude_max_budget_usd=float(claude.get("max_budget_usd", 1.0)),
        isolation=iso.get("mode", "macos-sandbox"),
        **{k: v for k, v in (("container_helper", p("helper", iso)), ("container_sudo", p("sudo", iso)),
                              ("container_helper_conf", p("helper_conf", iso))) if v is not None},
        token_file=p("token_file", http),
        http_host=http.get("host", "127.0.0.1"),
        http_port=int(http.get("port", 8765)),
    )
