"""Complete-draft retrieval (owner-checked, bounded, hash-verified) and task-specific skill excerpts."""
import hashlib
import importlib.util
import os
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from metricer_relay import service as service_mod
from metricer_relay.content import ROLE_CONTRACTS
from metricer_relay.server import build_server
from metricer_relay.service import RelayError

ROOT = Path(__file__).resolve().parents[1]
CTX = ROOT / "contexts/content-synthetic"
HEX = "a" * 64


async def _finished_job(svc, role="jp", caller="test", key="draft-01"):
    fact = "personal_fact" if role == "jame-preneur" else "business_fact"
    ids = [f"{role}.instruction.synthetic", f"{role}.{fact}.synthetic"]
    tid = svc.submit_task(relay_opt_in=True, role_id=role, worker="codex", objective="Synthetic text test only",
                          context_ids=ids, output_contract=ROLE_CONTRACTS[role], idempotency_key=key, caller=caller)["task_id"]
    m = svc.inspect_context(tid, caller)
    j = await svc.start_job(tid, m["manifest_hash"], caller)
    await svc.wait(j["job_id"], caller)
    return tid, j["job_id"]


def _all_pages(svc, job_id, caller="test"):
    pages, offset = [], 0
    while True:
        p = svc.get_full_draft(job_id, caller, offset)
        pages.append(p)
        if p["complete"]:
            return pages
        offset = p["next_offset"]


@pytest.mark.parametrize("role", ROLE_CONTRACTS)
async def test_full_draft_pages_rebuild_the_validated_draft(make_svc, monkeypatch, role):
    svc = make_svc(context_root=CTX)
    tid, jid = await _finished_job(svc, role)
    stored = (svc.workspace(tid) / "out/strategy.json").read_bytes()
    monkeypatch.setattr(service_mod, "FULL_DRAFT_PAGE_CHARS", 300)
    pages = _all_pages(svc, jid)
    assert len(pages) > 1 and all(len(p["content"]) <= 300 for p in pages)
    text = "".join(p["content"] for p in pages)
    assert text.encode() == stored and hashlib.sha256(stored).hexdigest() == pages[0]["sha256"]
    assert pages[0]["total_chars"] == len(text) and pages[-1]["next_offset"] is None
    assert svc.get_result(jid, "test")["summary"]  # the bounded summary is unchanged


async def test_full_draft_is_owner_checked_and_bounded(make_svc):
    svc = make_svc(context_root=CTX)
    tid, jid = await _finished_job(svc)
    with pytest.raises(RelayError, match="owner"):
        svc.get_full_draft(jid, "other-client")
    with pytest.raises(RelayError, match="owner"):
        svc.get_full_draft("job_doesnotexist0000000", "test")
    for bad in (-1, True, "0", 1.5):
        with pytest.raises(RelayError, match="offset"):
            svc.get_full_draft(jid, "test", bad)
    total = svc.get_full_draft(jid, "test")["total_chars"]
    with pytest.raises(RelayError, match="past the end"):
        svc.get_full_draft(jid, "test", total + 1)


async def test_full_draft_refuses_changed_or_replaced_files(make_svc):
    svc = make_svc(context_root=CTX)
    tid, jid = await _finished_job(svc)
    p = svc.workspace(tid) / "out/strategy.json"
    good = p.read_bytes()
    p.write_bytes(good.replace(b"DRAFT", b"FINAL", 1))
    with pytest.raises(RelayError, match="no longer matches"):
        svc.get_full_draft(jid, "test")
    other = svc.workspace(tid) / "out/other.json"
    other.write_bytes(good)
    p.unlink()
    os.symlink(other, p)  # same bytes behind a symlink are still refused
    with pytest.raises(RelayError, match="no longer available"):
        svc.get_full_draft(jid, "test")
    p.unlink()
    with pytest.raises(RelayError, match="no longer available"):
        svc.get_full_draft(jid, "test")


async def test_full_draft_only_for_succeeded_jobs(make_svc):
    svc = make_svc(context_root=CTX, fake_mode="fail")
    _, jid = await _finished_job(svc)
    with pytest.raises(RelayError, match="only a succeeded job"):
        svc.get_full_draft(jid, "test")


