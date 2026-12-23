"""Live operation contracts and asynchronous job receipts.

The contract never dispatches a write. It only prevents a model from turning
an explicitly requested tool action into unsupported prose. Monitoring may
use a currently reviewed, uniquely identified read-only status capability.
"""
import hashlib
import json
import re

ACTIVE=frozenset(('queued','pending','running','in_progress','starting','initializing'))
TERMINAL=frozenset(('succeeded','success','failed','error','interrupted','cancelled','canceled','completed','timed_out'))
IDENTITY=re.compile(r'^[A-Za-z0-9_-]{1,128}$')
VERB=re.compile(r'\b(?:invoke|call|run|execute|use|poll|trigger|prepare|check|fetch|read|verify|monitor)\b',re.I)
NEGATION=re.compile(r"\b(?:do not|don't|never|without|avoid)\s+",re.I)
DIRECTED=re.compile(r'\b(?:invoke|call|use|using|via|with)\b[^\n.!?]{0,150}\b(?:MCP|connector|native tool|connected tool|tool)\b',re.I)
MUTATION=re.compile(r'\b(?:create|edit|modify|write|publish|merge|deploy|release|rollback|update|delete|install|submit|send|execute|activate|prepare.*approval)\b',re.I)


def _named(text,name):
    return bool(name and re.search(r'(?<![\w])'+re.escape(name)+r'(?![\w])',text,re.I))


def contract(request,tools,diagnostics=(),connector_names=()):
    """Recognize explicit names from actual catalog, not per-app keyword routes."""
    # Negative instructions are never a reason to call the named tool.
    clauses=[x for x in re.split(r'[.!?;,\n]|\bbut\b|\band\s+(?=(?:do not|never|avoid|don.t)\b)',request,flags=re.I)
             if VERB.search(x) and not NEGATION.search(x)]
    required=[]
    for tool in tools:
        row=tool.tool
        if any(_named(x,row.name) or _named(x,row.alias) for x in clauses):
            required.append({'server':row.server_id,'name':row.name,'alias':row.alias,'risk':tool.grant.risk})
    for diagnostic in diagnostics:
        if diagnostic.name and any(_named(x,diagnostic.name) for x in clauses) and not any(r['name']==diagnostic.name and r['server']==diagnostic.server_id for r in required):
            required.append({'server':diagnostic.server_id,'name':diagnostic.name,'alias':None,'risk':'unavailable'})
    matched={name for name in connector_names if name and any(re.search(r'(?<!\w)'+r'[\s_-]+'.join(map(re.escape,name.split('-')))+r'(?!\w)',clause,re.I) for clause in clauses)}
    servers=sorted({server for name in matched for server in connector_names[name]}) if isinstance(connector_names,dict) else []
    directed=bool(required or matched or any(DIRECTED.search(x) for x in clauses))
    broad_action=bool(directed and (not required and any(MUTATION.search(x) for x in clauses) or matched and any(re.search(r'\b(?:to|and|then)\s+(?:create|edit|modify|write|publish|merge|deploy|release|rollback|update|delete|install|submit|send|execute|activate)\b',x,re.I) for x in clauses)))
    action=any(r['risk']=='approval_required' for r in required) or broad_action
    job_id=re.search(r'\bjob[ _-]+id\s*(?:[:=]\s*)?[`"\']?([A-Za-z0-9_-]{3,128})',request,re.I)
    workspace=re.search(r'\bworkspace_id\s*(?:[:=]\s*)?[`"\']?([A-Za-z0-9_-]{3,128})',request,re.I)
    return {'requires_live':directed,'allows_action':bool(action),'required':required,
        'servers':servers,'broad_action':broad_action,'job_id':job_id.group(1) if job_id else None,'workspace_id':workspace.group(1) if workspace else None}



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
    plan={'requires_live':True,'allows_action':g.grant.risk=='approval_required',
          'required':[{'server':row.server_id,'name':row.name,'alias':row.alias,'risk':g.grant.risk}],
          'servers':[row.server_id],'broad_action':False,
          'workspace_id':args.get('workspace_id') if isinstance(args.get('workspace_id'),str) else None,
          'job_id':args.get('job_id') if isinstance(args.get('job_id'),str) else None}
    return {'status':'ready','name':row.name,'binding':binding,'plan':plan,
            'call':{'id':'exact-1','function':{'name':row.alias,'arguments':args}}}


