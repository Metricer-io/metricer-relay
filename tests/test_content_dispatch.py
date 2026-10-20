"""Private dispatcher admission checks; no provider, context import or worker launch."""
import json
import os
import time
from dataclasses import replace
from pathlib import Path
import pytest
from metricer_relay import dispatch
from metricer_relay.content_dispatcher import Dispatcher

@pytest.fixture
def policy_fixture(tmp_path,monkeypatch,make_cfg):
    uid=os.geteuid();monkeypatch.setattr(dispatch,'OWNER_UID',uid)
    monkeypatch.setattr(dispatch,'_trusted_dirs',lambda *a:None)
    box=tmp_path/'mailbox';box.mkdir()
    for name in ('inbox','outbox','state'):(box/name).mkdir()
    p={'version':1,'caller':'oauth:synthetic-caller','codex_model':'gpt-6.1-sol','expires_at':int(time.time()+3600),
       'max_runs_total':2,'max_runs_per_day':1,'endpoint_uid':uid,'dispatcher_uid':uid+1,
       'package':{'id':'fixture','version':'1','status':'approved'},
       'roles':{'jp':{'context':[{'id':'jp.instruction','type':'instruction','sha256':'a'*64,'chars':10},
                                 {'id':'jp.facts','type':'business_fact','sha256':'b'*64,'chars':10}]}}}
    path=tmp_path/'policy.json';path.write_text(json.dumps(p));path.chmod(0o600)
    cfg=make_cfg(isolation='linux-container',worker='codex',codex_model='gpt-6.1-sol',content_policy=path,content_dispatch_dir=box)
    return cfg,p,path,box

@pytest.mark.parametrize('change',('caller','context_ids','policy_sha256','created_at'))
def test_private_dispatcher_rejects_unreviewed_requests(policy_fixture,change):
    cfg,p,path,box=policy_fixture;pol=dispatch.load_policy(path)
    req={'task_id':'task_'+'a'*20,'job_id':'job_fixture','caller':p['caller'],'role_id':'jp','objective':'A bounded draft',
         'context_ids':pol.context_ids('jp'),'output_contract':'jp_copy_v1','manifest_hash':'c'*64,
         'policy_sha256':pol.sha256,'created_at':time.time()}
    req[change]={'caller':'oauth:another-caller','context_ids':['private.personal'],
                 'policy_sha256':'0'*64,'created_at':0}[change]
    (box/'inbox'/(req['task_id']+'.json')).write_text(json.dumps(req))
    d=Dispatcher(cfg,readiness=lambda:[])
    with pytest.raises(ValueError):d.check_request(req['task_id'],pol)

def test_private_allowance_cannot_be_evaded_by_new_task(policy_fixture):
    cfg,p,path,box=policy_fixture;pol=dispatch.load_policy(path);d=Dispatcher(cfg,readiness=lambda:[])
    assert d.allowance_problem(pol) is None
    d._mark('launched','task_'+'a'*20,str(time.time()))
    assert 'daily' in d.allowance_problem(pol)
    d._mark('launched','task_'+'b'*20,str(time.time()))
    assert 'allowance used' in d.allowance_problem(pol)


def test_production_policy_retains_identity_and_markers_without_scan_or_expiry(policy_fixture, monkeypatch):
    cfg,p,path,box=policy_fixture
    p.update(version=2,expires_at=None,max_runs_total=None,max_runs_per_day=None)
    path.write_text(json.dumps(p))
    pol=dispatch.load_policy(path,now=10**12)
    d=Dispatcher(cfg,readiness=lambda:[])
    marker='task_'+'a'*20
    d._mark('launched',marker,'100')
    def forbidden_scan():raise AssertionError('unbounded admission must not scan all history')
    monkeypatch.setattr(d,'_launches',forbidden_scan)
    assert d.allowance_problem(pol) is None
    assert (box/'state/launched'/marker).read_text()=='100'
    assert pol.caller==p['caller'] and pol.context_ids('jp')==['jp.instruction','jp.facts']
    p['roles']['jp']['context'][1]['type']='personal_fact';path.write_text(json.dumps(p))
    with pytest.raises(ValueError,match='personal facts'):dispatch.load_policy(path)

@pytest.mark.parametrize('bad',('expired','personal','oversize','unapproved'))
def test_policy_refuses_unsafe_context_or_expiry(policy_fixture,bad):
    cfg,p,path,_=policy_fixture
    if bad=='expired':p['expires_at']=1
    if bad=='personal':p['roles']['jp']['context'][1]['type']='personal_fact'
    if bad=='oversize':p['roles']['jp']['context'][1]['chars']=16000
    if bad=='unapproved':p['package']['status']='draft'
    path.write_text(json.dumps(p))
    with pytest.raises(ValueError):dispatch.load_policy(path)

def test_mailbox_packets_publish_complete_and_never_overwrite(tmp_path,monkeypatch):
    destination=tmp_path/'packet.json';raw=b'{"complete":"'+b'x'*64000+b'"}'
    real_link=os.link;seen=[]
    def verify_complete(source,target,**kw):
        assert not destination.exists()
        assert Path(source).read_bytes()==raw
        seen.append(True);return real_link(source,target,**kw)
    monkeypatch.setattr(os,'link',verify_complete)
    dispatch.write_new(destination,raw)
    assert destination.read_bytes()==raw and seen==[True]
    monkeypatch.setattr(os,'link',real_link)
    with pytest.raises(FileExistsError):dispatch.write_new(destination,b'changed')
    assert destination.read_bytes()==raw and not list(tmp_path.glob('.packet-*'))
