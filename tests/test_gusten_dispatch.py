"""Gusten on the private dispatcher route (file delivery) and the separate GHL acceptance step. Offline: fake Claude only."""
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from metricer_relay import dispatch, ghl_acceptance
from metricer_relay.content import GUSTEN_CONTRACT, BuildFileError, GustenBuild
from metricer_relay.content_dispatcher import Dispatcher
from metricer_relay.service import RelayError
from metricer_relay.workers import container as container_mod
from test_gusten import IDS, gusten_root, run_gusten  # noqa: F401  (gusten_root is a fixture)

CALLER = "oauth:synthetic-caller"


# --- GHL acceptance: never from the worker ------------------------------------------------------

def _report(job_id, draft_sha, **kw):
    r = {"job_id": job_id, "draft_sha256": draft_sha, "validator": "browser",
         "ghl_page_url": "https://app.gohighlevel.com/v2/location/x/funnels/y/steps/z", "checked_at": 1_793_000_000,
         "buttons": [{"label": "Book a demo", "native_button": True, "editable_in_ghl": True},
                     {"label": "Request demo", "native_button": True, "editable_in_ghl": True}],
         "notes": "Checked in the GHL builder."}
    r.update(kw)
    return json.dumps(r).encode()


async def test_ghl_acceptance_is_set_only_by_a_recorded_browser_report(make_svc, gusten_root):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True)
    tid, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["ghl_acceptance"]["status"] == "unverified" and "problem" not in res["ghl_acceptance"]
    sha = svc.get_full_draft(jid, "test")["sha256"]

    for bad, needle in ((_report(jid, "0" * 64), "another version"),
                        (_report("job_" + "0" * 20, sha), "unknown job"),
                        (_report(jid, sha, validator="worker"), "validator"),
                        (_report(jid, sha, buttons=[{"label": "Book a demo", "native_button": True, "editable_in_ghl": True}]), "cover every"),
                        (_report(jid, sha, ghl_page_url="http://example.com"), "ghl_page_url")):
        with pytest.raises(ValueError, match=needle):
            ghl_acceptance.record(svc.cfg, json.loads(bad)["job_id"], bad)
    assert svc.get_result(jid, "test")["ghl_acceptance"]["status"] == "unverified"

    assert ghl_acceptance.record(svc.cfg, jid, _report(jid, sha))["ghl_acceptance"] == "verified"
    acc = svc.get_result(jid, "test")["ghl_acceptance"]
    assert acc["status"] == "verified" and acc["validator"] == "browser" and acc["draft_sha256"] == sha
    stored = svc.cfg.data_dir / "ghl-acceptance" / f"{jid}.json"
    assert svc.workspace(tid) not in stored.parents  # outside the task folder a worker can reach

    rejected = _report(jid, sha, buttons=[{"label": "Book a demo", "native_button": True, "editable_in_ghl": False},
                                         {"label": "Request demo", "native_button": True, "editable_in_ghl": True}])
    assert ghl_acceptance.record(svc.cfg, jid, rejected)["ghl_acceptance"] == "rejected"
    assert svc.get_result(jid, "test")["ghl_acceptance"]["status"] == "rejected"

    stored.write_bytes(_report(jid, sha).replace(b"Checked", b"x" * 3000))  # a hand-edited, invalid report counts for nothing
    acc = svc.get_result(jid, "test")["ghl_acceptance"]
    assert acc["status"] == "unverified" and "not used" in acc["problem"]


# --- dispatcher route ---------------------------------------------------------------------------

def _policy(tmp_path, uid, **kw):
    ctx = [{"id": i, "type": t, "sha256": "a" * 64, "chars": 10}
           for i, t in zip(IDS + ["gusten.reference.structure"], ("instruction", "business_fact", "reference"))]
    p = {"version": 2, "caller": CALLER, "codex_model": "gpt-6.1-sol", "claude_model": "fake-claude-model",
         "expires_at": None, "max_runs_total": None, "max_runs_per_day": None, "endpoint_uid": uid + 1, "dispatcher_uid": uid,
         "package": {"id": "fixture", "version": "1", "status": "approved"}, "roles": {"gusten": {"context": ctx}}}
    p.update(kw)
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(p))
    path.chmod(0o600)
    return p, path


