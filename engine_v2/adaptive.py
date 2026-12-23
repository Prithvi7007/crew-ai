"""Checkpointable, catalog-bound task plans. No connector-specific workflows.

The model proposes goals, reviewed tools and dependencies. This module validates
the proposal and derives progress from this run's real provider receipts, not
model assertions. It does not authorize or perform any operation.
"""
import json
from . import operations

SUCCESS={'succeeded','success','completed'}
READ_BINDING=('schema_digest','connector_revision','grant_revision')


def intent_schema():
    return {'type':'object','properties':{'goals':{'type':'array','items':{'type':'string'}}},
            'required':['goals'],'additionalProperties':False}


def intents(payload):
    if not isinstance(payload,dict) or not isinstance(payload.get('goals'),list):raise ValueError('Invalid goal extraction')
    goals={};seen=set()
    for item in payload['goals']:
        if not isinstance(item,str) or not item.strip():raise ValueError('Invalid goal extraction')
        key=' '.join(item.casefold().split())
        if key in seen:continue
        seen.add(key)
        goals['g'+str(len(goals)+1)]=item.strip()
    return goals



def coverage_schema(goals,servers=()):
    """Independent semantic enumeration anchored to the current user text."""
    row={'type':'object','properties':{'source':{'type':'string','minLength':1},
        'goal_id':{'enum':['',*goals]}},
        'required':['source','goal_id'],'additionalProperties':False}
    return {'type':'object','properties':{
        'objectives':{'type':'array','items':row},
        'answer_requirements':{'type':'array','items':row},
        'scope':{'type':'object','properties':{'servers':{'type':'array','items':{'enum':list(servers)} if servers else {'type':'string'}},
            'read_only':{'type':'boolean'},'wait_for_jobs':{'type':'boolean'}},
            'required':['servers','read_only','wait_for_jobs'],'additionalProperties':False}},
        'required':['objectives','answer_requirements','scope'],'additionalProperties':False}


def reconcile_intent(request,goals,payload):
    """Separate source-grounded answer deliverables from executable objectives.

    Both ledgers are anchored to the current request. An extracted objective
    may be reclassified as synthesis, but never silently disappear. Named
    operations are bound only within the audited executable objectives.
    """
    if not isinstance(payload,dict):raise ValueError('Invalid intent audit')
    rows=payload.get('answer_requirements',[])
    if not isinstance(rows,list):raise ValueError('Invalid answer requirements')
    answer=[];excluded=set();spans=set()
    for row in rows:
        if type(row) is not dict or set(row)!={'source','goal_id'}:
            raise ValueError('Invalid answer requirement')
        source=row['source'];identity=row['goal_id']
        if not isinstance(source,str) or not source.strip() or source not in request or source in spans:
            raise ValueError('Every answer requirement must quote a distinct CURRENT request clause verbatim')
        if not isinstance(identity,str) or identity and (identity not in goals or identity in excluded):
            raise ValueError('Answer requirement must map to a distinct extracted goal or an empty goal ID')
        spans.add(source)
        if identity:excluded.add(identity)
        answer.append(source)
    # Keep original IDs (including gaps); reconcile_coverage assigns fresh
    # IDs to any missing external objective, not to answer-formatting tasks.
    external={k:v for k,v in goals.items() if k not in excluded}
    if any(isinstance(r,dict) and (r.get('source') in spans or r.get('goal_id') in excluded)
           for r in payload.get('objectives',[])):
        raise ValueError('Separate executable objectives and answer deliverables')
    external,ledger=reconcile_coverage(request,external,payload)
    return external,ledger,answer


def requires_synthesis(plan,evidence):
    """Default natural content reads to synthesis, not receipt-only output.

    Exact invocation is handled independently by the runtime. A job or
    requested write needs authoritative receipt reporting; substantive answer
    deliverables may additionally require source-grounded synthesis.
    """
    return bool(plan.get('answer_requirements')) or not (
        any(s.get('risk')=='approval_required' for s in plan.get('steps',[]))
        or operations.jobs(evidence))


