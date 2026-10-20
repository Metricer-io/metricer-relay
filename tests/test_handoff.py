"""One-shot operator handoff, with no provider access or real credentials."""
import asyncio
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from metricer_relay import handoff as h, handoff_operator as op
from metricer_relay.config import ConfigError, OAuthSettings
from metricer_relay.service import RelayError, TaskService
from metricer_relay.snapshot import canonical, sha256
from conftest import submit


@pytest.fixture
def setup_handoff(make_cfg, tmp_path, monkeypatch):
    root = tmp_path / "operator"
    root.mkdir(mode=0o755)
    helper = tmp_path / "helper"
    helper.write_text("fixed-helper")
    helper.chmod(0o755)
    conf = tmp_path / "worker.conf"
    conf.write_text("fixed-network-config")
    cfg = make_cfg(isolation="linux-container", claude_handoff_dir=root, claude_model="claude-sonnet-5-5",
                   container_helper=helper, container_helper_conf=conf)
    monkeypatch.setattr(h, "OWNER_UID", os.getuid())
    monkeypatch.setattr(TaskService, "live_orphans", lambda self: [])
    return cfg


def create(svc, caller="oauth:tim"):
    tid = submit(svc, worker="claude", caller=caller, objective=h.OBJECTIVE, ids=h.CONTEXT_IDS)
    m = svc.inspect_context(tid, caller)
    return tid, m


def grant(svc, tid, m, **kw):
    d = svc.cfg.claude_handoff_dir / tid
    d.mkdir(mode=0o755)
    a = {"task_id": tid, "caller": "oauth:tim", "manifest_hash": m["manifest_hash"], "model": svc.cfg.claude_model,
         "endpoint_policy_sha256": sha256(h.policy(svc.cfg).encode()), "mode": "fake",
         "deployment": "frozen", "worker_config_sha256": "frozen", "private": {"task_id": "task_" + "a" * 20}, **kw}
    op.packet(d / "approval.json", a)
    return d, a


def arm(d, a, **kw):
    op.packet(d / "armed.json", {"approval_sha256": sha256(canonical(a)), "expires_at": time.time() + 60, **kw})


def test_handoff_config_does_not_enable_real_endpoint_worker(setup_handoff):
    cfg = setup_handoff
    assert cfg.claude_backend == "off" and cfg.worker == "fake"
    for kw in ({"isolation": "macos-sandbox"}, {"claude_backend": "claude"}, {"claude_model": None}, {"worker": "codex"}):
        with pytest.raises(ConfigError):
            replace(cfg, **kw)
    replace(cfg, oauth=OAuthSettings(base_url="https://relay.example", owner_file=Path("/owner")))


async def test_exact_synthetic_task_inspects_but_cannot_start_without_operator(setup_handoff):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        assert m["ready"] and m["manifest"]["caller"] == "oauth:tim"
        assert "operator-once" in m["manifest"]["worker_backend"]
        assert m["manifest"]["worker_command"] == ["operator-mediated-claude"]
        with pytest.raises(RelayError, match="operator approval"):
            await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        assert svc.store.get_job_for_task(tid) is None
        with pytest.raises(RelayError, match="fixed synthetic"):
            submit(svc, worker="claude", objective="invent prices", ids=h.CONTEXT_IDS)
    finally:
        await svc.aclose()


@pytest.mark.parametrize("fault", ["unarmed", "expiry", "caller", "manifest", "model", "policy", "spent", "permissions", "symlink", "oversize", "real-static"])
async def test_bad_grants_launch_nothing(setup_handoff, fault):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        kw = {"caller": "oauth:other"} if fault == "caller" else {"manifest_hash": "0" * 64} if fault == "manifest" else {"model": "wrong"} if fault == "model" else {"endpoint_policy_sha256": "0" * 64} if fault == "policy" else {}
        if fault == "real-static":
            # A root packet cannot authorize a non-OAuth caller for a real handoff.
            kw = {"mode": "claude", "caller": "it-operator"}
        d, a = grant(svc, tid, m, **kw)
        if fault != "unarmed": arm(d, a, **({"expires_at": time.time() - 1} if fault == "expiry" else {}))
        if fault == "spent": op.consume(d)
        if fault == "permissions": (d / "approval.json").chmod(0o666)
        if fault == "symlink":
            (d / "approval.json").rename(d / "real.json")
            (d / "approval.json").symlink_to(d / "real.json")
        if fault == "oversize": (d / "approval.json").write_bytes(b"x" * (h.MAX_PACKET + 1))
        with pytest.raises(RelayError, match="operator approval"):
            await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        assert svc.store.get_job_for_task(tid) is None
    finally:
        await svc.aclose()