@pytest.fixture
def route(tmp_path, monkeypatch):
    """One uid plays both mailbox accounts; ownership is otherwise checked as on the VPS."""
    uid = os.geteuid()
    monkeypatch.setattr(dispatch, "OWNER_UID", uid)
    monkeypatch.setattr(dispatch, "_trusted_dirs", lambda *a: None)
    real_owned = dispatch._owned_file
    monkeypatch.setattr(dispatch, "_owned_file", lambda path, owner, n: real_owned(path, uid, n))
    monkeypatch.setattr(container_mod, "running_containers", lambda cfg: [])
    monkeypatch.setattr(container_mod, "kill_task_container", lambda cfg, tid: None)
    box = tmp_path / "mailbox"
    for name in ("inbox", "outbox", "state"):
        (box / name).mkdir(parents=True)
    return uid, box


def test_policy_pins_claude_model_and_reference_for_gusten(tmp_path, route):
    uid, _ = route
    _, path = _policy(tmp_path, uid)
    pol = dispatch.load_policy(path)
    assert pol.model_for("gusten") == "fake-claude-model" and pol.model_for("jp") == "gpt-6.1-sol"
    p, path = _policy(tmp_path, uid)
    del p["claude_model"]
    path.write_text(json.dumps(p))
    with pytest.raises(ValueError, match="claude_model"):
        dispatch.load_policy(path)
    p["claude_model"] = "fake-claude-model"
    p["roles"]["gusten"]["context"].pop()
    path.write_text(json.dumps(p))
    with pytest.raises(ValueError, match="needs a reference"):
        dispatch.load_policy(path)


def test_private_dispatcher_admits_gusten_only_with_a_claude_worker(tmp_path, route, make_cfg):
    uid, box = route
    _, path = _policy(tmp_path, uid)
    pol = dispatch.load_policy(path)
    tid = "task_" + "b" * 20
    req = {"task_id": tid, "job_id": "job_fixture", "caller": CALLER, "role_id": "gusten", "objective": "Synthetic build",
           "context_ids": pol.context_ids("gusten"), "output_contract": GUSTEN_CONTRACT, "manifest_hash": "c" * 64,
           "policy_sha256": pol.sha256, "created_at": time.time()}
    (box / "inbox" / f"{tid}.json").write_text(json.dumps(req))
    base = dict(isolation="linux-container", worker="codex", codex_model="gpt-6.1-sol", content_policy=path, content_dispatch_dir=box)
    assert Dispatcher(make_cfg(**base, claude_backend="claude", claude_model="fake-claude-model")).check_request(tid, pol)[0] == req
    with pytest.raises(ValueError, match="no Claude worker"):
        Dispatcher(make_cfg(**base)).check_request(tid, pol)
    from metricer_relay.config import ConfigError
    with pytest.raises(ConfigError, match="pinned Claude model"):
        make_cfg(**base, claude_backend="claude")


async def _endpoint_job(make_svc, tmp_path, path, box):
    svc = make_svc(data_dir=tmp_path / "endpoint", isolation="linux-container", content_policy=path, content_dispatch_dir=box)
    tid = svc.submit_task(relay_opt_in=True, role_id="gusten", worker="claude", objective="Synthetic funnel build test only",
                          context_ids=dispatch.load_policy(path).context_ids("gusten"), output_contract=GUSTEN_CONTRACT,
                          idempotency_key="route-gusten-01", caller=CALLER)["task_id"]
    m = svc.inspect_context(tid, CALLER)
    assert m["ready"] and m["manifest"]["worker"] == "claude" and "delivery" in m["manifest"], m["manifest"]["problems"]
    job = await svc.start_job(tid, m["manifest_hash"], CALLER)
    return svc, tid, job["job_id"]


async def _private_build(make_svc, gusten_root, tmp_path):
    """What the dispatcher's own (fake Claude) job leaves in its job folder."""
    priv = make_svc(data_dir=tmp_path / "private", context_root=gusten_root, claude_backend="fake", build_screenshots=True)
    ptid, pjid, _ = await run_gusten(priv, caller="dispatch:x")
    raw = (priv.workspace(ptid) / "out/strategy.json").read_bytes()
    return priv.workspace(ptid), raw


