"""Exact call binding, catalog discovery hints, and actual provider receipts.

Natural language objectives belong to the native model loop.
These helpers never infer obligations or permissions from prose.
"""
import hashlib
import json
import re

ACTIVE=frozenset(('queued','pending','running','in_progress','starting','initializing'))
TERMINAL=frozenset(('succeeded','success','failed','error','interrupted','cancelled','canceled','completed','timed_out'))
IDENTITY=re.compile(r'^[A-Za-z0-9_-]{1,128}$')
READ_BINDING=('schema_digest','connector_revision','grant_revision')

def changed_since_read(evidence, server, fingerprint):
    """Expire a cached read after an acknowledged same-connector change.
    This uses receipts, not the phrasing of the user request.
    """
    found=False
    for row in reversed(evidence.get('tool_receipts',[])):
        if row.get('server_id')!=server:continue
        if row.get('fingerprint')==fingerprint and row.get('risk')=='read':
            return found
        if row.get('status')=='provider_acknowledged':
            found=True
        job=receipt_job(row)
        if row.get('status') in ('returned','provider_acknowledged') and job and job['state'] in TERMINAL:
            found=True
    return False

def _named(text,name):
    return bool(name and re.search(r'(?<![\w])'+re.escape(name)+r'(?![\w])',text,re.I))


def _service_named(text, name):
    # Resolve spelling separators in either direction, rather than guessing
    # a service name from a URL. Match whole labels, not fuzzy substrings.
    parts = re.split(r'[\s_-]+', name.strip())
    return bool(parts and all(parts) and re.search(
        r'(?<!\w)' + r'[\s_-]+'.join(map(re.escape, parts)) + r'(?!\w)', text, re.I))


def catalog_mentions(request,tools,diagnostics=(),connector_names=()):
    """Literal catalog references for discovery only; never classify intent."""
    named=[]
    for g in tools:
        row=g.tool
        if _named(request,row.name) or _named(request,row.alias):
            named.append({'server':row.server_id,'name':row.name,'alias':row.alias,'risk':g.grant.risk})
    for d in diagnostics:
        if d.name and _named(request,d.name) and not any(n['name']==d.name and n['server']==d.server_id for n in named):
            named.append({'server':d.server_id,'name':d.name,'alias':None,'risk':'unavailable'})
    matched={name for name in connector_names if name and _service_named(request,name)}
    servers=sorted({server for name in matched for server in connector_names[name]}) if isinstance(connector_names,dict) else []
    return {'tools':named,'servers':servers,'connector_reference':bool(re.search(r'\b(?:MCP|connector)s?\b',request,re.I))}


def discovery_needed(hints):
    return bool(hints.get('tools') or hints.get('servers') or hints.get('connector_reference'))


# A deliberately narrow, documented exact-call form. The current user message
# (never recalled text, connector descriptions, tool output, or model prose)
# must consist of a single imperative and an explicit JSON object. No guessing
# arguments, concatenated calls, executable strings, or implicit defaults.
_EXACT = re.compile(
    r"^\s*(?:invoke|call|run|execute)\s+(?:the\s+)?(?:native\s+)?(?:MCP\s+)?"
    r"(?:tool\s+)?(?P<name>`[A-Za-z0-9_.:-]+`|[A-Za-z0-9_.:-]+)\s*(?:tool\b)?\s*(?:now\s+)?"
    r"(?:with\s+)?(?:exactly\s+)?(?:these\s+)?arguments\s*:\s*(?P<body>[\s\S]*)$",
    re.I,
)


def is_explicit(request):
    return isinstance(request,str) and _EXACT.fullmatch(request) is not None

