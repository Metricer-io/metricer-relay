"""Owner-scoped image requests from validated GaryVee design drafts.

HTTP only records/queues requests and reads sealed results. A separate private
worker calls provider.py; the endpoint never gets credentials or a shell tool.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path

from ..content import GaryDesign
from .render import LAYOUT_ASSETS, rendered_text
from ..handoff import read_packet
from ..registry import _read_confined

TASK_RE=re.compile(r'task_[0-9a-f]{20}')
HASH_RE=re.compile(r'[0-9a-f]{64}')
RELEASE_RE=re.compile(r'metricer-relay-[0-9]{8}-[0-9a-f]{12}')
POLICY_OWNER_UID=0
MAX_IMAGE=16_000_000


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def policy(path: Path, *, allow_expired=False):
    from ..dispatch import _owned_file, _trusted_dirs
    _trusted_dirs(path.parent,POLICY_OWNER_UID)
    raw=_owned_file(path,POLICY_OWNER_UID,64_000)
    p=json.loads(raw)
    required={'version','caller','expires_at','model','max_runs_total','max_runs_per_day',
              'endpoint_uid','dispatcher_uid','asset_registry','asset_registry_sha256','asset_ids',
              'queue_dir','result_dir','state_dir','provider_sha256','renderer_sha256'}
    # release_id is optional: the deployment records which reviewed release the pins belong to.
    if not isinstance(p,dict) or not required<=set(p)<=required|{'release_id'} or type(p['version']) is not int or p['version'] not in (1,2):
        raise ValueError('invalid image policy')
    if 'release_id' in p and not (isinstance(p['release_id'],str) and RELEASE_RE.fullmatch(p['release_id'])):
        raise ValueError('invalid image policy release id')
    if not re.fullmatch(r'oauth:[A-Za-z0-9._-]{8,128}',p['caller']) or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}',p['model']):
        raise ValueError('image policy must pin an OAuth caller and model')
    for k in ('endpoint_uid','dispatcher_uid'):
        if isinstance(p[k],bool) or not isinstance(p[k],int) or p[k]<=0:
            raise ValueError('invalid image policy bound')
    if p['endpoint_uid']==p['dispatcher_uid']:
        raise ValueError('invalid image worker identity')
    from ..usage_policy import validate_usage
    validate_usage(p, legacy_ceiling=30, allow_expired=allow_expired)
    for k in ('asset_registry','queue_dir','result_dir','state_dir'):
        if not isinstance(p[k],str) or not Path(p[k]).is_absolute():
            raise ValueError('image storage paths must be absolute root-policy values')
    if not isinstance(p['asset_ids'],list) or not p['asset_ids'] or any(not isinstance(a,str) or not a.startswith('asset.') for a in p['asset_ids']):
        raise ValueError('missing reviewed image asset catalog')
    for k in ('asset_registry_sha256','provider_sha256','renderer_sha256'):
        if not isinstance(p[k],str) or not HASH_RE.fullmatch(p[k]):raise ValueError('invalid image policy hash')
    return p,digest(raw)


def image_uri(image_id: str, part: str = 'image.png') -> str:
    """MCP resource URI: an owner-checked name, never a filesystem path, public link or credential."""
    return f'relay://images/{image_id}/{part}'


def write_new(path: Path, raw: bytes):
    from ..dispatch import write_new as write
    write(path,raw)


class ImageJobs:
    def __init__(self,source_service,policy_path: Path):
        self.source=source_service
        self.policy_path=policy_path
        self.db=source_service.cfg.data_dir/'image-jobs.sqlite3'
        with self.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS image_jobs (id TEXT PRIMARY KEY, caller TEXT NOT NULL, request_key TEXT NOT NULL, input_hash TEXT NOT NULL, manifest_hash TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL, request_sha256 TEXT, UNIQUE(caller,request_key))')

    def connect(self):
        c=sqlite3.connect(self.db);c.row_factory=sqlite3.Row;return c

    def owned(self,image_id,caller):
        if not isinstance(image_id,str) or not TASK_RE.fullmatch(image_id):raise ValueError('unknown image request for this caller')
        with self.connect() as c:r=c.execute('SELECT * FROM image_jobs WHERE id=? AND caller=?',(image_id,caller)).fetchone()
        if r is None:raise ValueError('unknown image request for this caller')
        return dict(r)

    def source_draft(self,job_id,caller):
        j=self.source._job(job_id,caller)
        t=self.source._task(j['task_id'],caller)
        if j['state']!='succeeded' or t['role_id']!='garyvee' or t['output_contract']!='gary_design_brief_v1':
            raise ValueError('an owned, successful GaryVee design-brief job is required')
        chunks=[];offset=0;expected=None
        while True:
            page=self.source.get_full_draft(job_id,caller,offset)
            if expected and page['sha256']!=expected:raise ValueError('design changed during image preparation')
            expected=page['sha256'];chunks.append(page['content'])
            if page['next_offset'] is None:break
            offset=page['next_offset']
        raw=''.join(chunks).encode()
        if digest(raw)!=expected:raise ValueError('design draft hash did not match')
        design=GaryDesign.model_validate_json(raw)
        if design.status!='draft':raise ValueError('the design brief is blocked, not usable image copy')
        return design,expected

    def submit(self,*,caller,design_job_id,slide_index,idempotency_key,relay_opt_in):
        if relay_opt_in is not True:raise ValueError('relay_opt_in must be true for an image request')
        p,ph=policy(self.policy_path)
        if caller!=p['caller']:raise ValueError('image generation is not enabled for this caller')
        if not isinstance(idempotency_key,str) or not re.fullmatch(r'[A-Za-z0-9._:-]{8,128}',idempotency_key):raise ValueError('invalid image idempotency key')
        if isinstance(slide_index,bool) or not isinstance(slide_index,int) or not 0<=slide_index<10:raise ValueError('slide_index must be zero based, 0-9')
        design,dh=self.source_draft(design_job_id,caller)
        if slide_index>=len(design.slides):raise ValueError('slide_index exceeds the design brief')
        slide=design.slides[slide_index].model_dump()
        if slide.get('visual') is None:slide.pop('visual',None)  # Historical manifests retain their shape.
        if slide.get('layout','p3-header')=='p3-header':
            # Keep the original request shape so existing briefs freeze the same manifest as before.
            slide.pop('layout',None);slide.pop('diagram',None)
            missing=set(slide['required_asset_ids'])-set(p['asset_ids'])
        else:
            missing=(set(slide['required_asset_ids'])|set(LAYOUT_ASSETS[slide['layout']]))-set(p['asset_ids'])
        if missing:raise ValueError('required original assets are unavailable: '+','.join(sorted(missing)))
        payload={'caller':caller,'design_job_id':design_job_id,'design_sha256':dh,'slide_index':slide_index,
                 'slide':slide,'policy_sha256':ph,'model':p['model']}
        ih=digest(canonical(payload))
        with self.connect() as c:
            old=c.execute('SELECT * FROM image_jobs WHERE caller=? AND request_key=?',(caller,idempotency_key)).fetchone()
            if old:
                if old['input_hash']!=ih:raise ValueError('image idempotency key already used for a different request')
                return self.preview(dict(old))
            iid='task_'+uuid.uuid4().hex[:20]
            body={**payload,'image_id':iid};mh=digest(canonical(body))
            c.execute('INSERT INTO image_jobs VALUES (?,?,?,?,?,?,?,?)',(iid,caller,idempotency_key,ih,mh,json.dumps(body),'prepared',None))
            row=dict(c.execute('SELECT * FROM image_jobs WHERE id=?',(iid,)).fetchone())
        return self.preview(row)

    @staticmethod
    def preview(row):
        b=json.loads(row['body'])
        return {'image_id':row['id'],'state':row['state'],'manifest_hash':row['manifest_hash'],
                'selected_text':rendered_text(b['slide']),'slide_index':b['slide_index'],
                'model':None if b['slide'].get('layout','p3-header')=='p3-header' else b['model'],
                'images':1,'model_invoked':b['slide'].get('layout','p3-header')!='p3-header',
                'execution_mode':'local-compositor' if b['slide'].get('layout','p3-header')=='p3-header' else 'provider-and-compositor',
                'timeout_s':300,'review_status':'draft only; no publishing',
                'next_step':'review the selected copy, then call start_image_request with manifest_hash'}

    def start(self,*,image_id,manifest_hash,caller):
        from ..dispatch import _trusted_dirs
        row=self.owned(image_id,caller);p,ph=policy(self.policy_path);b=json.loads(row['body'])
        if manifest_hash!=row['manifest_hash'] or p['caller']!=caller or ph!=b['policy_sha256']:
            raise ValueError('image manifest/policy changed; prepare a new request')
        _,current=self.source_draft(b['design_job_id'],caller)
        if current!=b['design_sha256']:raise ValueError('source design changed; not queued')
        if row['state']!='prepared':raise ValueError('image request already started; never retried')
        request={**b,'manifest_hash':manifest_hash,'created_at':time.time()};raw=canonical(request)
        with self.connect() as c:
            if c.execute('UPDATE image_jobs SET state=?,request_sha256=? WHERE id=? AND caller=? AND state=?',('queued',digest(raw),image_id,caller,'prepared')).rowcount!=1:
                raise ValueError('image request already started')
        queue=Path(p['queue_dir']);_trusted_dirs(queue,p['endpoint_uid'])
        try:write_new(queue/(image_id+'.json'),raw)
        except Exception:
            with self.connect() as c:c.execute('UPDATE image_jobs SET state=? WHERE id=?',('failed',image_id))
            raise
        return {'image_id':image_id,'state':'queued','next_step':'get_image_result; never submit a retry automatically'}

    def sealed(self,image_id,caller):
        """The owner's sealed result packet and, when it succeeded, the hash-checked original PNG bytes."""
        row=self.owned(image_id,caller);p,_=policy(self.policy_path,allow_expired=True)
        try:r=read_packet(Path(p['result_dir']),image_id,'result.json',owner=p['dispatcher_uid'])
        except FileNotFoundError:return row,None,None
        b=json.loads(row['body'])
        if (r.get('request_sha256')!=row['request_sha256'] or r.get('manifest_hash')!=row['manifest_hash']
                or r.get('caller')!=caller or r.get('image_id')!=image_id):raise ValueError('image result does not match this request')
        if r.get('state')!='succeeded':return row,r,None
        raw=_read_confined(Path(p['result_dir'])/image_id,'image.png',MAX_IMAGE,'image artifact')
        if digest(raw)!=r.get('image_sha256') or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('image bytes changed after validation; not returned')
        if r.get('selected_text')!=rendered_text(b['slide']):
            raise ValueError('image copy differs from the inspected selection')
        return row,r,raw

    def result(self,*,image_id,caller):
        row,r,raw=self.sealed(image_id,caller)
        if r is None:return {'image_id':image_id,'state':row['state'],'review_status':'pending'},None
        if raw is None:
            with self.connect() as c:c.execute('UPDATE image_jobs SET state=? WHERE id=?',('failed',image_id))
            out={'image_id':image_id,'state':'failed','error':r.get('error','image worker failed'),'review_status':'not generated'}
            if r.get('error_category'):out['error_category']=r['error_category']
            return out,None
        with self.connect() as c:c.execute('UPDATE image_jobs SET state=? WHERE id=?',('succeeded',image_id))
        out={k:r[k] for k in ('image_id','state','image_sha256','width','height','selected_text','model','usage','review_status')}
        if r.get('review_warnings'):out['review_warnings']=r['review_warnings']
        out['full_file']={'tool':'get_image_file','resource_uri':image_uri(image_id),'bytes':len(raw)}
        return out,raw

    def report(self,*,image_id,caller):
        """Render report for the owner's succeeded image. Older results keep only what they recorded."""
        _,r,raw=self.sealed(image_id,caller)
        if raw is None:raise ValueError('no succeeded image for this caller')
        if 'report' not in r:
            return {'report_version':None,'image':{'image_id':image_id,'sha256':r['image_sha256'],'bytes':len(raw)},
                    'note':'this image predates render reports; release identity, per-run fonts and final-pixel '
                           'palette checks were not recorded and are not reconstructed',
                    'composition':r.get('composition')}
        return {**r['report'],'composition':r['composition']}
