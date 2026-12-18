"""Bounded execution controller; permissions remain in the frozen routing plan."""
VERSION = 1
MAX_REPLANS = 1

def required_tools(plan, schemas, expected):
    """Only enforce explicit auto-routed work, never expand a tool grant."""
    routing = plan.get('routing', {})
    if routing.get('mode') != 'auto' or expected:
        return []  # artifact verification has its own existing gate
    eligible = {schema['function']['name'] for schema in schemas}
    required = []
    if routing.get('auto_python') and 'run_python' in eligible:
        required.append('run_python')
    if routing.get('github') and plan.get('github_repos') and 'github_read' in eligible:
        required.append('github_read')
    return required

def missing(required, verified):
    return [name for name in required if name not in verified]

def guidance(required):
    return ('Execution plan: use the authorized tools '+', '.join(required)+
            ' to gather required evidence. Inspect their actual results before answering. '
            'Do not claim execution or repository evidence that was not returned.')

def correction(names):
    return ('[Execution controller: the prior draft is not verified. Required successful '
            'tool evidence is missing: '+', '.join(names)+'. Use only those authorized '
            'tools; inspect errors and change the approach. Do not repeat identical failures.]')

def incomplete(names):
    return ('Unable to verify the requested work: no successful acknowledged result from '
            +', '.join(names)+'. The unverified draft was withheld. Inspect the recorded '
            'tool results or retry with a narrower request.')


# Freeze a separate feature version so old in-flight graph checkpoints keep
# their original recovery contract.
GITHUB_RECOVERY_VERSION = 1
GITHUB_RECOVERY_TOKENS = 384
GITHUB_OPERATIONS = ('repositories', 'directory', 'file', 'issues', 'pulls', 'runs')


def github_recovery_schema(repos):
    """One model-chosen read; no arbitrary tool name, URL, or repository."""
    return {'type':'object','properties':{
        'operation':{'type':'string','enum':list(GITHUB_OPERATIONS)},
        'repository':{'type':'string','enum':['']+sorted(set(repos))},
        'path':{'type':'string','maxLength':500},
        'ref':{'type':'string','maxLength':200}},
        'required':['operation','repository','path','ref'],'additionalProperties':False}


def github_recovery_arguments(raw, repos):
    """Validate constrained output independently of the provider grammar.

    The existing execution node and connector still recheck current grants,
    path/ref syntax, call budgets and tool receipts before/after dispatch.
    """
    fields={'operation','repository','path','ref'}
    if not isinstance(raw,dict) or set(raw)!=fields or not all(isinstance(v,str) for v in raw.values()):
        raise ValueError('Invalid structured GitHub read')
    operation,repository,path,ref=(raw[k] for k in ('operation','repository','path','ref'))
    if operation not in GITHUB_OPERATIONS or len(path)>500 or len(ref)>200:
        raise ValueError('Invalid structured GitHub read')
    if operation=='repositories':
        if repository or path or ref:raise ValueError('Repository listing takes no target')
        return {'operation':'repositories'}
    if repository not in repos:raise ValueError('Repository not in frozen grant')
    if operation in ('issues','pulls','runs') and (path or ref):
        raise ValueError('Operation does not accept a path or ref')
    if operation=='file' and not path:raise ValueError('File path required')
    return {k:v for k,v in raw.items() if v}


def github_recovery_eligible(plan, missing, budget, state, available):
    """Recover only an already-required, unattempted read; never optional tools."""
    return (plan.get('github_recovery')==GITHUB_RECOVERY_VERSION
            and plan.get('routing',{}).get('github')
            and bool(plan.get('github_repos'))
            and missing==['github_read'] and 'github_read' in available
            and not state.get('tool_budget_exhausted')
            and not state.get('evidence',{}).get('github_recovery')
            and state.get('replans',0)>=MAX_REPLANS
            and budget['used']['github']==0
            and (budget['model_limit'] is None or state['generation']+1<budget['model_limit']))
