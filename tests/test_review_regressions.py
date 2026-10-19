"""The reviewer's three desired-behavior checks (HANDOFF.md, 19 Oct 2026), adapted to the
caller-scoped API. Fake worker only.

Change from the original third check: Relay now parses the whole event stream even when the
stored log is truncated, so a flood with no tool use legitimately succeeds. The check therefore
puts a tool event after the stored prefix, which must still fail the run.
"""

import pytest

from conftest import FACTS, INSTR, submit
from metricer_relay.config import Limits
from metricer_relay.service import RelayError


def test_unreviewed_business_context_cannot_become_ready(make_svc, ctx_root):
    registry = ctx_root / 'registry.toml'
    text = registry.read_text().replace('synthetic = true', 'synthetic = false\nstatus = "approved"')
    text = text.replace('approval = "synthetic"', 'approval = "approved"')
    head, tail = text.split(f'id = "{FACTS}"', 1)
    tail = tail.replace('approval = "approved"', 'approval = "unreviewed"', 1)
    registry.write_text(head + f'id = "{FACTS}"' + tail)
    svc = make_svc()
    task = submit(svc, ids=(INSTR, FACTS))
    inspected = svc.inspect_context(task, 'test')
    assert inspected['ready'] is False, 'Unreviewed business facts were accepted into a runnable prompt'


async def test_second_caller_cannot_start_first_callers_task(make_svc):
    svc = make_svc()
    task = submit(svc, caller='client-a')
    inspected = svc.inspect_context(task, 'client-a')
    with pytest.raises(RelayError, match='(?i)authoriz|owner|caller|forbidden'):
        await svc.start_job(task, inspected['manifest_hash'], 'client-b')


async def test_truncated_events_cannot_certify_tool_free_success(make_svc):
    svc = make_svc(fake_mode='flood_then_tool', limits=Limits(timeout_s=20, max_stdout_bytes=512))
    task = submit(svc)
    inspected = svc.inspect_context(task, 'test')
    job = await svc.start_job(task, inspected['manifest_hash'], 'test')
    await svc.wait(job['job_id'], 'test')
    result = svc.get_result(job['job_id'], 'test')
    assert result['state'] != 'succeeded', 'Truncated events lost tool-use/completion evidence but job succeeded'
    assert 'worker used tools' in result['error']
