"""Review fixes: worker isolation, run approval, whole-stream event checks, ownership, orphans, migration."""

import asyncio
import os
import signal
import socket
import sqlite3

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay.__main__ import readiness
from metricer_relay.config import Limits
from metricer_relay.server import build_server, new_token_line
from metricer_relay.service import RelayError, TaskService
from metricer_relay.store import Store
from metricer_relay.workers.codex import EventParser
from metricer_relay.workers.sandbox import SandboxError, build_profile
from conftest import FACTS, INSTR, all_text_under, run_to_end, submit


# --- isolation ---------------------------------------------------------------

async def test_worker_cannot_read_outside_its_workspace(make_svc, tmp_path):
    svc = make_svc(fake_mode="read_outside")
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "canary.txt").write_text("CANARY-OUTSIDE-WORKSPACE-5c2e\n")
    other = tmp_path / "data" / "tasks" / "other-task"
    other.mkdir(parents=True)
    (other / "prompt.md").write_text("CANARY-OTHER-TASK-PROMPT-88d1\n")
    res = await run_to_end(svc)
    assert res["state"] == "succeeded", res
    seen = res["summary"]["handoff_summary"].split(" | ")
    assert len(seen) == 3 and all(s.startswith("DENIED:PermissionError") for s in seen), seen
    ws_text = all_text_under(tmp_path / "data" / "tasks" / res["task_id"])
    assert "CANARY-OUTSIDE" not in ws_text and "CANARY-OTHER-TASK" not in ws_text


async def test_manifest_records_isolation_and_launch_is_wrapped(make_svc):
    svc = make_svc()
    m = svc.inspect_context(submit(svc), "test")["manifest"]
    assert m["worker_command"][:2] == ["/usr/bin/sandbox-exec", "-f"]
    assert m["worker_command"][2].endswith("/sandbox.sb")
    assert len(m["isolation"]["profile_sha256"]) == 64


def test_profile_refuses_unsafe_paths_and_denies_by_default(tmp_path):
    from pathlib import Path

    prof = build_profile(read_roots=[], rw_roots=[tmp_path])
    assert "(deny file-read* file-write*)" in prof and "(deny network-outbound (remote unix-socket))" in prof
    with pytest.raises(SandboxError):
        build_profile(read_roots=[Path('/tmp/x") (allow default')], rw_roots=[tmp_path])


def test_readiness_checks_isolation_for_the_fake_worker(make_cfg):
    r = readiness(make_cfg())
    assert r["checks"]["sandbox_denies_outside_read"]["ok"], r
    assert r["checks"]["sandbox_allows_workspace"]["ok"], r
    assert r["checks"]["orphan_workers"]["ok"], r


def test_codex_worker_needs_a_dedicated_home(make_cfg, tmp_path):
    from pathlib import Path
    from metricer_relay.config import ConfigError

    for bad in (None, Path.home(), Path.home() / ".codex", Path.home() / ".codex" / "sub"):
        with pytest.raises(ConfigError, match="home"):
            make_cfg(worker="codex", codex_bin=Path("/opt/codex/bin/codex"), codex_home=bad)


# --- approval gating ------------------------------------------------------------

def _real_package(ctx_root, status, fact_approval="approved", instr_approval="approved"):
    reg = ctx_root / "registry.toml"
    text = reg.read_text().replace("synthetic = true", f'synthetic = false\nstatus = "{status}"')
    text = text.replace('approval = "synthetic"', 'approval = "approved"')
    for cid, label in ((FACTS, fact_approval), (INSTR, instr_approval)):
        head, tail = text.split(f'id = "{cid}"', 1)
        text = head + f'id = "{cid}"' + tail.replace('approval = "approved"', f'approval = "{label}"', 1)
    reg.write_text(text)


async def test_draft_package_can_be_inspected_but_not_run(make_svc, ctx_root):
    _real_package(ctx_root, "draft")
    svc = make_svc()
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    assert m["ready"] is False
    assert any("package is 'draft'" in p for p in m["manifest"]["problems"])
    with pytest.raises(RelayError, match="blocked"):
        await svc.start_job(tid, m["manifest_hash"], "test")


async def test_approved_instruction_does_not_unlock_unreviewed_facts(make_svc, ctx_root):
    _real_package(ctx_root, "approved", fact_approval="unreviewed")
    svc = make_svc()
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    assert m["ready"] is False
    assert any(f"context '{FACTS}' is unreviewed" in p for p in m["manifest"]["problems"])
    assert m["manifest"]["prompt_chars"] == 0  # no prompt is even built
    with pytest.raises(RelayError, match="blocked"):
        await svc.start_job(tid, m["manifest_hash"], "test")


