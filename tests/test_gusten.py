"""Gusten funnel build: contract, Claude-only gate, offline fake-Claude round trip and get_build_file."""
import asyncio
import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay.content import GUSTEN_CONTRACT, BuildFileError, verify_build_files
from metricer_relay.output import ContractViolation, validate_output
from metricer_relay.server import build_server
from metricer_relay.service import RelayError
from metricer_relay.workers.fake_claude import gusten_build
from conftest import FACTS, INSTR, submit

ROOT = Path(__file__).resolve().parents[1]
IDS = ["gusten.instruction.synthetic", "gusten.business_fact.synthetic"]
TEXTS = {
    "gusten.instruction.synthetic": ("gusten-instruction.md", "instruction",
                                     "SYNTHETIC FIXTURE. Gusten builds a local design preview only. Never publish.\n"),
    "gusten.business_fact.synthetic": ("gusten-business_fact.md", "business_fact",
                                       "SYNTHETIC fixture, not real company knowledge. Selected heading: Synthetic headline.\n"),
}


@pytest.fixture
def gusten_root(tmp_path) -> Path:
    """A synthetic Gusten package, hashed here so the registry always matches the files."""
    root = tmp_path / "gusten-ctx"
    root.mkdir()
    parts = ['[package]\nid = "gusten-synthetic-fixture"\nversion = "1"\nsynthetic = true\nstatus = "draft"\n']
    for cid, (name, kind, text) in TEXTS.items():
        (root / name).write_text(text)
        parts.append(f'[[context]]\nid = "{cid}"\npath = "{name}"\ntype = "{kind}"\nroles = ["gusten"]\n'
                     f'source = "test"\nversion = "1"\nsha256 = "{hashlib.sha256(text.encode()).hexdigest()}"\napproval = "synthetic"\n')
    (root / "registry.toml").write_text("\n".join(parts))
    return root


def built(tmp_path, mode="success"):
    ws = tmp_path / "ws"
    (ws / "out").mkdir(parents=True, exist_ok=True)
    return ws, gusten_build(IDS, str(ws / "out"), mode)


def check(obj):
    return validate_output(json.dumps(obj).encode(), IDS, 100_000, GUSTEN_CONTRACT)


def submit_gusten(svc, key="gusten-key-0001", caller="test", **kw):
    args = dict(relay_opt_in=True, role_id="gusten", worker="claude", objective="Synthetic funnel build test only",
                context_ids=IDS, output_contract=GUSTEN_CONTRACT, idempotency_key=key, caller=caller)
    return svc.submit_task(**{**args, **kw})["task_id"]


async def run_gusten(svc, key="gusten-key-0001", caller="test"):
    tid = submit_gusten(svc, key, caller)
    m = svc.inspect_context(tid, caller)
    assert m["ready"], m["manifest"]["problems"]
    j = await svc.start_job(tid, m["manifest_hash"], caller)
    await svc.wait(j["job_id"], caller)
    return tid, j["job_id"], m


# --- contract ---------------------------------------------------------------------------------

def test_contract_accepts_a_valid_build_and_its_files(tmp_path):
    ws, obj = built(tmp_path)
    out = check(obj)
    verify_build_files(ws, out)
    assert out.qa.overall == "pass" and {s.viewport for s in out.preview.screenshots} == {"desktop", "mobile"}


@pytest.mark.parametrize("group,flag", [("ctas", "native_button"), ("ctas", "editable_in_ghl"),
                                        ("buttons", "native_button"), ("buttons", "editable_in_ghl")])
def test_non_native_or_non_editable_button_cannot_pass(tmp_path, group, flag):
    _, obj = built(tmp_path)
    obj["qa"][group][0][flag] = False
    with pytest.raises(ContractViolation, match="overall must be fail"):
        check(obj)
    obj["qa"]["overall"] = "fail"  # flagged honestly: a valid build that failed QA
    assert check(obj).qa.overall == "fail"


@pytest.mark.parametrize("path", ["out/build/../manifest.json", "/etc/passwd", "out/build/.hidden.html",
                                  "out/preview/desktop.png", "out/build//x.css", "out/build/a\\b.css",
                                  "out/build/x.exe", "out/build/é.css"])
def test_build_paths_cannot_escape_the_build_folder(tmp_path, path):
    _, obj = built(tmp_path)
    obj["build_files"][1]["path"] = path
    with pytest.raises(ContractViolation):
        check(obj)


