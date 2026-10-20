"""Meaningful queue guards without model calls or business context."""
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from metricer_relay.images import jobs
from metricer_relay.images.dispatcher import ImageDispatcher
from metricer_relay.content import GaryDesign

@pytest.fixture
def image_queue(tmp_path,monkeypatch):
    from metricer_relay import dispatch
    uid=os.geteuid()
    monkeypatch.setattr(jobs,'POLICY_OWNER_UID',uid)
    monkeypatch.setattr(dispatch,'OWNER_UID',uid)
    # Temporary ancestors are the test user's, not the VPS's root-owned /etc.
    monkeypatch.setattr(dispatch,'_trusted_dirs',lambda *a:None)
    dirs={k:tmp_path/k for k in ('queue','results','state')}
    for p in dirs.values():p.mkdir(mode=0o700)
    policy={'version':1,'caller':'oauth:synthetic-client','expires_at':int(time.time()+3600),'model':'gpt-6.1-sol',
            'max_runs_total':2,'max_runs_per_day':1,'endpoint_uid':uid,'dispatcher_uid':uid+1,
            'asset_registry':str(tmp_path/'assets.json'),'asset_registry_sha256':'a'*64,'asset_ids':['asset.mascot.met'],
            'queue_dir':str(dirs['queue']),'result_dir':str(dirs['results']),'state_dir':str(dirs['state']),
            'provider_sha256':'b'*64,'renderer_sha256':'c'*64}
    pp=tmp_path/'policy.json';pp.write_text(json.dumps(policy));pp.chmod(0o600)
    slide=SimpleNamespace(model_dump=lambda:{'heading':'Exact heading','description':'Selected description','cta':'Review draft',
        'visual_direction':'A clear customer journey','required_asset_ids':['asset.mascot.met']})
    design=SimpleNamespace(status='draft',slides=[slide])
    svc=SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path))
    queue=jobs.ImageJobs(svc,pp)
    monkeypatch.setattr(queue,'source_draft',lambda job,caller:(design,'d'*64))
    return queue,pp,policy,dirs

def submit(q,**changes):
    args=dict(caller='oauth:synthetic-client',design_job_id='job_synthetic',slide_index=0,idempotency_key='image-request-001',relay_opt_in=True)
    return q.submit(**{**args,**changes})

def test_request_freezes_copy_is_idempotent_and_owner_scoped(image_queue):
    q,_,_,_=image_queue
    r=submit(q);assert r==submit(q) and r['state']=='prepared'
    assert r['selected_text']['heading']=='Exact heading'
    with pytest.raises(ValueError,match='unknown image'):q.owned(r['image_id'],'oauth:someone-else')
    with pytest.raises(ValueError,match='enabled'):submit(q,caller='oauth:someone-else')
    with pytest.raises(ValueError,match='relay_opt'):submit(q,relay_opt_in=False)

def test_start_queues_exact_manifest_once_and_no_retry(image_queue):
    q,_,_,d=image_queue;r=submit(q)
    with pytest.raises(ValueError,match='manifest'):q.start(image_id=r['image_id'],manifest_hash='0'*64,caller='oauth:synthetic-client')
    q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller='oauth:synthetic-client')
    request=json.loads((d['queue']/(r['image_id']+'.json')).read_text())
    assert request['slide']['heading']=='Exact heading' and request['manifest_hash']==r['manifest_hash']
    with pytest.raises(ValueError,match='already started'):q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller='oauth:synthetic-client')

def test_policy_and_source_changes_refuse_start(image_queue,monkeypatch):
    q,pp,p,_=image_queue;r=submit(q)
    monkeypatch.setattr(q,'source_draft',lambda *a:(None,'e'*64))
    with pytest.raises(ValueError,match='source design'):q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller='oauth:synthetic-client')
    p['model']='other-model';pp.write_text(json.dumps(p))
    with pytest.raises(ValueError,match='policy changed'):q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller='oauth:synthetic-client')

def test_missing_assets_and_expired_allowance_refuse(image_queue,monkeypatch):
    q,pp,p,_=image_queue
    p['asset_ids']=['asset.different'];pp.write_text(json.dumps(p))
    with pytest.raises(ValueError,match='original assets'):submit(q)
    p['expires_at']=1;pp.write_text(json.dumps(p))
    with pytest.raises(ValueError,match='expired'):submit(q)


def test_production_image_policy_keeps_once_only_and_owner_checks(image_queue):
    q,pp,p,_=image_queue
    p.update(version=2,expires_at=None,max_runs_total=None,max_runs_per_day=None)
    pp.write_text(json.dumps(p))
    r=submit(q)
    with pytest.raises(ValueError,match='enabled'):submit(q,caller='oauth:someone-else')
    q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller=p['caller'])
    with pytest.raises(ValueError,match='already started'):
        q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller=p['caller'])

def test_dispatch_readiness_uses_actual_helper_prefix(monkeypatch):
    from metricer_relay import dispatch
    from metricer_relay.content_dispatcher import Dispatcher
    from metricer_relay.workers import container
    monkeypatch.setattr(dispatch,'egress_mode',lambda cfg:'enforce')
    checks={'container_egress_mode':{'ok':True,'detail':'enforce: proxy only'},
            'container_egress_proxy':{'ok':True,'detail':'pinned'},
            'container_codex_auth':{'ok':True,'detail':'Logged in using ChatGPT'}}
    monkeypatch.setattr(container,'helper_check',lambda *a:checks)
    d=object.__new__(Dispatcher);d.cfg=SimpleNamespace()
    assert d._readiness()==[]
    checks['container_codex_auth']['detail']='API key'
    assert any('subscription' in p for p in d._readiness())

