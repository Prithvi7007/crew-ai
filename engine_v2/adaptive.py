"""Checkpointable, catalog-bound task plans. No connector-specific workflows.

The model proposes goals, reviewed tools and dependencies. This module validates
the proposal and derives progress from this run's real provider receipts, not
model assertions. It does not authorize or perform any operation.
"""
import json
from . import operations

SUCCESS={'succeeded','success','completed'}


def intent_schema():
    return {'type':'object','properties':{'goals':{'type':'array','minItems':1,'items':{
        'type':'object','properties':{'id':{'type':'string'},'goal':{'type':'string'}},
        'required':['id','goal'],'additionalProperties':False}}},
        'required':['goals'],'additionalProperties':False}


def intents(payload):
    goals={}
    if not isinstance(payload,dict) or not isinstance(payload.get('goals'),list):raise ValueError('Invalid goal extraction')
    for item in payload['goals']:
        if (not isinstance(item,dict) or not isinstance(item.get('id'),str)
                or not operations.IDENTITY.fullmatch(item['id']) or item['id'] in goals
                or not isinstance(item.get('goal'),str) or not item['goal'].strip()):
            raise ValueError('Invalid goal extraction')
        goals[item['id']]=item['goal']
    if not goals:raise ValueError('No external goals identified')
    return goals


def plan_schema(aliases):
    return {'type':'object','properties':{'steps':{'type':'array','minItems':1,'items':{
        'type':'object','properties':{'id':{'type':'string'},'goal':{'type':'string'},
            'alias':{'enum':['',*aliases]},'arguments':{'type':['object','null']},
            'depends_on':{'type':'array','items':{'type':'string'}}},
        'required':['id','goal','alias','arguments','depends_on'],'additionalProperties':False}}},
        'required':['steps'],'additionalProperties':False}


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
        'schema_digest':row.schema_digest,'arguments':args,
        'fingerprint':operations.call_fingerprint(row.server_id,row.name,args)}


def validate(proposal, catalog, named=(), goals=None):
    """Validate DAG; unresolved arguments/tools remain explicit pending goals."""
    if type(proposal) is not dict or type(proposal.get('steps')) is not list or not proposal['steps']:
        raise ValueError('Empty operation plan')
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
            if row['arguments'] is not None:
                try:step=bind(step,chosen,row['arguments'])
                except ValueError:step['arguments']=None
        else:step['arguments']=None
        if goals and step['id'] in goals:step['goal']=goals[step['id']]
        result.append(step)
    if goals and not set(goals)<=ids:raise ValueError('Plan omitted an independently extracted goal')
    seen=set()
    while len(seen)<len(result):
        ready={s['id'] for s in result if s['id'] not in seen and set(s['depends_on'])<=seen}
        if not ready:raise ValueError('Cyclic or unknown plan dependency')
        seen.update(ready)
    if any(not any((s.get('server'),s.get('name'))==(n['server'],n['name']) for s in result) for n in named):
        raise ValueError('Plan omitted explicitly requested operation')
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
            if job:
                latest=jobs.get((s['server'],job['id']),job)
                status=('complete' if latest['state'] in SUCCESS else 'waiting' if latest['state'] in operations.ACTIVE else 'failed')
                out[s['id']]={'state':status,'label':latest.get('label',row['label']),'job_id':job['id']}
            else:out[s['id']]={'state':'complete','label':row['label']}
        elif fp and s.get('operation_id') and (matches or any(a.get('fingerprint')==fp for a in evidence.get('external_attempts',[]))
                     or any(a.get('goal')==s['id'] and a.get('fingerprint')==fp for a in plan.get('attempts',[]))):
            out[s['id']]={'state':'failed'}
        else:out[s['id']]={'state':'pending'}
    return out


def next_step(plan,evidence):
    current=statuses(plan,evidence)
    for s in plan.get('steps',[]):
        if current[s['id']]['state'] in ('pending','failed') and all(
                current[d]['state']=='complete' for d in s['depends_on']):
            return s
    return None


def summary(plan,evidence):
    states=statuses(plan,evidence)
    return {'state':plan.get('state'),'complete':plan.get('state')!='blocked' and bool(states) and all(v['state']=='complete' for v in states.values()),
            'steps':[{'id':s['id'],'goal':s['goal'],'tool':s.get('name'),'depends_on':s['depends_on'],**states[s['id']]}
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
