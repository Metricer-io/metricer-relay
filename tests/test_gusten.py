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

from metricer_relay.content import (GUSTEN_CONTRACT, BuildFileError, check_out_tree, seal_build,
                                    verify_build_files)
from metricer_relay.output import ContractViolation, validate_output
from metricer_relay.server import build_server
from metricer_relay.service import RelayError
from metricer_relay.workers.fake_claude import build_preview, gusten_build, png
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


def worker_built(tmp_path, mode="success"):
    """The worker's answer and files (out/build/ only, no screenshots)."""
    ws = tmp_path / "ws"
    (ws / "out").mkdir(parents=True, exist_ok=True)
    return ws, gusten_build(IDS, str(ws / "out"), mode)


def built(tmp_path, mode="success"):
    """A stored draft: the worker's answer plus the file hashes and screenshots Relay adds itself."""
    ws, obj = worker_built(tmp_path, mode)
    if obj["status"] == "draft":
        assert build_preview(str(ws), mode) == 0
    return ws, json.loads(seal_build(ws, check_worker(obj)).model_dump_json())


def check(obj):
    return validate_output(json.dumps(obj).encode(), IDS, 100_000, GUSTEN_CONTRACT)


def check_worker(obj):
    return validate_output(json.dumps(obj).encode(), IDS, 100_000, GUSTEN_CONTRACT, worker_output=True)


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
    assert out.local_preview_qa.overall == "pass" and {s.viewport for s in out.preview.screenshots} == {"desktop", "mobile"}
    assert out.ghl_acceptance == "unverified"


@pytest.mark.parametrize("group", ["ctas", "buttons"])
def test_button_not_planned_as_native_ghl_button_cannot_pass(tmp_path, group):
    _, obj = built(tmp_path)
    obj["local_preview_qa"][group][0]["planned_ghl_element"] = "Image"
    with pytest.raises(ContractViolation, match="overall must be fail"):
        check(obj)
    obj["local_preview_qa"]["overall"] = "fail"  # flagged honestly: a valid build that failed QA
    assert check(obj).local_preview_qa.overall == "fail"


@pytest.mark.parametrize("mutate", [
    lambda o: o.update(ghl_acceptance="verified"),
    lambda o: o.update(ghl_acceptance="rejected"),
    lambda o: o["local_preview_qa"]["ctas"][0].update(editable_in_ghl=True),
    lambda o: o["local_preview_qa"]["buttons"][0].update(native_button=True),
    lambda o: o.update(qa=o["local_preview_qa"]),
])
def test_worker_cannot_mark_ghl_editability_verified(tmp_path, mutate):
    _, obj = built(tmp_path)
    mutate(obj)
    with pytest.raises(ContractViolation):
        check(obj)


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


def test_worker_contract_has_no_screenshots(tmp_path):
    from metricer_relay.output import schema_for
    ws, obj = worker_built(tmp_path)
    worker_schema = schema_for(GUSTEN_CONTRACT)  # the schema the worker is given: no screenshot field anywhere
    assert set(worker_schema["$defs"]["WorkerPreview"]["properties"]) == {"local_preview_path", "notes"}
    assert set(worker_schema["$defs"]["WorkerBuildFile"]["properties"]) == {"path", "purpose"}  # no hash or size
    assert "BuildFile" not in worker_schema["$defs"]
    assert "Screenshot" not in worker_schema["$defs"] and "Preview" not in worker_schema["$defs"]
    assert check_worker(obj).preview.local_preview_path == "out/build/index.html"
    _, full = built(tmp_path)
    with pytest.raises(ContractViolation):  # the worker cannot supply screenshots (or their hashes)
        check_worker(full)
    with pytest.raises(ContractViolation):  # nor can a worker answer pass as a stored draft
        check(obj)


@pytest.mark.parametrize("extra", [{"sha256": "a" * 64}, {"bytes": 10}, {"sha256": "a" * 64, "bytes": 10},
                                   {"size": 10}, {"hash": "a" * 64}])
def test_worker_cannot_supply_file_hashes_or_sizes(tmp_path, extra):
    _, obj = worker_built(tmp_path)
    obj["build_files"][0].update(extra)
    with pytest.raises(ContractViolation, match="extra_forbidden"):
        check_worker(obj)


