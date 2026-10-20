"""Focused labelled-step layout checks: contract, frozen manifest, renderer and dispatcher.

No model or provider requests. Rendering checks need the private original fonts/mascot
(METRICER_TEST_ASSET_REGISTRY) and skip without them; they are never repository fixtures.
"""
import asyncio
import hashlib
import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from metricer_relay.content import DesignSlide, GaryDesign, schema
from metricer_relay.images import jobs, render
from metricer_relay.images.render import Assets, CompositionError

LEGACY = {'heading': 'Exact heading', 'description': 'Selected description', 'cta': 'Review draft',
          'visual_direction': 'A clear customer journey', 'required_asset_ids': ['asset.mascot.met']}
DIAGRAM = {'label': 'Synthetic pill', 'steps': ['First step', 'Second step label', 'Third step']}
STEPS = {**LEGACY, 'layout': 'p3-labelled-steps', 'diagram': DIAGRAM}
STEP_ASSETS = list(render.LAYOUT_ASSETS['p3-labelled-steps'])


def private_assets():
    registry = os.environ.get('METRICER_TEST_ASSET_REGISTRY')
    if not registry:
        pytest.skip('private original font/mascot assets are not a repository fixture')
    pytest.importorskip('PIL.Image')
    return Path(registry)


def png(colour='#FAFAFB', size=(1122, 1402)):
    from PIL import Image
    out = io.BytesIO(); Image.new('RGB', size, colour).save(out, format='PNG'); return out.getvalue()


# Contract

def test_existing_briefs_without_layout_fields_still_validate():
    slide = DesignSlide.model_validate(LEGACY)
    assert slide.layout == 'p3-header' and slide.diagram is None


def test_labelled_layout_requires_complete_structured_diagram():
    assert DesignSlide.model_validate(STEPS).diagram.steps == DIAGRAM['steps']
    bad = [{**LEGACY, 'layout': 'p3-labelled-steps'},
           {**LEGACY, 'layout': 'p3-header', 'diagram': DIAGRAM},
           {**STEPS, 'diagram': {**DIAGRAM, 'steps': DIAGRAM['steps'][:2]}},
           {**STEPS, 'diagram': {**DIAGRAM, 'label': ''}},
           {**STEPS, 'diagram': {**DIAGRAM, 'steps': ['A', '', 'C']}},
           {**STEPS, 'diagram': {**DIAGRAM, 'extra': 'x'}},
           {**STEPS, 'layout': 'freeform'}]
    for value in bad:
        with pytest.raises(ValidationError):
            DesignSlide.model_validate(value)


def test_structured_output_schema_lists_every_field_without_defaults():
    defs = schema('gary_design_brief_v1')['$defs']
    for name in ('DesignSlide', 'DesignDiagram'):
        assert defs[name]['required'] == list(defs[name]['properties'])
        assert not any('default' in p for p in defs[name]['properties'].values())


# Frozen manifest

@pytest.fixture
def queue(tmp_path, monkeypatch):
    from metricer_relay import dispatch
    uid = os.geteuid()
    monkeypatch.setattr(jobs, 'POLICY_OWNER_UID', uid)
    monkeypatch.setattr(dispatch, '_trusted_dirs', lambda *a: None)
    for k in ('queue', 'results', 'state'):
        (tmp_path / k).mkdir(mode=0o700)
    policy = {'version': 1, 'caller': 'oauth:synthetic-client', 'expires_at': 4102444800, 'model': 'gpt-6.1-sol',
              'max_runs_total': 2, 'max_runs_per_day': 1, 'endpoint_uid': uid, 'dispatcher_uid': uid + 1,
              'asset_registry': str(tmp_path / 'assets.json'), 'asset_registry_sha256': 'a' * 64, 'asset_ids': STEP_ASSETS,
              'queue_dir': str(tmp_path / 'queue'), 'result_dir': str(tmp_path / 'results'), 'state_dir': str(tmp_path / 'state'),
              'provider_sha256': 'b' * 64, 'renderer_sha256': 'c' * 64}
    pp = tmp_path / 'policy.json'; pp.write_text(json.dumps(policy)); pp.chmod(0o600)
    q = jobs.ImageJobs(SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path)), pp)
    slides = []
    monkeypatch.setattr(q, 'source_draft', lambda job, caller: (SimpleNamespace(status='draft', slides=slides), 'd' * 64))
    return q, pp, policy, slides