@pytest.mark.asyncio
async def test_private_claim_is_once_and_rejects_wrong_caller_before_provider(image_queue,monkeypatch):
    from metricer_relay import dispatch
    from metricer_relay.images import dispatcher as module
    q,pp,p,dirs=image_queue
    r=submit(q);q.start(image_id=r['image_id'],manifest_hash=r['manifest_hash'],caller=p['caller'])
    packet=dirs['queue']/(r['image_id']+'.json')
    request=json.loads(packet.read_text());request['caller']='oauth:another-client';packet.write_text(json.dumps(request))
    monkeypatch.setattr(module.os,'geteuid',lambda:p['dispatcher_uid'])
    # Owner check substitutes the endpoint uid; no provider or real container can start.
    original=dispatch._owned_file
    monkeypatch.setattr(dispatch,'_owned_file',lambda path,owner,size:original(path,os.stat(path).st_uid,size))
    calls=[]
    async def forbidden(*a,**kw):calls.append(1);raise AssertionError('must not run')
    monkeypatch.setattr(module.provider,'run_image_turn',forbidden)
    d=ImageDispatcher(SimpleNamespace(),pp)
    result=await d.handle(r['image_id'])
    assert result['state']=='failed' and calls==[]
    assert await d.handle(r['image_id']) is None

def test_generated_background_over_packet_limit_is_kept_private(tmp_path):
    # Regression: a real background (>128 KB) went through the mailbox packet writer and failed after generation.
    from metricer_relay import dispatch
    from metricer_relay.images import dispatcher as module
    background=b'\x89PNG\r\n\x1a\n'+os.urandom(200_000)
    assert len(background)>dispatch.MAX_PACKET
    kept=module.keep_background(tmp_path,background)
    assert kept==tmp_path/'generated-background.png' and kept.read_bytes()==background
    assert kept.stat().st_mode&0o777==0o600
    with pytest.raises(FileExistsError):module.keep_background(tmp_path,background)
    with pytest.raises(ValueError,match='image bound'):module.keep_background(tmp_path,b'\x89PNG'+bytes(module.provider.MAX_IMAGE))

def seal(q,d,r,caller,**packet):
    row=q.owned(r['image_id'],caller);out=d['results']/r['image_id'];out.mkdir()
    (out/'result.json').write_text(json.dumps({'image_id':r['image_id'],'caller':caller,'request_sha256':row['request_sha256'],
                                               'manifest_hash':row['manifest_hash'],**packet}))
    return out

def test_failed_result_shows_safe_category_and_old_reports_are_not_reconstructed(image_queue,monkeypatch):
    q,_,p,d=image_queue;caller=p['caller']
    monkeypatch.setattr(jobs,'read_packet',lambda root,iid,name,owner:json.loads((root/iid/name).read_text()))
    failed=submit(q);q.start(image_id=failed['image_id'],manifest_hash=failed['manifest_hash'],caller=caller)
    seal(q,d,failed,caller,state='failed',error_category='unsupported_glyph',error='image worker failed closed (unsupported_glyph): heading: U+0027')
    status,raw=q.result(image_id=failed['image_id'],caller=caller)
    assert raw is None and status['error_category']=='unsupported_glyph' and 'U+0027' in status['error']
    with pytest.raises(ValueError,match='no succeeded'):q.report(image_id=failed['image_id'],caller=caller)
    old=submit(q,idempotency_key='image-request-002');q.start(image_id=old['image_id'],manifest_hash=old['manifest_hash'],caller=caller)
    png=b'\x89PNG\r\n\x1a\n'+b'synthetic'
    out=seal(q,d,old,caller,state='succeeded',image_sha256=hashlib.sha256(png).hexdigest(),width=1080,height=1350,
             selected_text=old['selected_text'],model='gpt-6.1-sol',usage='unknown',review_status='draft',composition={'sha256':'x'})
    (out/'image.png').write_bytes(png)
    status,raw=q.result(image_id=old['image_id'],caller=caller)
    assert raw==png and status['full_file']=={'tool':'get_image_file','resource_uri':f"relay://images/{old['image_id']}/image.png",'bytes':len(png)}
    report=q.report(image_id=old['image_id'],caller=caller)
    assert report['report_version'] is None and 'not reconstructed' in report['note'] and report['composition']=={'sha256':'x'}
    with pytest.raises(ValueError,match='unknown image'):q.report(image_id=old['image_id'],caller='oauth:someone-else')

def test_policy_release_id_is_optional_and_strict(image_queue):
    _,pp,p,_=image_queue
    for good in (None,'metricer-relay-20261020-6712b6c913b3'):
        pp.write_text(json.dumps({**p,**({'release_id':good} if good else {})}));jobs.policy(pp)
    for bad in ('../release','metricer-relay-latest',7):
        pp.write_text(json.dumps({**p,'release_id':bad}))
        with pytest.raises(ValueError,match='release'):jobs.policy(pp)
    pp.write_text(json.dumps({**p,'extra':1}))
    with pytest.raises(ValueError,match='invalid image policy'):jobs.policy(pp)