def test_relay_hashes_the_build_files_itself(tmp_path):
    ws, obj = worker_built(tmp_path)
    assert all(set(f) == {"path", "purpose"} for f in obj["build_files"])
    assert build_preview(str(ws), "success") == 0
    out = seal_build(ws, check_worker(obj))
    for f in out.build_files:
        raw = (ws / f.path).read_bytes()
        assert (f.sha256, f.bytes) == (hashlib.sha256(raw).hexdigest(), len(raw))
    css = ws / "out/build/styles.css"
    css.unlink()
    with pytest.raises(BuildFileError, match="not found"):  # a listed file that does not exist
        seal_build(ws, check_worker(obj))
    (tmp_path / "outside.css").write_text("x")
    css.symlink_to(tmp_path / "outside.css")
    with pytest.raises(BuildFileError, match="symlink"):  # never hashed through a symlink
        seal_build(ws, check_worker(obj))
    css.unlink()
    (ws / "out/build/sub").mkdir()
    (ws / "out/build/sub/x.css").write_text("x")
    (ws / "out/build/sub2").symlink_to(ws / "out/build/sub")
    bad = copy.deepcopy(obj)
    bad["build_files"][1]["path"] = "out/build/sub2/x.css"
    with pytest.raises(BuildFileError, match="symlink"):  # nor through a symlinked folder
        seal_build(ws, check_worker(bad))
    css.write_text("")
    with pytest.raises(BuildFileError, match="invalid"):  # an empty file cannot be a build file
        seal_build(ws, check_worker(obj))


def test_relay_attaches_only_its_own_valid_screenshots(tmp_path):
    ws, obj = worker_built(tmp_path)
    worker = check_worker(obj)
    with pytest.raises(BuildFileError, match="not found"):  # no preview run yet
        seal_build(ws, worker)
    assert build_preview(str(ws), "success") == 0
    out = seal_build(ws, worker)
    verify_build_files(ws, out)
    assert [(s.viewport, s.width, s.height) for s in out.preview.screenshots] == [("desktop", 1440, 900), ("mobile", 390, 844)]
    assert check(json.loads(out.model_dump_json())).preview.screenshots == out.preview.screenshots
    mobile = ws / "out/preview/mobile.png"
    for bad, needle in ((png(400, 844), "not a 390x844 PNG"), (b"not a png", "not a 390x844 PNG"),
                        (png(390, 844)[:-12], "not a 390x844 PNG")):  # truncated: no IEND
        mobile.write_bytes(bad)
        with pytest.raises(BuildFileError, match=needle):
            seal_build(ws, worker)
    mobile.unlink()
    (tmp_path / "elsewhere.png").write_bytes(png(390, 844))
    mobile.symlink_to(tmp_path / "elsewhere.png")
    with pytest.raises(BuildFileError, match="symlink"):
        seal_build(ws, worker)


def test_out_tree_before_and_after_the_preview(tmp_path):
    ws, _ = worker_built(tmp_path)
    check_out_tree(ws, preview=False)
    assert build_preview(str(ws), "success") == 0
    with pytest.raises(BuildFileError, match="only Relay renders the screenshots"):
        check_out_tree(ws, preview=False)
    check_out_tree(ws)
    (ws / "out/preview/extra.png").write_bytes(png(10, 10))
    with pytest.raises(BuildFileError, match="only desktop.png and mobile.png"):
        check_out_tree(ws)