async def test_approved_real_package_runs_and_needs_facts(make_svc, ctx_root):
    _real_package(ctx_root, "approved")
    svc = make_svc()
    res = await run_to_end(svc)
    assert res["state"] == "succeeded", res
    m = svc.inspect_context(submit(svc, key="instr-only-01", ids=(INSTR,)), "test")
    assert any("no approved business fact" in p for p in m["manifest"]["problems"])


def test_unknown_package_status_is_rejected(make_cfg, ctx_root):
    reg = ctx_root / "registry.toml"
    reg.write_text(reg.read_text().replace("synthetic = true", 'synthetic = true\nstatus = "ready"'))
    assert not readiness(make_cfg())["checks"]["context_registry"]["ok"]


# --- event stream ---------------------------------------------------------------

@pytest.mark.parametrize("mode,needle", [
    ("flood_then_tool", "worker used tools"),
    ("giant_line", "could not be fully checked"),
    ("exit0_valid_no_completion", "turn.completed"),
])
async def test_incomplete_or_hidden_evidence_never_succeeds(make_svc, mode, needle):
    svc = make_svc(fake_mode=mode, limits=Limits(timeout_s=30, max_stdout_bytes=512, max_event_line_bytes=100_000))
    res = await run_to_end(svc)
    assert res["state"] == "output_invalid", res
    assert needle in res["error"]


def test_parser_handles_split_chunks_unknown_items_and_oversize_lines():
    ep = EventParser(max_line=200)
    stream = (b'{"type":"item.started","item":{"id":"c1","type":"command_execution"}}\n'
              b'{"type":"item.completed","item":{"id":"c1","type":"command_execution"}}\n'
              b'{"type":"item.completed","item":{"id":"t1","type":"todo_list"}}\n'
              + b'{"type":"item.completed","item":{"id":"x","type":"reasoning","text":"' + b"z" * 500 + b'"}}\n'
              + b'{"type":"turn.completed"}')
    for i in range(0, len(stream), 7):  # events split at arbitrary byte boundaries
        ep.feed(stream[i:i + 7])
    p = ep.finish()
    assert p.tool_items == {"command_execution": 1, "todo_list": 1}  # started+completed counted once
    assert p.oversize_lines == 1 and not p.complete
    assert p.turn_completed


# --- ownership ------------------------------------------------------------------

async def test_other_callers_cannot_touch_a_task_or_job(make_svc):
    svc = make_svc(fake_mode="hang")
    tid = submit(svc, key="shared-key-001", caller="client-a")
    m = svc.inspect_context(tid, "client-a")
    with pytest.raises(RelayError, match="owner"):
        svc.inspect_context(tid, "client-b")
    with pytest.raises(RelayError, match="owner"):
        await svc.start_job(tid, m["manifest_hash"], "client-b")
    job = await svc.start_job(tid, m["manifest_hash"], "client-a")
    for call in (svc.get_status, svc.get_result):
        with pytest.raises(RelayError, match="owner"):
            call(job["job_id"], "client-b")
    with pytest.raises(RelayError, match="owner"):
        await svc.cancel_job(job["job_id"], "client-b")
    assert svc.get_status(job["job_id"], "client-a")["state"] in ("starting", "running")
    # The same idempotency key from another caller is a different task, not client A's.
    tid_b = submit(svc, key="shared-key-001", caller="client-b", objective="Client B's own brief.")
    assert tid_b != tid
    assert submit(svc, key="shared-key-001", caller="client-a") == tid
    await svc.cancel_job(job["job_id"], "client-a")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_two_authenticated_mcp_clients_are_isolated(make_cfg, tmp_path):
    tok_a, line_a = new_token_line("client-a")
    tok_b, line_b = new_token_line("client-b")
    tf = tmp_path / "tokens.txt"
    tf.write_text(line_a + "\n" + line_b + "\n")
    port = _free_port()
    cfg = make_cfg(token_file=tf, http_port=port, fake_mode="hang")
    app = build_server(cfg, http_auth=True).http_app(path="/mcp")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        url = f"http://127.0.0.1:{port}/mcp"
        args = {"relay_opt_in": True, "role_id": "russell", "objective": "Proposed test brief: outline.",
                "context_ids": [INSTR, FACTS], "output_contract": "russell_strategy_v1", "idempotency_key": "dup-key-0001"}
        async with Client(url, auth=tok_a) as a, Client(url, auth=tok_b) as b:
            tid = (await a.call_tool("submit_task", args)).data["task_id"]
            insp = (await a.call_tool("inspect_context", {"task_id": tid})).data
            with pytest.raises(ToolError, match="owner"):
                await b.call_tool("inspect_context", {"task_id": tid})
            with pytest.raises(ToolError, match="owner"):
                await b.call_tool("start_job", {"task_id": tid, "manifest_hash": insp["manifest_hash"]})
            job = (await a.call_tool("start_job", {"task_id": tid, "manifest_hash": insp["manifest_hash"]})).data
            for tool in ("get_status", "get_result", "cancel_job"):
                with pytest.raises(ToolError, match="owner"):
                    await b.call_tool(tool, {"job_id": job["job_id"]})
            tid_b = (await b.call_tool("submit_task", args)).data["task_id"]
            assert tid_b != tid
            assert (await a.call_tool("cancel_job", {"job_id": job["job_id"]})).data["state"] == "cancelled"
    finally:
        server.should_exit = True
        await task