def reconcile_coverage(request,goals,payload):
    """Audit the extractor, not just its plan. Bind additions to verbatim text.

    Goal identity is assigned by the backend. The model can recover missing
    objectives only by quoting the current request, never by inventing work.
    An ambiguous/unmatched extraction is retried rather than dispatched.
    """
    rows=payload.get('objectives') if isinstance(payload,dict) else None
    if not isinstance(rows,list):raise ValueError('Invalid independently audited external objectives')
    found={};order=[];used=set();spans=set();next_id=len(goals)+1
    for row in rows:
        if type(row) is not dict or set(row)!={'source','goal_id'}:raise ValueError('Invalid objective coverage member')
        source=row['source'];identity=row['goal_id']
        if not isinstance(source,str) or not source.strip() or source not in request:
            raise ValueError('Every audited objective must quote the CURRENT request verbatim')
        if source in spans:raise ValueError('Duplicate objective source; enumerate distinct requested operations')
        spans.add(source)
        if not isinstance(identity,str) or identity and (identity not in goals or identity in used):
            raise ValueError('Audited objective must map to one distinct existing goal or an empty goal ID')
        if identity:used.add(identity)
        else:
            identity='g'+str(next_id)
            while identity in goals or identity in found:
                next_id+=1;identity='g'+str(next_id)
            next_id+=1
        found[identity]={'goal':goals.get(identity,source.strip()),'source':source}
        order.append((request.index(source),identity))
    if set(goals)!=used:raise ValueError('Account for every extracted objective against its exact current-request clause')
    ledger={identity:found[identity] for _,identity in sorted(order,key=lambda pair:pair[0])}
    return {identity:row['goal'] for identity,row in ledger.items()},ledger


def coverage_missing(plan,states):
    """Receipt completion must include every independently audited goal."""
    if not plan.get('coverage_required'):return []
    ledger=plan.get('objective_coverage')
    if not isinstance(ledger,dict) or not ledger:return ['independent request coverage']
    steps={s['id']:s for s in plan.get('steps',[])}
    return [row['goal'] for identity,row in ledger.items()
            if identity not in steps or steps[identity]['goal']!=row['goal']
            or states.get(identity,{}).get('state')!='complete']


def audited_scope(payload,servers,prior=None,*,research=False):
    """Validate planner-owned selection constraints; never expand live grants."""
    scope=payload.get('scope') or {}
    selected=scope.get('servers',[])
    if not isinstance(selected,list) or any(not isinstance(s,str) or s not in servers for s in selected):
        raise ValueError('Scope must select actual reviewed connector IDs')
    read_only=scope.get('read_only',False)
    wait=scope.get('wait_for_jobs',True)
    if type(read_only) is not bool or type(wait) is not bool:raise ValueError('Invalid planner scope')
    prior=prior or {}
    previous=prior.get('servers',[])
    if previous:
        if selected and not set(selected)<=set(previous):raise ValueError('Do not broaden the accepted connector scope')
        selected=selected or previous
    return {'servers':list(dict.fromkeys(selected)),'read_only':bool(read_only or research or prior.get('read_only')),
            'wait_for_jobs':bool(wait and prior.get('wait_for_jobs',True))}


def scoped_tools(scope,tools,*,named_by_goal=None):
    # A specifically requested exact tool may need approval even when the
    # requested effect is read-only (e.g. a read command through a command
    # broker). This is not authorization; the exact approval gate still runs.
    explicit={(n['server'],n['name']) for names in (named_by_goal or {}).values()
              for n in names if n['risk']=='approval_required'}
    return tuple(g for g in tools if (not scope.get('servers') or g.tool.server_id in scope['servers'])
                 and (not scope.get('read_only') or g.grant.risk=='read' or
                      (g.tool.server_id,g.tool.name) in explicit))


def named_objectives(coverage,tools,diagnostics=(),scope=None):
    """Bind explicit names within executable spans, not every name in chat."""
    out={}
    for identity,row in coverage.items():
        hints=operations.catalog_mentions(row['source'],tools,diagnostics)
        import re
        source=row['source']
        def identity_reference(n):
            # Common words in descriptions are not literal tool IDs. Qualified
            # names, punctuation-bearing identifiers, quoted names or explicit
            # "tool NAME" syntax are unambiguous catalog references.
            return any(name and operations._named(source,name) and (re.search(r'[_:.\-]',name) or
                re.search(r'(?i)(?:`'+re.escape(name)+r'`|\btool\s+'+re.escape(name)+
                          r'\b|\b'+re.escape(name)+r'\s+tool\b)',source))
                for name in (n.get('name'),n.get('alias')))
        matches=[n for n in hints['tools'] if identity_reference(n)]
        allowed=(scope or {}).get('servers',[])
        if allowed:
            in_scope=[n for n in matches if n['server'] in allowed]
            if in_scope:matches=in_scope
        qualified=[n for n in matches if n.get('alias') and operations._named(row['source'],n['alias'])]
        if qualified:matches=qualified
        if matches:out[identity]=matches
    return out