def submit(q, key='image-request-001'):
    return q.submit(caller='oauth:synthetic-client', design_job_id='job_synthetic', slide_index=0,
                    idempotency_key=key, relay_opt_in=True)


def test_manifest_freezes_every_rendered_word(queue):
    q, _, _, slides = queue
    slides.append(DesignSlide.model_validate(STEPS))
    first = submit(q)
    assert first['selected_text'] == {**{k: LEGACY[k] for k in ('heading', 'description', 'cta')},
                                      'workflow_label': DIAGRAM['label'], 'steps': DIAGRAM['steps']}
    slides[0] = DesignSlide.model_validate({**STEPS, 'diagram': {**DIAGRAM, 'steps': ['First step', 'Changed', 'Third step']}})
    second = submit(q, 'image-request-002')
    assert second['manifest_hash'] != first['manifest_hash'] and second['selected_text']['steps'][1] == 'Changed'
    with pytest.raises(ValueError, match='different request'):
        submit(q)


def test_existing_brief_request_shape_and_text_are_unchanged(queue):
    q, _, _, slides = queue
    slides.append(DesignSlide.model_validate(LEGACY))
    r = submit(q); row = q.owned(r['image_id'], 'oauth:synthetic-client')
    assert set(json.loads(row['body'])['slide']) == render.LAYOUT_FIELDS
    assert r['selected_text'] == {k: LEGACY[k] for k in ('heading', 'description', 'cta')}


def test_labelled_layout_blocks_when_its_fonts_are_unavailable(queue):
    q, pp, policy, slides = queue
    slides.append(DesignSlide.model_validate(STEPS))
    policy['asset_ids'] = [a for a in STEP_ASSETS if a != 'asset.font.sinar-semibold']; pp.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match='asset.font.sinar-semibold'):
        submit(q)


# Renderer

def test_layout_choice_is_explicit():
    assert render.layout_of(dict(LEGACY)) == 'p3-header'
    for slide in ({**STEPS, 'layout': 'freeform'}, {**STEPS, 'diagram': None}, {**LEGACY, 'layout': 'p3-header'}):
        with pytest.raises(CompositionError):
            render.layout_of(slide)


def test_labelled_render_exact_text_fonts_dimensions_and_new_candidate(tmp_path):
    from PIL import Image
    assets = Assets.load(private_assets())
    slide = {**STEPS, 'diagram': {**DIAGRAM, 'steps': ['First step', 'Pay ₹ step', 'Third step']}}
    meta = render.render(png(), slide, assets, tmp_path / 'candidate.png')
    assert meta['selected_text'] == render.rendered_text(slide) and meta['fallback_glyphs'] == ['₹']
    for aid in ('asset.font.sinar-bold', 'asset.font.sinar-regular', 'asset.font.sinar-semibold',
                'asset.font.inter-variable'):
        assert meta['font_sha256'][aid] == assets.entries[aid]['sha256']
    assert meta['font_weights'] == {'heading': 'bold', 'description': 'regular', 'pill': 'semibold',
                                    'step': 'bold', 'cta': 'bold'}
    assert meta['background_centre_bridged'] is False
    assert ' '.join(meta['heading_lines']) == slide['heading']  # frozen heading drawn as selected
    assert meta['mascot_sha256'] == assets.entries['asset.mascot.met']['sha256']
    assert meta['sha256'] == hashlib.sha256((tmp_path / 'candidate.png').read_bytes()).hexdigest()
    with Image.open(tmp_path / 'candidate.png') as image:
        assert image.size == (1080, 1350) and image.format == 'PNG'
    with pytest.raises(CompositionError, match='overwrite'):
        render.render(png(), slide, assets, tmp_path / 'candidate.png')