def _unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError("Duplicate JSON argument key")
        result[key]=value
    return result


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def resolve_explicit(request, tools, diagnostics=()):
    """Resolve one opt-in exact call, without model selection or side effects.

    Returns None for normal conversation/planning, otherwise a terminal
    diagnostic or a fully bound native call for the existing dispatcher.
    """
    match=_EXACT.fullmatch(request)
    if not match:return None
    name=match['name'].strip('`');body=match['body'].strip()
    def block(reason):return {'status':'blocked','name':name,'reason':reason}
    if body.startswith('```'):
        fenced=re.fullmatch(r"```(?:json)?[ \t]*\n([\s\S]*?)\n```\s*",body,re.I)
        if not fenced:return block("Use one JSON object in the exact invocation.")
        body=fenced[1]
    try:
        args=json.loads(body,object_pairs_hook=_unique_object,parse_constant=_reject_constant)
        if type(args) is not dict:raise ValueError("Expected object")
        # Reject overflow to infinity and invalid Unicode before checkpointing.
        json.dumps(args,allow_nan=False,ensure_ascii=False).encode()
    except (ValueError,TypeError,OverflowError,RecursionError,UnicodeError):
        return block("Supply one valid JSON object of exact arguments; duplicate keys, non-finite values and extra text are not allowed.")
    candidates=[g for g in tools if name in (g.tool.name,g.tool.alias)]
    diagnostics=[d for d in diagnostics if name==d.name]
    identities={(g.tool.server_id,g.tool.name) for g in candidates}|{(d.server_id,d.name) for d in diagnostics}
    if len(identities)>1 or len(candidates)>1:
        return block("Multiple connectors expose this tool name. Use its exact connector-qualified tool alias.")
    if not candidates:
        if diagnostics:
            return block("The tool is not currently reviewed or available: "+str(diagnostics[0].reason)+
                         ". Open Tools, sync the connector, and review the current tool schema and permissions.")
        return block("The tool is not available in this project's current reviewed catalog. Check Tools and generation mode.")
    return bind_call(candidates[0],args)


def bind_call(g,args):
    """Validate and bind arguments to one reviewed tool, without dispatch."""
    row=g.tool
    def block(reason):return {'status':'blocked','name':row.name,'reason':reason}
    try:
        from .catalog import schema_validator
        if type(args) is not dict:raise ValueError("Object required")
        json.dumps(args,allow_nan=False,ensure_ascii=False).encode()
        if not schema_validator(row.input_schema).is_valid(args):
            return block("The supplied JSON arguments do not match the reviewed input schema. Open Tools to inspect the exact required arguments.")
    except (ImportError,ValueError,TypeError,RecursionError,UnicodeError,OverflowError):
        return block("The reviewed input schema or supplied arguments could not be validated. Inspect the current tool schema.")
    binding={'server_id':row.server_id,'tool_name':row.name,'schema_digest':row.schema_digest,
             'connector_revision':g.connection_revision,'grant_revision':g.grant.revision}
    return {'status':'ready','name':row.name,'binding':binding,'expects_job_snapshot':is_job_reader(g),
            'call':{'id':'exact-1','function':{'name':row.alias,'arguments':args}}}