async def test_full_draft_tool_over_mcp(make_cfg):
    mcp = build_server(make_cfg(context_root=CTX))
    async with Client(mcp) as c:
        sub = (await c.call_tool("submit_task", {"relay_opt_in": True, "role_id": "jp", "objective": "Synthetic text test only",
                                                 "context_ids": ["jp.instruction.synthetic", "jp.business_fact.synthetic"],
                                                 "output_contract": "jp_copy_v1", "idempotency_key": "mcp-draft-01"})).data
        insp = (await c.call_tool("inspect_context", {"task_id": sub["task_id"]})).data
        job = (await c.call_tool("start_job", {"task_id": sub["task_id"], "manifest_hash": insp["manifest_hash"]})).data
        for _ in range(100):
            if (await c.call_tool("get_status", {"job_id": job["job_id"]})).data["state"] not in ("starting", "running"):
                break
            import asyncio
            await asyncio.sleep(0.1)
        page = (await c.call_tool("get_full_draft", {"job_id": job["job_id"]})).data
        assert page["complete"] and hashlib.sha256(page["content"].encode()).hexdigest() == page["sha256"]
        with pytest.raises(ToolError, match="offset"):
            await c.call_tool("get_full_draft", {"job_id": job["job_id"], "offset": -5})
        tool = next(t for t in await c.list_tools() if t.name == "get_full_draft")
        assert set(tool.input_schema["properties"]) == {"job_id", "offset"}  # no path or file argument


# --- context preparation: one 16k budget, task-specific skill excerpts only ---------------------

def _stage_module():
    spec = importlib.util.spec_from_file_location("stage_context", ROOT / "scripts/stage_content_context.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _files(tmp_path, role, skill_chars=400, **skill):
    (tmp_path / "role.md").write_text("Role instruction for review")
    (tmp_path / "facts.md").write_text("Selected facts for review")
    (tmp_path / "skill.md").write_text("s" * skill_chars)
    fact = "personal_fact" if role == "jame-preneur" else "business_fact"
    task = {"jp": "social-copy", "garyvee": "design-brief", "jame-preneur": "personal-story"}[role]
    entry = {"id": f"{role}.skill.excerpt", "type": "skill", "path": str(tmp_path / "skill.md"), "source": "Hub skill v1",
             "skill": "Task skill", "task": task, "excerpt": True, "excerpt_of_sha256": HEX}
    entry.update(skill)
    return {"role": role, "version": "1-draft", "files": [
        {"id": f"{role}.role", "type": "instruction", "path": str(tmp_path / "role.md"), "source": "Hub role v1"},
        {"id": f"{role}.facts", "type": fact, "path": str(tmp_path / "facts.md"), "source": "Hub facts v1"}, entry]}


@pytest.mark.parametrize("role", ROLE_CONTRACTS)
def test_task_specific_skill_excerpt_is_staged_and_counted(tmp_path, role):
    m = _stage_module()
    r = m.stage(_files(tmp_path, role), tmp_path / "pkg")
    assert r["context_chars"] == len("Role instruction for review") + len("Selected facts for review") + 400
    assert r["skill_excerpts"] == [{"id": f"{role}.skill.excerpt", "skill": "Task skill", "task": m.ROLE_SKILL_TASKS[role],
                                    "excerpt_of_sha256": HEX, "chars": 400}]
    assert r["runnable"] is False


def test_skills_count_toward_the_single_16k_budget(tmp_path):
    m = _stage_module()
    small = len("Role instruction for review") + len("Selected facts for review")
    assert m.stage(_files(tmp_path, "jp", skill_chars=16_000 - small), tmp_path / "fits")["context_chars"] == 16_000
    with pytest.raises(ValueError, match="16001 characters; limit is 16000"):
        m.stage(_files(tmp_path, "jp", skill_chars=16_001 - small), tmp_path / "over")
    assert not (tmp_path / "over").exists()


@pytest.mark.parametrize("role,change,message", [
    ("jp", {"excerpt": False}, "not a full skill or library"),
    ("jp", {"excerpt": None}, "not a full skill or library"),
    ("jp", {"task": "design-brief"}, "must be 'social-copy'"),
    ("garyvee", {"task": "content-calendar"}, "must be 'design-brief'"),
    ("garyvee", {"skill": "Organic Social Content Brief and Calendar"}, "not used for design-brief"),
    ("jame-preneur", {"task": "social-copy"}, "must be 'personal-story'"),
    ("jp", {"skill": ""}, "name their skill"),
    ("jp", {"excerpt_of_sha256": "abc"}, "excerpt_of_sha256"),
])
def test_full_libraries_wrong_tasks_and_calendar_skill_are_refused(tmp_path, role, change, message):
    m = _stage_module()
    with pytest.raises(ValueError, match=message):
        m.stage(_files(tmp_path, role, **change), tmp_path / "pkg")
    assert not (tmp_path / "pkg").exists()