def test_labelled_render_refuses_to_clip_instead_of_rewriting(tmp_path):
    assets = Assets.load(private_assets())
    too_long = [{**STEPS, 'diagram': {**DIAGRAM, 'steps': ['First', 'Unbreakablesteplabelword', 'Third']}},
                {**STEPS, 'heading': ' '.join(['Heading'] * 40)},
                {**STEPS, 'cta': 'A call to action far too long for one medium button'}]
    for i, slide in enumerate(too_long):
        with pytest.raises(CompositionError):
            render.render(png(), slide, assets, tmp_path / f'refused-{i}.png')
        assert not (tmp_path / f'refused-{i}.png').exists()


def test_missing_or_changed_layout_font_fails_before_drawing(tmp_path):
    registry = private_assets()
    entries = json.loads(registry.read_text())['assets']
    copy = Assets(registry.parent.resolve(), {k: v for k, v in entries.items() if k != 'asset.font.sinar-semibold'})
    with pytest.raises(CompositionError, match='asset.font.sinar-semibold'):
        render.render(png(), dict(STEPS), copy, tmp_path / 'missing.png')
    changed = Assets(registry.parent.resolve(), {**entries, 'asset.font.sinar-semibold': {**entries['asset.font.sinar-semibold'], 'sha256': '0' * 64}})
    with pytest.raises(CompositionError, match='checksum'):
        render.render(png(), dict(STEPS), changed, tmp_path / 'changed.png')
    assert not list(tmp_path.glob('*.png'))


def test_only_permitted_symbols_fall_back_and_every_run_is_reported(tmp_path):
    assets = Assets.load(private_assets())
    slide = {**STEPS, 'description': 'Save 20% on $ and ₹ plans + more', 'diagram': {**DIAGRAM, 'steps': ['First step', 'Pay ₹ step', 'Third step']}}
    meta = render.render(png(), slide, assets, tmp_path / 'symbols.png')
    runs = [run for line in meta['text_runs'] for run in line['runs']]
    for run in runs:
        assert run['symbol_fallback'] == (run['asset_id'] == 'asset.font.inter-variable')
        assert set(run['text']) <= set('+%$₹') if run['symbol_fallback'] else not set(run['text']) & set('+%$₹')
        assert run['font_sha256'] == assets.entries[run['asset_id']]['sha256']
    assert {(g['glyph'], g['block']) for g in meta['fallback_glyph_runs']} == {('%', 'description'), ('$', 'description'),
                                                                                ('₹', 'description'), ('+', 'description'), ('₹', 'step_2')}
    drawn = {line['block']: line['weight'] for line in meta['text_runs']}
    assert drawn == {'heading': 'bold', 'description': 'regular', 'workflow_label': 'semibold',
                     'step_1': 'bold', 'step_2': 'bold', 'step_3': 'bold', 'cta': 'bold'}
    for bad in ("Can't", 'Leads: now', 'A/B', '“Quoted”', 'Q1–Q2', 'A\u2009B'.replace('\u2009', '\u00b7')):
        with pytest.raises(CompositionError) as refused:
            render.render(png(), {**STEPS, 'heading': bad}, assets, tmp_path / 'refused.png')
        assert refused.value.category == 'unsupported_glyph' and 'heading: U+' in str(refused.value)
    assert not (tmp_path / 'refused.png').exists()


