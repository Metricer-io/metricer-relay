"""Relay configuration, loaded from a local TOML file (see relay.example.toml)."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

WorkerKind = Literal["fake", "codex"]
ClaudeBackend = Literal["off", "fake", "claude"]
FAKE_CLAUDE_EXTRA_MODES = ("init_tools", "permission_denied", "is_error", "no_init",
                           "gusten_non_native", "gusten_bad_hash", "gusten_escape", "gusten_blocked",
                           "gusten_bad_tool", "gusten_stray_write", "gusten_self_verified", "gusten_bash",
                           "gusten_preview_planted", "gusten_preview_fail", "gusten_preview_wrong_size",
                           "gusten_preview_not_png", "gusten_preview_symlink")
FAKE_MODES = ("success", "fail", "malformed", "contract_violation", "hang", "exit0_no_output", "flood", "env_probe", "tool_use",
              "flood_then_tool", "exit0_valid_no_completion", "giant_line", "read_outside", "diagnostic_item")


class ConfigError(ValueError):
    pass


# Grok's connector callbacks and the Cursor callback Grok Bot uses (same list as the GHL MCP).
DEFAULT_REDIRECT_URIS = (
    "https://grok.com/connectors-oauth-exchange-code/",
    "https://grok.com/connectors/oauth/callback",
    "https://www.cursor.com/agents/mcp/oauth/callback",
)
# Browsers apply the consent page's form-action to every redirect after Approve, so origins a
# callback immediately redirects to must be allowed too (exact origins, keyed by callback origin).
# www.cursor.com answers 308 to cursor.com, which answers 302 to Grok Bot's loopback receiver.
CALLBACK_REDIRECT_ORIGINS = {"https://www.cursor.com": ("https://cursor.com", "http://localhost:8787")}


@dataclass(frozen=True)
class OAuthSettings:
    """[oauth]: the HTTP endpoint's own authorization server (oauth.py). Only the owner can grant access."""

    base_url: str  # public origin, e.g. https://relay.metricer.io (the MCP resource is base_url + /mcp)
    owner_file: Path
    redirect_uris: tuple[str, ...] = DEFAULT_REDIRECT_URIS
    allow_loopback_redirects: bool = False  # local tests only
    access_ttl_s: int = 3600
    refresh_ttl_s: int = 30 * 86400
    code_ttl_s: int = 300
    consent_ttl_s: int = 600
    max_clients: int = 25
    registrations_per_hour: int = 10
    failures_before_lockout: int = 5
    lockout_window_s: int = 900

    def __post_init__(self) -> None:
        u = urlparse(self.base_url)
        if u.path not in ("", "/") or u.query or u.fragment or not u.hostname:
            raise ConfigError("[oauth] base_url must be an origin such as https://relay.metricer.io")
        if u.scheme != "https" and not (u.scheme == "http" and _is_loopback(u.hostname)):
            raise ConfigError("[oauth] base_url must use https (plain http only on loopback, for local tests)")
        if not self.owner_file.is_absolute():
            raise ConfigError("[oauth] owner_file must be an absolute path")
        for r in self.redirect_uris:
            if urlparse(r).scheme != "https":
                raise ConfigError("[oauth] redirect_uris must be https (loopback test callbacks use allow_loopback_redirects)")
        if not (60 <= self.access_ttl_s <= 86400 and 60 <= self.code_ttl_s <= 600 and 3600 <= self.refresh_ttl_s <= 90 * 86400):
            raise ConfigError("[oauth] token lifetimes out of range")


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
    oauth: OAuthSettings | None = None
    claude_handoff_dir: Path | None = None  # root-owned operator mailbox; no real worker in HTTP service
    # [dispatch]: bounded real-text route for the content roles (dispatch.py). The endpoint (worker =
    # "fake") only posts requests; the private dispatcher (worker = "codex", no HTTP/OAuth) runs them.
    content_dispatch_dir: Path | None = None
    content_policy: Path | None = None
    image_policy: Path | None = None
    preview_root: Path | None = None
    preview_base_url: str | None = None
    build_screenshots: bool = False  # optional; live preview never requires a renderer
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
        if self.claude_handoff_dir is not None:
            if (not self.claude_handoff_dir.is_absolute() or self.isolation != "linux-container"
                    or self.worker != "fake" or self.claude_backend != "off" or not self.claude_model
                    or self.limits.timeout_s > 300):
                raise ConfigError("Claude handoff needs Linux isolation, fake/off backends, a pinned model, absolute mailbox and timeout <= 300")
        if (self.content_dispatch_dir is None) != (self.content_policy is None):
            raise ConfigError("[dispatch] needs both mailbox and policy")
        if self.content_dispatch_dir is not None:
            if (not self.content_dispatch_dir.is_absolute() or not self.content_policy.is_absolute()
                    or self.isolation != "linux-container" or self.limits.timeout_s > 300 or self.limits.max_active_jobs != 1):
                raise ConfigError("[dispatch] needs absolute paths, Linux isolation, one job at a time and timeout <= 300")
            # Claude serves only Gusten here; a real Claude backend must pin its model (checked against the policy).
            if self.worker == "codex" and (self.oauth is not None or not self.codex_model
                                           or (self.claude_backend == "claude" and not self.claude_model)):
                raise ConfigError("the private content dispatcher has no OAuth/HTTP route, a pinned Codex model "
                                  "and, with [claude] backend = 'claude', a pinned Claude model")
        if self.image_policy is not None and (not self.image_policy.is_absolute() or self.isolation != "linux-container"):
            raise ConfigError("[images] requires an absolute root-owned policy and Linux-container isolation")
        if self.oauth is not None and (self.worker != "fake" or self.claude_backend != "off"):
            # The OAuth endpoint is for the Grokbot integration test: fake worker only.
            raise ConfigError("[oauth] is allowed only with worker = 'fake' and [claude] backend = 'off'")
        if type(self.build_screenshots) is not bool:
            raise ConfigError("[preview] capture_screenshots must be boolean")
        if (self.preview_root is None) != (self.preview_base_url is None):
            raise ConfigError("[preview] needs both root and base_url")
        if self.preview_root is not None:
            from .previews import validate_base_url
            if not self.preview_root.is_absolute():
                raise ConfigError("[preview] root must be absolute")
            validate_base_url(self.preview_base_url)
            if self.oauth is not None and self.preview_base_url.rstrip("/") == self.oauth.base_url.rstrip("/"):
                raise ConfigError("preview hosting must use a separate origin from Relay OAuth")
        if not _is_loopback(self.http_host):
            # No public exposure in this milestone.
            raise ConfigError("http_host must be a loopback address (127.0.0.1 or ::1)")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "relay.sqlite3"

    @property
    def oauth_db_path(self) -> Path:
        return self.data_dir / "oauth.sqlite3"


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
    oauth = raw.get("oauth", {})
    dispatch = raw.get("dispatch", {})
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
        oauth=_oauth(oauth, p) if oauth.get("enabled") else None,
        claude_handoff_dir=p("claude_handoff_dir", relay),
        content_dispatch_dir=p("mailbox", dispatch),
        content_policy=p("policy", dispatch),
        image_policy=p("policy", raw.get("images", {})),
        preview_root=p("root", raw.get("preview", {})),
        preview_base_url=raw.get("preview", {}).get("base_url"),
        build_screenshots=raw.get("preview", {}).get("capture_screenshots", False),
    )


def _oauth(sec: dict, p) -> OAuthSettings:
    owner = p("owner_file", sec)
    if owner is None or not sec.get("base_url"):
        raise ConfigError("[oauth] needs base_url and owner_file")
    kw = {k: int(sec[k]) for k in ("access_ttl_s", "refresh_ttl_s", "code_ttl_s") if k in sec}
    if "redirect_uris" in sec:
        kw["redirect_uris"] = tuple(str(u) for u in sec["redirect_uris"])
    return OAuthSettings(base_url=str(sec["base_url"]), owner_file=owner,
                         allow_loopback_redirects=bool(sec.get("allow_loopback_redirects", False)), **kw)
