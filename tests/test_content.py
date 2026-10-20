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
    fact_type = 'personal_fact' if role == 'jame-preneur' else 'business_fact'
    ids = [f'{role}.instruction.synthetic', f'{role}.{fact_type}.synthetic']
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
        obj['recommended_first_test'] = {'hook_id':'', 'rationale':''}
    elif role == 'garyvee':
        obj['slides'] = []
    else:
        for name in ('image_lines','captions','facts_used'): obj[name] = []
        obj['story_id'] = ''; obj['photo_asset_id'] = ''; obj['signature_asset_id'] = ''
    validate_output(json.dumps(obj).encode(), ['facts'], 100_000, ROLE_CONTRACTS[role])
    if role == 'jp':
        obj['recommended_first_test']['rationale'] = 'No first test: the approved hashtag bank was not supplied.'
        validate_output(json.dumps(obj).encode(), ['facts'], 100_000, 'jp_copy_v1')
        for name, value in (('recommended_first_test', {'hook_id': 'H1', 'rationale': 'x'}),
                            ('hooks', fake_draft('jp', ['facts'])['hooks'])):
            with pytest.raises(ContractViolation, match='blocked copy must contain no'):
                validate_output(json.dumps({**obj, name: value}).encode(), ['facts'], 100_000, 'jp_copy_v1')
    obj['missing_inputs'] = []
    with pytest.raises(ContractViolation):
        validate_output(json.dumps(obj).encode(), ['facts'], 100_000, ROLE_CONTRACTS[role])


def test_hook_test_fields_and_selected_claim_sources():
    data = fake_draft('jp', ['facts'])
    for change in ('missing-angle', 'unknown-claim-source', 'bad-first-test'):
        bad = copy.deepcopy(data)
        if change == 'missing-angle': del bad['hooks'][0]['angle_name']
        if change == 'unknown-claim-source': bad['hooks'][0]['claim_source'] = 'unselected-source'
        if change == 'bad-first-test': bad['recommended_first_test']['hook_id'] = 'H9'
        with pytest.raises(ContractViolation):
            validate_output(json.dumps(bad).encode(), ['facts'], 100_000, 'jp_copy_v1')


def test_contract_mismatch_names_the_field_and_rule_without_input_values():
    data = fake_draft('jp', ['facts'])
    data['hooks'][0]['variant_type'] = 'PRIVATE-CANARY-VALUE'
    data['hooks'][1]['PRIVATE_CANARY_KEY'] = 'x'
    with pytest.raises(ContractViolation) as e:
        validate_output(json.dumps(data).encode(), ['facts'], 100_000, 'jp_copy_v1')
    assert str(e.value) == ('output does not match jp_copy_v1: hooks.0.variant_type: literal_error; '
                            'hooks.1.<unexpected>: extra_forbidden')
    assert 'CANARY' not in str(e.value)
    blocked = fake_draft('jp', ['facts'])
    blocked['status'] = 'blocked'
    with pytest.raises(ContractViolation) as e:
        validate_output(json.dumps(blocked).encode(), ['facts'], 100_000, 'jp_copy_v1')
    assert str(e.value) == 'output does not match jp_copy_v1: <root>: blocked copy must contain no draft content'


def test_contract_validator_messages_are_constant_text():
    """Model validator messages reach callers, so none may be built from submitted values."""
    import ast
    tree = ast.parse((ROOT/'src/metricer_relay/content.py').read_text())
    raises = [n for c in tree.body if isinstance(c, ast.ClassDef) for n in ast.walk(c) if isinstance(n, ast.Raise)]
    assert raises
    for r in raises:
        assert (isinstance(r.exc, ast.Call) and getattr(r.exc.func, 'id', None) == 'ValueError'
                and len(r.exc.args) == 1 and isinstance(r.exc.args[0], ast.Constant)), ast.unparse(r)


def test_story_fixed_hashtags_one_line_and_layout():
    data = fake_draft('jame-preneur', ['facts'])
    for change in ('tags', 'two-lines', 'signature', 'aspect'):
        bad = copy.deepcopy(data)
        if change == 'tags': bad['captions'][0]['text'] = bad['captions'][0]['text'].replace('#SI ', '')
        if change == 'two-lines': bad['image_lines'].append('An unwanted second line')
        if change == 'signature': bad['signature_placement'] = 'top-left'
        if change == 'aspect': bad['aspect_ratio'] = '1:1'
        with pytest.raises(ContractViolation):
            validate_output(json.dumps(bad).encode(), ['facts'], 100_000, 'jame_story_v1')


