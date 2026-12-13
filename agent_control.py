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
