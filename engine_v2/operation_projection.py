"""Backend-owned action outcomes, derived from the current durable run.

Approval, dispatch acknowledgement, and independent verification are distinct.
This presentation port cannot dispatch, authorize, or retry an operation.
Raw arguments, binary blocks, structured payloads and provider URLs are not
copied into the report. Full results remain subject to normal source access.
"""
import hashlib
import json
import re

import agent_ledger
import answer_grounding
from . import approval_store, operations
from .catalog import canonical_digest, model_alias


_STATUS = {
    'pending': 'Awaiting approval; no dispatch recorded.',
    'approved': 'Approved; no dispatch recorded.',
    'rejected': 'Approval declined; no dispatch recorded.',
    'unknown': 'Outcome unknown; do not automatically retry.',
    'unverified': 'Operation outcome could not be reconciled with the durable approval and dispatch records.',
    'provider_error': 'Provider returned an error; external effect not independently verified.',
    'acknowledged': 'Provider acknowledged the request; external effect not independently verified.',
}
_KEYS = {'operation_id','tool_name','status','receipt_sha256','source_label','source_sha256','job'}
_DIGEST = re.compile(r'^[0-9a-f]{64}$')
_LABEL = re.compile(r'^M[1-9][0-9]*$')
_SAFE_TOOL = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')
_PLAIN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 .,!?:_-]{0,239}$')
_SECRET = re.compile(r'(?i)(password|passwd|secret|token|authorization|credential|api[_ -]?key|'
                     r'private[_ -]?key|bearer|gh[pousr]_|github_pat_|sk-|akia|'
                     r'\b[0-9a-f]{32,}\b|\b[a-z0-9_+/-]{40,}\b)')


