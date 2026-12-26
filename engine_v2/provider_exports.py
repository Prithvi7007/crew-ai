"""Operator-reviewed job-to-artifact handoff on the existing run ledger.

No model-supplied URL, tool-name heuristic, credentials in records, or implicit
grant. A contract is private configuration scoped to exact live tool reviews.
The first supported wire adapter is id/status + same-origin PPTX result path.
"""
from __future__ import annotations
import asyncio
import base64
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit, unquote, urlunsplit

import agent_ledger
from crew_core.contracts import canonical_digest
from .catalog import model_alias
from . import approval_store, operations

ADAPTER = 'id-status-https-pptx-v1'
MIME = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
KEYS = ('server_id','tool_name','schema_digest','connector_revision','grant_revision','risk')
ID = re.compile(r'task-[A-Za-z0-9_-]{1,150}\Z')
DIGEST = re.compile(r'[a-f0-9]{64}\Z')
STATES = frozenset(('queued','pending','running','in_progress','starting','completed','failed','cancelled','canceled','error'))
MAX_CONFIG = 128 * 1024
MAX_RECEIPT = 256 * 1024
PATH_IDENTITY_RULES = frozenset(('presentation_id_segment','job_id_segment','presentation_id_filename','job_id_filename'))
STATUS_IDENTITY_RULE = 'authenticated_status_path'


def _unique(pairs):
    d = {}
    for k,v in pairs:
        if k in d:raise ValueError('Duplicate JSON key')
        d[k]=v
    return d


def _parse(text):
    if not isinstance(text,str) or len(text.encode()) > MAX_RECEIPT:raise ValueError('Response exceeds adapter limit')
    return json.loads(text,object_pairs_hook=_unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))


def scope_key(scope):
    return {k:getattr(scope,k) for k in ('profile_id','project_id','actor_id')}


def grant_key(g):
    return dict(server_id=g.tool.server_id,tool_name=g.tool.name,schema_digest=g.tool.schema_digest,
                connector_revision=g.connection_revision,grant_revision=g.grant.revision,risk=g.grant.risk)


def raw_key(raw):
    return {k:raw.get(k) for k in KEYS}


def _binding_valid(b):
    return (isinstance(b,dict) and set(b)==set(KEYS)
            and all(isinstance(b[k],str) and 0<len(b[k])<=256 for k in KEYS)
            and DIGEST.fullmatch(b['schema_digest']) and DIGEST.fullmatch(b['connector_revision'])
            and b['risk'] in ('read','approval_required'))


def _ownership_review(p):
    proof=p.get('ownership_proof')
    return (isinstance(proof,dict)
            and set(proof)=={'method','receipt_sha256','service_revision_sha256','owner_namespace_sha256'}
            and proof['method']=='owner_scoped_job_and_export'
            and all(isinstance(proof[k],str) and DIGEST.fullmatch(proof[k]) for k in
                    ('receipt_sha256','service_revision_sha256','owner_namespace_sha256'))
            and isinstance(p.get('path_prefix'),str)
            and proof['owner_namespace_sha256']==hashlib.sha256(p['path_prefix'].encode()).hexdigest())


def _validate_contract(p):
    fields={'adapter','scope','review_revision','endpoint','path_prefix','identity_rule','submit','status'}
    if (not isinstance(p,dict) or set(p) not in (fields,fields|{'ownership_proof'})
            or p['adapter']!=ADAPTER or not isinstance(p['scope'],dict) or set(p['scope'])!={'profile_id','project_id','actor_id'}
            or not all(isinstance(s,str) and 0<len(s)<=256 for s in (*p['scope'].values(),p['review_revision']))):
        raise ValueError('Invalid private provider review')
    u=urlsplit(p['endpoint'])
    if (u.scheme!='https' or not u.hostname or u.netloc!=u.hostname or u.query or u.fragment or not u.path
            or not re.fullmatch(r'[a-z0-9.-]+',u.hostname)):
        raise ValueError('Invalid enrolled HTTPS endpoint')
    prefix=p['path_prefix']
    if not isinstance(prefix,str) or not re.fullmatch(r'/(?:[A-Za-z0-9_-]+/){3,}',prefix):
        raise ValueError('Require a reviewed owner namespace and exact export identity rule')
    rule=p['identity_rule']
    if rule==STATUS_IDENTITY_RULE:
        if not _ownership_review(p):
            raise ValueError('Require explicit owner-scoped status and export proof')
    elif rule not in PATH_IDENTITY_RULES or 'ownership_proof' in p:
        raise ValueError('Invalid export identity rule')
    subs=p['submit'];status=p['status']
    if (not isinstance(subs,list) or not 1<=len(subs)<=8 or not all(_binding_valid(b) for b in [*subs,status])
            or any(b['risk']!='approval_required' for b in subs)
            or any(b['server_id']!=status['server_id'] for b in subs)
            or len({b['tool_name'] for b in [*subs,status]})!=len(subs)+1):
        raise ValueError('Invalid enrolled tool pair')
    return p


