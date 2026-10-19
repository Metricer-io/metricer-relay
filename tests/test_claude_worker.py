"""Claude worker on the fake adapter: same selection, isolation, ownership, status and result handling."""

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay.__main__ import readiness
from metricer_relay.config import ConfigError, Limits
from metricer_relay.server import build_server
from metricer_relay.service import RelayError
from metricer_relay.workers.claude import ClaudeParser, claude_argv, claude_env
from conftest import FACTS, INSTR, all_text_under, submit


async def run_claude(svc, key="claude-key-0001", ids=(INSTR, FACTS), caller="test"):
    tid = submit(svc, key=key, ids=ids, worker="claude", caller=caller)
    m = svc.inspect_context(tid, caller)
    assert m["ready"], m["manifest"]["problems"]
    job = await svc.start_job(tid, m["manifest_hash"], caller)
    await svc.wait(job["job_id"], caller)
    return svc.get_result(job["job_id"], caller), m


async def test_claude_success_uses_the_same_pipeline(make_svc, tmp_path):
    svc = make_svc(claude_backend="fake")
    res, m = await run_claude(svc)
    assert res["state"] == "succeeded", res
    assert res["summary"]["approved_source_references"] == [INSTR, FACTS]
    assert res["summary"]["review_notice"].startswith("DRAFT")
    assert res["usage"]["source"] == "worker result event" and res["usage"]["input_tokens"] == 100
    man = m["manifest"]
    assert man["worker"] == "claude" and man["worker_backend"] == "fake:success"
    assert man["worker_command"][:2] == ["/usr/bin/sandbox-exec", "-f"]
    assert "You are the Claude worker" in man["prompt_preview"]
    job = svc.store.get_job(res["job_id"])
    assert job["result"]["model"] == "fake-claude-model"
    strategy = tmp_path / "data" / next(a["path"] for a in res["artifacts"] if a["path"].endswith("strategy.json"))
    assert json.loads(strategy.read_text())["review_notice"].startswith("DRAFT")


async def test_claude_is_refused_when_not_enabled(make_svc):
    svc = make_svc()  # claude_backend defaults to "off"
    with pytest.raises(RelayError, match="not enabled"):
        submit(svc, worker="claude")


@pytest.mark.parametrize("mode,state,needle", [
    ("fail", "failed", "fake failure"),
    ("is_error", "failed", "Not logged in"),          # subtype "success" but is_error true
    ("init_tools", "output_invalid", "offered_tool:Read,Bash"),
    ("tool_use", "output_invalid", "tool_use:Read"),
    ("permission_denied", "output_invalid", "permission_denial"),
    ("flood_then_tool", "output_invalid", "tool_use:Bash"),
    ("giant_line", "output_invalid", "could not be fully checked"),
    ("no_init", "output_invalid", "no init event"),
    ("exit0_no_output", "output_invalid", "result event"),
    ("exit0_valid_no_completion", "output_invalid", "result event"),
    ("malformed", "output_invalid", "not valid JSON"),
    ("contract_violation", "output_invalid", "russell_strategy_v1"),
])
async def test_claude_failures_are_explicit(make_svc, mode, state, needle):
    svc = make_svc(claude_backend="fake", fake_mode=mode,
                   limits=Limits(timeout_s=30, max_stdout_bytes=512, max_event_line_bytes=100_000))
    res, _ = await run_claude(svc)
    assert res["state"] == state, res
    assert needle in res["error"], res["error"]
    assert res["summary"] is None


async def test_claude_flood_is_fully_checked_and_succeeds(make_svc):
    svc = make_svc(claude_backend="fake", fake_mode="flood", limits=Limits(timeout_s=60, max_stdout_bytes=200_000))
    res, _ = await run_claude(svc)
    assert res["state"] == "succeeded", res
    assert any("all events were still checked" in n for n in res["notes"])


async def test_claude_worker_is_sandboxed(make_svc, tmp_path):
    svc = make_svc(claude_backend="fake", fake_mode="read_outside")
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "canary.txt").write_text("CANARY-CLAUDE-OUTSIDE-71aa\n")
    other = tmp_path / "data" / "tasks" / "other-task"
    other.mkdir(parents=True)
    (other / "prompt.md").write_text("CANARY-CLAUDE-OTHER-TASK-0b3c\n")
    res, _ = await run_claude(svc)
    assert res["state"] == "succeeded", res
    seen = res["summary"]["handoff_summary"].split(" | ")
    assert len(seen) == 3 and all(s.startswith("DENIED:PermissionError") for s in seen), seen
    ws_text = all_text_under(tmp_path / "data" / "tasks" / res["task_id"])
    assert "CANARY-CLAUDE-OUTSIDE" not in ws_text and "CANARY-CLAUDE-OTHER-TASK" not in ws_text