def test_cards_hold_only_labels_and_the_check_badge_follows_the_flow(tmp_path):
    from PIL import Image
    assets = Assets.load(private_assets())
    meta = render.render(png('#FDFDFE'), dict(STEPS), assets, tmp_path / 'cards.png')
    assert meta['decorations']['card_icons'] == 'none' and 'unlabelled neutral check' in meta['decorations']['check_badge']
    assert meta['mascot'] == {'asset_id': 'asset.mascot.met', 'sha256': assets.entries['asset.mascot.met']['sha256'],
                              'box_xywh': meta['mascot']['box_xywh'], 'alpha': meta['mascot_alpha'],
                              'processing': 'resized only; alpha-composited unaltered'}
    assert set(meta['assets_used']) == {'asset.mascot.met', 'asset.font.sinar-bold', 'asset.font.sinar-regular', 'asset.font.sinar-semibold'}
    boxes = meta['boxes_xywh']
    with Image.open(tmp_path / 'cards.png') as image:
        px = image.convert('RGB').load()
        for i, (x, y, w, h) in enumerate(boxes['cards']):
            lines = [line for line in meta['text_runs'] if line['block'] == f'step_{i + 1}']
            # Ink inside a card is only its label: nothing above the label's line band.
            ink = [(cx, cy) for cx in range(x + 16, x + w - 16, 2) for cy in range(y + 16, y + h - 16, 2) if sum(px[cx, cy]) < 600]
            assert ink and min(cy for _, cy in ink) >= y + (h - 40 * len(lines)) // 2 - 4
        bx, by, bw, bh = boxes['check_badge']
        assert by > max(y + h for _, y, _, h in boxes['cards']) and by + bh < boxes['cta'][1]
        assert px[bx + bw // 2 - 3, by + bh // 2 + 6][2] - px[bx + bw // 2 - 3, by + bh // 2 + 6][0] > 100  # purple check mark
        cx, cy, cw, ch = boxes['cta']
        below = px[cx + cw // 2, cy + ch + 14]  # the CTA glow is lavender, never a grey halo
        assert below[2] >= 250 and below[2] > below[0]
    assert all(meta['palette']['measured']['checks'][k] for k in ('no_dark_purple', 'no_grey_cast'))


# Dispatcher (no provider: the image turn is replaced by a fixed synthetic background)

def run_dispatcher(tmp_path, monkeypatch, policy_version, slide):
    registry = private_assets()
    from metricer_relay import dispatch
    from metricer_relay.images import dispatcher as module
    uid = os.geteuid()
    monkeypatch.setattr(jobs, 'POLICY_OWNER_UID', uid)
    monkeypatch.setattr(dispatch, '_trusted_dirs', lambda *a: None)
    monkeypatch.setattr(dispatch, '_owned_file', lambda path, owner, size: Path(path).read_bytes())
    monkeypatch.setattr(module.os, 'geteuid', lambda: uid + 1)
    monkeypatch.setattr(module.provider, 'require_provider_egress', lambda conf: None)
    prompts = []

    async def synthetic_turn(helper, conf, iid, model, prompt, refs, timeout):
        prompts.append(prompt)
        return png('#F1EEFF'), {'usage': {'synthetic': True}}
    monkeypatch.setattr(module.provider, 'run_image_turn', synthetic_turn)
    for k in ('queue', 'results', 'state', 'data/tasks'):
        (tmp_path / k).mkdir(parents=True, mode=0o700)
    entries = json.loads(registry.read_text())['assets']
    policy = {'version': 1, 'caller': 'oauth:synthetic-client', 'expires_at': 4102444800, 'model': 'gpt-6.1-sol',
              'max_runs_total': 1, 'max_runs_per_day': 1, 'endpoint_uid': uid, 'dispatcher_uid': uid + 1,
              'asset_registry': str(registry), 'asset_registry_sha256': hashlib.sha256(registry.read_bytes()).hexdigest(),
              'asset_ids': sorted(entries), 'queue_dir': str(tmp_path / 'queue'), 'result_dir': str(tmp_path / 'results'),
              'state_dir': str(tmp_path / 'state'),
              'provider_sha256': hashlib.sha256(Path(module.provider.__file__).read_bytes()).hexdigest(),
              'renderer_sha256': hashlib.sha256(Path(render.__file__).read_bytes()).hexdigest()}
    if policy_version == 2:
        policy.update(version=2, expires_at=None, max_runs_total=None, max_runs_per_day=None)
        # Old launch markers remain audit evidence; they must not block continuous operation.
        (tmp_path / 'state/launched').mkdir()
        for i in range(4):
            (tmp_path / 'state/launched' / ('task_' + f'{i:020x}')).write_text(str(time.time()))
    pp = tmp_path / 'policy.json'; pp.write_text(json.dumps(policy)); pp.chmod(0o600)
    q = jobs.ImageJobs(SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path)), pp)
    design = GaryDesign.model_validate({'status': 'draft', 'objective': 'Synthetic', 'approved_source_references': ['synthetic'],
                                        'missing_inputs': [], 'review_notice': 'DRAFT for Jame review. Not approved for publishing.',
                                        'width': 1080, 'height': 1350, 'slides': [{**slide, 'required_asset_ids': STEP_ASSETS}],
                                        'composition_notes': 'Synthetic', 'missing_asset_ids': []})
    monkeypatch.setattr(q, 'source_draft', lambda job, caller: (design, 'd' * 64))
    r = submit(q); q.start(image_id=r['image_id'], manifest_hash=r['manifest_hash'], caller=policy['caller'])
    d = module.ImageDispatcher(SimpleNamespace(data_dir=tmp_path / 'data', container_helper=None, container_helper_conf=None), pp)
    result = asyncio.run(d.handle(r['image_id']))
    monkeypatch.setattr(jobs, 'read_packet', lambda root, iid, name, owner: json.loads((root / iid / name).read_text()))
    return SimpleNamespace(r=r, result=result, q=q, policy=policy, prompts=prompts, out=tmp_path / 'results' / r['image_id'],
                           launched=tmp_path / 'state/launched')


