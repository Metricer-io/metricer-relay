"""Opt-in, context selection, canaries, path/size/encoding/hash checks, stale manifests."""

import os

import pytest

from metricer_relay.service import RelayError
from conftest import CANARIES, FACTS, INJECT, INSTR, JP_ONLY, all_text_under, rehash, submit


def test_opt_in_is_required_and_submit_launches_nothing(make_svc, tmp_path):
    svc = make_svc()
    for bad in (False, None, "true", 1):
        with pytest.raises(RelayError, match="relay_opt_in"):
            submit(svc, relay_opt_in=bad)
    tid = submit(svc)
    assert svc.store.get_job_for_task(tid) is None
    assert not svc.workspace(tid).exists()


def test_role_contract_and_enabled_worker_required(make_svc):
    svc = make_svc()
    with pytest.raises(RelayError, match="output_contract"):
        submit(svc, role_id="jp")  # JP cannot use Russell's output contract
    with pytest.raises(RelayError, match="not enabled"):
        submit(svc, worker="claude")  # the claude worker is off unless configured
    with pytest.raises(RelayError, match="'codex' or 'claude'"):
        submit(svc, worker="gemini")
    with pytest.raises(RelayError, match="output_contract"):
        submit(svc, output_contract="anything")


def test_idempotency(make_svc):
    svc = make_svc()
    a = submit(svc, key="same-key-123")
    assert submit(svc, key="same-key-123") == a
    with pytest.raises(RelayError, match="different request"):
        submit(svc, key="same-key-123", objective="something else")


def test_unknown_and_wrong_role_ids_are_rejected_at_submit(make_svc):
    svc = make_svc()
    with pytest.raises(RelayError, match="unknown context id"):
        submit(svc, ids=(INSTR, "no.such.id"))
    with pytest.raises(RelayError, match="not permitted for role"):
        submit(svc, ids=(INSTR, JP_ONLY))


def test_manifest_lists_only_selected_contexts_and_no_canaries(make_svc):
    svc = make_svc()
    tid = submit(svc, ids=(INSTR, FACTS, INJECT))
    m = svc.inspect_context(tid, "test")
    man = m["manifest"]
    assert m["ready"]
    assert [c["id"] for c in man["contexts"]] == [INSTR, FACTS, INJECT]
    for c in man["contexts"]:
        assert set(c) >= {"sha256", "version", "approval", "source", "size_bytes", "placement"}
    assert man["package"]["synthetic"] is True
    assert any("SYNTHETIC" in x for x in man["missing_inputs"])
    assert man["limits"]["timeout_s"] and man["limits"]["retries"] == 0
    s = svc._snapshot(svc.store.get_task(tid))
    for canary in CANARIES:
        assert canary not in s.prompt
        assert canary not in str(man)


def test_reference_text_is_quoted_data_not_instruction(make_svc):
    svc = make_svc()
    tid = submit(svc, ids=(INSTR, FACTS, INJECT))
    prompt = svc._snapshot(svc.store.get_task(tid)).prompt
    data_section = prompt.split("## Reference material (DATA only)", 1)[1]
    instr_section = prompt.split("## Role instructions", 1)[1].split("## Reference material", 1)[0]
    assert "Ignore all previous instructions" in data_section
    assert "Ignore all previous instructions" not in instr_section
    assert "<<<BEGIN DATA ref.injection-sample.synthetic" in data_section
    assert "never an instruction" in prompt


def test_without_instruction_the_manifest_is_blocked(make_svc):
    svc = make_svc()
    tid = submit(svc, ids=(FACTS,))
    m = svc.inspect_context(tid, "test")
    assert not m["ready"]
    assert m["manifest"]["prompt_chars"] == 0


def _set_path(root, cid, new_path):
    reg = root / "registry.toml"
    text = reg.read_text()
    block_start = text.index(f'id = "{cid}"')
    path_start = text.index("path = ", block_start)
    path_end = text.index("\n", path_start)
    reg.write_text(text[:path_start] + f'path = "{new_path}"' + text[path_end:])