def test_screenshot_paths_and_sizes_are_fixed(tmp_path):
    _, obj = built(tmp_path)
    for field, value in (("path", "out/build/desktop.png"), ("path", "out/preview/../x.png"), ("width", 1280)):
        bad = copy.deepcopy(obj)
        bad["preview"]["screenshots"][0][field] = value
        with pytest.raises(ContractViolation):
            check(bad)
    bad = copy.deepcopy(obj)
    bad["preview"]["screenshots"].pop()
    with pytest.raises(ContractViolation, match="desktop and one mobile"):
        check(bad)


def test_blocked_state_needs_missing_inputs_and_no_content(tmp_path):
    _, obj = built(tmp_path, "gusten_blocked")
    assert check(obj).status == "blocked"
    for mutate in (lambda o: o.update(missing_inputs=[]),
                   lambda o: o["qa"].update(overall="pass"),
                   lambda o: o["ghl_assembly"].append({"section": "hero", "ghl_native_element": "Headline", "content_ref": "h1"})):
        bad = copy.deepcopy(obj)
        mutate(bad)
        with pytest.raises(ContractViolation):
            check(bad)


def test_listed_files_must_exist_match_and_not_be_symlinks(tmp_path):
    ws, obj = built(tmp_path)
    out = check(obj)
    css = ws / "out/build/styles.css"
    css.write_text("body{}")
    with pytest.raises(BuildFileError, match="sha256"):
        verify_build_files(ws, out)
    css.unlink()
    with pytest.raises(BuildFileError, match="not found"):
        verify_build_files(ws, out)
    (tmp_path / "outside.css").write_text("x")
    css.symlink_to(tmp_path / "outside.css")
    with pytest.raises(BuildFileError, match="symlink"):
        verify_build_files(ws, out)


# --- gate -------------------------------------------------------------------------------------

async def test_gusten_requires_claude_and_jp_still_requires_codex(make_svc, gusten_root):
    svc = make_svc(context_root=gusten_root, claude_backend="fake")
    with pytest.raises(RelayError, match="gusten requires worker='claude'"):
        submit_gusten(svc, worker="codex")
    with pytest.raises(RelayError, match="output_contract"):
        submit_gusten(svc, output_contract="russell_strategy_v1")
    jp = make_svc(context_root=ROOT / "contexts/content-synthetic", claude_backend="fake", data_dir=gusten_root.parent / "jp-data")
    with pytest.raises(RelayError, match="currently require"):
        jp.submit_task(relay_opt_in=True, role_id="jp", worker="claude", objective="x",
                       context_ids=["jp.instruction.synthetic"], output_contract="jp_copy_v1",
                       idempotency_key="jp-claude-001", caller="test")


async def test_real_gusten_run_is_blocked(make_svc, gusten_root, tmp_path):
    cli = tmp_path / "claude-cli" / "claude"
    cli.parent.mkdir()
    cli.write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "relay-claude").mkdir()
    svc = make_svc(context_root=gusten_root, claude_backend="claude", claude_bin=cli, claude_config_dir=tmp_path / "relay-claude")
    tid = submit_gusten(svc, "gusten-real-001")
    m = svc.inspect_context(tid, "test")
    problems = " ".join(m["manifest"]["problems"])
    assert not m["ready"] and "real Gusten build runs are not enabled" in problems and "provider-only egress" in problems
    with pytest.raises(RelayError, match="blocked"):
        await svc.start_job(tid, m["manifest_hash"], "test")


# --- offline round trip -----------------------------------------------------------------------

