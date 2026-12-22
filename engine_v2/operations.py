"""Live operation contracts and asynchronous job receipts.

The contract never dispatches a write. It only prevents a model from turning
an explicitly requested tool action into unsupported prose. Monitoring may
use a currently reviewed, uniquely identified read-only status capability.
"""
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
            job=job_snapshot(r.get('result'))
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
            latest[key]={**j,'label':receipt['label'],'monitor':bool(old.get('monitor') or receipt.get('risk')=='approval_required')}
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
            if not isinstance(out,str):out=json.dumps(out,ensure_ascii=False,sort_keys=True)
            # Indented literal output prevents provider text becoming executable
            # Markdown or citations; source details retain the full receipt.
            lines.append('Provider output:\n'+'\n'.join('    '+x for x in out[:3200].splitlines())+('\n    [truncated; see tool receipt]' if len(out)>3200 else ''))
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

def exact_report(plan,evidence):
    if not plan or plan.get('broad_action') or not plan.get('required') or missing(plan,evidence):return ''
    for need in plan['required']:
        if not any(_actual(r) and r.get('server_id')==need['server'] and r.get('tool_name')==need['name'] and job_snapshot(r.get('result')) for r in evidence.get('tool_receipts',[])):
            return ''
    return report(evidence,plan)