# --- restart with a surviving worker ----------------------------------------------

async def test_surviving_worker_blocks_new_starts_until_gone(make_cfg):
    cfg = make_cfg(fake_mode="hang")
    svc = TaskService(cfg)
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    job = await svc.start_job(tid, m["manifest_hash"], "test")
    for _ in range(50):
        if svc.store.get_job(job["job_id"])["pid"]:
            break
        await asyncio.sleep(0.05)
    pid = svc.store.get_job(job["job_id"])["pid"]
    # Crash without cleanup: the relay task stops, the worker keeps running.
    svc._runs[job["job_id"]].cancel()
    await asyncio.sleep(0.1)
    svc.close()
    os.kill(pid, 0)  # still alive
    svc2 = TaskService(cfg)
    try:
        assert svc2.interrupted_on_start == [job["job_id"]]
        assert not readiness(cfg)["checks"]["orphan_workers"]["ok"]
        t2 = submit(svc2, key="after-restart-01")
        m2 = svc2.inspect_context(t2, "test")
        with pytest.raises(RelayError, match="may still be running"):
            await svc2.start_job(t2, m2["manifest_hash"], "test")
        os.killpg(pid, signal.SIGKILL)
        for _ in range(50):
            try:
                os.killpg(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.05)
        j2 = await svc2.start_job(t2, m2["manifest_hash"], "test")
        assert readiness(cfg)["checks"]["orphan_workers"]["ok"]
        await svc2.cancel_job(j2["job_id"], "test")
    finally:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await svc2.aclose()


# --- database migration ------------------------------------------------------------

def test_v0_database_is_migrated_in_place(tmp_path):
    db = tmp_path / "relay.sqlite3"
    c = sqlite3.connect(db)
    c.executescript("""
CREATE TABLE tasks (id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
  role_id TEXT NOT NULL, worker TEXT NOT NULL, objective TEXT NOT NULL, context_ids TEXT NOT NULL,
  output_contract TEXT NOT NULL, caller TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE manifests (hash TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), manifest TEXT NOT NULL,
  blocked INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE jobs (id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id), manifest_hash TEXT NOT NULL,
  state TEXT NOT NULL, caller TEXT NOT NULL, workspace TEXT NOT NULL, pid INTEGER, exit_code INTEGER, error TEXT,
  usage TEXT, result TEXT, created_at REAL NOT NULL, started_at REAL, finished_at REAL);
INSERT INTO tasks VALUES ('task_old', 'old-key-0001', 'h', 'russell', 'codex', 'o', '["a"]', 'russell_strategy_v1', 'prep', 1.0);
INSERT INTO manifests VALUES ('mh', 'task_old', '{}', 0, 1.0);
""")
    c.commit()
    c.close()
    st = Store(db)
    assert st.get_task("task_old")["caller"] == "prep"
    with sqlite3.connect(db) as c2:
        assert c2.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "orphan_pid" in {r[1] for r in c2.execute("PRAGMA table_info(jobs)")}
        assert c2.execute("PRAGMA foreign_key_check").fetchall() == []
    fields = dict(role_id="russell", worker="codex", objective="o", context_ids=["a"], output_contract="russell_strategy_v1")
    t, created = st.create_task(idempotency_key="old-key-0001", request_hash="h", fields={**fields, "caller": "other"})
    assert created and t["id"] != "task_old"
    t, created = st.create_task(idempotency_key="old-key-0001", request_hash="h", fields={**fields, "caller": "prep"})
    assert not created and t["id"] == "task_old"
    Store(db)  # reopening a migrated database is a no-op