def _digest_text(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _raw(row):
    try:
        value=json.loads(row['result_json']) if row and row['result_json'] else None
        return value if isinstance(value,dict) else None
    except (ValueError,TypeError):
        return None


def _matches(approval,ledger,raw):
    if not ledger or ledger['state']!='completed' or not raw:return False
    try:
        args=approval['arguments']
        binding={k:approval[k] for k in ('server_id','tool_name',*operations.READ_BINDING)}
        payload={'name':model_alias(binding['server_id'],binding['tool_name']),
                 'binding':binding,'arguments':args}
        if raw.get('provider_review'):payload['provider_review']=raw['provider_review']
        immutable={k:approval[k] for k in ('run_id','project_id','operation_id',
                      'server_id','tool_name','schema_digest','grant_revision','connector_revision','arguments')}
        return (raw.get('kind')=='mcp' and raw.get('risk')=='approval_required'
            and all(raw.get(k)==v for k,v in binding.items())
            and approval['digest']==canonical_digest(immutable)
            and approval['arguments_digest']==canonical_digest(args)
            and ledger['payload_sha256']==agent_ledger.payload_digest(payload)
            and raw.get('fingerprint')==operations.call_fingerprint(
                binding['server_id'],binding['tool_name'],args)
            and canonical_digest(raw.get('result'))==canonical_digest(approval['result'])
            and isinstance(raw.get('result'),dict)
            and type(raw['result'].get('isError')) is bool
            and isinstance(raw['result'].get('content'),list))
    except (KeyError,TypeError,ValueError,OverflowError,RecursionError,UnicodeError):
        return False


def _source(approval,raw,evidence):
    """A state source must match the exact immutable operation, not just its name."""
    expected=canonical_digest(raw)
    for entry in evidence.get('tool_receipts',[]):
        if (not isinstance(entry,dict) or entry.get('operation_id')!=approval['operation_id']
                or entry.get('status')!='provider_acknowledged'):continue
        try:
            if canonical_digest({k:entry[k] for k in raw})!=expected:continue
        except (KeyError,ValueError,TypeError,UnicodeError):continue
        label=entry.get('label')
        if not isinstance(label,str) or not _LABEL.fullmatch(label):continue
        sources=[s for s in evidence.get('sources',[]) if s.get('label')==label]
        if len(sources)!=1:continue
        source=sources[0]
        if source.get('kind')!='mcp' or source.get('name')!=approval['tool_name']:continue
        # Runtime's text view intentionally excludes binary/transport details.
        # Compare the exact human-readable view to the durable provider result.
        expected_views=answer_grounding.source_views([{**source,
                           'text':json.dumps(raw['result'],ensure_ascii=False,allow_nan=False)}])
        observed_views=answer_grounding.source_views([source])
        if expected_views and observed_views and expected_views==observed_views:
            return label,_digest_text(source['text'])
    return None,None


def _job(approval,raw,ledger,approval_map=None):
    # Only a recognized actual job acknowledgement and backend-enqueued,
    # exact reviewed monitor reads for that same connector/job identity
    # can update the reported job state. This is not independent effect proof.
    initial=operations.receipt_job(raw)
    if not initial:return None
    job_id=initial['id'];state=initial['state'];identity=initial.get('export_identity');hashes=[canonical_digest(raw)]
    after_dispatch=False
    for op,entry in ledger.items():
        if op==approval['operation_id']:
            after_dispatch=True;continue
        if not after_dispatch or entry['state']!='completed':continue
        value=_raw(entry)
        if not value or value.get('kind')!='mcp' or value.get('server_id')!=approval['server_id']:continue
        typed=bool(initial.get('provider_policy'))
        if typed:
            projected=operations.receipt_job(value)
            if not projected or projected.get('provider_policy')!=initial['provider_policy'] or projected['id']!=job_id:continue
            if projected.get('provider_role')=='submit':
                state='conflicting';hashes=[hashes[-1],canonical_digest(value)];continue
            if value.get('risk')=='approval_required':
                a=(approval_map or {}).get(op)
                if not a or a['state']!='completed' or not _matches(a,entry,value) or a['arguments']!={'id':job_id}:continue
            elif value.get('risk')!='read':continue
        elif value.get('risk')!='read' or value.get('monitor_job_id')!=job_id:continue
        try:
            args={'id':job_id} if initial.get('provider_policy') else {'job_id':job_id}
            binding={k:value[k] for k in ('server_id','tool_name',*operations.READ_BINDING)}
            payload={'name':model_alias(binding['server_id'],binding['tool_name']),
                     'binding':binding,'arguments':args}
            if value.get('provider_review'):payload['provider_review']=value['provider_review']
            if (agent_ledger.payload_digest(payload)!=entry['payload_sha256'] or
                    operations.call_fingerprint(binding['server_id'],binding['tool_name'],args)!=value.get('fingerprint')):
                continue
            result=value['result']
            if (not isinstance(result,dict) or result.get('isError') is not False
                    or not isinstance(result.get('content'),list)):continue
            job=operations.receipt_job(value)
            if initial.get('provider_policy') and (not job or job.get('provider_policy')!=initial['provider_policy'] or job.get('provider_role')!='status'):continue
            if not job or job['id']!=job_id:continue
            observed=job['state']
            if state=='conflicting':continue
            if state in operations.TERMINAL and observed in operations.ACTIVE and not typed:continue
            if state in operations.TERMINAL and (observed in operations.TERMINAL or typed) and (observed!=state or (typed and identity!=job.get('export_identity'))):
                state='conflicting';hashes=[hashes[-1],canonical_digest(value)]
            else:
                state=observed;identity=job.get('export_identity');hashes=[canonical_digest(value)]
        except (KeyError,TypeError,ValueError,UnicodeError,OverflowError,RecursionError):
            continue
    return {'id':job_id,'state':state,'receipt_hashes':hashes}


def collect(conn,run_id,project_id,evidence):
    """Read scoped final approval and dispatch records in the caller's transaction."""
    if not conn.execute('SELECT 1 FROM analysis_runs WHERE id=? AND project_id=?',
                        (run_id,project_id)).fetchone():
        return []
    # Older test/storage snapshots without an approval table may contain
    # historical reads. An orphan write receipt remains explicitly unverified.
    has_table=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='engine_v2_approvals'").fetchone()
    approvals=approval_store.list_for_project(conn,project_id,run_id) if has_table else []
    # Do not pull large ordinary read/artifact bodies into the presentation
    # port. Include exact approval records (even incomplete/malformed ones),
    # orphan write receipts, and backend-bound job-monitor receipts only.
    admitted="CASE WHEN json_valid(result_json) THEN (json_extract(result_json,'$.risk')='approval_required' OR json_extract(result_json,'$.monitor_job_id') IS NOT NULL OR json_extract(result_json,'$.provider_job') IS NOT NULL) ELSE 0 END"
    parameters=[run_id]
    if has_table:
        admitted+=" OR operation IN (SELECT operation_id FROM engine_v2_approvals WHERE run_id=? AND project_id=?)"
        parameters.extend((run_id,project_id))
    ledger={r['operation']:r for r in conn.execute(
        'SELECT operation,state,payload_sha256,result_json FROM tool_operations WHERE run_id=? AND ('+
        admitted+') ORDER BY created,operation',parameters)}
    rows=[];seen=set()
    for approval in approvals:
        op=approval['operation_id'];seen.add(op);entry=ledger.get(op);raw=_raw(entry)
        state=approval['state'];label=source_hash=receipt_hash=job=None
        if state in ('unknown','in_flight'):
            status='unknown'
        elif state in ('pending','approved','rejected'):
            status=state if entry is None else 'unverified'
        elif state=='completed' and _matches(approval,entry,raw):
            receipt_hash=canonical_digest(raw)
            if raw['result']['isError'] or raw['result'].get('error'):
                status='provider_error'
            else:
                status='acknowledged';label,source_hash=_source(approval,raw,evidence)
                job=_job(approval,raw,ledger,{a['operation_id']:a for a in approvals})
        else:status='unverified'
        rows.append({'operation_id':op,'tool_name':approval['tool_name'],'status':status,
                     'receipt_sha256':receipt_hash,'source_label':label,'source_sha256':source_hash,'job':job})
    for op,entry in ledger.items():
        if op in seen:continue
        raw=_raw(entry)
        if raw and raw.get('kind')=='mcp' and raw.get('risk')=='approval_required':
            rows.append({'operation_id':op,'tool_name':str(raw.get('tool_name','')),
                         'status':'unverified','receipt_sha256':None,
                         'source_label':None,'source_sha256':None,'job':None})
    return rows


def _preview(source):
    """Only a bounded plain-text value from an already accessible source.

    Complex/long, link-like and credential-like outputs stay in source detail;
    no arbitrary provider instructions or secret-bearing structured data are
    added to the generated answer. This is conservative, not a secret detector.
    """
    try:
        body=json.loads(source['text']);blocks=body['content']
        if body['isError'] is not False or body.get('error') or body.get('structuredContent') not in (None,{},[],''):
            return None
        if not isinstance(blocks,list) or len(blocks)!=1 or blocks[0].get('type')!='text':return None
        value=blocks[0]['text']
        if not isinstance(value,str) or not _PLAIN.fullmatch(value) or _SECRET.search(value):return None
        if answer_grounding.source_views([source])[0]['text']!=value:return None
        return value
    except (TypeError,ValueError,KeyError,AttributeError,IndexError):
        return None


def render(rows,sources):
    """Reconstruct the report and independent source anchors from its manifest."""
    if not isinstance(rows,list) or not rows:raise ValueError('Missing operation outcomes')
    seen=set();lines=['**Operation outcomes (backend receipts)**'];anchors=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)!=_KEYS:raise ValueError('Invalid operation outcome')
        op=row['operation_id'];name=row['tool_name'];status=row['status']
        if (not isinstance(op,str) or not op or len(op)>256 or op in seen or
                not isinstance(name,str) or status not in _STATUS):raise ValueError('Invalid operation identity')
        seen.add(op)
        receipt=row['receipt_sha256'];label=row['source_label'];digest=row['source_sha256']
        if status in ('acknowledged','provider_error'):
            if not isinstance(receipt,str) or not _DIGEST.fullmatch(receipt):raise ValueError('Missing receipt binding')
        elif receipt is not None:raise ValueError('Unverified operation cannot carry an acknowledged receipt')
        display=name if _SAFE_TOOL.fullmatch(name) else 'Reviewed operation'
        line=f'- {display}: '+_STATUS[status]
        if label is not None:
            if (status!='acknowledged' or not isinstance(label,str) or not _LABEL.fullmatch(label)
                    or not isinstance(digest,str) or not _DIGEST.fullmatch(digest)):
                raise ValueError('Invalid operation source binding')
            matched=[s for s in sources if s.get('label')==label]
            if len(matched)!=1:raise ValueError('Missing operation source')
            source=matched[0]
            if (source.get('kind')!='mcp' or source.get('name')!=name or
                    not isinstance(source.get('text'),str) or _digest_text(source['text'])!=digest):
                raise ValueError('Operation source changed')
            line+=' ['+label+']'
            preview=_preview(source)
            if preview is not None:
                line+=' Returned text: `'+preview+'`.'
                anchors.append({'evidence_id':'OP'+str(len(anchors)+1),'label':label,'field':'text',
                                'quote':preview,'start':0,'end':len(preview)})
            else:line+=' See the source for returned details.'
        else:
            if digest is not None:raise ValueError('Unbound operation source hash')
            if status=='acknowledged':line+=' No linked textual result is available in this response.'
        job=row['job']
        if job is not None:
            if (status!='acknowledged' or not isinstance(job,dict) or set(job)!={'id','state','receipt_hashes'}
                    or not isinstance(job['id'],str) or not operations.IDENTITY.fullmatch(job['id'])
                    or job['state'] not in operations.ACTIVE|operations.TERMINAL|{'conflicting'}
                    or not isinstance(job['receipt_hashes'],list)
                    or len(job['receipt_hashes'])!=(2 if job['state']=='conflicting' else 1)
                    or not all(isinstance(h,str) and _DIGEST.fullmatch(h) for h in job['receipt_hashes'])):
                raise ValueError('Invalid bound job outcome')
            identity=job['id'] if not _SECRET.search(job['id']) else '(see receipt)'
            line+=' Provider job '+identity+': '+job['state']+' (reported status).'
        lines.append(line)
    return '\n'.join(lines),anchors