@pytest.mark.parametrize('policy_version', [1, 2])
def test_dispatcher_renders_labelled_layout_and_reports_all_text(tmp_path, monkeypatch, policy_version):
    run = run_dispatcher(tmp_path, monkeypatch, policy_version, STEPS)
    r, result, q, policy, prompts = run.r, run.result, run.q, run.policy, run.prompts
    assert result['state'] == 'succeeded', (run.out / 'operator-error.txt').read_text()
    assert result['selected_text'] == r['selected_text'] and len(prompts) == 1 and 'labelled step cards' in prompts[0]
    assert (tmp_path / 'data/tasks' / r['image_id'] / 'out/layout-preflight.png').exists()
    status, raw = q.result(image_id=r['image_id'], caller=policy['caller'])
    assert status['selected_text']['steps'] == DIAGRAM['steps'] and raw.startswith(b'\x89PNG')
    report = q.report(image_id=r['image_id'], caller=policy['caller'])
    assert report['image']['sha256'] == hashlib.sha256(raw).hexdigest() == status['image_sha256']
    assert report['identity']['renderer_sha256'] == policy['renderer_sha256'] and report['source']['manifest_hash'] == r['manifest_hash']
    ref = json.loads(Path(policy['asset_registry']).read_text())['assets']['asset.ref.p3-v4-approved']
    assert report['generation_inputs'] == {'reference_images_supplied': 1, 'style_reference': {
        'asset_id': 'asset.ref.p3-v4-approved', 'sha256': ref['sha256'], 'bytes': ref['bytes'],
        'verified': 'registry hash checked on read, before staging'}}
    assert 'asset.ref.p3-v4-approved' not in report['composition']['assets_used']
    kept = run.out / 'generated-background.png'
    assert report['generated_background']['retained_privately'] and kept.stat().st_mode & 0o777 == 0o600
    assert report['composition']['background']['source_sha256'] == hashlib.sha256(kept.read_bytes()).hexdigest()


def test_dispatcher_refuses_unsupported_glyphs_before_any_provider_call(tmp_path, monkeypatch):
    slide = {**STEPS, 'heading': "Don't guess: which leads matter?", 'diagram': {**DIAGRAM, 'steps': ['First', 'Lead/sale', 'Third']}}
    run = run_dispatcher(tmp_path, monkeypatch, 2, slide)
    assert run.result['state'] == 'failed' and run.result['error_category'] == 'unsupported_glyph'
    assert run.prompts == [] and not (run.launched / run.r['image_id']).exists()
    error = run.result['error']
    assert 'heading: U+0027' in error and 'U+003A' in error and 'step_2: U+002F' in error and '/' + 'srv' not in error
    status, raw = run.q.result(image_id=run.r['image_id'], caller=run.policy['caller'])
    assert raw is None and status['error_category'] == 'unsupported_glyph'


def synthetic_mascot_assets(tmp_path, mascot):
    """Private fonts plus a synthetic mascot, so mascot pixels can be checked exactly."""
    registry = private_assets()
    entries = json.loads(registry.read_text())['assets']
    root = tmp_path / 'assets'; root.mkdir(parents=True)
    out = {}
    for aid in render.LAYOUT_ASSETS['p3-labelled-steps']:
        if aid == 'asset.mascot.met':
            raw = io.BytesIO(); mascot.save(raw, format='PNG'); raw = raw.getvalue()
        else:
            raw = (registry.parent / entries[aid]['path']).read_bytes()
        (root / aid).write_bytes(raw)
        out[aid] = {'path': aid, 'sha256': hashlib.sha256(raw).hexdigest()}
    return Assets(root.resolve(), out)