def load_contracts(path=None):
    """Only server-owned, private regular files are eligible; no auto discovery."""
    name=path if path is not None else os.getenv('CREW_PROVIDER_EXPORT_CONTRACTS')
    if not name:return ()
    p=Path(name)
    if not p.is_absolute():return ()
    try:
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            st=os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_mode&0o077 or st.st_size>MAX_CONFIG:return ()
            b=f.read(MAX_CONFIG+1)
            if len(b)>MAX_CONFIG:return ()
            data=json.loads(b,object_pairs_hook=_unique)
        if not isinstance(data,dict) or set(data)!={'schema','contracts'} or data['schema']!=1 or not isinstance(data['contracts'],list) or len(data['contracts'])>64:return ()
        policies=tuple(_validate_contract(x) for x in data['contracts'])
        seen=set()
        for p in policies:
            for b in [*p['submit'],p['status']]:
                key=(tuple(sorted(p['scope'].items())),b['server_id'],b['tool_name'])
                if key in seen:return ()
                seen.add(key)
        return policies
    except (OSError,ValueError,TypeError,KeyError,RecursionError,UnicodeError):return ()


def current_contracts(scope,granted,policies=None):
    live=[grant_key(g) for g in granted if g.grant.active and g.grant.project_id==scope.project_id]
    return tuple(p for p in (load_contracts() if policies is None else policies)
        if p['scope']==scope_key(scope) and all(live.count(b)==1 for b in [*p['submit'],p['status']]))


def payload(result):
    if not isinstance(result,dict) or result.get('isError') is not False or result.get('error'):return None
    try:
        structured=result.get('structuredContent')
        blocks=result.get('content')
        if not isinstance(blocks,list):return None
        text=None
        if len(blocks)==1 and isinstance(blocks[0],dict) and blocks[0].get('type')=='text':
            txt=blocks[0].get('text')
            try:text=_parse(txt)
            except (ValueError,TypeError,UnicodeError,RecursionError):
                if isinstance(txt,str) and txt.lstrip().startswith(('{','[')):return None
        if structured is not None and not isinstance(structured,dict):return None
        if isinstance(structured,dict):
            if len(json.dumps(structured,allow_nan=False).encode())>MAX_RECEIPT:return None
            if isinstance(text,dict) and canonical_digest(text)!=canonical_digest(structured):return None
            return structured
        return text if isinstance(text,dict) else None
    except (ValueError,TypeError,RecursionError,UnicodeError):return None


def observation(raw):
    d=payload(raw.get('result'))
    if not d or not isinstance(d.get('id'),str) or not ID.fullmatch(d['id']) or not isinstance(d.get('status'),str) or d['status'] not in STATES:return None
    return d