async def test_operator_result_is_validated_and_owned(setup_handoff):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m)
        arm(d, a)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        # Use the existing fake's real structured strategy, without starting a worker.
        from metricer_relay.workers.fake_claude import strategy
        out = strategy(h.CONTEXT_IDS)
        op.packet(d / "result.json", {"approval_sha256": sha256(canonical(a)), "state": "succeeded", "strategy": out})
        await svc.wait(j["job_id"], "oauth:tim")
        result = svc.get_result(j["job_id"], "oauth:tim")
        assert result["state"] == "succeeded", result
        with pytest.raises(RelayError, match="unknown job_id"):
            svc.get_result(j["job_id"], "oauth:other")
        with pytest.raises(RelayError):
            await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
    finally:
        await svc.aclose()


async def test_handoff_cancel_and_timeout(setup_handoff):
    cfg = replace(setup_handoff, limits=replace(setup_handoff.limits, timeout_s=0.2))
    svc = TaskService(cfg)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m); arm(d, a)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        await svc.wait(j["job_id"], "oauth:tim")
        assert svc.get_status(j["job_id"], "oauth:tim")["state"] == "timed_out"
    finally:
        await svc.aclose()


def test_consume_is_atomic_and_permanent(tmp_path):
    op.consume(tmp_path)
    with pytest.raises(FileExistsError): op.consume(tmp_path)


def test_prepare_rebuilds_context_before_authorizing(setup_handoff):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        t, s = op.source_task(svc.cfg, tid, "oauth:tim", m["manifest_hash"])
        assert s.manifest_hash == m["manifest_hash"]
        with pytest.raises(ValueError): op.source_task(svc.cfg, tid, "oauth:other", m["manifest_hash"])
        svc.cfg.container_helper_conf.write_text("changed")
        with pytest.raises(ValueError, match="stale"): op.source_task(svc.cfg, tid, "oauth:tim", m["manifest_hash"])
    finally:
        svc.close()


async def test_operator_fake_round_trip_consumes_once(setup_handoff, monkeypatch, tmp_path):
    cfg = setup_handoff
    svc = TaskService(cfg)
    stopped = []
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m)
        from metricer_relay.workers.fake_claude import strategy
        result = {"state": "succeeded", "strategy": strategy(h.CONTEXT_IDS), "usage": {"synthetic": True}}
        fake = tmp_path / "fake_operator_child.py"
        fake.write_text("import json\nprint(" + repr(json.dumps(result)) + ")\n")
        monkeypatch.setattr(op, "check_deployment", lambda a: None)
        monkeypatch.setattr(op, "child_command", lambda action, req: [sys.executable, str(fake)])
        monkeypatch.setattr(op, "stop_private", lambda a, proc: stopped.append(proc.returncode))
        runner = asyncio.create_task(asyncio.to_thread(op.run, cfg, tid, sha256(canonical(a)), False))
        for _ in range(100):
            if (d / "armed.json").exists(): break
            await asyncio.sleep(0.01)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        await runner
        await svc.wait(j["job_id"], "oauth:tim")
        assert svc.get_result(j["job_id"], "oauth:tim")["state"] == "succeeded"
        assert (d / "spent").exists() and stopped == [0]
        with pytest.raises(ValueError, match="already armed"):
            op.run(cfg, tid, sha256(canonical(a)), False)
    finally:
        await svc.aclose()