def test_met_is_alpha_composited_unaltered_and_opaque_ground_is_reported(tmp_path):
    from PIL import Image
    met = Image.new('RGBA', (300, 300), (0, 0, 0, 0))
    met.paste((99, 91, 255, 255), (60, 60, 240, 240))
    met.putpixel((150, 150), (12, 200, 40, 255))
    transparent = synthetic_mascot_assets(tmp_path / 't', met)
    meta = render.render(png(), dict(STEPS), transparent, tmp_path / 'transparent.png')
    # A flat synthetic ground truthfully reports invisible waves; only the Met warning matters here.
    assert meta['mascot_alpha'] == 'transparent' and not any('Met' in w for w in meta['review_warnings'])
    with Image.open(tmp_path / 'transparent.png') as image:
        # 300 -> 150 px at x=862, y=40: the transparent ground leaves the background
        # untouched and the opaque artwork keeps its exact colour.
        assert image.getpixel((862 + 5, 45)) == (253, 253, 254)
        assert image.getpixel((862 + 50, 40 + 50)) == (99, 91, 255)
    opaque = synthetic_mascot_assets(tmp_path / 'o', Image.new('RGB', (300, 300), (254, 254, 254)))
    meta = render.render(png(), dict(STEPS), opaque, tmp_path / 'opaque.png')
    assert meta['mascot_alpha'] == 'opaque' and 'opaque background' in meta['review_warnings'][0]
    with Image.open(tmp_path / 'opaque.png') as image:
        assert image.getpixel((862 + 5, 45)) == (254, 254, 254)


def test_dark_generated_waves_are_recoloured_into_the_light_palette():
    from PIL import Image, ImageDraw
    scene = Image.new('RGB', (1080, 1350), '#FEFBF6'); draw = ImageDraw.Draw(scene)
    for i, y in enumerate(range(700, 1350, 60)):
        draw.ellipse((-300, y, 1380, y + 400), outline=('#53497F', '#958CE1', '#D5C4ED')[i % 3], width=40)
    out = render._lavender_waves(scene)
    lightest = tuple(min(c) for c in zip(*[out.getpixel((x, y)) for x in range(0, 1080, 7) for y in range(0, 1350, 7)]))
    assert all(actual >= floor for actual, floor in zip(lightest, (0xE0, 0xDB, 0xFD)))
    assert out.getpixel((540, 20)) == (0xFD, 0xFD, 0xFE) and out.getpixel((540, 1349)) == (0xFE, 0xFE, 0xFE)
    band = min(out.getpixel((x, int(1350 * render.WAVE_DEEP_AT)))[0] for x in range(0, 1080, 3))
    upper = min(out.getpixel((x, 760))[0] for x in range(0, 1080, 3))
    assert band < upper  # only the band around 75% down reaches the deep tone


def test_copy_wash_stops_at_the_workflow_and_final_pixels_keep_the_waves(tmp_path):
    from PIL import Image, ImageDraw, ImageOps
    assets = Assets.load(private_assets())
    scene = Image.new('RGB', (1122, 1402), '#FEFBF6'); draw = ImageDraw.Draw(scene)
    for i, y in enumerate(range(560, 1402, 70)):
        draw.ellipse((-400, y, 1500, y + 380), outline=('#8F86D8', '#B9B0EE', '#D5CDF6')[i % 3], width=46)
    raw = io.BytesIO(); scene.save(raw, format='PNG')
    meta = render.render(raw.getvalue(), dict(STEPS), assets, tmp_path / 'waves.png')
    wash = meta['background']['copy_wash']; pill = meta['boxes_xywh']['workflow_label'][1]
    assert wash['clear_from_row'] == pill and wash['opaque_through_row'] < pill
    waves = render._lavender_waves(ImageOps.fit(scene, (1080, 1350), method=Image.Resampling.LANCZOS))
    with Image.open(tmp_path / 'waves.png') as image:
        final = image.convert('RGB')
        for y in range(pill, 1350, 25):  # gutter pixels below the copy are the recoloured waves, unfaded
            assert final.getpixel((4, y)) == waves.getpixel((4, y)), y
    checks = meta['palette']['measured']['checks']
    assert checks == {'no_dark_purple': True, 'no_grey_cast': True, 'waves_visible': True} and meta['review_warnings'] == []


