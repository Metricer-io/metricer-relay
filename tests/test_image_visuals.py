"""Illustrated route checks; synthetic artwork only, never a real provider call."""
import hashlib
import io
import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from metricer_relay.content import DesignSlide
from metricer_relay.images import render
from test_image_layouts import LEGACY, png, private_assets, run_dispatcher, queue, submit


def illustrated(arrangement='comparison'):
    n={'single':1,'comparison':2,'flow':3,'grid':4}[arrangement]
    return {**LEGACY,'layout':'p3-illustrated','diagram':None,'visual':{'arrangement':arrangement,'items':[
        {'label':f'Selected label {i+1}','caption':'Selected caption.','art_direction':'A conceptual rounded purple object'} for i in range(n)]}}


@pytest.mark.parametrize('arrangement',['single','comparison','flow','grid'])
def test_visual_contract_and_exact_text(arrangement):
    slide=illustrated(arrangement)
    assert DesignSlide.model_validate(slide).visual.arrangement==arrangement
    assert render.layout_of(slide)=='p3-illustrated'
    text=render.rendered_text(slide)
    assert text['visual_labels']==[i['label'] for i in slide['visual']['items']]
    assert text['visual_captions']==[i['caption'] for i in slide['visual']['items']]
    broken={**slide,'visual':{**slide['visual'],'items':[]}}
    with pytest.raises(ValidationError):DesignSlide.model_validate(broken)
    with pytest.raises(render.CompositionError):render.layout_of(broken)
    with pytest.raises(ValidationError):DesignSlide.model_validate({**slide,'layout':'p3-header'})
    with pytest.raises(ValidationError):DesignSlide.model_validate({**slide,'diagram':{'label':'Pill','steps':['A','B','C']}})


def test_visual_labels_and_creative_direction_are_frozen(queue):
    q,_,_,slides=queue
    # The existing fixture policy has the same font/mascot originals this route requires.
    slide=illustrated();slides.append(DesignSlide.model_validate(slide))
    first=submit(q)
    assert first['selected_text']['visual_labels']==['Selected label 1','Selected label 2']
    assert first['execution_mode']=='provider-and-compositor' and first['model_invoked']
    slides[0]=DesignSlide.model_validate({**slide,'visual':{**slide['visual'],'items':[
        {**slide['visual']['items'][0],'art_direction':'Another selected object'},slide['visual']['items'][1]]}})
    second=submit(q,'image-request-002')
    assert first['manifest_hash']!=second['manifest_hash']
    with pytest.raises(ValueError,match='different request'):submit(q)


@pytest.mark.parametrize('arrangement',['single','comparison','flow','grid'])
def test_visual_compositor_uses_only_art_regions_and_registered_text(tmp_path,arrangement):
    from PIL import Image,ImageDraw
    assets=render.Assets.load(private_assets());slide=illustrated(arrangement)
    # Stray material outside art boxes must never enter the composed image.
    source=Image.new('RGB',(1080,1350),'#00FF00');draw=ImageDraw.Draw(source)
    for region in render.illustration_regions(slide):
        x,y,w,h=region['art_xywh'];draw.rectangle((x,y,x+w,y+h),fill='#DDD8FD')
    raw=io.BytesIO();source.save(raw,format='PNG')
    meta=render.render(raw.getvalue(),slide,assets,tmp_path/'visual.png')
    assert meta['selected_text']==render.rendered_text(slide) and not meta['fallback_glyphs']
    assert meta['visual']['connectors']==(len(slide['visual']['items'])-1 if arrangement=='flow' else 0)
    assert meta['mascot_alpha']=='transparent' and not meta['review_warnings']
    assert meta['fonts_used']['asset.font.sinar-bold']==assets.entries['asset.font.sinar-bold']['sha256']
    assert meta['sha256']==hashlib.sha256((tmp_path/'visual.png').read_bytes()).hexdigest()
    with Image.open(tmp_path/'visual.png') as final:
        assert final.size==(1080,1350) and final.getpixel((4,20))==render._rgb(render.WAVE_BASE)
        assert (0,255,0) not in [colour for count,colour in final.getcolors(2_000_000)]
        for region in meta['visual']['regions']:
            x,y,w,h=region['art_xywh'];assert final.getpixel((x+w//2,y+h//2))==(221,216,253)
    with pytest.raises(render.CompositionError,match='overwrite'):
        render.render(raw.getvalue(),slide,assets,tmp_path/'visual.png')


def test_visual_fit_and_missing_glyph_fail_before_provider(tmp_path,monkeypatch):
    slide=illustrated();slide['visual']['items'][0]['label']='Unbreakablylonglabel'*8
    # Direct rendering must refuse oversized selected text rather than hide it.
    with pytest.raises(render.CompositionError):
        render.render(png(),slide,render.Assets.load(private_assets()),tmp_path/'too-long.png')
    slide=illustrated();slide['visual']['items'][0]['label']="Don't guess"
    run=run_dispatcher(tmp_path/'dispatch',monkeypatch,2,slide)
    assert run.result['error_category']=='unsupported_glyph' and run.prompts==[]


def test_visual_dispatcher_delivers_report_and_stages_spatial_reference(tmp_path,monkeypatch):
    run=run_dispatcher(tmp_path,monkeypatch,2,illustrated('grid'))
    assert run.result['state']=='succeeded',(run.out/'operator-error.txt').read_text()
    assert len(run.prompts)==1 and 'artwork_box_xywh' in run.prompts[0]
    assert 'No text, letters, numbers' in run.prompts[0]
    status,raw=run.q.result(image_id=run.r['image_id'],caller=run.policy['caller'])
    report=run.q.report(image_id=run.r['image_id'],caller=run.policy['caller'])
    assert status['selected_text']==run.r['selected_text']
    assert report['execution']=={'mode':'provider-and-compositor','model_invoked':True}
    assert report['generation_inputs']['reference_images_supplied']==2
    assert report['generation_inputs']['layout_reference']['kind']=='renderer-generated spatial guide'
    assert report['composition']['visual']['arrangement']=='grid'
    assert report['image']['sha256']==hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):run.q.report(image_id=run.r['image_id'],caller='oauth:another-client')


def test_visual_item_does_not_accept_blank_selected_labels():
    slide=illustrated()
    slide['visual']['items'][0]['label']='   '
    with pytest.raises(ValidationError):DesignSlide.model_validate(slide)


def test_selected_unlabelled_artwork_has_no_invented_text(tmp_path):
    slide=illustrated('single');slide['visual']['items'][0].update(label='',caption='')
    assert DesignSlide.model_validate(slide).visual.items[0].label==''
    meta=render.render(png(),slide,render.Assets.load(private_assets()),tmp_path/'unlabelled.png')
    assert meta['selected_text']['visual_labels']==[''] and meta['selected_text']['visual_captions']==['']
    assert not any(r['block'].startswith('visual_') for r in meta['text_runs'])
    assert meta['visual']['connectors']==0