def verify_report(receipt,sources):
    if (not isinstance(receipt,dict) or set(receipt)!={'rows','rows_sha256','report_sha256'} or
            canonical_digest(receipt['rows'])!=receipt['rows_sha256']):
        raise ValueError('Invalid operation outcome receipt')
    report,anchors=render(receipt['rows'],sources)
    if _digest_text(report)!=receipt['report_sha256']:raise ValueError('Operation report changed')
    return report,anchors


def publish(conn,run_id,project_id,answer,evidence):
    """Append the authoritative action outcome within the final DB transaction.

    The report proves a ledger acknowledgement, not actual external effect.
    Source anchors are independently bound; prior model sections stay intact.
    """
    rows=collect(conn,run_id,project_id,evidence)
    if not rows:return answer,evidence
    report,anchors=render(rows,evidence.get('sources',[]))
    receipt={'rows':rows,'rows_sha256':canonical_digest(rows),'report_sha256':_digest_text(report)}
    # A provider acknowledging a dispatch is not a terminal successful job.
    # Keep the receipt visible when any outcome still needs review.
    review_required=any(row['status']!='acknowledged' or
                        (row.get('job') and row['job']['state'] not in ('completed','success','succeeded'))
                        for row in rows)
    evidence={**evidence,'operation_outcome_receipt':receipt,
              'operation_display':{'report':report,'report_sha256':receipt['report_sha256'],
                                   'review_required':review_required}}
    review=evidence.get('grounding_review',{})
    if review.get('method')=='structured_source_sections' and review.get('sections'):
        evidence['grounding_review']={**review,'operation_outcome_receipt':receipt,
                                       'anchors':[*review.get('anchors',[]),*anchors]}
    return answer+'\n\n'+report,evidence