def test_operator_requires_exact_review_and_real_permission(setup_handoff, monkeypatch):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m, mode="claude")
        with pytest.raises(ValueError, match="hash"):
            op.run(svc.cfg, tid, "0" * 64, False)
        with pytest.raises(ValueError, match="explicit approval"):
            op.run(svc.cfg, tid, sha256(canonical(a)), False)
        assert not (d / "armed.json").exists()
        monkeypatch.setattr(op, "check_deployment", lambda a: (_ for _ in ()).throw(ValueError("deployment changed")))
        with pytest.raises(ValueError, match="deployment changed"):
            op.run(svc.cfg, tid, sha256(canonical(a)), True)
        assert not (d / "armed.json").exists()
    finally:
        svc.close()


@pytest.mark.parametrize("bad", ["schema", "model", "other-approval"])
async def test_results_cannot_bypass_contract_or_model(setup_handoff, bad):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m, mode="claude")
        arm(d, a)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        from metricer_relay.workers.fake_claude import strategy
        r = {"state": "succeeded", "strategy": strategy(h.CONTEXT_IDS), "model": svc.cfg.claude_model,
             "approval_sha256": sha256(canonical(a))}
        if bad == "schema": r["strategy"] = {"anything": "invalid"}
        if bad == "model": r["model"] = "unexpected"
        if bad == "other-approval": r["approval_sha256"] = "0" * 64
        op.packet(d / "result.json", r)
        await svc.wait(j["job_id"], "oauth:tim")
        assert svc.get_result(j["job_id"], "oauth:tim")["state"] == "failed"
    finally:
        await svc.aclose()


async def test_cancelled_handoff_starts_no_endpoint_worker(setup_handoff):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m); arm(d, a)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        await svc.cancel_job(j["job_id"], "oauth:tim")
        assert svc.get_status(j["job_id"], "oauth:tim")["state"] == "cancelled"
    finally:
        await svc.aclose()


# Reuse the existing Linux helper stub: it runs the deterministic Claude stand-in.
from test_container import stub


async def test_private_child_uses_existing_bounded_fake_pipeline(make_cfg, stub, monkeypatch, tmp_path, capsys):
    cfg = make_cfg(isolation="linux-container", container_sudo=stub["sudo"], container_helper=stub["helper"],
                   container_helper_conf=stub["conf"], claude_backend="fake", claude_model="claude-sonnet-5-5")
    main = tmp_path / "main.toml"; main.write_text("operator owned config")
    monkeypatch.setattr(op, "MAIN_CONFIG", main)
    monkeypatch.setattr(op, "load_config", lambda p: cfg)
    req = tmp_path / "request.json"
    a = {"mode": "fake", "model": cfg.claude_model, "worker_config_sha256": sha256(main.read_bytes()),
         "task": {"id": "task_" + "f" * 20, "role_id": "russell", "objective": h.OBJECTIVE,
                  "context_ids": h.CONTEXT_IDS, "output_contract": "russell_strategy_v1"}}
    req.write_text(json.dumps(a))
    await op.child("child-prepare", req)
    a["private"] = json.loads(capsys.readouterr().out)
    a["prompt_sha256"] = a["private"]["prompt_sha256"]
    req.write_text(json.dumps(a))
    await op.child("child-run", req)
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "succeeded" and result["strategy"]["review_notice"].startswith("DRAFT")
    # Replaying the private task is refused by the original one-job-per-task rule too.
    with pytest.raises(RelayError, match="already has job"):
        await op.child("child-run", req)


def test_packet_rejects_untrusted_directories(setup_handoff):
    root = setup_handoff.claude_handoff_dir
    tid = "task_" + "b" * 20
    d = root / tid; d.mkdir()
    op.packet(d / "approval.json", {"a": 1})
    d.chmod(0o777)
    with pytest.raises(ValueError, match="directory"):
        h.read_packet(root, tid, "approval.json")
    d.chmod(0o755)
    root.chmod(0o777)
    with pytest.raises(ValueError, match="directory"):
        h.read_packet(root, tid, "approval.json")
    root.chmod(0o755)
    with pytest.raises(ValueError, match="invalid handoff"):
        h.read_packet(root, "../../other", "approval.json")
    with pytest.raises(ValueError, match="invalid handoff"):
        h.read_packet(root, tid, "../other")
    with pytest.raises(ValueError, match="directory"):
        h.read_packet(root, tid, "approval.json", owner=99999)