def reviewed_path(p,d):
    """Strict relative same-origin export route. No arbitrary URL or decoding ambiguity."""
    data=d.get('data')
    if not isinstance(data,dict) or not isinstance(data.get('presentation_id'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,150}',data['presentation_id']):return None
    value=data.get('path')
    if not isinstance(value,str) or len(value)>2048:return None
    try:u=urlsplit(value)
    except ValueError:return None
    host=urlsplit(p['endpoint']).hostname
    if (u.scheme not in ('','https') or u.netloc not in ('',host) or u.query or u.fragment
            or (u.scheme=='https' and u.netloc!=host)
            or not re.fullmatch(r'/[A-Za-z0-9_.%/-]+[.]pptx',u.path)
            or re.search(r'(?i)%2f|%5c|%00|%25',u.path)):return None
    path=unquote(u.path)
    if (not path.startswith(p['path_prefix']) or not path.isascii()
            or any(not k or k in ('.','..') for k in path.split('/')[1:])
            or not re.fullmatch(r'/[A-Za-z0-9_./ -]+[.]pptx',path)):return None
    relative=path.removeprefix(p['path_prefix']).split('/')
    rule=p['identity_rule']
    if rule==STATUS_IDENTITY_RULE:
        # The authenticated status API, not a guessed filename, is the
        # reviewed job-to-path authority. admit() independently verifies the
        # exact approved submission and subsequent matching status receipt.
        return u.path if _ownership_review(p) and isinstance(d.get('id'),str) and ID.fullmatch(d['id']) and all(relative) else None
    if rule not in PATH_IDENTITY_RULES:return None
    identifier=data['presentation_id'] if rule.startswith('presentation_id') else d.get('id')
    if not isinstance(identifier,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,155}',identifier):return None
    if rule.endswith('_segment') and identifier not in relative[:-1]:return None
    if rule.endswith('_filename') and relative[-1].removesuffix('.pptx')!=identifier:return None
    return u.path


def review_marker(policy,binding):
    if binding not in policy['submit'] and binding!=policy['status']:return None
    return {'adapter':ADAPTER,'policy_sha256':canonical_digest(policy),'role':'status' if binding==policy['status'] else 'submit'}


def review_for(policies,binding):
    candidates=[p for p in policies if binding in p['submit'] or binding==p['status']]
    return (candidates[0],review_marker(candidates[0],binding)) if len(candidates)==1 else (None,None)


def _raw(row):
    try:
        if row['state']!='completed':return None
        v=json.loads(row['result_json'])
        return v if isinstance(v,dict) else None
    except (TypeError,ValueError,KeyError):return None


def _proof_checked(conn,scope,run,row,raw,args):
    """Reconstruct actual accepted dispatcher payload and completed approval."""
    b=raw_key(raw)
    if not _binding_valid(b) or raw.get('kind')!='mcp':return False
    if b['risk']=='approval_required':
        a=approval_store.get(conn,run,scope.project_id,row['operation'])
        if not a or a['state']!='completed':return False
        if args is not None and a['arguments']!=args:return False
        args=a['arguments']
        immutable={k:a[k] for k in ('run_id','project_id','operation_id','server_id','tool_name','schema_digest','grant_revision','connector_revision','arguments')}
        if (not all(a[k]==b[k] for k in KEYS if k!='risk')
                or a['digest']!=canonical_digest(immutable) or a['arguments_digest']!=canonical_digest(args)
                or canonical_digest(a['result'])!=canonical_digest(raw['result'])):return False
    elif args is None:return False
    binding={k:b[k] for k in KEYS if k!='risk'}
    expected={'name':model_alias(b['server_id'],b['tool_name']),'binding':binding,'arguments':args}
    if raw.get('provider_review'):expected['provider_review']=raw['provider_review']
    if raw.get('asset_review'):expected['asset_review']=raw['asset_review']
    return (row['payload_sha256']==agent_ledger.payload_digest(expected)
            and raw.get('fingerprint')==operations.call_fingerprint(b['server_id'],b['tool_name'],args))


def _proof(conn,scope,run,row,raw,args):
    try:return _proof_checked(conn,scope,run,row,raw,args)
    except (KeyError,TypeError,ValueError,RecursionError,UnicodeError):return False


def same_run_status_monitor(conn,scope,run_id,granted,server,job,*,policies=None):
    """Propose (never authorize) a same-run enrolled status with its original risk.

    The job ID must come from a completed, exact-approved durable submission.
    A provider review and project grant must both still match. A status-only
    observation, stale checkpoint, or arbitrary model-supplied ID is insufficient.
    """
    try:
        jid=job.get('id');op=job.get('provider_submit_op')
        if (not isinstance(jid,str) or not ID.fullmatch(jid) or not isinstance(op,str) or not op
                or job.get('state') not in operations.ACTIVE or job.get('provider_conflict')):
            return None
        from v1_migrations import accepted_ref
        accepted=accepted_ref(conn,scope,run_id)
        if not accepted or accepted.scope!=scope:return None
        matches=[p for p in current_contracts(scope,granted,policies)
                 if canonical_digest(p)==job.get('provider_policy') and p['status']['server_id']==server
                 and p['status']['risk'] in ('read','approval_required')]
        if len(matches)!=1:return None
        policy=matches[0]
        candidates=[g for g in granted if grant_key(g)==policy['status']]
        if len(candidates)!=1:return None
        from .catalog import schema_validator
        try:
            if not schema_validator(candidates[0].tool.input_schema).is_valid({'id':jid}):return None
        except Exception:return None
        row=conn.execute("SELECT operation,state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND operation=?",
                         (run_id,op)).fetchone()
        raw=_raw(row) if row else None
        if not raw or raw_key(raw) not in policy['submit']:return None
        if raw.get('provider_review')!=review_marker(policy,raw_key(raw)):return None
        snapshot=typed_snapshot(raw)
        if not snapshot or snapshot['id']!=jid or snapshot['provider_role']!='submit' or not _proof(conn,scope,run_id,row,raw,None):
            return None
        return candidates[0]
    except (LookupError,TypeError,ValueError,AttributeError,RecursionError,UnicodeError):
        return None


@dataclass(frozen=True)
class Admission:
    policy: dict
    scope: dict
    run_id: str
    job_id: str
    submit_op: str
    submit_hash: str
    status_op: str
    status_hash: str
    path: str
    presentation_id: str

    def identity(self):
        return {'policy':self.policy,'scope':self.scope,'run_id':self.run_id,'job_id':self.job_id,
                'submit_op':self.submit_op,'submit_hash':self.submit_hash,'status_op':self.status_op,
                'status_hash':self.status_hash,'path':self.path,'presentation_id':self.presentation_id}

    @property
    def claim_op(self):
        return self.op+'-admission'

    @property
    def op(self):
        # One acquisition for a given reviewed job, regardless of repeated status.
        return 'provider-export-'+canonical_digest([self.scope,self.run_id,canonical_digest(self.policy),self.job_id,self.submit_op])


def approval_status_monitor(conn,scope,run_id,granted,server,job,*,policies=None):
    """Compatibility: the original approval-only selector retains its contract."""
    selected=same_run_status_monitor(conn,scope,run_id,granted,server,job,policies=policies)
    return selected if selected and selected.grant.risk=='approval_required' else None


def active_submission(evidence,server,policy_digest):
    """A reviewed in-flight submission is not permission to submit another.
    Return the already admitted provider job, including conflicting observations.
    """
    for (sid,_),job in operations.jobs(evidence).items():
        if (sid==server and job.get('provider_policy')==policy_digest
                and job.get('provider_submit_op')
                and (job.get('state') in operations.ACTIVE or job.get('provider_conflict'))):
            return job
    return None


def admit(conn,scope,run_id,policy):
    """Reconstruct only same accepted run, exact submit + one terminal status."""
    try:_validate_contract(policy)
    except (ValueError,TypeError,KeyError,UnicodeError):return ()
    from v1_migrations import accepted_ref
    accepted=accepted_ref(conn,scope,run_id)
    if not accepted or accepted.scope!=scope or policy['scope']!=scope_key(scope):return ()
    names=[b['tool_name'] for b in [*policy['submit'],policy['status']]]
    predicate=("run_id=? AND state='completed' AND json_valid(result_json) AND json_extract(result_json,'$.kind')='mcp' "
            "AND json_extract(result_json,'$.server_id')=? AND json_extract(result_json,'$.tool_name') IN ("+','.join('?' for _ in names)+")")
    parameters=(run_id,policy['status']['server_id'],*names)
    counts=conn.execute("SELECT count(*),coalesce(sum(length(result_json)),0) FROM tool_operations WHERE "+predicate,parameters).fetchone()
    if counts[0]>1024 or counts[1]>8*1024*1024:return ()
    rows=conn.execute("SELECT operation,state,payload_sha256,result_json FROM tool_operations WHERE "+predicate+" ORDER BY created,operation",parameters).fetchall()
    subs={};statuses={};blocked=set()
    for row in rows:
        raw=_raw(row)
        if not raw or raw.get('kind')!='mcp':continue
        b=raw_key(raw)
        if b not in policy['submit'] and b!=policy['status']:continue
        marker=review_marker(policy,b)
        if raw.get('provider_review')!=marker or not typed_snapshot(raw):continue
        d=observation(raw)
        if not d:continue
        jid=d['id']
        if b in policy['submit']:
            if not _proof(conn,scope,run_id,row,raw,None):continue
            if jid in subs:blocked.add(jid)
            subs[jid]=(row['operation'],canonical_digest(raw))
        elif jid in subs and _proof(conn,scope,run_id,row,raw,{'id':jid}):
            prior=statuses.get(jid)
            if prior and prior[2]['status'] in ('completed','failed','cancelled','canceled','error') and d['status']!=prior[2]['status']:
                blocked.add(jid)
            if prior and prior[2]['status']=='completed' and d['status']=='completed' and (reviewed_path(policy,d)!=reviewed_path(policy,prior[2]) or not isinstance(d.get('data'),dict) or not isinstance(prior[2].get('data'),dict) or d['data'].get('presentation_id')!=prior[2]['data'].get('presentation_id')):
                blocked.add(jid)
            # Once a consistent terminal read is recorded, keep its identity
            # stable across repeated status calls. Conflicts still block admission.
            if prior and prior[2]['status'] in ('completed','failed','cancelled','canceled','error'):continue
            statuses[jid]=(row['operation'],canonical_digest(raw),d)
    out=[]
    for jid,(sop,shash) in subs.items():
        if jid in blocked or jid not in statuses:continue
        top,thash,d=statuses[jid]
        path=reviewed_path(policy,d) if d['status']=='completed' else None
        if path:out.append(Admission(policy,scope.model_dump(mode='json'),run_id,jid,sop,shash,top,thash,path,d['data']['presentation_id']))
    if policy['identity_rule']==STATUS_IDENTITY_RULE:
        # Distinct acknowledged jobs must not claim a shared opaque export or
        # presentation identity. Compare decoded paths to catch URL aliases.
        paths=Counter(unquote(a.path) for a in out)
        presentations=Counter(a.presentation_id for a in out)
        out=[a for a in out if paths[unquote(a.path)]==1 and presentations[a.presentation_id]==1]
    return tuple(out)


async def fetch_bytes(admission,endpoint,token,*,target=None,client_factory=None):
    """No network authority from arbitrary provider text. Exact enrolled origin."""
    import httpx
    import mcp_direct
    from artifact_contract import MAX_BYTES,validate_provider_bytes
    if endpoint!=admission.policy['endpoint'] or not token:raise ValueError('Export connection changed')
    pinned,host=await (target or mcp_direct.target)(endpoint)
    if host!=urlsplit(endpoint).hostname:raise ValueError('Unbound export origin')
    path=admission.path
    if reviewed_path(admission.policy,{'id':admission.job_id,'data':{'path':path,'presentation_id':admission.presentation_id}})!=path:
        raise ValueError('Export path not reviewed')
    url=urlunsplit(('https',urlsplit(pinned).netloc,path,'',''))
    raw=bytearray()
    async with (client_factory or httpx.AsyncClient)(timeout=30,trust_env=False,follow_redirects=False) as client:
        async with client.stream('GET',url,headers={'Host':host,'Authorization':'Bearer '+token,'Accept-Encoding':'identity'},extensions={'sni_hostname':host}) as r:
            if r.status_code!=200 or r.headers.get('content-encoding','identity').lower()!='identity':raise ValueError('Export unavailable')
            async for chunk in r.aiter_bytes():
                raw.extend(chunk)
                if len(raw)>MAX_BYTES:raise ValueError('Export exceeds artifact budget')
    data=bytes(raw)
    if not data or not await validate_provider_bytes('pptx',data,token):raise ValueError('Export PPTX structure invalid')
    return {'name':'presentation.pptx','mime':MIME,'size':len(data),'sha256':hashlib.sha256(data).hexdigest(),
            'data':base64.b64encode(data).decode()}


def claim_receipt(a):
    return {'kind':'provider_export_admission','admission':a.identity()}


def record_admission(conn,a):
    # The committed receipt reserves a read, not a provider mutation. The
    # claim and complete occur atomically, so a crash cannot leave a started
    # read blocking run recovery. The network response is a separate receipt.
    prior=agent_ledger.claim(conn,a.run_id,a.claim_op,{'provider_export_admission':a.identity()})
    if prior is None:
        agent_ledger.complete(conn,a.run_id,a.claim_op,claim_receipt(a));return True
    if prior!=claim_receipt(a):raise ValueError('Export admission changed')
    return False


def record_acquisition(conn,a,artifact):
    prior=agent_ledger.claim(conn,a.run_id,a.op,{'provider_export':a.identity()})
    if prior is None:agent_ledger.complete(conn,a.run_id,a.op,make_receipt(a,artifact))
    return prior is None


def make_receipt(a,artifact=None):
    return {'kind':'provider_artifact','risk':'read','server_id':a.policy['status']['server_id'],
            'tool_name':a.policy['status']['tool_name'],'schema_digest':a.policy['status']['schema_digest'],
            'connector_revision':a.policy['status']['connector_revision'],'grant_revision':a.policy['status']['grant_revision'],
            'admission':a.identity(),'result':{'artifacts':[artifact] if artifact else [{'name':'presentation.pptx','mime':MIME,'unavailable':True}],
                'status':'bytes_verified' if artifact else 'unavailable'}}


def verify_parent(conn,scope,run,raw,operation):
    """Historical custody proof, not current authorization to request bytes."""
    from . import provider_assets
    admission=raw.get('admission') if isinstance(raw,dict) else None
    policy=admission.get('policy') if isinstance(admission,dict) else None
    if isinstance(policy,dict) and policy.get('adapter')==provider_assets.ADAPTER:
        return provider_assets.verify_parent(conn,scope,run,raw,operation)
    try:
        a=raw['admission']
        if (raw.get('kind')!='provider_artifact' or a['scope']!=scope.model_dump(mode='json') or a['run_id']!=run
                or raw_key(raw)!={**a['policy']['status'],'risk':'read'}):
            return False
        policy=_validate_contract(a['policy'])
        if policy['scope']!=scope_key(scope):return False
        # Confirm exact recorded raw parents and complete scope-bound proof.
        # Re-admit against the accepted scope (not against a changed current grant).
        for x in admit(conn,scope,run,policy):
            if x.identity()!=a or x.op!=operation:continue
            row=conn.execute("SELECT state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND operation=?",(run,operation)).fetchone()
            claim=conn.execute("SELECT state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND operation=?",(run,x.claim_op)).fetchone()
            if (row and row['state']=='completed' and claim and claim['state']=='completed'
                    and claim['payload_sha256']==agent_ledger.payload_digest({'provider_export_admission':x.identity()})
                    and json.loads(claim['result_json'])==claim_receipt(x)
                    and row['payload_sha256']==agent_ledger.payload_digest({'provider_export':x.identity()})
                    and canonical_digest(json.loads(row['result_json']))==canonical_digest(raw)):
                return True
        return False
    except (KeyError,TypeError,ValueError,RecursionError,UnicodeError):return False


async def acquire_for_run(ports,validate_scope=None):
    """Acquire only same-run successful exports through a separately claimed read.

    Raw terminal MCP receipt remains unchanged. On failure keep a durable local
    unavailable observation. No re-dispatch of a provider submission or status.
    """
    from contextlib import closing
    import workspace_store
    # Avoid touching the DB or connectors for the normal, unenrolled workflow.
    policies=load_contracts()
    if not policies:return
    def current(c):
        scope=workspace_store.host_v1_scope(c,ports.project,ports.b['USERNAME'])
        return scope,current_contracts(scope,ports.view(c).tools,load_contracts())
    with closing(ports.b['db']()) as c:
        scope,active=current(c)
        admissions=tuple(a for p in active for a in admit(c,scope,ports.run_id,p))
    from artifact_contract import MAX_BYTES
    # A separate, bounded file-acquisition resource budget; not a model round cap.
    deadline=asyncio.get_running_loop().time()+120
    acquired=0
    for a in admissions:
        with closing(ports.b['db']()) as c:
            if c.execute("SELECT 1 FROM tool_operations WHERE run_id=? AND operation=? AND state='completed'",(ports.run_id,a.op)).fetchone():continue
        # Refresh exact wire contracts before the claim, not just cached discovery.
        try:
            await ports.manager.prepare_invoke(a.policy['status']['server_id'],a.policy['status']['tool_name'])
            for binding in a.policy['submit']:
                await ports.manager.prepare_invoke(binding['server_id'],binding['tool_name'])
        except Exception:continue
        with closing(ports.b['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE');ports.assert_worker(c)
            scope,active=current(c)
            if a.policy not in active or a not in admit(c,scope,ports.run_id,a.policy):continue
            if validate_scope:validate_scope(c)
            if not record_admission(c,a):
                # Already acquired, or interrupted before bytes committed. Do
                # not repeat an external request on resume; publish unavailable
                # only when no immutable result exists.
                record_acquisition(c,a,None)
                continue
        try:
            if getattr(ports,'lease',None):ports.lease.park()
            remaining=deadline-asyncio.get_running_loop().time()
            if remaining<=0 or acquired>=2*MAX_BYTES:raise ValueError('Export acquisition budget elapsed')
            async with asyncio.timeout(min(45,remaining)):
                artifact=await ports.manager.fetch_reviewed_export(a)
            if artifact['size']+acquired>2*MAX_BYTES:raise ValueError('Export acquisition byte budget elapsed')
            acquired+=artifact['size']
        except Exception:
            # A GET failure is not a provider mutation and never becomes a file.
            artifact=None
        with closing(ports.b['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE');ports.assert_worker(c)
            scope,active=current(c)
            if a.policy not in active or a not in admit(c,scope,ports.run_id,a.policy):artifact=None
            if validate_scope:
                try:validate_scope(c)
                except Exception:artifact=None
            record_acquisition(c,a,artifact)


def project_observation(policies,raw,args):
    """Derive a backend-only projection of an explicitly enrolled native receipt."""
    b=raw_key(raw)
    candidates=[p for p in policies if b in p['submit'] or b==p['status']]
    if len(candidates)!=1:return None
    p=candidates[0]
    if raw.get('provider_review')!=review_marker(p,b):return None
    d=observation(raw)
    if not d:return None
    role='status' if b==p['status'] else 'submit'
    if role=='status' and args!={'id':d['id']}:return None
    state=d['status']
    # Even a submission claiming completed is only an acknowledged pending job.
    if role=='submit' and state in ('completed','failed','cancelled','canceled','error'):state='pending'
    identity=export_identity(d) if role=='status' and state=='completed' else None
    return {'adapter':ADAPTER,'policy_sha256':canonical_digest(p),'role':role,'id':d['id'],'state':state,'export_identity':identity}


def export_identity(d):
    data=d.get('data')
    if not isinstance(data,dict):return None
    p=data.get('path');identifier=data.get('presentation_id')
    if not isinstance(p,str) or not isinstance(identifier,str):return None
    return canonical_digest([identifier,p])


def typed_snapshot(raw):
    m=raw.get('provider_job')
    if not isinstance(m,dict) or set(m)!={'adapter','policy_sha256','role','id','state','export_identity'} or m['adapter']!=ADAPTER:return None
    if not isinstance(m['policy_sha256'],str) or not DIGEST.fullmatch(m['policy_sha256']):return None
    if raw.get('provider_review')!={k:m[k] for k in ('adapter','policy_sha256','role')}:return None
    d=observation(raw)
    if not d or m['id']!=d['id'] or m['role'] not in ('submit','status'):return None
    expected=d['status']
    if m['role']=='submit' and expected in ('completed','failed','cancelled','canceled','error'):expected='pending'
    identity=export_identity(d) if m['role']=='status' and expected=='completed' else None
    if m['state']!=expected or m['export_identity']!=identity:return None
    return {'id':m['id'],'state':expected,'provider_policy':m['policy_sha256'],'provider_role':m['role'],'export_identity':identity}