def test_blocked_state_needs_missing_inputs_and_no_content(tmp_path):
    _, obj = built(tmp_path, "gusten_blocked")
    assert check(obj).status == "blocked"
    for mutate in (lambda o: o.update(missing_inputs=[]),
                   lambda o: o["local_preview_qa"].update(overall="pass"),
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
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True)
    with pytest.raises(RelayError, match="gusten requires worker='claude'"):
        submit_gusten(svc, worker="codex")
    with pytest.raises(RelayError, match="output_contract"):
        submit_gusten(svc, output_contract="russell_strategy_v1")
    jp = make_svc(context_root=ROOT / "contexts/content-synthetic", claude_backend="fake", build_screenshots=True, data_dir=gusten_root.parent / "jp-data")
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
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True)
    tid, jid, m = await run_gusten(svc)
    assert m["manifest"]["output_contract"] == GUSTEN_CONTRACT and "ROLE_ID: gusten" in m["manifest"]["prompt_preview"]
    assert svc.get_status(jid, "test")["state"] == "succeeded"
    res = svc.get_result(jid, "test")
    assert res["state"] == "succeeded", res
    qa = res["summary"]["local_preview_qa"]
    assert qa["overall"] == "pass" and qa["ctas"][0] == {"label": "Book a demo", "colour_hex": "#1A73E8",
                                                         "destination": "#booking (booking section on this page)",
                                                         "planned_ghl_element": "Button"}
    assert res["summary"]["ghl_acceptance"] == "unverified" and res["ghl_acceptance"]["status"] == "unverified"
    draft = svc.get_full_draft(jid, "test")
    assert draft["complete"] and json.loads(draft["content"])["preview"]["local_preview_path"] == "out/build/index.html"
    ws = svc.workspace(tid)

    idx = {f["path"]: f["file_index"] for f in res["build_file_index"]}
    assert idx == {"out/build/index.html": 0, "out/build/styles.css": 1, "out/preview/desktop.png": 2, "out/preview/mobile.png": 3}
    for f in json.loads(draft["content"])["build_files"]:  # recorded by Relay, not the worker
        raw = (ws / f["path"]).read_bytes()
        assert (f["sha256"], f["bytes"]) == (hashlib.sha256(raw).hexdigest(), len(raw))
    meta, raw = svc.get_build_file(jid, "test", idx["out/build/index.html"])
    stored = (ws / "out/build/index.html").read_bytes()
    assert raw is None and meta["kind"] == "text" and meta["content"].encode() == stored
    assert meta["sha256"] == hashlib.sha256(stored).hexdigest() and meta["draft_sha256"] == draft["sha256"]
    for view, size in (("desktop", (1440, 900)), ("mobile", (390, 844))):
        meta, raw = svc.get_build_file(jid, "test", idx[f"out/preview/{view}.png"])
        assert meta["path"] == f"out/preview/{view}.png"
        assert meta["kind"] == "image" and meta["mime_type"] == "image/png" and raw.startswith(b"\x89PNG")
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"] == next(
            s["sha256"] for s in json.loads(draft["content"])["preview"]["screenshots"] if s["viewport"] == view)
        assert (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")) == size

    with pytest.raises(RelayError, match="owner"):
        svc.get_build_file(jid, "other-client", 0)
    for bad in (4, -1, 99, True, "0", "out/build/index.html", "manifest.json", None, 1.0):
        with pytest.raises(RelayError, match="not a validated build file"):
            svc.get_build_file(jid, "test", bad)
    with pytest.raises(RelayError, match="text files only"):
        svc.get_build_file(jid, "test", idx["out/preview/mobile.png"], 10)
    (ws / "out/build/styles.css").write_text("body{background:red}")
    with pytest.raises(RelayError, match="no longer matches"):
        svc.get_build_file(jid, "test", idx["out/build/styles.css"])
    (ws / "out/preview/desktop.png").unlink()
    with pytest.raises(RelayError, match="no longer available"):
        svc.get_build_file(jid, "test", idx["out/preview/desktop.png"])
    strategy = ws / "out/strategy.json"  # a tampered draft pins nothing: no file is served
    strategy.write_text(strategy.read_text().replace("out/build/styles.css", "out/build/stylez.css"))
    with pytest.raises(RelayError, match="no longer matches the validated draft"):
        svc.get_build_file(jid, "test", 0)


@pytest.mark.parametrize("mode,needle", [("gusten_non_native", "overall must be fail"),
                                         ("gusten_self_verified", "ghl_acceptance"),
                                         ("gusten_bad_hash", "build_files.1.sha256: extra_forbidden"),
                                         ("gusten_escape", "plain relative files"),
                                         ("gusten_preview_planted", "only Relay renders the screenshots"),
                                         ("gusten_preview_wrong_size", "not a 390x844 PNG"),
                                         ("gusten_preview_not_png", "not a 390x844 PNG"),
                                         ("gusten_preview_symlink", "symlink")])
async def test_bad_builds_are_output_invalid(make_svc, gusten_root, mode, needle):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True, fake_mode=mode)
    _, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["state"] == "output_invalid" and needle in res["error"], res
    with pytest.raises(RelayError, match="only a succeeded job"):
        svc.get_build_file(jid, "test", 0)


