"""Launch, single slot, concurrency, failure modes, cancel, timeout, restart, secrets."""

import asyncio
import json
import os

import pytest

from metricer_relay.config import Limits
from metricer_relay.service import RelayError, TaskService
from conftest import FACTS, INSTR, all_text_under, run_to_end, submit


async def test_success_persists_result_and_usage(make_svc, tmp_path):
    svc = make_svc()
    res = await run_to_end(svc)
    assert res["state"] == "succeeded", res
    assert res["review_status"].startswith("draft")
    assert res["summary"]["approved_source_references"] == [INSTR, FACTS]
    assert res["usage"]["source"] == "worker turn.completed event"
    paths = {a["path"].split("/", 2)[-1] for a in res["artifacts"]}
    assert {"manifest.json", "prompt.md", "out/events.jsonl", "out/strategy.json"} <= paths
    strategy = json.loads((tmp_path / "data" / next(a["path"] for a in res["artifacts"] if a["path"].endswith("strategy.json"))).read_text())
    assert strategy["review_notice"].startswith("DRAFT")


async def test_start_returns_promptly(make_svc):
    svc = make_svc(fake_mode="hang")
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    assert loop.time() - t0 < 1.0
    assert job["state"] == "starting"
    await svc.cancel_job(job["job_id"], "test")


async def test_concurrent_starts_launch_once(make_svc):
    svc = make_svc(fake_mode="hang")
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    results = await asyncio.gather(*[svc.start_job(tid, m["manifest_hash"], "test") for _ in range(8)], return_exceptions=True)
    ok = [r for r in results if isinstance(r, dict)]
    errs = [r for r in results if isinstance(r, RelayError)]
    assert len(ok) == 1 and len(errs) == 7
    assert all("already has job" in str(e) for e in errs)
    # A different task cannot start while the slot is taken.
    t2 = submit(svc, key="test-key-0002")
    m2 = svc.inspect_context(t2, "test")
    with pytest.raises(RelayError, match="one job may run"):
        await svc.start_job(t2, m2["manifest_hash"], "test")
    await svc.cancel_job(ok[0]["job_id"], "test")
    # After the slot frees, the second task may start; the first may not run again.
    j2 = await svc.start_job(t2, m2["manifest_hash"], "test")
    await svc.cancel_job(j2["job_id"], "test")
    with pytest.raises(RelayError, match="submit a new task"):
        await svc.start_job(tid, m["manifest_hash"], "test")


async def test_claim_is_atomic_across_store_connections(make_svc):
    """Two stores on the same database (as two processes would be) cannot both claim the slot."""
    from concurrent.futures import ThreadPoolExecutor
    from metricer_relay.store import Store, StoreError

    svc = make_svc()
    t1, t2 = submit(svc, key="atomic-key-1"), submit(svc, key="atomic-key-2")

    def claim(tid):
        try:
            return Store(svc.cfg.db_path).claim_job(task_id=tid, manifest_hash="h", caller="t", workspace="w", max_active=1)
        except StoreError as e:
            return e

    with ThreadPoolExecutor(8) as ex:
        out = list(ex.map(claim, [t1, t2] * 4))
    assert sum(isinstance(o, dict) for o in out) == 1


@pytest.mark.parametrize("mode,state,needle", [
    ("fail", "failed", "fake failure"),
    ("malformed", "output_invalid", "not valid JSON"),
    ("contract_violation", "output_invalid", "russell_strategy_v1"),
    ("exit0_no_output", "output_invalid", "turn.completed"),
    ("exit0_valid_no_completion", "output_invalid", "turn.completed"),  # valid output alone is not enough
    ("tool_use", "output_invalid", "worker used tools"),
])
async def test_failures_are_explicit(make_svc, mode, state, needle):
    svc = make_svc(fake_mode=mode)
    res = await run_to_end(svc)
    assert res["state"] == state
    assert needle in res["error"]
    assert res["summary"] is None


async def test_contract_violation_reports_unsupplied_reference(make_svc, ctx_root):
    from metricer_relay.output import REVIEW_NOTICE, ContractViolation, validate_output

    good = {"objective": "o", "page_flow": ["a"], "sections": [{"name": "n", "purpose": "p", "cta_intent": "c",
            "cta_destination_requirements": "d"}], "approved_source_references": ["x"], "assumptions": [],
            "missing_inputs": [], "handoff_summary": "h", "review_notice": REVIEW_NOTICE}
    validate_output(json.dumps(good).encode(), ["x"], 32000)
    with pytest.raises(ContractViolation, match="not supplied"):
        validate_output(json.dumps(good).encode(), ["y"], 32000)
    with pytest.raises(ContractViolation, match="review_notice"):
        validate_output(json.dumps({**good, "review_notice": "approved!"}).encode(), ["x"], 32000)
    with pytest.raises(ContractViolation, match="russell_strategy_v1"):
        validate_output(json.dumps({**good, "extra": 1}).encode(), ["x"], 32000)


async def test_flood_output_is_bounded(make_svc, tmp_path):
    svc = make_svc(fake_mode="flood", limits=Limits(timeout_s=60, max_stdout_bytes=200_000))
    res = await run_to_end(svc)
    events = next(a for a in res["artifacts"] if a["path"].endswith("events.jsonl"))
    assert events["bytes"] <= 200_000
    assert any("truncated" in n and "all events were still checked" in n for n in res["notes"])
    assert res["state"] == "succeeded"
    # The stored log stops at the bound, but the parser saw the whole stream, including turn.completed.
    assert res["usage"]["source"] == "worker turn.completed event"


