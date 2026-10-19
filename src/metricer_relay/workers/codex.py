"""Codex CLI adapter: the fixed argv, a minimal environment and JSONL parsing.

Event shapes follow the documented `codex exec --json` stream:
thread.started, turn.started, turn.completed (usage), turn.failed,
item.started / item.completed (item.type e.g. agent_message, command_execution), error.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import RelayConfig
from .jsonl import JsonlStream, Outcome, short

# Item types that mean the worker acted beyond answering from the prompt.
TOOL_ITEM_TYPES = ("command_execution", "file_change", "file_changes", "mcp_tool_call", "web_search")
# The only item types a no-tools answer may contain. Anything else (known tool
# types and unknown types alike) is treated as possible tool use.
ANSWER_ITEM_TYPES = ("agent_message", "reasoning")
# Items Codex uses for warnings about its own setup (e.g. "Code Mode is unavailable because
# code-mode host is disabled", which our --disable flags cause). They are not tool use and
# are reported as notes. Real failures still come from top-level `error` events and `turn.failed`.
DIAGNOSTIC_ITEM_TYPES = ("error",)
MAX_DIAGNOSTICS = 20
# Feature flags disabled for every run. Each name is listed by this CLI's
# `codex features list`, and `codex --disable <name> features list` was checked
# to report it false (codex-cli 0.162.0-alpha.17.2). `unified_exec` is not here:
# the CLI keeps it true even when disabled, so it cannot be relied on. These
# reduce what the worker is offered; the sandbox (sandbox.py) is the boundary.
DISABLED_FEATURES = (
    "shell_tool", "apps", "plugins", "browser_use", "browser_use_external", "computer_use", "in_app_browser",
    "image_generation", "view_image", "multi_agent", "hooks", "tool_suggest", "skill_search",
    "skill_mcp_dependency_install", "code_mode_host", "sleep_tool", "goals", "daemon_auto_start",
)


def codex_argv(cfg: RelayConfig, workspace: Path) -> list[str]:
    assert cfg.codex_bin is not None
    argv = [
        str(cfg.codex_bin),
        "exec",
        "--json",
        "--ephemeral",            # no session files kept by Codex
        "--ignore-user-config",   # do not load $CODEX_HOME/config.toml (MCP servers, connectors, profiles)
        "--ignore-rules",         # execpolicy .rules only adjust approvals for commands, and no command is
                                  # allowed here; skipping them keeps runs independent of local rule files
        "--skip-git-repo-check",  # the per-task workspace is not a repository
        "--sandbox", "read-only",
        "--cd", str(workspace),
        "--output-schema", str(workspace / "schema.json"),
        "--output-last-message", str(workspace / "out" / "last_message.json"),
        "--color", "never",
    ]
    for f in DISABLED_FEATURES:
        argv += ["--disable", f]
    if cfg.codex_model:
        argv += ["-m", cfg.codex_model]
    argv.append("-")  # prompt from stdin, never from argv
    return argv


def worker_env(cfg: RelayConfig, workspace: Path) -> dict[str, str]:
    """Only what the CLI needs to find its own login. No inherited secrets or API keys.
    HOME points inside the workspace; the real home is outside the sandbox anyway."""
    env = {
        "HOME": str(workspace / "home"),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "TMPDIR": str(workspace / "tmp"),
        "NO_COLOR": "1",
    }
    if cfg.codex_home:
        env["CODEX_HOME"] = str(cfg.codex_home)
    return env


@dataclass
class ParsedEvents:
    thread_id: str | None = None
    usage: dict | None = None
    turn_completed: bool = False
    turn_failed: str | None = None
    errors: list[str] = field(default_factory=list)
    agent_messages: list[str] = field(default_factory=list)
    item_types: dict[str, int] = field(default_factory=dict)
    non_answer_items: dict[str, int] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)
    malformed_lines: int = 0
    oversize_lines: int = 0
    events: int = 0

    @property
    def tool_items(self) -> dict[str, int]:
        """Every item that is not part of a plain answer, seen started, updated or completed."""
        return dict(self.non_answer_items)

    @property
    def complete(self) -> bool:
        """True when every byte of the stream was parsed as an event."""
        return self.malformed_lines == 0 and self.oversize_lines == 0


class EventParser(JsonlStream):
    """Codex `exec --json` events, parsed incrementally from the whole stream."""

    def __init__(self, max_line: int):
        super().__init__(max_line)
        self.p = ParsedEvents()
        self._seen_items: set[str] = set()

    def on_event(self, ev: dict) -> None:
        p = self.p
        t = ev.get("type")
        if t == "thread.started":
            p.thread_id = short(ev.get("thread_id", ""), 80) or None
        elif t == "turn.completed":
            p.turn_completed = True
            u = ev.get("usage")
            if isinstance(u, dict):
                p.usage = {k: u[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens") if isinstance(u.get(k), int)}
        elif t == "turn.failed":
            err = ev.get("error")
            p.turn_failed = short(err.get("message") if isinstance(err, dict) else err or "turn failed")
        elif t == "error":
            p.errors.append(short(ev.get("message") or ev))
        elif t in ("item.started", "item.completed", "item.updated"):
            item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            it = str(item.get("type", "unknown"))[:40]
            if it in DIAGNOSTIC_ITEM_TYPES:
                if t == "item.completed" and len(p.diagnostics) < MAX_DIAGNOSTICS:
                    p.diagnostics.append(short(item.get("message") or item.get("text") or "", 300))
            elif it not in ANSWER_ITEM_TYPES:
                key = f"{it}:{short(item.get('id', ''), 80)}" if item.get("id") else f"{it}:#{p.events}"
                if key not in self._seen_items:
                    self._seen_items.add(key)
                    p.non_answer_items[it] = p.non_answer_items.get(it, 0) + 1
            if t == "item.completed":
                p.item_types[it] = p.item_types.get(it, 0) + 1
                if it == "agent_message" and isinstance(item.get("text"), str):
                    p.agent_messages.append(item["text"][:2000])

    def outcome(self) -> Outcome:
        p = self.p
        return Outcome(
            complete=p.complete, tool_items=p.tool_items,
            incomplete_reason=f"event stream could not be fully checked ({p.malformed_lines} unparseable, "
                              f"{p.oversize_lines} oversize lines); tool use cannot be ruled out",
            failure=p.turn_failed or (p.errors[0] if p.errors else None),
            finished=p.turn_completed,
            unfinished_reason="worker exited without a turn.completed event; the run is not certified complete",
            usage=p.usage, usage_source="worker turn.completed event", run_id=p.thread_id,
            notes=[f"worker diagnostic: {d}" for d in p.diagnostics],
        )


def parse_jsonl(stdout: bytes, max_line: int = 1_000_000) -> ParsedEvents:
    ep = EventParser(max_line)
    ep.feed(stdout)
    return ep.finish()