async def test_blocked_build_succeeds_with_nothing_to_serve(make_svc, gusten_root):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True, fake_mode="gusten_blocked")
    _, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["state"] == "succeeded" and res["summary"]["status"] == "blocked" and res["summary"]["missing_inputs"]
    assert res["build_file_index"] == []
    with pytest.raises(RelayError, match="not a validated build file"):
        svc.get_build_file(jid, "test", 0)


async def test_russell_jobs_have_no_build_files(make_svc):
    svc = make_svc(claude_backend="fake", build_screenshots=True)
    tid = submit(svc, key="russell-build-01", ids=(INSTR, FACTS), worker="claude")
    m = svc.inspect_context(tid, "test")
    j = await svc.start_job(tid, m["manifest_hash"], "test")
    await svc.wait(j["job_id"], "test")
    with pytest.raises(RelayError, match="no build files"):
        svc.get_build_file(j["job_id"], "test", 0)
    assert "build_file_index" not in svc.get_result(j["job_id"], "test")


async def test_build_files_over_mcp(make_cfg, gusten_root):
    async with Client(build_server(make_cfg(context_root=gusten_root, claude_backend="fake", build_screenshots=True))) as client:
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
        tool = next(t for t in await client.list_tools() if t.name == "get_build_file")
        assert set(tool.input_schema["properties"]) == {"job_id", "file_index", "offset"}  # no path argument
        res = (await client.call_tool("get_result", {"job_id": job["job_id"]})).data
        assert res["state"] == "succeeded"
        idx = {f["path"]: f["file_index"] for f in res["build_file_index"]}
        html = json.loads((await client.call_tool("get_build_file", {"job_id": job["job_id"], "file_index": idx["out/build/index.html"]})).content[0].text)
        assert html["content"].startswith("<!doctype html>") and html["path"] == "out/build/index.html"
        assert hashlib.sha256(html["content"].encode()).hexdigest() == html["sha256"]
        res = await client.call_tool("get_build_file", {"job_id": job["job_id"], "file_index": idx["out/preview/mobile.png"]})
        meta, image, block = res.content
        meta, block = json.loads(meta.text), json.loads(block.text)
        assert image.type == "image" and image.mimeType == "image/png"
        assert base64.b64decode(image.data) == base64.b64decode(block["data"])
        assert hashlib.sha256(base64.b64decode(block["data"])).hexdigest() == meta["sha256"] == block["sha256"]
        assert block["relay_file"] == "mobile.png" and block["path"] == "out/preview/mobile.png"
        with pytest.raises(ToolError, match="not a validated build file"):
            await client.call_tool("get_build_file", {"job_id": job["job_id"], "file_index": 4})
        with pytest.raises(ToolError):
            await client.call_tool("get_build_file", {"job_id": job["job_id"], "file_index": "out/build/index.html"})


# --- real-run wiring (no CLI is run) ----------------------------------------------------------

def _real_cfg(make_cfg, tmp_path):
    return make_cfg(claude_backend="claude", claude_bin=Path("/opt/claude/bin/claude"),
                    claude_config_dir=tmp_path / "relay-claude", claude_max_budget_usd=0.5)