async def test_claude_env_has_no_inherited_secrets(make_svc, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-never-leak-1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "should-never-leak-2")
    svc = make_svc(claude_backend="fake", fake_mode="env_probe")
    res, _ = await run_claude(svc)
    env_keys = set(res["summary"]["handoff_summary"].removeprefix("ENV:").split(","))
    assert not env_keys & {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"}
    assert env_keys <= {"HOME", "PATH", "LANG", "TMPDIR", "CLAUDE_CODE_TMPDIR", "NO_COLOR", "DISABLE_AUTOUPDATER",
                        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    assert "should-never-leak" not in all_text_under(tmp_path / "data")


async def test_claude_jobs_are_owned_cancellable_and_time_out(make_svc):
    svc = make_svc(claude_backend="fake", fake_mode="hang", limits=Limits(timeout_s=1.5, cancel_grace_s=1))
    tid = submit(svc, key="claude-own-001", worker="claude", caller="client-a")
    m = svc.inspect_context(tid, "client-a")
    with pytest.raises(RelayError, match="owner"):
        svc.inspect_context(tid, "client-b")
    job = await svc.start_job(tid, m["manifest_hash"], "client-a")
    with pytest.raises(RelayError, match="owner"):
        svc.get_status(job["job_id"], "client-b")
    st = await svc.wait(job["job_id"], "client-a", timeout=15)
    assert st["state"] == "timed_out"
    with pytest.raises(ProcessLookupError):
        os.kill(svc.store.get_job(job["job_id"])["pid"], 0)


async def test_claude_over_mcp(make_cfg):
    async with Client(build_server(make_cfg(claude_backend="fake"))) as client:
        sub = (await client.call_tool("submit_task", {
            "relay_opt_in": True, "role_id": "russell", "worker": "claude", "objective": "Proposed test brief.",
            "context_ids": [INSTR, FACTS], "output_contract": "russell_strategy_v1", "idempotency_key": "mcp-claude-01"})).data
        insp = (await client.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
        job = (await client.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})).data
        for _ in range(100):
            st = (await client.call_tool("get_status", {"job_id": job["job_id"]})).data
            if st["state"] not in ("starting", "running"):
                break
            await asyncio.sleep(0.1)
        res = (await client.call_tool("get_result", {"job_id": job["job_id"]})).data
        assert res["state"] == "succeeded"
    async with Client(build_server(make_cfg())) as client:  # claude off
        with pytest.raises(ToolError, match="not enabled"):
            await client.call_tool("submit_task", {
                "relay_opt_in": True, "role_id": "russell", "worker": "claude", "objective": "x",
                "context_ids": [INSTR], "output_contract": "russell_strategy_v1", "idempotency_key": "mcp-claude-02"})


# --- real-CLI wiring (no CLI is run) -------------------------------------------------

def test_claude_argv_is_fixed_and_tool_free(make_cfg, tmp_path):
    cfg = make_cfg(claude_backend="claude", claude_bin=Path("/opt/claude/bin/claude"),
                   claude_config_dir=tmp_path / "relay-claude", claude_max_budget_usd=0.5)
    argv = claude_argv(cfg)
    assert argv[:2] == ["/opt/claude/bin/claude", "-p"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.50"
    for flag in ("--strict-mcp-config", "--safe-mode", "--restricted", "--no-session-persistence", "--disable-slash-commands"):
        assert flag in argv
    json.loads(argv[argv.index("--json-schema") + 1])
    joined = " ".join(argv)
    for forbidden in ("dangerously", "bypassPermissions", "--add-dir", "--mcp-config", "--allowed", "--resume", "--bare"):
        assert forbidden not in joined
    env = claude_env(cfg, tmp_path / "ws")
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "relay-claude")
    assert env["HOME"] == str(tmp_path / "ws" / "home") and env["CLAUDE_CODE_TMPDIR"] == str(tmp_path / "ws" / "tmp")


def test_claude_needs_a_dedicated_config_dir(make_cfg):
    for bad in (None, Path.home(), Path.home() / ".claude", Path.home() / ".claude" / "x"):
        with pytest.raises(ConfigError, match="config_dir"):
            make_cfg(claude_backend="claude", claude_bin=Path("/opt/claude/bin/claude"), claude_config_dir=bad)
    with pytest.raises(ConfigError, match="backend"):
        make_cfg(claude_backend="maybe")


def test_parser_treats_is_error_as_failure_even_with_success_subtype():
    p = ClaudeParser(10_000)
    p.feed(b'{"type":"system","subtype":"init","tools":["StructuredOutput"],"mcp_servers":[],"model":"m"}\n'
           b'{"type":"result","subtype":"success","is_error":true,"result":"Not logged in"}\n')
    p.finish()
    oc = p.outcome()
    assert oc.failure == "Not logged in" and oc.complete and not oc.tool_items


def test_readiness_covers_the_claude_worker(make_cfg, tmp_path):
    r = readiness(make_cfg(claude_backend="fake"))
    assert r["checks"]["claude_sandbox_denies_outside_read"]["ok"], r
    assert r["checks"]["claude_sandbox_allows_workspace"]["ok"], r
    # A stand-in CLI that reports a login with an email: readiness must not echo the email.
    cd = tmp_path / "relay-claude"
    cd.mkdir()
    fake = tmp_path / "claude-cli" / "claude"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo "9.9.9 (Claude Code)"; exit 0; fi\n'
                    'echo \'{"loggedIn": true, "authMethod": "claude.ai", "email": "someone@example.com"}\'\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    r = readiness(make_cfg(claude_backend="claude", claude_bin=fake, claude_config_dir=cd))
    assert r["checks"]["claude_version"]["ok"] and r["checks"]["claude_auth"]["ok"], r
    assert "someone@example.com" not in json.dumps(r)
    fake.write_text('#!/bin/sh\necho \'{"loggedIn": false}\'\n')
    r = readiness(make_cfg(claude_backend="claude", claude_bin=fake, claude_config_dir=cd))
    assert not r["checks"]["claude_auth"]["ok"] and not r["ready"]