async def test_timeout_kills_and_does_not_retry(make_svc):
    svc = make_svc(fake_mode="hang", limits=Limits(timeout_s=1.5, cancel_grace_s=1))
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    pid_wait = await svc.wait(job["job_id"], "test", timeout=15)
    assert pid_wait["state"] == "timed_out"
    pid = svc.store.get_job(job["job_id"])["pid"]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert svc.store.get_job_for_task(tid)["id"] == job["job_id"]  # still the only job


async def test_cancel_terminates_and_preserves_partial_output(make_svc, tmp_path):
    svc = make_svc(fake_mode="hang")
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    for _ in range(50):
        if svc.get_status(job["job_id"], "test")["state"] == "running":
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)  # let the fake emit its partial event
    out = await svc.cancel_job(job["job_id"], "test")
    assert out["state"] == "cancelled"
    pid = svc.store.get_job(job["job_id"])["pid"]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    res = svc.get_result(job["job_id"], "test")
    events = (tmp_path / "data" / next(a["path"] for a in res["artifacts"] if a["path"].endswith("events.jsonl"))).read_text()
    assert "partial work" in events
    again = await svc.cancel_job(job["job_id"], "test")
    assert again["cancelled"] is False


async def test_restart_marks_active_jobs_interrupted(make_cfg):
    cfg = make_cfg(fake_mode="hang")
    svc = TaskService(cfg)
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    await asyncio.sleep(0.3)
    with pytest.raises(RelayError, match="another relay process"):
        TaskService(cfg)
    # Simulate a crash: the worker dies and the process lock is released without cleanup.
    pid = svc.store.get_job(job["job_id"])["pid"]
    os.killpg(pid, 9)
    svc._runs[job["job_id"]].cancel()
    svc.close()
    svc2 = TaskService(cfg)
    try:
        assert svc2.interrupted_on_start == [job["job_id"]]
        st = svc2.get_status(job["job_id"], "test")
        assert st["state"] == "interrupted" and "not retried" in st["error"]
        with pytest.raises(RelayError, match="submit a new task"):
            await svc2.start_job(tid, m["manifest_hash"], "test")
    finally:
        await svc2.aclose()


async def test_worker_env_has_no_inherited_secrets(make_svc, tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_TEST_SECRET", "sk-should-never-leak-123")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-never-leak-456")
    svc = make_svc(fake_mode="env_probe")
    res = await run_to_end(svc)
    assert res["state"] == "succeeded"
    env_keys = res["summary"]["handoff_summary"].removeprefix("ENV:").split(",")
    assert "RELAY_TEST_SECRET" not in env_keys and "OPENAI_API_KEY" not in env_keys
    assert set(env_keys) <= {"HOME", "PATH", "LANG", "TMPDIR", "NO_COLOR", "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
    assert "sk-should-never-leak" not in all_text_under(tmp_path / "data")


def test_codex_argv_is_fixed_and_bounded(make_cfg, tmp_path):
    from pathlib import Path
    from metricer_relay.workers import worker_command

    from metricer_relay.workers.codex import DISABLED_FEATURES

    cfg = make_cfg(worker="codex", codex_bin=Path("/opt/codex/bin/codex"), codex_model=None,
                   codex_home=tmp_path / "relay-codex-home")
    ws = tmp_path / "ws"
    argv, env = worker_command(cfg, ws)
    assert argv[:2] == ["/opt/codex/bin/codex", "exec"]
    assert argv[-1] == "-"
    for flag in ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--cd") + 1] == str(ws)
    joined = " ".join(argv)
    for forbidden in ("danger", "bypass", "full-auto", "workspace-write", "--search", "--add-dir"):
        assert forbidden not in joined
    assert set(env) <= {"HOME", "PATH", "LANG", "TMPDIR", "NO_COLOR", "CODEX_HOME"}
    assert env["HOME"] == str(ws / "home") and env["CODEX_HOME"] == str(tmp_path / "relay-codex-home")
    disabled = [argv[i + 1] for i, a in enumerate(argv) if a == "--disable"]
    assert disabled == list(DISABLED_FEATURES) and "shell_tool" in disabled


def test_codex_jsonl_parsing():
    from metricer_relay.workers.codex import parse_jsonl

    stream = b"\n".join([
        b'{"type":"thread.started","thread_id":"t1"}',
        b'{"type":"turn.started"}',
        b'not json',
        b'{"type":"item.completed","item":{"id":"a","type":"command_execution","command":"ls"}}',
        b'{"type":"item.completed","item":{"id":"b","type":"agent_message","text":"hi"}}',
        b'{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":2,"output_tokens":5}}',
    ])
    p = parse_jsonl(stream)
    assert p.thread_id == "t1" and p.turn_completed and p.malformed_lines == 1
    assert p.usage == {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 5}
    assert p.tool_items == {"command_execution": 1}
    assert parse_jsonl(b'{"type":"turn.failed","error":{"message":"quota"}}').turn_failed == "quota"