def plan_schema(aliases,goals):
    """Backend-assigned keys make omissions/extra IDs structurally invalid."""
    properties={}
    for identity in goals:
        properties[identity]={'type':'object','properties':{
            'alias':{'enum':['',*aliases]},'arguments':{'type':['object','null']},
            'depends_on':{'type':'array','items':{'enum':list(goals)}}},
            'required':['alias','arguments','depends_on'],'additionalProperties':False}
    return {'type':'object','properties':{'steps':{'type':'object','properties':properties,
                'required':list(goals),'additionalProperties':False}},
            'required':['steps'],'additionalProperties':False}


def plan_rows(proposal,goals):
    """Convert the exact keyed structured response into checkpointable rows."""
    if not isinstance(proposal,dict) or set(proposal)!={'steps'} or not isinstance(proposal['steps'],dict):
        raise ValueError('Plan must be keyed by the supplied goal IDs')
    steps=proposal['steps']
    if set(steps)!=set(goals):raise ValueError('Plan must include each goal ID exactly once')
    rows=[]
    for identity,goal in goals.items():
        row=steps[identity]
        if not isinstance(row,dict) or set(row)!={'alias','arguments','depends_on'}:
            raise ValueError('Invalid keyed plan member')
        rows.append({'id':identity,'goal':goal,**row})
    return {'steps':rows}


def literal_arguments(request,selected,named):
    """Pin unambiguous current-user exact JSON in a compound tool request.

    This recognizes argument syntax only, not particular tools or workflows.
    It never guesses omitted values or authorizes a call.
    """
    import re
    scoped={(n['server'],n['name']) for n in named}
    out={}
    decoder=json.JSONDecoder(object_pairs_hook=operations._unique_object,
                             parse_constant=operations._reject_constant)
    for alias,g in selected.items():
        if (g.tool.server_id,g.tool.name) not in scoped:continue
        matches=[]
        for name in set((g.tool.name,alias)):
            pattern=r'(?<![\w])'+re.escape(name)+r'(?![\w])`?(?:\s+tool)?\s+with\s+exactly\s+(?:(?:these\s+)?arguments\s*:\s*)?(?=\{)'
            for m in re.finditer(pattern,request,re.I):
                try:
                    value,_=decoder.raw_decode(request[m.end():])
                    if type(value) is not dict:raise ValueError('Expected JSON object')
                    json.dumps(value,allow_nan=False,ensure_ascii=False).encode()
                    matches.append(value)
                except (ValueError,TypeError,UnicodeError,RecursionError):
                    raise ValueError('Invalid explicit JSON arguments in compound request') from None
        if len(matches)==1:
            if operations.bind_call(g,matches[0])['status']!='ready':
                raise ValueError('Explicit JSON arguments do not match the reviewed tool schema')
            out[alias]=matches[0]
    return out