def _post_result(box, tid, raw_draft, **kw):
    req_sha = hashlib.sha256((box / "inbox" / f"{tid}.json").read_bytes()).hexdigest()
    packet = {"task_id": tid, "state": "succeeded", "request_sha256": req_sha, "usage": "unknown", "model": "fake-claude-model",
              "draft": json.loads(raw_draft), "draft_sha256": hashlib.sha256(raw_draft).hexdigest(), **kw}
    dispatch.write_new(box / "outbox" / f"{tid}.json", packet)


async def test_dispatched_build_files_are_delivered_and_served(make_svc, gusten_root, tmp_path, route):
    uid, box = route
    _, path = _policy(tmp_path, uid)
    ws_src, raw = await _private_build(make_svc, gusten_root, tmp_path)
    svc, tid, jid = await _endpoint_job(make_svc, tmp_path, path, box)
    cfg = svc.cfg
    sent = dispatch.export_build_files(cfg, tid, ws_src, GustenBuild.model_validate_json(raw))
    assert sent == sum(p.stat().st_size for p in (ws_src / "out").rglob("*") if p.parent.name in ("build", "preview"))
    _post_result(box, tid, raw, build_bytes=sent)
    await svc.wait(jid, CALLER)
    res = svc.get_result(jid, CALLER)
    assert res["state"] == "succeeded", res
    assert res["ghl_acceptance"]["status"] == "unverified"
    assert [f["path"] for f in res["build_file_index"]] == ["out/build/index.html", "out/build/styles.css",
                                                           "out/preview/desktop.png", "out/preview/mobile.png"]
    for f in res["build_file_index"]:
        meta, image = svc.get_build_file(jid, CALLER, f["file_index"])
        want = (ws_src / f["path"]).read_bytes()
        assert (image if image is not None else meta["content"].encode()) == want and meta["sha256"] == f["sha256"]
    with pytest.raises(FileExistsError):  # one delivery per request
        dispatch.export_build_files(cfg, tid, ws_src, GustenBuild.model_validate_json(raw))


@pytest.mark.parametrize("damage,needle", [("tamper", "differs from the validated draft"),
                                           ("missing", "did not deliver"),
                                           ("none", "did not deliver")])
async def test_dispatched_build_with_bad_files_is_output_invalid(make_svc, gusten_root, tmp_path, route, damage, needle):
    uid, box = route
    _, path = _policy(tmp_path, uid)
    ws_src, raw = await _private_build(make_svc, gusten_root, tmp_path)
    svc, tid, jid = await _endpoint_job(make_svc, tmp_path, path, box)
    draft = GustenBuild.model_validate_json(raw)
    if damage != "none":
        dispatch.export_build_files(svc.cfg, tid, ws_src, draft)
        f = dispatch.build_files_dir(svc.cfg, tid) / draft.build_files[1].sha256
        if damage == "tamper":
            f.chmod(0o600)
            f.write_text("body{background:red}")
            f.chmod(0o640)
        else:
            f.unlink()
    _post_result(box, tid, raw)
    await svc.wait(jid, CALLER)
    res = svc.get_result(jid, CALLER)
    assert res["state"] == "output_invalid" and needle in res["error"], res
    with pytest.raises(RelayError, match="only a succeeded job"):
        svc.get_build_file(jid, CALLER, 0)


async def test_export_refuses_a_file_changed_after_validation(make_svc, gusten_root, tmp_path, route):
    uid, box = route
    _, path = _policy(tmp_path, uid)
    ws_src, raw = await _private_build(make_svc, gusten_root, tmp_path)
    (ws_src / "out/build/styles.css").write_text("body{}")
    cfg = make_svc(data_dir=tmp_path / "d2", isolation="linux-container", content_policy=path, content_dispatch_dir=box).cfg
    with pytest.raises(BuildFileError, match="changed before delivery"):
        dispatch.export_build_files(cfg, "task_" + "c" * 20, ws_src, GustenBuild.model_validate_json(raw))