def single_requested_tool(request,plan,tools):
    """A fallback only for an imperative naming exactly one current native tool.
    Questions, examples, multi-tool contracts and negative requests remain in
    normal model planning. This function resolves identity, never arguments.
    """
    if not re.match(r'^\s*(?:invoke|call|run|execute)\b',request,re.I) or plan.get('broad_action'):
        return None
    required=plan.get('required',[])
    if len(required)!=1 or required[0].get('risk')=='unavailable':return None
    n=required[0]
    # The initial imperative must explicitly name the target before a sentence
    # break; later quoted instructions or examples cannot select another tool.
    first=re.split(r'[.!?;\n]',request,maxsplit=1)[0]
    if not any(_named(first,name) for name in (n.get('name'),n.get('alias'))):return None
    if any(NEGATION.search(c) and any(_named(c,name) for name in (n.get('name'),n.get('alias')))
           for c in re.split(r'[.!?;\n]',request)):
        return None
    candidates=[g for g in tools if (g.tool.server_id,g.tool.name,g.tool.alias)==(n['server'],n['name'],n['alias'])]
    return candidates[0] if len(candidates)==1 else None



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


def status_literal(request,plan,tools):
    """Resolve a named read status with one user-supplied job ID.

    This is not a connector-specific route: only the unique live reviewed
    status schema qualifies. Never infer a job identity from history.
    """
    selected=single_requested_tool(request,plan,tools)
    identity=plan.get('job_id')
    if not selected or not identity or not IDENTITY.fullmatch(identity):return None
    status=monitor_tool(tools,selected.tool.server_id)
    if status is not selected:return None
    return bind_call(selected,{'job_id':identity})


def scoped_tools(plan,tools):
    """Restrict a directed operation to its reviewed connector(s) and risk."""
    servers=set(plan.get('servers',[]))|{r['server'] for r in plan.get('required',[])}
    return tuple(g for g in tools if (not servers or g.tool.server_id in servers)
                 and (plan.get('allows_action') or g.grant.risk=='read'))


def planning_tools(plan,tools,evidence,*,allow_action=False):
    """Repair a scoped current operation; never retry a failed/rejected tool.

    Mutations must be explicitly requested and go through the same exact
    approval gate. A repair cannot repeat an already acknowledged mutation.
    """
    if not plan.get('requires_live') or not (plan.get('servers') or plan.get('required')):return ()
    failed={a.get('tool') for a in evidence.get('external_attempts',[])
            if a.get('status') in ('blocked','error','unacknowledged')}
    attempted={(r.get('server_id'),r.get('tool_name')) for r in evidence.get('tool_receipts',[])
               if r.get('risk')=='approval_required'}
    return tuple(g for g in scoped_tools(plan,tools) if g.tool.name not in failed and
                 (g.grant.risk=='read' or (allow_action and plan.get('allows_action')
                  and (g.tool.server_id,g.tool.name) not in attempted)))


def read_planning_tools(plan,tools,evidence):
    return planning_tools(plan,tools,evidence)


def fresh_status_read(cached,args,granted,tools):
    """New operation IDs may refresh only the unambiguous reviewed job reader.

    A replay of the *same* durable operation is handled before this function.
    Terminal/error receipts and ordinary reads retain deduplication.
    """
    if not granted or monitor_tool(tools,granted.tool.server_id) is not granted:return False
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


def repeat_blocked(evidence,server,fingerprint):
    """Avoid blindly replaying a failed mutation within one run.

    A rejected exact action stays rejected. A known provider failure may be
    reconsidered only after new same-connector acknowledged work or a terminal
    success for a different job; it still needs a fresh exact approval.
    """
    if any(a.get('fingerprint')==fingerprint and a.get('status')=='blocked'
           and 'User rejected this operation' in str(a.get('reason',''))
           for a in evidence.get('external_attempts',[])):
        return True
    failed=False
    failed_jobs=set()
    for r in evidence.get('tool_receipts',[]):
        if r.get('server_id')!=server:continue
        job=job_snapshot(r.get('result'))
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


def failure_details(plan,evidence):
    """Render actual failure/availability, not an unsupported success claim."""
    required={r['name'] for r in plan.get('required',[])}
    lines=[]
    for attempt in evidence.get('external_attempts',[]):
        if required and attempt.get('tool') not in required:continue
        if attempt.get('status') in ('blocked','error','unacknowledged','no_result'):
            reason=provider_error({'error':attempt.get('reason','')})
            if reason:
                lines.append(str(attempt.get('tool','Tool'))+':\n'+'\n'.join('    '+x for x in reason.splitlines()))
    return '\n\n'.join(dict.fromkeys(lines))


def explicit_report(plan,evidence):
    """One exact call concludes from current receipts, including failures.
    No second model turn can reinterpret the call or replay a mutation.
    """
    actual=report(evidence,plan) if not missing(plan,evidence) else ''
    if actual:
        diagnostic=failure_details({},evidence)
        return actual+('\n\nProvider or access diagnostics:\n'+diagnostic if diagnostic else '')
    required=plan.get('required',[])
    for r in evidence.get('tool_receipts',[]):
        if not missing(plan,evidence) and _actual(r) and any(n['name']==r.get('tool_name') and n['server']==r.get('server_id') for n in required):
            # Non-job acknowledgements are not proof of an external effect.
            result=r.get('result',{})
            if r.get('risk')=='approval_required':
                title='Provider acknowledged the exact operation'
            else:title='Provider returned the exact requested result'
            return title+' ['+r['label']+'].\n\nProvider receipt:\n\n'+literal_output(receipt_payload(result))
    reason=failure_details(plan,evidence)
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