def current_arguments(request,selected,named):
    """Bind exact current-user arguments using the reviewed input schemas.

    Explicit JSON takes precedence. For named tools, complete unambiguous
    schema-labeled string arguments are also valid, e.g. "for resource_id X"
    or "for resource ID X". No tool names or field values are hardcoded.
    Incomplete/ambiguous bindings stay with the adaptive model, not a second
    resolver. No mutation is authorized here.
    """
    import re
    out=literal_arguments(request,selected,named)
    scoped={(n['server'],n['name']) for n in named}
    for alias,g in selected.items():
        if alias in out or (g.tool.server_id,g.tool.name) not in scoped:continue
        schema=g.tool.input_schema
        properties=schema.get('properties',{})
        if not properties or not isinstance(properties,dict):continue
        values={}
        for key,prop in properties.items():
            if not isinstance(prop,dict) or prop.get('type')!='string':continue
            parts=re.split(r'[_ -]+',key)
            # "workspace X" and "workspace ID X" label the same schema
            # property when the schema names an identifier.
            label=r'[ _-]+'.join(re.escape(part) for part in parts)
            if len(parts)>1 and parts[-1].casefold()=='id':
                label=r'[ _-]+'.join(re.escape(part) for part in parts[:-1])+r'(?:[ _-]+id)?'
            # Quoted literal values or single identifier-like tokens after a
            # current, explicitly labeled schema field. Do not parse prose
            # after a quoted JSON key or assume unnamed/omitted defaults.
            expression=r'(?<![\w"])'+label+r'''(?![\w"])\s*(?:[:=]\s*|\s+)(?:"([^"\n]+)"|'([^'\n]+)'|([A-Za-z0-9_:@/-]+(?:\.[A-Za-z0-9_:@/-]+)*))'''
            observed=set()
            for match in re.finditer(expression,request,re.I):
                value=next(x for x in match.groups() if x is not None)
                # Unquoted values need a literal-like shape or an explicit
                # assignment separator; ordinary prose remains model input.
                if match.group(3) is not None:
                    if not re.search(r'[0-9_:@/.-]',value):continue
                    tail=request[match.end():]
                    if tail and not re.match(r'(?:[.!?,;\n]|\s*$|\s+(?:with|and|then|for|using|to)\b)',tail,re.I):continue
                observed.add(value)
            if len(observed)>1:
                values={};break
            if observed:values[key]=observed.pop()
        if values and set(values)==set(properties) and operations.bind_call(g,values)['status']=='ready':
            # All declared properties are bound; partial optional or complex
            # arguments remain model-resolved against the reviewed schema.
            out[alias]=values
    return out


def objective_arguments(coverage,catalog,named_by_goal):
    """An audited clause owns its own literal values, including repeated tools."""
    return {identity:current_arguments(coverage[identity]['source'],catalog,names)
            for identity,names in named_by_goal.items()}


def single_mapping(goals,named,catalog,literal):
    """A fully bound single goal is a plan, not a separate execution route."""
    if len(goals)!=1 or len(named)!=1:return None
    n=named[0]
    matches=[a for a,g in catalog.items() if (g.tool.server_id,g.tool.name)==(n['server'],n['name'])]
    if len(matches)!=1 or matches[0] not in literal:return None
    a=matches[0]
    return {'steps':{next(iter(goals)):{'alias':a,'arguments':literal[a],'depends_on':[]}}}


def resolution_schema(aliases):
    return {'type':'object','properties':{'decision':{'enum':['invoke','prerequisite','clarify']},
        'alias':{'enum':['',*aliases]},'arguments':{'type':'object'},'reason':{'type':'string'}},
        'required':['decision','alias','arguments','reason'],'additionalProperties':False}


def bind(step, granted, args):
    """Pin exact validated call identity; live dispatch rechecks authorization."""
    resolved=operations.bind_call(granted,args)
    if resolved['status']!='ready':raise ValueError('Unvalidated planned arguments')
    row=granted.tool
    return {**step,'alias':row.alias,'server':row.server_id,'name':row.name,'risk':granted.grant.risk,
        'schema_digest':row.schema_digest,'connector_revision':granted.connection_revision,
        'grant_revision':granted.grant.revision,'arguments':args,'expects_job_snapshot':resolved['expects_job_snapshot'],
        'fingerprint':operations.call_fingerprint(row.server_id,row.name,args)}