def test_header_layout_uses_procedural_waves_without_generated_scenery(tmp_path):
    from PIL import Image
    assets = Assets.load(private_assets())
    # Header output cannot inherit a provider's scenery, text or grain, regardless of input.
    slide = {**LEGACY, 'description': 'A selected sentence. Another selected sentence for review.'}
    meta = render.render(png('#101080'), slide, assets, tmp_path / 'header.png')
    other = render.render(png('#FFFFFF'), slide, assets, tmp_path / 'other.png')
    assert meta['sha256'] == other['sha256']
    assert meta['selected_text'] == {k: slide[k] for k in ('heading', 'description', 'cta')}
    assert ' '.join(meta['description_lines']) == slide['description']
    assert meta['geometry']['heading_size'] == 134 and meta['geometry']['description_size'] == 52
    assert meta['background']['kind'] == 'procedural' and not meta['background']['provider_image_used']
    assert meta['background']['source_sha256'] == other['background']['source_sha256']
    assert meta['mascot_alpha'] == 'transparent' and meta['geometry']['mascot_visible_bbox'][2] == 1024
    assert meta['fallback_glyphs'] == []
    assert set(meta['assets_used']) == {'asset.mascot.met', 'asset.font.sinar-bold', 'asset.font.sinar-regular'}
    assert all(run['weight'] == 'bold' for run in meta['text_runs'] if run['block'] == 'cta')
    with Image.open(tmp_path / 'header.png') as image:
        assert image.size == (1080, 1350) and image.mode == 'RGB'
        assert image.getpixel((4, 20)) == render._rgb(render.WAVE_BASE)
        # There is no horizontal panel boundary in the old join area.
        for x in (4, 540, 1075):
            rows = [image.getpixel((x, y)) for y in range(600, 800)]
            assert max(max(abs(a-b) for a,b in zip(p,q)) for p,q in zip(rows, rows[1:])) <= 6
    assert meta['palette']['measured']['checks'] == {'no_dark_purple': True, 'no_grey_cast': True, 'waves_visible': True}
    assert meta['review_warnings'] == []
    with pytest.raises(CompositionError, match='overwrite'):
        render.render(b'', slide, assets, tmp_path / 'header.png')


def test_header_dispatcher_delivers_owned_image_without_a_provider_turn(tmp_path, monkeypatch):
    run = run_dispatcher(tmp_path, monkeypatch, 2, LEGACY)
    assert run.result['state'] == 'succeeded', (run.out / 'operator-error.txt').read_text()
    assert run.prompts == [] and run.result['model'] is None
    assert run.result['usage'] == {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0}
    assert not (run.out / 'generated-background.png').exists()
    assert (run.launched / run.r['image_id']).exists()  # A render is still an audited, one-shot job.
    status, raw = run.q.result(image_id=run.r['image_id'], caller=run.policy['caller'])
    report = run.q.report(image_id=run.r['image_id'], caller=run.policy['caller'])
    assert hashlib.sha256(raw).hexdigest() == status['image_sha256'] == report['image']['sha256']
    assert status['selected_text'] == run.r['selected_text']
    assert report['execution'] == {'mode': 'local-compositor', 'model_invoked': False}
    assert report['generation_inputs'] == {'style_reference': None, 'reference_images_supplied': 0}
    assert report['generated_background'] == {'sha256': None, 'retained_privately': False}
    with pytest.raises(ValueError):
        run.q.result(image_id=run.r['image_id'], caller='oauth:another-client')


def test_centre_fill_distinguishes_waves_from_an_occluded_feature():
    from PIL import Image, ImageDraw

    # Curved, low-contrast waves should retain their continuity through the card column.
    waves = Image.new('RGB', (1080, 1350), '#FDFDFE')
    draw = ImageDraw.Draw(waves)
    draw.ellipse((-900, 650, 1700, 2100), fill='#E0DBFD')
    draw.ellipse((-700, 850, 1900, 2200), fill='#F3F1FE')
    assert render._centre_feature(waves, 300, 780) is False

    # A high-contrast central illustration needs the legacy fill, rather than being
    # left half-visible behind the deterministic cards.
    feature = waves.copy()
    ImageDraw.Draw(feature).rounded_rectangle((400, 450, 680, 1300), radius=30, fill='#302060')
    assert render._centre_feature(feature, 300, 780) is True


