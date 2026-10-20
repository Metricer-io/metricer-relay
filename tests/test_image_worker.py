"""Focused image checks: protocol scope, original assets and exact-copy rendering.

No provider requests; private original assets are optional and never in the repo.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path

import pytest

from metricer_relay.images.provider import ImageWorkerError, Protocol, app_server_argv, decode_image_item
from metricer_relay.images.render import Assets, CompositionError


def event(kind, **fields):
    return {'method':'item/completed','params':{'item':{'id':'item-1','type':kind,**fields}}}


def test_image_profile_preserves_text_worker_tool_restrictions():
    from metricer_relay.workers.codex import DISABLED_FEATURES
    argv = app_server_argv('gpt-6.1-sol')
    assert 'image_generation' in DISABLED_FEATURES and 'code_mode_host' in DISABLED_FEATURES
    assert '--enable' in argv and argv[argv.index('--enable')+1] == 'image_generation'
    disabled = {argv[i+1] for i,x in enumerate(argv) if x=='--disable'}
    assert {'shell_tool','multi_agent','plugins','apps','browser_use','view_image'} <= disabled
    assert 'code_mode_host' not in disabled


def test_protocol_distinguishes_normal_messages_from_external_actions():
    p = Protocol()
    p.observe(event('userMessage',content=[]))
    p.observe(event('agentMessage',text='An image draft'))
    for kind in ('commandExecution','fileChange','mcpToolCall','webSearch','dynamicToolCall'):
        with pytest.raises(ImageWorkerError,match='outside'):
            Protocol().observe(event(kind))
    with pytest.raises(ImageWorkerError,match='client action'):
        Protocol().observe({'id':23,'method':'item/commandExecution/requestApproval','params':{}})


def test_one_image_and_completed_turn_required():
    png=b'\x89PNG\r\n\x1a\nsynthetic-header'
    p=Protocol();p.observe(event('imageGeneration',status='completed',result=base64.b64encode(png).decode()))
    assert p.image==png and not p.finished
    with pytest.raises(ImageWorkerError,match='one image'):
        p.observe({'method':'item/started','params':{'item':{'type':'imageGeneration','id':'second'}}})
    with pytest.raises(ImageWorkerError,match='failed'):
        Protocol().observe({'method':'turn/completed','params':{'turn':{'status':'failed'}}})


def test_no_remote_url_or_file_path_fallback():
    for result in ('https://example.com/image.png','/codex-home/auth.json','not base64'):
        with pytest.raises(ImageWorkerError):
            decode_image_item({'type':'imageGeneration','status':'completed','result':result})


def test_original_asset_hash_and_symlink_guard(tmp_path):
    data=tmp_path/'original.txt';data.write_bytes(b'original asset fixture')
    entries={'fixture':{'path':'original.txt','sha256':hashlib.sha256(data.read_bytes()).hexdigest()}}
    a=Assets(tmp_path,entries);assert a.bytes('fixture')==data.read_bytes()
    data.write_bytes(b'changed')
    with pytest.raises(CompositionError,match='checksum'):a.bytes('fixture')
    link=tmp_path/'link';link.symlink_to(data)
    with pytest.raises(CompositionError,match='symlink'):
        Assets(tmp_path,{'fixture':{'path':'link','sha256':'0'*64}}).bytes('fixture')
    with pytest.raises(CompositionError,match='escapes'):
        Assets(tmp_path,{'fixture':{'path':'../outside','sha256':'0'*64}}).bytes('fixture')


def test_composition_preserves_copy_dimensions_and_symbol_fallback(tmp_path):
    Image=pytest.importorskip('PIL.Image')
    registry=os.environ.get('METRICER_TEST_ASSET_REGISTRY')
    if not registry:pytest.skip('private original font/mascot assets are not a repository fixture')
    from metricer_relay.images.render import Type,compose
    assets=Assets.load(Path(registry));typography=Type(assets)
    typography.width('+ % $ ₹','bold',48)
    assert typography.fallback_glyphs==set('+%$₹')
    bg=Image.new('RGB',(1080,1350),'#FAFAFB');out=io.BytesIO();bg.save(out,format='PNG')
    copy={'heading':'A clearer journey','description':'Exact selected text + % $ ₹','cta':'Review the draft'}
    meta=compose(out.getvalue(),copy,assets,tmp_path/'draft.png')
    assert meta['selected_text']==copy and meta['fallback_glyphs']==sorted('+%$₹')
    assert meta['sha256']==hashlib.sha256((tmp_path/'draft.png').read_bytes()).hexdigest()
    with Image.open(tmp_path/'draft.png') as image:assert image.size==(1080,1350) and image.format=='PNG'
    with pytest.raises(CompositionError,match='overwrite'):
        compose(out.getvalue(),copy,assets,tmp_path/'draft.png')