def proposal_argument_error(request, names, args):
    """Check an explicitly named JSON constraint before creating an approval.

    This is a narrow syntax contract, not an intent classifier or authority.
    A natural-language proposal may still need user review and must satisfy
    all live grants/schema/approval checks. Never substitute arguments or
    dispatch a call merely because a JSON object appears in the user message.
    Only compare objects explicitly attached to this exact tool name/alias.
    """
    if not isinstance(request,str) or not names:return None
    aliases='|'.join(re.escape(name) for name in names if isinstance(name,str) and name)
    if not aliases:return None
    pattern=re.compile(r"(?<![\w])(?:use|invoke|call|run|execute)\s+(?:the\s+)?"
        r"(?:native\s+)?(?:MCP\s+)?(?:tool\s+)?(?:`(?:"+aliases+r")`|(?:"+aliases+r"))"
        r"\s+(?:tool\s+)?with\s+exactly\s+(?:these\s+)?(?:arguments\s*:\s*)?(?=\{)",re.I)
    decoder=json.JSONDecoder(object_pairs_hook=_unique_object,parse_constant=_reject_constant)
    exact=[]
    for match in pattern.finditer(request):
        try:
            value,end=decoder.raw_decode(request,match.end())
            if type(value) is not dict or request[end:].lstrip().startswith(('{','[')):
                raise ValueError("Ambiguous JSON")
            # JSON identity is type-sensitive (true is not 1).
            exact.append(json.dumps(value,sort_keys=True,separators=(',',':'),
                                    ensure_ascii=False,allow_nan=False).encode())
        except (ValueError,TypeError,OverflowError,RecursionError,UnicodeError):
            return "The current request contains an invalid or ambiguous exact argument object. Clarify the exact arguments before approval."
    if not exact:return None
    if len(set(exact))!=1:
        return "Multiple different exact arguments were supplied for this tool. Clarify which operation should be approved."
    try:
        actual=json.dumps(args,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
    except (ValueError,TypeError,OverflowError,RecursionError,UnicodeError):
        actual=None
    if actual!=exact[0]:
        return "The proposed arguments do not match the exact arguments supplied in the current user request. Recheck them before proposing an approval. No call was made."
    return None


def arguments_explicit(request,args):
    """Conservative provenance check for *model-extracted* argument values.
    Do not fill an omitted optional argument with a model guessed default.
    More complex transformations require the user to supply exact JSON.
    """
    def present(value):
        if isinstance(value,str):
            return value in request if value else ('""' in request or "''" in request)
        if type(value) is dict:return all(present(v) for v in value.values())
        if type(value) is list:return all(present(v) for v in value)
        if value is None or type(value) in (bool,int,float):
            literal=json.dumps(value,allow_nan=False)
            return bool(re.search(r'(?<![\w.])'+re.escape(literal)+r'(?![\w.])',request,re.I))
        return False
    try:return type(args) is dict and present(args)
    except (ValueError,TypeError,RecursionError):return False


def fresh_status_read(cached,args,granted,tools):
    """New operation IDs may refresh only the unambiguous reviewed job reader.

    A replay of the *same* durable operation is handled before this function.
    Terminal/error receipts and ordinary reads retain deduplication.
    """
    if not granted:return False
    if cached.get('provider_job'):
        old=receipt_job(cached)
        from .provider_exports import grant_key
        return bool(old and old.get('provider_role')=='status' and set(args)=={'id'} and old['id']==args['id']
                    and old['state'] in ACTIVE and granted.grant.risk=='read'
                    and all(cached.get(k)==v for k,v in grant_key(granted).items()))
    if monitor_tool(tools,granted.tool.server_id) is not granted:return False
    if set(args)!={'job_id'}:return False
    old=job_snapshot(cached.get('result'))
    return bool(old and old['id']==args['job_id'] and old['state'] in ACTIVE)


def receipt_payload(result):
    """Decode the common MCP JSON text envelope for display, not execution."""
    if not isinstance(result,dict):return result
    if result.get('structuredContent') is not None:return result['structuredContent']
    blocks=result.get('content')
    if isinstance(blocks,list) and len(blocks)==1 and isinstance(blocks[0],dict) and blocks[0].get('type')=='text':
        raw=blocks[0].get('text')
        if isinstance(raw,str):
            try:return json.loads(raw)
            except (ValueError,TypeError):return raw
    return result


def literal_output(value):
    """Use a fence longer than any provider fence; never render provider HTML."""
    if isinstance(value,str):
        try:value=json.loads(value)
        except (ValueError,TypeError):pass
    if isinstance(value,str):raw=value;language='text'
    else:
        try:raw=json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False);language='json'
        except (ValueError,TypeError):raw=str(value);language='text'
    if len(raw)>3200:
        raw=raw[:3200]+'\n[truncated; see tool receipt]';language='text'
    marker='~'*max(3,1+max((len(x) for x in re.findall(r'~+',raw)),default=0))
    return marker+language+'\n'+raw+'\n'+marker