# --- 20 Oct 2026: narrow system-file reads for Codex; diagnostic items ---------------

def _sandboxed_cat(profile: str, ws, target: str):
    import subprocess
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "p.sb").write_text(profile)
    return subprocess.run(["/usr/bin/sandbox-exec", "-f", str(ws / "p.sb"), "/bin/cat", target],
                          cwd=ws, capture_output=True, text=True, errors="replace", env={"PATH": "/usr/bin:/bin"})


def test_codex_profile_allows_only_the_mds_folders(make_cfg, tmp_path):
    from pathlib import Path
    from metricer_relay.workers import worker_profile
    from metricer_relay.workers.sandbox import MDS_SYSTEM_DIR, user_mds_dir

    cfg = make_cfg(worker="codex", codex_bin=Path("/opt/codex/bin/codex"), codex_home=tmp_path / "relay-codex")
    ws = tmp_path / "ws"
    prof = worker_profile(cfg, ws)
    umds = user_mds_dir()
    assert f'(subpath "{MDS_SYSTEM_DIR}")' in prof and f'(subpath "{umds}")' in prof
    assert f'(remote unix-socket (subpath "{umds}"))' not in prof  # file access only
    assert "com.apple.networkd.plist" not in prof and "com.apple.security.plist" not in prof
    # Allowed: reads in both MDS folders (no write is attempted on the real user cache here).
    for ok in (MDS_SYSTEM_DIR / "mdsDirectory.db", next(f for f in sorted(umds.iterdir()) if f.is_file())):
        assert _sandboxed_cat(prof, ws, str(ok)).returncode == 0, ok
    # Still denied: the removed plists, MDS neighbours, the rest of the user cache and other preferences.
    cache = umds.parent
    sibling = next(p for p in sorted(cache.iterdir()) if p.name != "mds" and p.is_dir())
    denied = ["/Library/Preferences/com.apple.networkd.plist", "/Library/Preferences/com.apple.security.plist",
              "/private/var/db/mds/messages", str(sibling), str(cache.parent / "T"),
              "/Library/Preferences/.GlobalPreferences.plist", str(Path.home() / ".CFUserTextEncoding"),
              str(Path.home() / "Library" / "Keychains")]
    for target in denied:
        r = _sandboxed_cat(prof, ws, target)
        assert r.returncode != 0 and "Operation not permitted" in r.stderr, (target, r.stderr)
    # Writes outside the MDS folder in the same cache dir are denied.
    import subprocess
    w = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(ws / "p.sb"), "/usr/bin/touch", str(cache / "relay-write-probe")],
                       cwd=ws, capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert w.returncode != 0 and not (cache / "relay-write-probe").exists()
    # Other workers do not get the MDS folders.
    fake_prof = worker_profile(make_cfg(), tmp_path / "ws2")
    assert str(MDS_SYSTEM_DIR) not in fake_prof and str(umds) not in fake_prof
    assert _sandboxed_cat(fake_prof, tmp_path / "ws2", str(MDS_SYSTEM_DIR / "mdsDirectory.db")).returncode != 0


async def test_codex_diagnostic_item_is_not_tool_use(make_svc):
    from conftest import run_to_end

    res = await run_to_end(make_svc(fake_mode="diagnostic_item"))
    assert res["state"] == "succeeded", res
    assert any(n.startswith("worker diagnostic: Code Mode is unavailable") for n in res["notes"])


def test_codex_parser_keeps_genuine_failures_and_tools_separate():
    from metricer_relay.workers.codex import EventParser

    def outcome(lines: bytes):
        p = EventParser(10_000)
        p.feed(lines)
        p.finish()
        return p.outcome()

    diag = b'{"type":"item.completed","item":{"id":"e1","type":"error","message":"setup warning"}}\n'
    ok = outcome(diag + b'{"type":"turn.completed"}\n')
    assert not ok.tool_items and ok.failure is None and ok.notes == ["worker diagnostic: setup warning"]
    # A top-level error event and turn.failed are still failures.
    assert outcome(diag + b'{"type":"error","message":"workspace routing discovery failed"}\n').failure
    assert outcome(b'{"type":"turn.failed","error":{"message":"quota"}}\n').failure == "quota"
    # A diagnostic does not hide a real tool item next to it.
    t = outcome(diag + b'{"type":"item.started","item":{"id":"c1","type":"command_execution"}}\n{"type":"turn.completed"}\n')
    assert t.tool_items == {"command_execution": 1}
