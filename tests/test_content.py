"""Focused migration checks: contracts, role scope, draft gating and offline round trips."""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from metricer_relay.content import ROLE_CONTRACTS
from metricer_relay.output import ContractViolation, validate_output
from metricer_relay.service import RelayError
from metricer_relay.workers.content_fixture import fake_draft

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('role', ROLE_CONTRACTS)
async def test_offline_content_roundtrip(make_svc, role):
    svc = make_svc(context_root=ROOT/'contexts/content-synthetic')
    ids = [f'{role}.instruction.synthetic', f'{role}.business_fact.synthetic']
    args = dict(relay_opt_in=True, role_id=role, worker='codex', objective='Synthetic text test only', context_ids=ids,
                output_contract=ROLE_CONTRACTS[role], idempotency_key=f'content-{role}-01', caller='test')
    with pytest.raises(RelayError, match='output_contract'):
        svc.submit_task(**{**args, 'output_contract':'russell_strategy_v1'})
    with pytest.raises(RelayError, match='currently require'):
        svc.submit_task(**{**args, 'worker':'claude'})
    with pytest.raises(RelayError, match='role'):
        svc.submit_task(**{**args, 'context_ids':['garyvee.instruction.synthetic' if role != 'garyvee' else 'jp.instruction.synthetic']})
    tid = svc.submit_task(**args)['task_id']
    inspected = svc.inspect_context(tid, 'test')
    assert inspected['ready'], inspected
    assert inspected['manifest']['output_contract'] == ROLE_CONTRACTS[role]
    assert f'ROLE_ID: {role}' in svc._snapshot(svc._task(tid, 'test')).prompt
    j = await svc.start_job(tid, inspected['manifest_hash'], 'test')
    await svc.wait(j['job_id'], 'test')
    result = svc.get_result(j['job_id'], 'test')
    assert result['state'] == 'succeeded', result
    raw = (svc.workspace(tid)/'out/strategy.json').read_bytes()
    validate_output(raw, ids, 100_000, ROLE_CONTRACTS[role])
    with pytest.raises(RelayError, match='owner'):
        svc.get_result(j['job_id'], 'other-client')


def test_two_distinct_three_line_captions():
    data = fake_draft('jp', ['facts'])
    validate_output(json.dumps(data).encode(), ['facts'], 100_000, 'jp_copy_v1')
    for bad in ('same', 'two-lines', 'unknown-source'):
        broken = copy.deepcopy(data)
        if bad == 'same': broken['captions'][1]['lines'] = broken['captions'][0]['lines']
        if bad == 'two-lines': broken['captions'][1]['lines'].pop()
        if bad == 'unknown-source': broken['approved_source_references'] = ['not-selected']
        with pytest.raises(ContractViolation):
            validate_output(json.dumps(broken).encode(), ['facts'], 100_000, 'jp_copy_v1')


async def test_selected_files_stay_private_draft(tmp_path, make_svc):
    spec = importlib.util.spec_from_file_location('stage_context', ROOT/'scripts/stage_content_context.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    (tmp_path/'role.md').write_text('Draft role for review')
    (tmp_path/'facts.md').write_text('Selected facts for review')
    (tmp_path/'unrelated.md').write_text('UNSELECTED PRIVATE CANARY')
    selection = {'role':'jp', 'version':'1-draft', 'files':[
        {'id':'jp.role','type':'instruction','path':str(tmp_path/'role.md'),'source':'test'},
        {'id':'jp.facts','type':'business_fact','path':str(tmp_path/'facts.md'),'source':'test'}]}
    destination = tmp_path/'private-package'
    result = module.stage(selection, destination)
    assert result['runnable'] is False
    assert not any('CANARY' in f.read_text() for f in destination.iterdir())
    svc = make_svc(context_root=destination)
    with pytest.raises(RelayError, match='unreviewed instructions'):
        svc.submit_task(relay_opt_in=True, role_id='jp', worker='codex', objective='Review only',
              context_ids=['jp.role','jp.facts'], output_contract='jp_copy_v1', idempotency_key='draft-gate-01', caller='test')
    (tmp_path/'facts.md').write_text('x' * 16_001)
    with pytest.raises(ValueError, match='limit'):
        module.stage(selection, tmp_path/'oversized')
    assert not (tmp_path/'oversized').exists()

@pytest.mark.parametrize('role', ROLE_CONTRACTS)
def test_missing_inputs_can_block_without_inventing_copy(role):
    obj = fake_draft(role, ['facts'])
    obj['status'] = 'blocked'
    if role == 'jp':
        for name in ('hooks','sublines','ctas','visual_ideas','slide_outline','captions','hashtag_sets'):
            obj[name] = []
    elif role == 'garyvee':
        obj['slides'] = []
    else:
        for name in ('image_lines','captions','facts_used'): obj[name] = []
        obj['story_id'] = ''; obj['photo_asset_id'] = ''
    validate_output(json.dumps(obj).encode(), ['facts'], 100_000, ROLE_CONTRACTS[role])
    obj['missing_inputs'] = []
    with pytest.raises(ContractViolation):
        validate_output(json.dumps(obj).encode(), ['facts'], 100_000, ROLE_CONTRACTS[role])