SYNTHETIC_ROW_DESCRIPTION = ('First selected row. Second selected row. Third selected row. '
                             'Fourth selected row. This closing sentence explains the selected rows without adding facts.')


def test_header_checklist_preserves_five_sentences_and_refuses_overflow(tmp_path):
    from PIL import Image
    assets = Assets.load(private_assets())
    slide = {**LEGACY, 'heading': 'Inspect the selected stages', 'cta': '', 'description': SYNTHETIC_ROW_DESCRIPTION}
    meta = render.render(b'', slide, assets, tmp_path / 'rows.png')
    assert meta['layout_variant'] == 'four-rows-with-support'
    assert meta['selected_text'] == {k: slide[k] for k in ('heading', 'description', 'cta')}
    assert ' '.join(meta['description_lines']) == slide['description']
    rows = [r for r in meta['text_runs'] if r['block'].startswith('row_')]
    assert [r['text'] for r in rows] == ['First selected row.', 'Second selected row.',
                                         'Third selected row.', 'Fourth selected row.']
    assert all(r['size'] == 48 and r['weight'] == 'regular' for r in rows)
    assert all(r['size'] == 42 for r in meta['text_runs'] if r['block'] == 'supporting_text')
    assert not any(r['block'] == 'cta' for r in meta['text_runs'])
    assert meta['fallback_glyphs'] == [] and meta['review_warnings'] == []
    boxes = meta['geometry']['row_boxes_xyxy']
    assert len(boxes) == 4 and all(60 <= x0 < x1 <= 1020 and 0 < y0 < y1 < 1080 for x0,y0,x1,y1 in boxes)
    assert all(a[3] < b[1] for a,b in zip(boxes,boxes[1:]))
    assert boxes[-1][3] < meta['geometry']['supporting_first_baseline'] - 42
    assert meta['mascot_alpha'] == 'transparent'
    with Image.open(tmp_path / 'rows.png') as image:
        assert image.size == (1080, 1350)
    with pytest.raises(CompositionError, match='overwrite'):
        render.render(b'', slide, assets, tmp_path / 'rows.png')
    unsupported = [
        {**slide, 'description': ' '.join(['A selected sentence.'] * 6)},
        {**slide, 'description': ' '.join(['A selected sentence.'] * 4) + ' Closing text without terminal punctuation'},
        {**slide, 'cta': 'A selected action'},
        {**slide, 'description': ('A very long row ' * 14) + '. Second row. Third row. Fourth row. Supporting sentence.'},
        {**slide, 'description': 'First row. Second row. Third row. Fourth row. ' + 'Supporting text ' * 45 + '.'},
    ]
    for i, bad in enumerate(unsupported):
        with pytest.raises(CompositionError):
            render.render(b'', bad, assets, tmp_path / f'refused-{i}.png')
        assert not (tmp_path / f'refused-{i}.png').exists()


def test_header_checklist_existing_brief_dispatches_without_contract_changes(tmp_path, monkeypatch):
    slide = {**LEGACY, 'cta': '', 'description': SYNTHETIC_ROW_DESCRIPTION}
    run = run_dispatcher(tmp_path, monkeypatch, 2, slide)
    assert run.result['state'] == 'succeeded', (run.out / 'operator-error.txt').read_text()
    assert run.prompts == [] and run.result['model'] is None
    assert run.result['usage']['total_tokens'] == 0
    report = run.q.report(image_id=run.r['image_id'], caller=run.policy['caller'])
    assert report['composition']['layout_variant'] == 'four-rows-with-support'
    assert report['composition']['selected_text'] == run.r['selected_text']
    assert report['source']['manifest_hash'] == run.r['manifest_hash']
    assert report['execution'] == {'mode': 'local-compositor', 'model_invoked': False}
    with pytest.raises(ValueError):
        run.q.report(image_id=run.r['image_id'], caller='oauth:another-client')