def test_simultaneous_consumption_has_one_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    def once(_):
        try:
            op.consume(tmp_path)
            return True
        except FileExistsError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(once, range(2))) == 1


async def test_real_grant_cannot_target_static_token(setup_handoff):
    svc = TaskService(setup_handoff)
    try:
        tid, m = create(svc, caller="it-operator")
        d, a = grant(svc, tid, m, mode="claude", caller="it-operator"); arm(d, a)
        with pytest.raises(RelayError, match="operator approval"):
            await svc.start_job(tid, m["manifest_hash"], "it-operator")
    finally:
        await svc.aclose()


async def test_mcp_can_prepare_but_cannot_arm_handoff(setup_handoff, monkeypatch):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError
    from metricer_relay.server import build_server
    monkeypatch.setattr("metricer_relay.server._caller", lambda: "oauth:tim")
    async with Client(build_server(setup_handoff)) as client:
        tools = {t.name for t in await client.list_tools()}
        assert tools == {"submit_task", "inspect_context", "start_job", "get_status", "get_result", "get_full_draft", "cancel_job"}
        sub = (await client.call_tool("submit_task", {"relay_opt_in": True, "role_id": "russell", "worker": "claude",
               "objective": h.OBJECTIVE, "context_ids": h.CONTEXT_IDS, "output_contract": "russell_strategy_v1",
               "idempotency_key": "mcp-handoff-001"})).data
        insp = (await client.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
        with pytest.raises(ToolError, match="operator approval"):
            await client.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})


async def test_operator_cancellation_stops_private_worker(setup_handoff, monkeypatch, tmp_path):
    svc = TaskService(setup_handoff)
    stopped = []
    def stop(a, proc):
        stopped.append(True)
        if proc and proc.poll() is None:
            proc.terminate(); proc.wait(timeout=5)
    try:
        tid, m = create(svc)
        d, a = grant(svc, tid, m)
        fake = tmp_path / "slow.py"; fake.write_text("import time; time.sleep(30)")
        monkeypatch.setattr(op, "check_deployment", lambda a: None)
        monkeypatch.setattr(op, "child_command", lambda action, req: [sys.executable, str(fake)])
        monkeypatch.setattr(op, "stop_private", stop)
        runner = asyncio.create_task(asyncio.to_thread(op.run, svc.cfg, tid, sha256(canonical(a)), False))
        for _ in range(100):
            if (d / "armed.json").exists(): break
            await asyncio.sleep(0.01)
        j = await svc.start_job(tid, m["manifest_hash"], "oauth:tim")
        for _ in range(100):
            if (d / "spent").exists(): break
            await asyncio.sleep(0.01)
        await svc.cancel_job(j["job_id"], "oauth:tim")
        with pytest.raises(ValueError, match="cancelled"):
            await runner
        assert stopped and (d / "spent").exists()
        assert h.read_packet(svc.cfg.claude_handoff_dir, tid, "result.json")["state"] == "failed"
    finally:
        await svc.aclose()


def test_deployment_and_worker_config_changes_reject_authorization(tmp_path, monkeypatch):
    cfg = tmp_path / "worker.toml"; cfg.write_text("frozen")
    monkeypatch.setattr(op, "MAIN_CONFIG", cfg)
    monkeypatch.setattr(op, "deployment", lambda: "same")
    a = {"deployment": "same", "worker_config_sha256": sha256(cfg.read_bytes())}
    op.check_deployment(a)
    monkeypatch.setattr(op, "deployment", lambda: "changed")
    with pytest.raises(ValueError, match="deployment changed"):
        op.check_deployment(a)
    monkeypatch.setattr(op, "deployment", lambda: "same")
    cfg.write_text("changed")
    with pytest.raises(ValueError, match="deployment changed"):
        op.check_deployment(a)