def validate(proposal, catalog, named=(), goals=None, literal=None, *, named_by_goal=None, scope=None):
    """Validate DAG; unresolved arguments/tools remain explicit pending goals."""
    if type(proposal) is not dict or type(proposal.get('steps')) is not list or not proposal['steps']:
        raise ValueError('Empty operation plan')
    literal=literal or {}
    result=[]; ids=set()
    for row in proposal['steps']:
        if (type(row) is not dict or set(row)!={'id','goal','alias','arguments','depends_on'}
                or not isinstance(row['id'],str) or not operations.IDENTITY.fullmatch(row['id'])
                or row['id'] in ids or not isinstance(row['goal'],str) or not row['goal'].strip()
                or not isinstance(row['alias'],str) or row['alias'] and row['alias'] not in catalog
                or type(row['depends_on']) is not list
                or any(not isinstance(x,str) for x in row['depends_on'])
                or len(set(row['depends_on']))!=len(row['depends_on'])
                or row['arguments'] is not None and type(row['arguments']) is not dict):
            raise ValueError('Invalid operation plan member')
        ids.add(row['id'])
        step={**row}
        chosen=catalog.get(row['alias'])
        if chosen:
            step.update(server=chosen.tool.server_id,name=chosen.tool.name,risk=chosen.grant.risk,
                        schema_digest=chosen.tool.schema_digest)
            args=literal.get(row['id'],{}).get(row['alias'],row['arguments']) if named_by_goal is not None else literal.get(row['alias'],row['arguments'])
            if args is not None:
                try:step=bind(step,chosen,args)
                except ValueError:step['arguments']=None
        else:step['arguments']=None
        if goals and step['id'] in goals:step['goal']=goals[step['id']]
        if named_by_goal and row['id'] in named_by_goal:
            names=named_by_goal[row['id']]
            identities={(n['server'],n['name']) for n in names}
            if len(identities)!=1:raise ValueError('Explicit tool identity is ambiguous; clarify the connector')
            step['named_identity']=list(next(iter(identities)))
            if chosen and (chosen.tool.server_id,chosen.tool.name) not in identities:
                raise ValueError('An explicitly requested operation cannot be substituted')
        if (scope or {}).get('read_only') and step.get('risk')=='approval_required' and step.get('named_identity')!=[step.get('server'),step.get('name')]:
            raise ValueError('Read-only scope permits an approval-required tool only for its expressly named objective')
        result.append(step)
    if goals and not set(goals)<=ids:raise ValueError('Plan omitted an independently extracted goal')
    seen=set()
    while len(seen)<len(result):
        ready={s['id'] for s in result if s['id'] not in seen and set(s['depends_on'])<=seen}
        if not ready:raise ValueError('Cyclic or unknown plan dependency')
        seen.update(ready)
    missing=[n['name'] for n in named if not any((s.get('server'),s.get('name'))==(n['server'],n['name']) for s in result)]
    if missing:raise ValueError('Plan omitted explicitly requested operation(s): '+', '.join(missing))
    return {'steps':result,'state':'active','attempts':[],'repairs':[]}


def statuses(plan,evidence):
    receipts=evidence.get('tool_receipts',[])
    jobs=operations.jobs(evidence)
    out={}
    for s in plan.get('steps',[]):
        fp=s.get('fingerprint')
        matches=[r for r in receipts if fp and s.get('operation_id') and r.get('operation_id')==s['operation_id']
                 and r.get('fingerprint')==fp and r.get('server_id')==s.get('server') and r.get('tool_name')==s.get('name')]
        actual=[r for r in matches if operations._actual(r)]
        if actual:
            row=actual[-1]; job=operations.job_snapshot(row['result'])
            expected=row.get('monitor_job_id') or (s.get('arguments') or {}).get('job_id')
            if ((row.get('monitor_job_id') or s.get('expects_job_snapshot')) and not job) or (job and expected and job['id']!=expected):
                out[s['id']]={'state':'failed'}
                continue
            if job:
                workspace=(s.get('arguments') or {}).get('workspace_id')
                if workspace and job.get('workspace')!=workspace:
                    out[s['id']]={'state':'failed'};continue
                latest=jobs.get((s['server'],job['id']),job)
                status=('complete' if latest['state'] in SUCCESS else 'waiting' if latest['state'] in operations.ACTIVE else 'failed')
                out[s['id']]={'state':status,'label':latest.get('label',row['label']),'job_id':job['id']}
            else:out[s['id']]={'state':'complete','label':row['label']}
        elif fp and s.get('operation_id') and (matches or any(a.get('fingerprint')==fp for a in evidence.get('external_attempts',[]))
                     or any(a.get('goal')==s['id'] and a.get('fingerprint')==fp for a in plan.get('attempts',[]))):
            out[s['id']]={'state':'failed'}
        else:out[s['id']]={'state':'pending'}
    return out


def _receipt_positions(evidence):
    return {r['label']:i for i,r in enumerate(evidence.get('tool_receipts',[]))
            if operations._actual(r)}


def _live_read_binding(step,tools):
    """A shared result must still belong to a reviewed read capability."""
    if tools is None:return True
    return any(g.tool.server_id==step.get('server') and g.tool.name==step.get('name')
        and g.grant.risk=='read' and (g.tool.schema_digest,g.connection_revision,g.grant.revision)
        ==tuple(step.get(k) for k in READ_BINDING) for g in tools)