def test_claude_argv_passes_the_gusten_schema_and_confined_tools(make_cfg, tmp_path):
    from metricer_relay.output import schema_for
    from metricer_relay.workers.claude import claude_argv
    from metricer_relay.workers.container import inner_argv
    cfg = _real_cfg(make_cfg, tmp_path)
    ws = tmp_path / "data" / "tasks" / "task_0123456789abcdef0123"
    argv = claude_argv(cfg, GUSTEN_CONTRACT, ws)
    assert json.loads(argv[argv.index("--json-schema") + 1]) == json.loads(json.dumps(schema_for(GUSTEN_CONTRACT)))
    assert argv[argv.index("--tools") + 1] == "Read,Edit,Write"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk" and argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[argv.index("--allowedTools") + 1:] == [f"Read(/{ws}/out/build/**)", f"Edit(/{ws}/out/build/**)"]
    flags = [a for i, a in enumerate(argv) if argv[i - 1] != "--json-schema"]  # the schema's descriptions may name it
    assert not any("Bash" in a or "relay-build-preview" in a for a in flags)  # no command tool, no preview command
    for flag in ("--strict-mcp-config", "--safe-mode", "--restricted", "--no-session-persistence", "--disable-slash-commands"):
        assert flag in argv
    joined = " ".join(argv)
    for forbidden in ("dangerously", "bypassPermissions", "--add-dir", "--mcp-config", "WebFetch", "WebSearch", "--resume"):
        assert forbidden not in joined
    inner = inner_argv(cfg, "claude", GUSTEN_CONTRACT)
    assert inner[0] == "/usr/local/bin/claude" and "Edit(//work/out/build/**)" in inner and str(tmp_path) not in " ".join(inner)
    # Russell keeps its tool-free argv and schema; a Gusten argv needs the job folder.
    russell = claude_argv(cfg)
    assert russell[russell.index("--tools") + 1] == "" and "--allowedTools" not in russell
    assert json.loads(russell[russell.index("--json-schema") + 1]) == json.loads(json.dumps(schema_for("russell_strategy_v1")))
    with pytest.raises(ValueError, match="job folder"):
        claude_argv(cfg, GUSTEN_CONTRACT)


async def test_manifest_records_the_gusten_argv_and_stays_blocked(make_svc, gusten_root, tmp_path):
    cli = tmp_path / "claude-cli" / "claude"
    cli.parent.mkdir()
    cli.write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "relay-claude").mkdir()
    svc = make_svc(context_root=gusten_root, claude_backend="claude", claude_bin=cli, claude_config_dir=tmp_path / "relay-claude")
    m = svc.inspect_context(submit_gusten(svc, "gusten-argv-001"), "test")
    cmd = m["manifest"]["worker_command"]
    assert "--allowedTools" in cmd and "build_files" in cmd[cmd.index("--json-schema") + 1]
    assert m["manifest"]["build_preview"] == {"screenshots_optional": True, "capture_screenshots": False, "files_sealed_by_relay": True}
    assert not m["ready"]


def test_preview_command_is_fixed_and_takes_nothing_from_the_worker(make_cfg, tmp_path):
    from metricer_relay.workers import preview_command
    from metricer_relay.workers.container import container_policy
    ws = tmp_path / "data" / "tasks" / "task_0123456789abcdef0123"
    for backend, name in (("claude", "claude"), ("fake", "claude-fake")):
        cfg = make_cfg(isolation="linux-container", claude_backend=backend, claude_bin=Path("/opt/claude/bin/claude"),
                       claude_config_dir=tmp_path / "relay-claude")
        argv, env = preview_command(cfg, ws)
        assert argv == [str(cfg.container_sudo), "-n", str(cfg.container_helper), "preview", ws.name, name]
        assert env == {"PATH": "/usr/bin:/bin"}
        policy = json.loads(container_policy(cfg, "claude", GUSTEN_CONTRACT))["build_preview"]
        assert policy == {"helper_args": ["preview", "<task_id>", name], "inner_argv": ["/usr/local/bin/relay-build-preview"],
                          "network": "none", "credentials": "none"}
        with pytest.raises(ValueError, match="task id"):
            preview_command(cfg, tmp_path / "data" / "tasks" / "../etc")
    with pytest.raises(ValueError, match="linux-container"):  # no browser on the Mac: a real build cannot render there
        preview_command(_real_cfg(make_cfg, tmp_path), ws)
    fake = make_cfg(claude_backend="fake", build_screenshots=True)
    assert preview_command(fake, ws)[0][-3:] == ["--build-preview", "--mode", fake.fake_mode]


@pytest.mark.parametrize("name,inp,ok", [
    ("Write", {"file_path": "/work/out/build/index.html"}, True),
    ("Edit", {"file_path": "/work/out/build/css/site.css"}, True),
    ("Read", {"file_path": "out/build/index.html"}, True),
    ("Bash", {"command": "/usr/local/bin/relay-build-preview"}, False),  # no commands at all, not even the preview
    ("Write", {"file_path": "/work/out/build"}, False),
    ("Write", {"file_path": "/work/out/strategy.json"}, False),
    ("Write", {"file_path": "/work/out/build/../strategy.json"}, False),
    ("Write", {"file_path": "/work/out/preview/desktop.png"}, False),
    ("Read", {"file_path": "/claude-home/.credentials.json"}, False),
    ("Write", {"file_path": "/work/out/buildx/a.html"}, False),
    ("Bash", {"command": "/usr/local/bin/relay-build-preview; cat /claude-home/x"}, False),
    ("Bash", {"command": "relay-build-preview"}, False),
    ("WebFetch", {"url": "https://example.com"}, False),
    ("Write", "not-a-dict", False),
])
def test_parser_allows_only_confined_build_tools(name, inp, ok):
    from metricer_relay.workers.claude import ClaudeParser

    def line(ev):
        return (json.dumps(ev) + "\n").encode()
    init = {"type": "system", "subtype": "init", "tools": ["StructuredOutput", "Read", "Edit", "Write"], "mcp_servers": []}
    call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}
    p = ClaudeParser(100_000, Path("/work"))
    p.feed(line(init) + line(call))
    p.finish()
    assert (p.outcome().tool_items == {}) is ok
    russell = ClaudeParser(100_000)  # no build folder: every tool is flagged
    russell.feed(line(init) + line(call))
    russell.finish()
    assert russell.outcome().tool_items


def test_a_gusten_cli_offering_bash_is_output_invalid():
    from metricer_relay.workers.claude import ClaudeParser
    init = {"type": "system", "subtype": "init", "tools": ["StructuredOutput", "Read", "Edit", "Write", "Bash"], "mcp_servers": []}
    p = ClaudeParser(100_000, Path("/work"))
    p.feed((json.dumps(init) + "\n").encode())
    p.finish()
    assert p.outcome().tool_items == {"offered_tool:Bash": 1}


@pytest.mark.parametrize("mode,needle", [("gusten_bad_tool", "worker used tools"),
                                         ("gusten_bash", "tool_use:Bash"),
                                         ("gusten_stray_write", "out/notes.sh; only out/build/ and out/preview/")])
async def test_tools_or_writes_outside_the_build_are_output_invalid(make_svc, gusten_root, mode, needle):
    svc = make_svc(context_root=gusten_root, claude_backend="fake", build_screenshots=True, fake_mode=mode)
    _, jid, _ = await run_gusten(svc)
    res = svc.get_result(jid, "test")
    assert res["state"] == "output_invalid" and needle in res["error"], res


def test_out_tree_refuses_symlinks_inside_the_build(tmp_path):
    from metricer_relay.content import check_out_tree
    ws, _ = built(tmp_path)
    check_out_tree(ws)
    (tmp_path / "secret").write_text("x")
    (ws / "out/build/link.css").symlink_to(tmp_path / "secret")
    with pytest.raises(BuildFileError, match="link.css is not a regular file"):
        check_out_tree(ws)


# --- staging and image ------------------------------------------------------------------------

def test_staging_accepts_gusten_with_reference_sources(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("stage_gusten", ROOT / "scripts/stage_content_context.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    for name, text in (("role.md", "Gusten role"), ("facts.md", "Facts"), ("structure.md", "Russell structure"),
                       ("skill.md", "Build skill excerpt")):
        (tmp_path / name).write_text(text)
    files = [{"id": "gusten.role", "type": "instruction", "path": str(tmp_path / "role.md"), "source": "Hub role v1"},
             {"id": "gusten.facts", "type": "business_fact", "path": str(tmp_path / "facts.md"), "source": "Hub facts v1"},
             {"id": "gusten.skill", "type": "skill", "path": str(tmp_path / "skill.md"), "source": "Hub skill v1",
              "skill": "gusten-funnel-build-orchestrator", "task": "funnel-build", "excerpt": True, "excerpt_of_sha256": "a" * 64}]
    with pytest.raises(ValueError, match="reference sources"):
        m.stage({"role": "gusten", "version": "1", "files": files}, tmp_path / "pkg-a")
    files.append({"id": "gusten.structure", "type": "reference", "path": str(tmp_path / "structure.md"), "source": "Russell draft v1"})
    r = m.stage({"role": "gusten", "version": "1", "files": files}, tmp_path / "pkg-b")
    assert r["output_contract"] == GUSTEN_CONTRACT and r["worker"] == "claude" and r["runnable"] is False
    assert 'approval = "unreviewed"' in (tmp_path / "pkg-b" / "registry.toml").read_text()
    files[2]["task"] = "social-copy"
    with pytest.raises(ValueError, match="funnel-build"):
        m.stage({"role": "gusten", "version": "1", "files": files}, tmp_path / "pkg-c")


def test_claude_image_pins_the_headless_browser_and_preview_command():
    text = (ROOT / "deploy/vps/Dockerfile.worker").read_text()
    fetch = text.split("AS fetch-browser\n", 1)[1].split("FROM ", 1)[0]
    assert "ARG CHROME_HEADLESS_VERSION=156.0.8078.47\n" in fetch
    assert "ARG CHROME_HEADLESS_SHA256=0d5acc62c3e213f8c87d3c298d66ffcf9a236d12ea4b9f85318bf85dbc279daa\n" in fetch
    assert "grep -Eq '^[0-9a-f]{64}$'" in fetch and "sha256sum -c -" in fetch  # malformed pin or mismatch fails closed
    claude = text.split("AS claude\n", 1)[1].split("FROM ", 1)[0]
    assert "COPY --from=fetch-browser /opt/chrome-headless-shell /opt/chrome-headless-shell" in claude
    assert "COPY --chmod=0755 deploy/vps/relay-build-preview /usr/local/bin/relay-build-preview" in claude
    preview = (ROOT / "deploy/vps/relay-build-preview").read_text()
    for needle in ('--window-size="$2,$3"', "shot desktop 1440 900", "shot mobile 390 844",
                   "--proxy-server=http://127.0.0.1:9", "--blink-settings=scriptEnabled=false",
                   'busybox httpd -f -p "127.0.0.1:$PORT"', "--force-device-scale-factor=1", "--disable-dev-shm-usage",
                   '--user-data-dir="$run/profile"', "--run-all-compositor-stages-before-draw", "env -i PATH=/usr/bin:/bin"):
        assert needle in preview, needle
    # Every host fails to resolve except the loopback preview server (without EXCLUDE the page itself
    # is mapped to NOTFOUND and never loads); the browser starts only once httpd answers.
    assert "--host-resolver-rules='MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'" in preview
    code_lines = [ln for ln in preview.splitlines() if not ln.lstrip().startswith("#")]
    assert sum(ln.count("--host-resolver-rules") for ln in code_lines) == 1 and "sleep 1\n" not in preview
    assert preview.index('busybox wget -q -T 2 -O /dev/null "$URL"') < preview.index("shot desktop 1440 900")
    assert "claude-home" not in preview.split("set -eu", 1)[1] and "CLAUDE_CONFIG_DIR" not in preview
    assert "file://" not in preview.split("set -eu", 1)[1]  # the page is never opened from the filesystem
    helper = (ROOT / "deploy/vps/relay-worker-run").read_text()
    assert "--workdir /work --env CLAUDE_CONFIG_DIR=/claude-home" in helper
    # The helper's preview: fixed command, network none, no credentials, nothing taken from the caller but ids.
    preview_fn = helper.split("cmd_preview() {", 1)[1].split("\n}\n", 1)[0]
    assert '[[ $# -eq 2 ]] || die "usage: preview <task_id> <claude|claude-fake>"' in preview_fn
    assert "--network none" in preview_fn and '--entrypoint /usr/local/bin/relay-build-preview "$image_id"' in preview_fn
    assert preview_fn.rstrip().endswith('"$image_id"')  # no argv after the image
    for absent in ("cred_flags", "claude-home", "codex-home", "HTTPS_PROXY", "worker_network", '"$@"'):
        assert absent not in preview_fn, absent
    assert "preview) shift; cmd_preview" in helper
