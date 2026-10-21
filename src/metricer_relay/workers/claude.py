"""Claude Code CLI adapter: the fixed argv, a minimal environment and stream-json parsing.

Flags and event shapes were checked against the installed CLI (Claude Code 2.1.303)
with `claude --help` and a logged-out run inside the Relay sandbox whose API URL
pointed at an unreachable address, so no request could reach a model:
- `--tools ""` with `--json-schema` leaves exactly one tool, `StructuredOutput`,
  in the `system`/`init` event; `mcp_servers` is empty.
- The final `result` event can say `subtype: "success"` while `is_error` is true
  (e.g. "Not logged in"), so `is_error` decides failure.
- `CLAUDE_CONFIG_DIR` selects the login/config folder; `CLAUDE_CODE_TMPDIR`
  replaces the CLI's fixed /tmp/claude-<uid> folder, which the sandbox denies.

Gusten builds (gusten_funnel_build_v1) are the one exception to "no tools": Read/Edit/Write
limited by permission rules to out/build/, and Bash limited to the image's fixed
`relay-build-preview` command. That argv was checked on a Mac against Claude Code 2.1.304 (not
the image's 2.1.303) on 21 Oct 2026: every flag parses; init offers exactly Bash, Edit, Read,
StructuredOutput and Write with no MCP servers in dontAsk mode; a Write under out/build/ was
allowed, a Write to out/ and a Read outside the job folder were denied, and the preview command
was permitted. But `echo hi` also ran with no rule allowing it: the CLI auto-allows some read-only
commands, so the Bash rule alone does not confine Bash. Real Gusten runs stay blocked at inspection.
The parser enforces the limits on every tool call in the event stream (any other command makes the
job output_invalid), and Relay checks the out/ tree after the run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..config import RelayConfig
from ..content import GUSTEN_CONTRACT
from ..output import CONTRACT_ID, schema_for
from .jsonl import JsonlStream, Outcome, short

STRUCTURED_TOOL = "StructuredOutput"
# Content block types a no-tools answer may contain, plus the structured-output tool call.
ANSWER_BLOCK_TYPES = ("text", "thinking", "redacted_thinking")
SYSTEM_PROMPT = ("You are a bounded worker for Metricer Relay. You have no tools except returning the required "
                 "structured output. Follow the task in the user message exactly.")
# Gusten: the only command the worker may run (installed by deploy/vps/Dockerfile.worker, claude stage).
BUILD_PREVIEW_CMD = "/usr/local/bin/relay-build-preview"
BUILD_TOOLS = ("Read", "Edit", "Write", "Bash")
GUSTEN_SYSTEM_PROMPT = (
    "You are a bounded build worker for Metricer Relay. Write preview files only under out/build/ in the job folder "
    f"(Read/Edit/Write). The only command you may run is {BUILD_PREVIEW_CMD}: it renders out/build/index.html offline "
    "at 1440x900 and 390x844 into out/preview/ and prints each file's sha256 and bytes. Nothing else is allowed. "
    "Finish by returning the required structured output.")


def schema_arg(contract: str = CONTRACT_ID) -> str:
    return json.dumps(schema_for(contract), separators=(",", ":"), sort_keys=True)


def build_rules(workdir: Path) -> list[str]:
    """Permission rules for a Gusten build. `//` makes the CLI read the path as absolute."""
    build = f"/{workdir.as_posix().rstrip('/')}/out/build/**"
    return [f"Read({build})", f"Edit({build})", f"Bash({BUILD_PREVIEW_CMD})"]


def claude_argv(cfg: RelayConfig, contract: str = CONTRACT_ID, workdir: Path | None = None) -> list[str]:
    """The fixed CLI argv. `workdir` is the job folder as the CLI sees it (Gusten builds only)."""
    assert cfg.claude_bin is not None
    build = contract == GUSTEN_CONTRACT
    if build and workdir is None:
        raise ValueError("a Gusten build needs the job folder for its file rules")
    argv = [
        str(cfg.claude_bin),
        "-p",                              # non-interactive; the prompt comes on stdin
        "--input-format", "text",
        "--output-format", "stream-json",
        "--verbose",
        "--tools", ",".join(BUILD_TOOLS) if build else "",   # no built-in tools, except Gusten's
        "--strict-mcp-config",             # no MCP servers (none are passed)
        "--safe-mode",                     # no CLAUDE.md, skills, plugins, hooks, custom agents
        "--restricted",                    # ignore user/project/local settings files
        "--disable-slash-commands",
        "--no-session-persistence",
        "--permission-mode", "dontAsk",
        "--permission-prompts", "none",    # anything that would prompt is denied
        "--system-prompt", GUSTEN_SYSTEM_PROMPT if build else SYSTEM_PROMPT,
        "--json-schema", schema_arg(contract),
        "--max-budget-usd", f"{cfg.claude_max_budget_usd:.2f}",
    ]
    if build:  # dontAsk denies every call these rules do not allow
        argv += ["--allowedTools", *build_rules(workdir)]
    if cfg.claude_model:
        argv += ["--model", cfg.claude_model]
    return argv


def claude_env(cfg: RelayConfig, workspace: Path) -> dict[str, str]:
    """No inherited secrets. The config dir holds Relay's own Claude login only."""
    env = {
        "HOME": str(workspace / "home"),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "TMPDIR": str(workspace / "tmp"),
        "CLAUDE_CODE_TMPDIR": str(workspace / "tmp"),
        "NO_COLOR": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    if cfg.claude_config_dir:
        env["CLAUDE_CONFIG_DIR"] = str(cfg.claude_config_dir)
    return env


@dataclass
class ParsedClaude:
    session_id: str | None = None
    model: str | None = None
    init_seen: bool = False
    offered_tools: list[str] = field(default_factory=list)
    mcp_servers: list = field(default_factory=list)
    non_answer_items: dict[str, int] = field(default_factory=dict)
    result: dict | None = None
    malformed_lines: int = 0
    oversize_lines: int = 0
    events: int = 0


def build_tool_ok(workdir: Path, name: str, inp: object) -> bool:
    """A Gusten tool call is allowed only inside out/build/, or as the exact preview command."""
    if not isinstance(inp, dict):
        return False
    if name == "Bash":
        return inp.get("command") == BUILD_PREVIEW_CMD
    path = inp.get("file_path")
    if name not in ("Read", "Edit", "Write") or not isinstance(path, str) or "\x00" in path:
        return False
    base = workdir / "out" / "build"
    full = Path(path) if Path(path).is_absolute() else workdir / path
    parts = full.parts
    return ".." not in parts and len(parts) > len(base.parts) and Path(*parts[:len(base.parts)]) == base


class ClaudeParser(JsonlStream):
    """`claude -p --output-format stream-json` events, parsed incrementally from the whole stream.
    With `build_workdir` (Gusten builds) the build tools are allowed, each call checked by build_tool_ok."""

    def __init__(self, max_line: int, build_workdir: Path | None = None):
        super().__init__(max_line)
        self.p = ParsedClaude()
        self.build_workdir = build_workdir
        self.allowed_tools = {STRUCTURED_TOOL, *(BUILD_TOOLS if build_workdir else ())}

    def _flag(self, kind: str, n: int = 1) -> None:
        self.p.non_answer_items[kind] = self.p.non_answer_items.get(kind, 0) + n

    def on_event(self, ev: dict) -> None:
        p = self.p
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            p.init_seen = True
            p.session_id = short(ev.get("session_id", ""), 80) or None
            p.model = short(ev.get("model", ""), 80) or None
            tools = ev.get("tools") if isinstance(ev.get("tools"), list) else ["<unreadable>"]
            p.offered_tools = [str(x)[:60] for x in tools]
            p.mcp_servers = ev.get("mcp_servers") if isinstance(ev.get("mcp_servers"), list) else ["<unreadable>"]
            extra = [x for x in p.offered_tools if x not in self.allowed_tools]
            if extra:
                self._flag("offered_tool:" + ",".join(extra)[:80])
            if p.mcp_servers:
                self._flag("mcp_server", len(p.mcp_servers))
        elif t in ("assistant", "user"):
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            content = msg.get("content")
            if isinstance(content, str):
                return
            for block in content if isinstance(content, list) else [{"type": "<unreadable>"}]:
                bt = str(block.get("type", "unknown") if isinstance(block, dict) else "unknown")[:40]
                if t == "assistant":
                    if bt == "tool_use" and block.get("name") == STRUCTURED_TOOL:
                        continue
                    if (bt == "tool_use" and self.build_workdir is not None and block.get("name") in BUILD_TOOLS
                            and build_tool_ok(self.build_workdir, block["name"], block.get("input"))):
                        continue
                    if bt not in ANSWER_BLOCK_TYPES:
                        name = block.get("name") if isinstance(block, dict) else None
                        self._flag(f"{bt}:{name}" if name else bt)
                elif bt not in ("text", "tool_result"):  # user turns carry only the structured-output receipt
                    self._flag(f"user:{bt}")
        elif t == "result":
            p.result = ev

    def outcome(self) -> Outcome:
        p = self.p
        r = p.result or {}
        failure = None
        if r:
            if r.get("is_error") is not False:
                failure = short(r.get("result") or r.get("terminal_reason") or "worker reported an error")
            elif r.get("subtype") != "success":
                failure = f"worker result subtype {short(r.get('subtype'), 60)}"
            denials = r.get("permission_denials")
            if denials:
                self._flag("permission_denial", len(denials) if isinstance(denials, list) else 1)
            stats = r.get("subagent_stats") if isinstance(r.get("subagent_stats"), dict) else {}
            if stats.get("spawned"):
                self._flag("subagent", int(stats["spawned"]))
            stu = (r.get("usage") or {}).get("server_tool_use") if isinstance(r.get("usage"), dict) else None
            for k, v in (stu or {}).items():
                if isinstance(v, int) and v > 0:
                    self._flag(f"server_tool:{k}", v)
        usage = None
        if isinstance(r.get("usage"), dict):
            u = r["usage"]
            usage = {k: u[k] for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                       "cache_creation_input_tokens") if isinstance(u.get(k), int)}
            if isinstance(r.get("total_cost_usd"), (int, float)):
                usage["reported_cost_usd"] = r["total_cost_usd"]  # as reported by the CLI, not computed
        final = None
        notes = []
        so = r.get("structured_output")
        if isinstance(so, dict):
            final = json.dumps(so, ensure_ascii=False).encode("utf-8")
        elif isinstance(r.get("result"), str) and r:
            final = r["result"].encode("utf-8")
            notes.append("no structured_output in the result event; validated the result text instead")
        return Outcome(
            # Without the init event the offered tool list was never shown, so the stream proves nothing.
            complete=p.malformed_lines == 0 and p.oversize_lines == 0 and p.init_seen,
            incomplete_reason=(f"event stream could not be fully checked ({p.malformed_lines} unparseable, "
                               f"{p.oversize_lines} oversize lines"
                               + ("" if p.init_seen else "; no init event listing the offered tools")
                               + "); tool use cannot be ruled out"),
            tool_items=dict(p.non_answer_items),
            failure=failure,
            finished=bool(r),
            unfinished_reason="worker exited without a result event; the run is not certified complete",
            usage=usage, usage_source="worker result event", run_id=p.session_id, model=p.model,
            final_output=final if final is not None else b"", notes=notes,
        )