def _read_receipt(step,plan,evidence):
    """Find a current-run acknowledged read with its exact reviewed binding.

    Direct dispatch and automatic monitoring produce the same durable
    receipts. A separate planner goal is not required to own that operation.
    Never turn a reused, failed, active or wrong-resource result into proof.
    """
    if step.get('risk')!='read' or not step.get('fingerprint'):return None
    states=statuses(plan,evidence)
    jobs=operations.jobs(evidence)
    sources={s.get('operation_id'):s for s in plan['steps'] if s['id']!=step['id']
             and s.get('operation_id') and s.get('risk')=='read'
             and states[s['id']]['state']=='complete'}
    for row in reversed(evidence.get('tool_receipts',[])):
        if (row.get('server_id')!=step.get('server') or row.get('tool_name')!=step.get('name')
                or row.get('fingerprint')!=step['fingerprint'] or row.get('risk')!='read'
                or row.get('status')=='reused'):continue
        # The ledger's dispatch binding is authoritative, not a provider
        # result or the model's proposed alias. Do not reuse receipts from a
        # different schema, connector or permission revision.
        if not all(step.get(k) and row.get(k)==step[k] for k in READ_BINDING):continue
        if not operations._actual(row) or not row.get('operation_id'):return None
        job=operations.job_snapshot(row.get('result'))
        expected=row.get('monitor_job_id') or (step.get('arguments') or {}).get('job_id')
        if ((row.get('monitor_job_id') or step.get('expects_job_snapshot')) and not job) or (job and expected and job['id']!=expected):return None
        label=row['label']
        if job:
            latest=jobs.get((step['server'],job['id']),{})
            if latest.get('state') not in SUCCESS:return None
            label=latest['label']
        return row,sources.get(row['operation_id']),label
    return None


def _stale_read(step,plan,evidence,label):
    positions=_receipt_positions(evidence)
    position=positions.get(label,-1)
    # A read before an acknowledged same-provider mutation can no longer
    # establish the current state. A prerequisite observed after this read
    # likewise requires a fresh observation instead of the cached result.
    if any(operations._actual(r) and r.get('risk')=='approval_required'
           and r.get('server_id')==step.get('server')
           for r in evidence.get('tool_receipts',[])[position+1:]):return True
    states=statuses(plan,evidence)
    return any(positions.get(states[d].get('label'),-1)>position for d in step.get('depends_on',[]) if d in states)


def share_verified_reads(plan,evidence,tools=None):
    """Reconcile equivalent read goals with the original verified receipt.

    Preserve each goal ID and its dependencies; the authoritative operation
    ID remains the actual read, including a backend monitor operation. An
    acknowledged cache hit can also be linked back to its original read, but
    cannot be treated as a second actual receipt or cover a real failed call.
    """
    changed=0
    while True:
        states=statuses(plan,evidence)
        for step in plan.get('steps',[]):
            if states[step['id']]['state'] not in ('pending','failed'):continue
            if not _live_read_binding(step,tools):continue
            reused=None
            if step.get('operation_id'):
                attempts=[r for r in evidence.get('tool_receipts',[]) if r.get('operation_id')==step['operation_id']]
                if len(attempts)!=1 or attempts[0].get('status')!='reused':continue
                reused=attempts[0].get('source_operation_id')
                if not reused:continue
            if not all(states[d]['state']=='complete' for d in step['depends_on']):continue
            match=_read_receipt(step,plan,evidence)
            if match and (not reused or match[0]['operation_id']==reused) and not _stale_read(step,plan,evidence,match[2]):
                row,source,_=match
                step['operation_id']=row['operation_id']
                step['shared_receipt_from']=source.get('shared_receipt_from',source['id']) if source else row['operation_id']
                changed+=1
                break
        else:return changed


def fresh_read_required(step,plan,evidence):
    match=_read_receipt(step,plan,evidence)
    return bool(match and _stale_read(step,plan,evidence,match[2]))


def next_step(plan,evidence):
    current=statuses(plan,evidence)
    for s in plan.get('steps',[]):
        if current[s['id']]['state'] in ('pending','failed') and all(
                current[d]['state']=='complete' for d in s['depends_on']):
            return s
    return None