def stage_module():
    spec = importlib.util.spec_from_file_location('private_stage', ROOT/'scripts/stage_content_context.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_staging_refuses_git_symlink_aliases_and_absolute_provenance(tmp_path):
    module = stage_module()
    repo = tmp_path/'repo'; repo.mkdir(); (repo/'.git').mkdir()
    (repo/'.gitignore').write_text('contexts/content-private*/\n')
    alias = tmp_path/'alias'; alias.symlink_to(repo, target_is_directory=True)
    for path in (repo/'unignored-package', repo/'contexts/content-private-one', alias/'package'):
        with pytest.raises(ValueError, match='outside Git'):
            module.stage({'role':'jp','files':[]}, path)
        assert not path.exists()
    role = tmp_path/'role.md'; role.write_text('Synthetic role')
    facts = tmp_path/'facts.md'; facts.write_text('Synthetic private facts')
    selection = {'role':'jp','version':'1','files':[
        {'id':'role','type':'instruction','path':str(role),'source':'Hub/role'},
        {'id':'facts','type':'business_fact','path':str(facts),'source':'/workspace/private/facts.md'}]}
    with pytest.raises(ValueError, match='logical Hub/skill'):
        module.stage(selection, tmp_path/'outside')
    assert not (tmp_path/'outside').exists()


def test_personal_facts_cannot_be_staged_or_registered_for_company_roles(tmp_path):
    from metricer_relay.registry import RegistryError, load_registry
    module = stage_module()
    role_file = tmp_path/'role.md'; role_file.write_text('Synthetic role')
    fact_file = tmp_path/'fact.md'; fact_file.write_text('Synthetic fact, no actual story')
    selection = {'role':'jame-preneur','version':'1','files':[
        {'id':'role','type':'instruction','path':str(role_file),'source':'role-v1'},
        {'id':'private.facts','type':'personal_fact','path':str(fact_file),'source':'private-story-facts-v1'}]}
    for role in ('jp', 'garyvee'):
        with pytest.raises(ValueError, match='cannot be staged'):
            module.stage({**selection, 'role':role}, tmp_path/role)
    target = tmp_path/'private-story'
    result = module.stage(selection, target)
    assert not result['runnable']
    reg = target/'registry.toml'
    # Even hand-editing the registry to allow another role is rejected at load.
    reg.write_text(reg.read_text().replace('roles = ["jame-preneur"]', 'roles = ["jame-preneur", "jp"]'))
    with pytest.raises(RegistryError, match='personal_fact is restricted'):
        load_registry(target)


@pytest.mark.parametrize('role', ROLE_CONTRACTS)
async def test_real_content_run_is_blocked_without_provider_egress(make_svc, role, monkeypatch):
    from dataclasses import replace
    svc = make_svc(context_root=ROOT/'contexts/content-synthetic')
    fact = 'personal_fact' if role == 'jame-preneur' else 'business_fact'
    tid = svc.submit_task(relay_opt_in=True, role_id=role, worker='codex', objective='Synthetic test only',
          context_ids=[f'{role}.instruction.synthetic', f'{role}.{fact}.synthetic'],
          output_contract=ROLE_CONTRACTS[role], idempotency_key=f'egress-{role}-01', caller='test')['task_id']
    # Reopen/config-change scenario: even a task created in fake mode cannot later
    # be started on a real backend. No process or provider call is made here.
    svc.cfg = replace(svc.cfg, worker='codex', codex_bin=Path('/usr/bin/false'), codex_home=svc.cfg.data_dir/'dedicated-home')
    monkeypatch.setattr('metricer_relay.service.sandboxed_command', lambda *a: (['fixed-preview'], {}, 'synthetic-profile'))
    inspected = svc.inspect_context(tid, 'test')
    assert not inspected['ready']
    assert inspected['manifest']['prompt_sha256'] is None
    assert 'provider-only egress' in ' '.join(inspected['manifest']['problems'])
    with pytest.raises(RelayError, match='manifest is blocked'):
        await svc.start_job(tid, inspected['manifest_hash'], 'test')
    assert svc.store.get_job_for_task(tid) is None