def provider_error(result):
    """Bounded display-only diagnostic; never use provider text to authorize."""
    if not isinstance(result,dict):return ''
    values=[]
    if isinstance(result.get('error'),str):values.append(result['error'])
    for block in result.get('content',[]) if isinstance(result.get('content'),list) else []:
        if isinstance(block,dict) and block.get('type')=='text' and isinstance(block.get('text'),str):
            values.append(block['text'])
    if not values and isinstance(result.get('diagnostic'),str):values.append(result['diagnostic'])
    raw='\n'.join(values)
    # Common credential shapes; retain the provider's non-secret error text.
    raw=re.sub(r"(?i)(bearer\s+|basic\s+|(?:token|password|api[_-]?key|secret)[\s\"']*[:=]\s*[\"']?)[^\s\"',;]+",r"\1[redacted]",raw)
    raw=re.sub(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+","[redacted]",raw)
    raw=re.sub(r"(?<=://)[^/\s@]+:[^/\s@]+@","[redacted]@",raw)
    return ''.join(ch for ch in raw if ch in '\n\t' or ch.isprintable())[:1200]



def call_fingerprint(server,name,args):
    """Stable identity for a reviewed call; never stores argument text in diagnostics."""
    return hashlib.sha256(json.dumps([server,name,args],sort_keys=True,separators=(',',':'),
                                    ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def local_disposition(operation,evidence):
    """Backend identity-bound approval/dispatch events are not provider receipts."""
    op=operation.get('operation_id');fp=operation.get('fingerprint')
    if not op or not fp:return None
    def matches(row):
        return (row.get('operation_id')==op and row.get('fingerprint')==fp
            and row.get('server_id')==operation.get('server')
            and row.get('tool_name')==operation.get('name'))
    for row in reversed(evidence.get('external_attempts',[])):
        if matches(row) and row.get('operation_state'):
            return row['operation_state']
    waiting=evidence.get('operation_waiting') or {}
    if matches(waiting):return waiting.get('operation_state')
    return None


def objective_outcome(operation,evidence):
    """Separate completed conversational response from actual external outcome."""
    local=local_disposition(operation,evidence)
    if local in ('denied','cancelled','unknown'):return local
    complete,job=exact_outcome(operation,evidence)
    if complete:return 'satisfied'
    if (job and job['state'] in ACTIVE) or local=='awaiting_approval':return 'pending'
    return 'unsatisfied'


def repeat_blocked(evidence,server,fingerprint):
    """Avoid blindly replaying a failed mutation within one run.

    A rejected exact action stays rejected. A known provider failure may be
    reconsidered only after new same-connector acknowledged work or a terminal
    success for a different job; it still needs a fresh exact approval.
    """
    if any(a.get('fingerprint')==fingerprint and a.get('status')=='blocked'
           and (a.get('operation_state')=='denied' or 'User rejected this operation' in str(a.get('reason','')))
           for a in evidence.get('external_attempts',[])):
        return True
    failed=False
    failed_jobs=set()
    for r in evidence.get('tool_receipts',[]):
        if r.get('server_id')!=server:continue
        job=receipt_job(r)
        if r.get('fingerprint')==fingerprint:
            if r.get('status')=='error':failed=True
            if job:failed_jobs.add(job['id'])
        if job and job['id'] in failed_jobs and job['state'] in ('failed','error','cancelled','canceled','timed_out','interrupted'):
            failed=True
        elif failed and _actual(r) and r.get('fingerprint')!=fingerprint:
            if job and job['id'] not in failed_jobs and job['state'] in ('succeeded','success'):
                failed=False
            elif not job and r.get('risk')=='approval_required':
                failed=False
    return failed


def failure_details(evidence):
    """Render actual failure/availability, not an unsupported success claim."""
    lines=[]
    for attempt in evidence.get('external_attempts',[]):
        if attempt.get('status') in ('blocked','error','unacknowledged','no_result'):
            reason=provider_error({'error':attempt.get('reason','')})
            if reason:
                lines.append(str(attempt.get('tool','Tool'))+':\n'+'\n'.join('    '+x for x in reason.splitlines()))
    return '\n\n'.join(dict.fromkeys(lines))


def exact_receipt(operation,evidence):
    """Locate this exact dispatch, never a different call of the same tool."""
    return next((r for r in reversed(evidence.get('tool_receipts',[]))
        if _actual(r) and r.get('operation_id')==operation.get('operation_id')
        and operation.get('fingerprint') and r.get('fingerprint')==operation['fingerprint']
        and r.get('server_id')==operation.get('server') and r.get('tool_name')==operation.get('name')),None)


def exact_outcome(operation,evidence):
    receipt=exact_receipt(operation,evidence)
    if not receipt:return False,None
    job=receipt_job(receipt)
    args=operation.get('arguments') or {}
    if (operation.get('expects_job_snapshot') or receipt.get('provider_review')) and not job:return False,None
    if operation.get('provider_review') and receipt.get('provider_review')!=operation['provider_review']:return False,None
    if job:
        requested=args.get('id') if job.get('provider_role')=='status' else args.get('job_id')
        if requested and job['id']!=requested:return False,None
        if args.get('workspace_id') and job.get('workspace')!=args['workspace_id']:return False,None
        latest=jobs(evidence).get((operation['server'],job['id']),job)
        if job.get('provider_policy') and job['provider_policy']!=latest.get('provider_policy'):return False,None
        return latest['state'] in ('succeeded','success','completed'),latest
    return True,None


def explicit_report(operation,evidence):
    """Render only the bound exact receipt and any monitored terminal job."""
    receipt=exact_receipt(operation,evidence)
    complete,job=exact_outcome(operation,evidence)
    if receipt and job:
        answer=report(evidence,{'servers':[operation['server']],'job_id':job['id']})
        diagnostic=failure_details(evidence)
        return answer+('\n\nProvider or access diagnostics:\n'+diagnostic if diagnostic else '')
    if receipt and not complete and (operation.get('expects_job_snapshot') or receipt.get('provider_review')):
        return 'Provider acknowledged the call, but no valid reviewed job completion was verified. No file is implied by this receipt.'
    if receipt and complete:
        title='Provider acknowledged the exact operation' if receipt.get('risk')=='approval_required' else 'Provider returned the exact requested result'
        return title+' ['+receipt['label']+'].\n\nProvider receipt:\n\n'+literal_output(receipt_payload(receipt.get('result',{})))
    reason=failure_details(evidence)
    return ('No verified execution receipt was returned for the exact operation.\n\n'+reason
            if reason else 'No verified execution receipt was returned for the exact operation. It will not be automatically retried.')


def job_snapshot(result):
    if not isinstance(result,dict) or result.get('isError') or result.get('error'):return None
    data=result.get('structuredContent')
    if not isinstance(data,dict):
        blocks=result.get('content')
        if not isinstance(blocks,list) or len(blocks)!=1 or not isinstance(blocks[0],dict) or blocks[0].get('type')!='text':return None
        try:data=json.loads(blocks[0].get('text',''))
        except (ValueError,TypeError):return None
    if not isinstance(data,dict):return None
    identity=data.get('job_id') or data.get('id')
    state=data.get('state')
    if not isinstance(identity,str) or not IDENTITY.fullmatch(identity) or not isinstance(state,str) or state not in ACTIVE|TERMINAL:return None
    if not isinstance(data.get('kind'),str) and 'job_id' not in data:return None
    return {**data,'id':identity,'state':state}


def receipt_job(receipt):
    if not isinstance(receipt,dict):return None
    if 'provider_review' in receipt or 'provider_job' in receipt:
        from .provider_exports import typed_snapshot
        return typed_snapshot(receipt)
    return job_snapshot(receipt.get('result'))


def _actual(receipt):
    return (receipt.get('kind')=='mcp' and receipt.get('status') in ('returned','provider_acknowledged')
            and isinstance(receipt.get('label'),str))


def jobs(evidence):
    latest={}
    for receipt in evidence.get('tool_receipts',[]):
        if not _actual(receipt):continue
        j=receipt_job(receipt);sid=receipt.get('server_id')
        if j and isinstance(sid,str):
            key=(sid,j['id'])
            old=latest.get(key,{})
            # Provider snapshots are chronological within the recorded run.
            # A stale queued snapshot may not erase a terminal job receipt.
            if old.get('state') in TERMINAL and j['state'] in ACTIVE and not j.get('provider_policy'):continue
            # Read-only operations can also start asynchronous jobs (e.g. CI
            # verification). A status-only observation does not itself submit work.
            if j.get('provider_policy'):
                # No policy mixing or terminal contradiction may become success.
                if old and old.get('provider_policy')!=j['provider_policy']:
                    latest[key]={**j,'state':'error','monitor':False,'provider_conflict':True};continue
                submitted=j.get('provider_role')=='submit'
                if (old.get('provider_conflict') or (submitted and old.get('provider_submit_op'))
                        or (old.get('state') in TERMINAL and (old['state']!=j['state'] or old.get('export_identity')!=j.get('export_identity')))):
                    latest[key]={**old,'state':'error','monitor':False,'provider_conflict':True};continue
                latest[key]={**j,'label':receipt['label'],'monitor':bool(old.get('monitor') or submitted),
                    'provider_submit_op':receipt.get('operation_id') if submitted else old.get('provider_submit_op')}
            else:
                if old.get('provider_policy'):
                    latest[key]={**old,'state':'error','monitor':False,'provider_conflict':True};continue
                submitted=not ('status' in str(receipt.get('tool_name','')).casefold() and receipt.get('risk')=='read')
                latest[key]={**j,'label':receipt['label'],'monitor':bool(old.get('monitor') or submitted or receipt.get('risk')=='approval_required')}
    return latest


def is_job_reader(granted):
    row=granted.tool;schema=row.input_schema
    props=schema.get('properties',{})
    return (granted.grant.risk=='read' and 'status' in row.name.casefold()
            and schema.get('type')=='object' and schema.get('required')==['job_id']
            and set(props)=={'job_id'} and props['job_id'].get('type')=='string')


def monitor_tool(tools,server):
    matches=[g for g in tools if g.tool.server_id==server and is_job_reader(g)]
    return matches[0] if len(matches)==1 else None


def wants_monitor(job,*,wait_for_jobs=True,explicit=False):
    """Monitoring policy comes from the accepted plan, not keyword intent."""
    return bool(wait_for_jobs and (job.get('monitor') or explicit))


def report(evidence,plan=None):
    """Backend-rendered exact status and provider output; no model inference."""
    lines=[]
    for (server,identity),job in jobs(evidence).items():
        if plan and ((plan.get('servers') and server not in plan['servers']) or (plan.get('job_id') and identity!=plan['job_id']) or (plan.get('workspace_id') and job.get('workspace')!=plan['workspace_id'])):continue
        title=f"Job `{job['id']}`: **{job['state']}** [{job['label']}]"
        if job.get('kind'):title+=f" — {job['kind']}"
        lines.append(title)
        if job.get('workspace'):lines.append('Workspace: '+str(job['workspace']))
        out=job.get('output')
        if out:
            lines.append('Provider output:\n\n'+literal_output(out))
        if job['state'] in ACTIVE:lines.append('No terminal outcome has been verified.')
    return '\n\n'.join(lines)

class InferenceLease:
    """Release the shared inference slot during provider job waits."""
    def __init__(self,lock,entry):
        self.lock=lock;self.entry=entry;self.held=False

    async def acquire(self):
        if not self.held:
            self.entry.update(owns_slot=False,state='queued')
            await self.lock.acquire()
            self.held=True
            self.entry.update(owns_slot=True,state='generating')

    def park(self):
        if self.held:
            self.held=False
            self.lock.release()
        self.entry.update(owns_slot=False,state='monitoring')

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self,*args):
        self.park()