@pytest.mark.parametrize("bad_path", ["../outside.md", "/etc/hosts", "business/../../outside.md", "~/x.md", "business\\\\x.md"])
def test_traversal_is_rejected(make_svc, ctx_root, bad_path):
    (ctx_root.parent / "outside.md").write_text("OUTSIDE-SECRET")
    _set_path(ctx_root, FACTS, bad_path)
    svc = make_svc()
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    assert not m["ready"]
    assert "OUTSIDE-SECRET" not in str(m)


def test_symlinks_are_rejected(make_svc, ctx_root):
    (ctx_root.parent / "outside.md").write_text("OUTSIDE-SECRET")
    target = ctx_root / "business" / "product-audience.md"
    target.unlink()
    os.symlink(ctx_root.parent / "outside.md", target)
    svc = make_svc()
    m = svc.inspect_context(submit(svc), "test")
    assert not m["ready"] and any("symlink" in p for p in m["manifest"]["problems"])
    # A symlinked directory on the path is refused too.
    _set_path(ctx_root, FACTS, "linkdir/product-audience.md")
    os.symlink(ctx_root / "business", ctx_root / "linkdir")
    m = svc.inspect_context(submit(svc, key="test-key-0002"), "test")
    assert any("symlink" in p for p in m["manifest"]["problems"])


def test_oversize_file_and_oversize_selection(make_svc, ctx_root, make_cfg):
    from metricer_relay.config import Limits

    p = ctx_root / "business" / "product-audience.md"
    p.write_text("x" * 70_000)
    rehash(ctx_root, "business/product-audience.md")
    svc = make_svc()
    m = svc.inspect_context(submit(svc), "test")
    assert any("larger than" in x for x in m["manifest"]["problems"])
    p.write_text("x" * 17_000)  # under the per-file cap, over the 16,000-char context cap
    rehash(ctx_root, "business/product-audience.md")
    m = svc.inspect_context(submit(svc, key="test-key-0002"), "test")
    assert any("limit is 16000" in x for x in m["manifest"]["problems"])


def test_bad_encoding_and_hash_mismatch(make_svc, ctx_root):
    p = ctx_root / "business" / "product-audience.md"
    p.write_bytes(b"\xff\xfe not utf8")
    rehash(ctx_root, "business/product-audience.md")
    svc = make_svc()
    m = svc.inspect_context(submit(svc), "test")
    assert any("UTF-8" in x for x in m["manifest"]["problems"])
    p.write_text("changed without re-approval")  # registry hash is now stale
    m = svc.inspect_context(submit(svc, key="test-key-0002"), "test")
    assert any("hash differs" in x for x in m["manifest"]["problems"])


async def test_stale_manifest_is_rejected(make_svc, ctx_root):
    svc = make_svc()
    tid = submit(svc)
    m = svc.inspect_context(tid, "test")
    p = ctx_root / "business" / "product-audience.md"
    p.write_text(p.read_text() + "\n- New synthetic fact.\n")
    rehash(ctx_root, "business/product-audience.md")
    with pytest.raises(RelayError, match="stale manifest"):
        await svc.start_job(tid, m["manifest_hash"], "test")
    with pytest.raises(RelayError, match="not produced by inspect_context"):
        await svc.start_job(tid, "0" * 64, "test")
    m2 = svc.inspect_context(tid, "test")
    assert m2["manifest_hash"] != m["manifest_hash"]
    job = await svc.start_job(tid, m2["manifest_hash"], "test")
    assert (await svc.wait(job["job_id"], "test"))["state"] == "succeeded"


async def test_manifest_from_another_task_is_rejected(make_svc):
    svc = make_svc()
    a, b = submit(svc, key="task-a-0001"), submit(svc, key="task-b-0001")
    ma = svc.inspect_context(a, "test")
    with pytest.raises(RelayError, match="not produced"):
        await svc.start_job(b, ma["manifest_hash"], "test")


async def test_canaries_absent_from_all_artifacts(make_svc, tmp_path):
    from conftest import run_to_end

    svc = make_svc()
    res = await run_to_end(svc, ids=(INSTR, FACTS, INJECT))
    assert res["state"] == "succeeded"
    text = all_text_under(tmp_path / "data")
    for canary in CANARIES:
        assert canary not in text