def _actual(receipt):
    return (receipt.get('kind')=='mcp' and receipt.get('status') in ('returned','provider_acknowledged')
            and isinstance(receipt.get('label'),str))


def missing(plan,evidence):
    receipts=evidence.get('tool_receipts',[])
    unmet=[]
    for need in plan.get('required',[]):
        def matches(r):
            if not _actual(r) or r.get('server_id')!=need['server'] or r.get('tool_name')!=need['name']:return False
            if need.get('fingerprint') and r.get('fingerprint')!=need['fingerprint']:return False
            job=job_snapshot(r.get('result'))
            if need.get('terminal') and job:
                latest=jobs(evidence).get((need['server'],job['id']),{})
                if latest.get('state') not in ('succeeded','success','completed'):return False
            if plan.get('job_id') and need['risk']=='read' and 'status' in need['name'].lower() and (not job or job['id']!=plan['job_id']):return False
            if plan.get('workspace_id') and job and job.get('workspace')!=plan['workspace_id']:return False
            return True
        if not any(matches(r) for r in receipts):
            unmet.append(need['name'])
    if plan.get('requires_live') and not plan.get('required'):
        scoped=[r for r in receipts if not plan.get('servers') or r.get('server_id') in plan['servers']]
        if not any(_actual(r) or r.get('kind') in ('github','search') and r.get('status')=='returned' for r in scoped):
            unmet.append('current authorized external result')
        elif plan.get('allows_action') and not any(_actual(r) and r.get('risk')=='approval_required' for r in scoped):
            unmet.append('requested native action')
    if plan.get('broad_action') and plan.get('required') and not any(_actual(r) and r.get('risk')=='approval_required' and (not plan.get('servers') or r.get('server_id') in plan['servers']) for r in receipts):
        unmet.append('requested native action')
    return unmet


def jobs(evidence):
    latest={}
    for receipt in evidence.get('tool_receipts',[]):
        if not _actual(receipt):continue
        j=job_snapshot(receipt.get('result'));sid=receipt.get('server_id')
        if j and isinstance(sid,str):
            key=(sid,j['id'])
            old=latest.get(key,{})
            # Provider snapshots are chronological within the recorded run.
            # A stale queued snapshot may not erase a terminal job receipt.
            if old.get('state') in TERMINAL and j['state'] in ACTIVE:continue
            # Read-only operations can also start asynchronous jobs (e.g. CI
            # verification). A status-only observation does not itself submit work.
            submitted=not ('status' in str(receipt.get('tool_name','')).casefold() and receipt.get('risk')=='read')
            latest[key]={**j,'label':receipt['label'],'monitor':bool(old.get('monitor') or submitted or receipt.get('risk')=='approval_required')}
    return latest


def monitor_tool(tools,server):
    matches=[]
    for granted in tools:
        row=granted.tool;schema=row.input_schema
        props=schema.get('properties',{})
        if (row.server_id==server and granted.grant.risk=='read' and 'status' in row.name.casefold()
                and schema.get('type')=='object' and schema.get('required')==['job_id']
                and set(props)=={'job_id'} and props['job_id'].get('type')=='string'):
            matches.append(granted)
    return matches[0] if len(matches)==1 else None


def wants_monitor(request,job,explicit=False):
    if re.search(r"\b(?:do not wait|don't wait|return immediately|do not poll|don't poll|no polling)\b",request,re.I):
        return False
    return bool(job.get('monitor') or explicit or re.search(r'\b(?:poll|monitor|wait)\b[^.!?]{0,100}\b(?:terminal|completion|finish|complete)\b',request,re.I))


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

def active_jobs(plan,evidence):
    return [j for (sid,jid),j in jobs(evidence).items()
            if j['state'] in ACTIVE and (not plan.get('servers') or sid in plan['servers'])
            and (not plan.get('job_id') or jid==plan['job_id'])
            and (not plan.get('workspace_id') or j.get('workspace')==plan['workspace_id'])]


def exact_report(plan,evidence):
    if not plan or plan.get('broad_action') or not plan.get('required') or missing(plan,evidence):return ''
    for need in plan['required']:
        if not any(_actual(r) and r.get('server_id')==need['server'] and r.get('tool_name')==need['name'] and job_snapshot(r.get('result')) for r in evidence.get('tool_receipts',[])):
            return ''
    return report(evidence,plan)