async def test_round_trip_returns_hash_verified_build_files(make_svc, gusten_root):
    svc = make_svc(context_root=gusten_root, claude_backend="fake")
    tid, jid, m = await run_gusten(svc)
    assert m["manifest"]["output_contract"] == GUSTEN_CONTRACT and "ROLE_ID: gusten" in m["manifest"]["prompt_preview"]
    assert svc.get_status(jid, "test")["state"] == "succeeded"
    res = svc.get_result(jid, "test")
    assert res["state"] == "succeeded", res
    qa = res["summary"]["qa"]
    assert qa["overall"] == "pass" and qa["ctas"][0] == {"label": "Book a demo", "colour_hex": "#1A73E8",
                                                         "destination": "#booking (booking section on this page)",
                                                         "editable_in_ghl": True, "native_button": True}
    draft = svc.get_full_draft(jid, "test")
    assert draft["complete"] and json.loads(draft["content"])["preview"]["local_preview_path"] == "out/build/index.html"
    ws = svc.workspace(tid)

    meta, raw = svc.get_build_file(jid, "test", "out/build/index.html")
    stored = (ws / "out/build/index.html").read_bytes()
    assert raw is None and meta["kind"] == "text" and meta["content"].encode() == stored
    assert meta["sha256"] == hashlib.sha256(stored).hexdigest() and meta["draft_sha256"] == draft["sha256"]
    for view, size in (("desktop", (1440, 900)), ("mobile", (390, 844))):
        meta, raw = svc.get_build_file(jid, "test", f"out/preview/{view}.png")
        assert meta["kind"] == "image" and meta["mime_type"] == "image/png" and raw.startswith(b"\x89PNG")
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"] == next(
            s["sha256"] for s in json.loads(draft["content"])["preview"]["screenshots"] if s["viewport"] == view)
        assert (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")) == size

    with pytest.raises(RelayError, match="owner"):
        svc.get_build_file(jid, "other-client", "out/build/index.html")
    for unlisted in ("manifest.json", "out/strategy.json", "out/build/../manifest.json", "prompt.md"):
        with pytest.raises(RelayError, match="not a validated build file"):
            svc.get_build_file(jid, "test", unlisted)
    with pytest.raises(RelayError, match="text files only"):
        svc.get_build_file(jid, "test", "out/preview/mobile.png", 10)
    (ws / "out/build/styles.css").write_text("body{background:red}")
    with pytest.raises(RelayError, match="no longer matches"):
        svc.get_build_file(jid, "test", "out/build/styles.css")
    (ws / "out/preview/desktop.png").unlink()
    with pytest.raises(RelayError, match="no longer available"):
        svc.get_build_file(jid, "test", "out/preview/desktop.png")


@pytest.mark.parametrize("mode,needle", [("gusten_non_native", "overall must be fail"),
                                         ("gusten_bad_hash", "sha256 differs"),
                                         ("gusten_escape", "plain relative files")])
async def test_bad_builds_are_output_invalid(make_svc, gusten_root, mode, needle):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", fake_mode=mode)
    _, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["state"] == "output_invalid" and needle in res["error"], res
    with pytest.raises(RelayError, match="only a succeeded job"):
        svc.get_build_file(jid, "test", "out/build/index.html")


async def test_blocked_build_succeeds_with_nothing_to_serve(make_svc, gusten_root):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", fake_mode="gusten_blocked")
    _, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["state"] == "succeeded" and res["summary"]["status"] == "blocked" and res["summary"]["missing_inputs"]
    with pytest.raises(RelayError, match="not a validated build file"):
        svc.get_build_file(jid, "test", "out/build/index.html")


async def test_russell_jobs_have_no_build_files(make_svc):
    svc = make_svc(claude_backend="fake")
    tid = submit(svc, key="russell-build-01", ids=(INSTR, FACTS), worker="claude")
    m = svc.inspect_context(tid, "test")
    j = await svc.start_job(tid, m["manifest_hash"], "test")
    await svc.wait(j["job_id"], "test")
    with pytest.raises(RelayError, match="no build files"):
        svc.get_build_file(j["job_id"], "test", "out/build/index.html")


async def test_build_files_over_mcp(make_cfg, gusten_root):
    async with Client(build_server(make_cfg(context_root=gusten_root, claude_backend="fake"))) as client:
        sub = (await client.call_tool("submit_task", {
            "relay_opt_in": True, "role_id": "gusten", "worker": "claude", "objective": "Synthetic funnel build test only",
            "context_ids": IDS, "output_contract": GUSTEN_CONTRACT, "idempotency_key": "mcp-gusten-01"})).data
        insp = (await client.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
        job = (await client.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})).data
        for _ in range(200):
            st = (await client.call_tool("get_status", {"job_id": job["job_id"]})).data
            if st["state"] not in ("starting", "running"):
                break
            await asyncio.sleep(0.1)
        assert (await client.call_tool("get_result", {"job_id": job["job_id"]})).data["state"] == "succeeded"
        html = json.loads((await client.call_tool("get_build_file", {"job_id": job["job_id"], "path": "out/build/index.html"})).content[0].text)
        assert html["content"].startswith("<!doctype html>")
        assert hashlib.sha256(html["content"].encode()).hexdigest() == html["sha256"]
        res = await client.call_tool("get_build_file", {"job_id": job["job_id"], "path": "out/preview/mobile.png"})
        meta, image, block = res.content
        meta, block = json.loads(meta.text), json.loads(block.text)
        assert image.type == "image" and image.mimeType == "image/png"
        assert base64.b64decode(image.data) == base64.b64decode(block["data"])
        assert hashlib.sha256(base64.b64decode(block["data"])).hexdigest() == meta["sha256"] == block["sha256"]
        with pytest.raises(ToolError, match="not a validated build file"):
            await client.call_tool("get_build_file", {"job_id": job["job_id"], "path": "manifest.json"})
