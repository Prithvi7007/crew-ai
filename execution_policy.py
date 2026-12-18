"""Deterministic, permission-bound run budgets and safe intermediate files.

Only server-authorized tools are eligible. Plans depend on the frozen request,
not on instructions embedded in tool results. Budgets are per run and are
checkpointed; never reset them during retries or output continuations.
"""
import base64
import binascii
import hashlib
import json
import os
import re

from artifact_policy import artifact_limit

DEFAULT_SHARED = 3
MAX_MODEL_ROUNDS = 24
MAX_WORKSPACE_BYTES = 8 * 1024 * 1024
MAX_WORKSPACE_FILES = 12
CATEGORIES = ('web', 'python', 'github', 'plugin')
COMPLEX = re.compile(r'\b(?:forecast|research|compare|report|analy[sz]e|analysis|chart|plot|visuali[sz]e|dashboard|dataset|spreadsheet|multi.step|comprehensive|presentation|benchmark|regression)\b', re.I)
SAFE_NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}\Z')


def category(name):
    return {'search_web':'web', 'run_python':'python', 'github_read':'github'}.get(name, 'plugin')


def progress_enabled(mode,legacy_limit):
    return (mode=='auto' and legacy_limit==DEFAULT_SHARED
            and 'CREW_PYTHON_CALLS' not in os.environ and os.getenv('CREW_EXECUTION_POLICY','progress')=='progress')


def plan(req, schemas, expected, legacy_limit):
    # Explicit old deployment overrides remain honored for compatibility.
    # A legacy limit changed in tests is likewise a real limit, not a signal
    # to silently override operator settings.
    names = [s['function']['name'] for s in schemas]
    allowed = {category(name) for name in names}
    repo_task=(getattr(req,'_plan',None) or {}).get('routing',{}).get('repository_task',{})
    review=repo_task.get('kind')=='review'
    complex_task = bool(expected or getattr(req,'file_ids',[]) or len(allowed)>1 or COMPLEX.search(req.content) or review)
    caps = {'web':10,'python':8,'github':6 if review else 4,'plugin':3} if complex_task else dict.fromkeys(CATEGORIES,3)
    if legacy_limit != DEFAULT_SHARED:
        caps = {k:min(v,max(0,legacy_limit)) for k,v in caps.items()}
    progress = progress_enabled(getattr(req,'tool_mode','manual'),legacy_limit)
    caps = {k:(None if progress else v) if k in allowed else 0 for k,v in caps.items()}
    # Initial authorized search in prepare consumes one web call too.
    if caps['web'] is not None: caps['web'] = max(caps['web'], int(bool(getattr(req,'web_search',False))))
    return {'tier':'complex' if complex_task else 'standard',
            'limits':caps,'used':dict.fromkeys(CATEGORIES,0),
            'repair_limit':4 if complex_task else 2,'repairs':0,
            'model_limit':None if progress else MAX_MODEL_ROUNDS if complex_task else 10,
            'policy':'progress' if progress else 'bounded','failure_streak':dict.fromkeys(CATEGORIES,0),
            'stop_reason':None,'fingerprints':{},'blocked':[]}


def available(budget, schema):
    key = category(schema['function']['name'])
    limit=budget['limits'][key]
    return key not in budget['blocked'] and (limit is None or budget['used'][key] < limit)


def fingerprint(name, args, workspace):
    # Include the actual workspace hashes: identical code with new inputs can
    # be a legitimate next computation. Never hash/persist raw file bytes here.
    return hashlib.sha256(json.dumps([name,args,workspace],sort_keys=True,
                                      ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def charge(budget, name):
    key = category(name)
    limit=budget['limits'][key]
    if key in budget['blocked'] or (limit is not None and budget['used'][key] >= limit):
        return False
    budget['used'][key] += 1
    return True


def model_available(budget, generation):
    limit=budget['model_limit']
    return limit is None or generation<limit


def success(budget,name,key):
    if budget.get('policy')=='progress':
        budget['failure_streak'][category(name)]=0
        budget['fingerprints'][key]='verified'


def repair(budget, name):
    if budget.get('policy')=='progress':
        key=category(name)
        budget['repairs']+=1
        streak=budget['failure_streak']
        streak[key]+=1
        if streak[key]>=budget['repair_limit']:
            if key not in budget['blocked']:budget['blocked'].append(key)
            budget['stop_reason']='Repeated failures without progress for '+key
        return key not in budget['blocked']
    budget['repairs']=min(budget['repairs']+1,budget['repair_limit'])
    if budget['repairs']>=budget['repair_limit']:
        key=category(name)
        if key not in budget['blocked']:budget['blocked'].append(key)
        budget['stop_reason']='Error correction budget reached for '+key
    return budget['repairs']<budget['repair_limit']


def public(budget):
    return {k:v for k,v in budget.items() if k != 'fingerprints'}


def workspace(evidence, selected, code=''):
    """Copy successful prior-run-step artifacts into the next offline container.

    Never read host paths or share a container. Reverify each artifact and
    reserve room for selected user files and the submitted code. Input names
    are namespaced by execution number; collisions are skipped, never replaced.
    """
    configured = int(os.getenv('CREW_PYTHON_INPUT_BYTES',32*1024*1024))
    remaining = min(MAX_WORKSPACE_BYTES,max(0,configured-len(code.encode())-
                                             sum(len(f['data']) for f in selected)))
    taken = {f['name'] for f in selected}
    items,manifest = [],[]
    for index, result in enumerate(evidence.get('python',[]),1):
        if result.get('exit_code') != 0 or result.get('timed_out') or result.get('plugin'):
            continue
        for a in result.get('artifacts',[]):
            name = a.get('name')
            size = a.get('size')
            data = a.get('data')
            if (not isinstance(name,str) or not SAFE_NAME.fullmatch(name)
                    or name in ('.','..') or type(size) is not int
                    or not 0 < size <= min(remaining,artifact_limit())
                    or not isinstance(data,str) or len(data) != ((size+2)//3)*4):
                continue
            destination = 'generated-'+str(index)+'-'+name
            if len(destination)>200 or destination in taken or len(items)>=MAX_WORKSPACE_FILES:
                continue
            try:
                raw=base64.b64decode(data,validate=True)
            except (ValueError,binascii.Error):
                continue
            digest=hashlib.sha256(raw).hexdigest()
            if len(raw)!=size or digest!=a.get('sha256'):
                continue
            taken.add(destination)
            remaining-=size
            items.append({'name':destination,'data':raw})
            manifest.append({'path':'/work/input/'+destination,'sha256':digest,'size':size})
    return items,manifest


def failed_python(result):
    return result.get('exit_code') != 0 or bool(result.get('timed_out'))


def failure_hint(result):
    stderr = result.get('stderr','')
    # The exception tail matters more than the first traceback frame.
    return {'failed':failed_python(result),'exit_code':result.get('exit_code'),
            'timed_out':bool(result.get('timed_out')),'exception_tail':stderr[-2000:],
            'guidance':'Inspect the exception tail. Correct the cause; do not repeat identical failed code. Each Python call runs in a fresh offline container. Use pathlib to create output directories with exist_ok=True. Use only listed input paths; no network or package installation.'}


def incomplete_text(evidence, budget):
    good=sum(not failed_python(r) for r in evidence.get('python',[]))
    bad=len(evidence.get('python',[]))-good
    reason=budget.get('stop_reason') or 'configured execution limit reached'
    return ('The task may be incomplete: '+reason+'. '
            f'Python executions: {good} succeeded, {bad} failed. '
            'Only acknowledged tool results and existing downloads are available; '
            'no new file creation is claimed.')