def summary(plan,evidence):
    states=statuses(plan,evidence)
    missing=coverage_missing(plan,states)
    return {'state':plan.get('state'),'answer_requirements':list(plan.get('answer_requirements',[])),'complete':plan.get('state')!='blocked' and bool(states) and not missing and all(v['state']=='complete' for v in states.values()),
            'coverage_missing':missing,
            'steps':[{'id':s['id'],'goal':s['goal'],'tool':s.get('name'),'depends_on':s['depends_on'],**states[s['id']],
                      **({'shared_receipt_from':s['shared_receipt_from']} if s.get('shared_receipt_from') else {})}
                     for s in plan.get('steps',[])]}


def report(plan,evidence):
    view=summary(plan,evidence)
    lines=['Verified operation plan:']
    for s in view['steps']:
        lines.append('- '+s['goal']+': **'+s['state']+'**'+(' ['+s['label']+']' if s.get('label') else ''))
    if not view['complete']:
        lines.append('The workflow is incomplete. No successful outcome is claimed for missing or failed steps.')
        if plan.get('reason'):lines.append(plan['reason'])
    jobs=operations.report(evidence)
    if jobs:lines.extend(['',jobs])
    # Non-job mutations have no terminal job to report. Preserve the exact
    # acknowledged output of each verified bound operation, without asking
    # the model to infer or re-execute its effect.
    completed={s['id']:s for s in view['steps'] if s['state']=='complete'}
    shown=set()
    for step in plan.get('steps',[]):
        if step.get('risk')!='approval_required' or step['id'] not in completed:continue
        label=completed[step['id']].get('label')
        for receipt in evidence.get('tool_receipts',[]):
            if (not operations._actual(receipt) or receipt['label']!=label or label in shown
                or receipt.get('operation_id')!=step.get('operation_id')
                or receipt.get('fingerprint')!=step.get('fingerprint')
                or receipt.get('server_id')!=step.get('server')
                or receipt.get('tool_name')!=step.get('name')
                or operations.job_snapshot(receipt.get('result'))):continue
            shown.add(label)
            lines.extend(['','Provider acknowledged '+step['name']+' ['+label+'].',
                          'Provider receipt:',operations.literal_output(operations.receipt_payload(receipt.get('result')))])
    return '\n'.join(lines)


def provenance(args,request,receipts):
    ids={k:v for k,v in args.items() if k=='id' or k.endswith('_id')}
    return operations.arguments_explicit(request+' '+json.dumps(receipts,ensure_ascii=False),ids)


def repair_basis(step,evidence):
    # Model wording/attempt count cannot create progress. A new distinct
    # acknowledged result or diagnostic may justify reconsidering a goal.
    data=[(r.get('server_id'),r.get('tool_name'),r.get('fingerprint'),r.get('status'),r.get('result'))
          for r in evidence.get('tool_receipts',[]) if r.get('status')!='reused']
    data.extend((a.get('tool'),a.get('status'),a.get('fingerprint'),a.get('reason'))
                for a in evidence.get('external_attempts',[]))
    return operations.call_fingerprint('plan',step['id'],sorted(set(
        json.dumps(x,sort_keys=True,ensure_ascii=False) for x in data)))


def eligible_attempt(step,plan,evidence):
    """An exact failed mutation may be repaired, never blindly replayed.

    Existing provider-specific failure/rejection policy is the authority.
    Only an actual known failed invocation followed by supporting evidence can
    ever become eligible; dispatch still requires a new approval.
    """
    fp=step.get('fingerprint')
    previous=[a for a in plan.get('attempts',[]) if a['goal']==step['id'] and a['fingerprint']==fp]
    if not previous:return True
    if step.get('risk')!='approval_required':return False
    op=previous[-1].get('operation_id')
    if not op or operations.repeat_blocked(evidence,step.get('server'),fp):return False
    matches=[r for r in evidence.get('tool_receipts',[]) if r.get('operation_id')==op
             and r.get('fingerprint')==fp and r.get('server_id')==step.get('server')]
    if not matches:return False
    receipt=matches[-1]
    if receipt.get('status')=='error':return True
    job=operations.job_snapshot(receipt.get('result'))
    latest=operations.jobs(evidence).get((step.get('server'),job['id']),job) if job else None
    return bool(latest and latest['state'] in operations.TERMINAL and latest['state'] not in SUCCESS)
