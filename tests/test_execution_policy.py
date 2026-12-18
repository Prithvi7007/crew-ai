"""Unit checks for bounded execution decisions and isolated file handoffs."""
import base64
import hashlib
from types import SimpleNamespace
import execution_policy as p

def schema(name):return {'function':{'name':name}}
def req(content,web=False,files=()):
    return SimpleNamespace(content=content,web_search=web,file_ids=list(files))
def artifact(name,raw):
    return {'name':name,'size':len(raw),'data':base64.b64encode(raw).decode(),
            'sha256':hashlib.sha256(raw).hexdigest()}
def result(*artifacts,exit_code=0,**kwargs):
    return {'exit_code':exit_code,'timed_out':False,'artifacts':list(artifacts),**kwargs}

def test_complex_plan_has_independent_limits_and_no_new_permissions():
    b=p.plan(req('Research and chart a forecast',True),[schema('search_web'),schema('run_python')],['png'],3)
    assert b['tier']=='complex' and b['limits']=={'web':10,'python':8,'github':0,'plugin':0}
    b['used']['web']=1
    for _ in range(9):assert p.charge(b,'search_web')
    assert not p.charge(b,'search_web')
    assert all(p.charge(b,'run_python') for _ in range(8))
    assert not p.charge(b,'run_python') and not p.charge(b,'github_read')
    assert b['used']==b['limits']

def test_standard_and_legacy_override_are_bounded():
    b=p.plan(req('Calculate 42'),[schema('run_python')],[],3)
    assert b['tier']=='standard' and b['limits']['python']==3
    assert p.plan(req('Create a report'),[schema('run_python')],['pdf'],1)['limits']['python']==1
    assert not p.charge(p.plan(req('hello'),[],[],3),'run_python')

def test_repair_cap_blocks_only_failing_category():
    b=p.plan(req('Research and chart a forecast',True),[schema('search_web'),schema('run_python')],[],3)
    for _ in range(4):p.repair(b,'run_python')
    assert b['repairs']==4 and b['blocked']==['python']
    assert not p.charge(b,'run_python') and p.charge(b,'search_web')
    p.repair(b,'search_web')
    assert b['repairs']==4 and 'web' in b['blocked']

def test_workspace_copies_only_successful_verified_namespaced_artifacts(monkeypatch):
    monkeypatch.setenv('CREW_PYTHON_INPUT_BYTES','1024')
    a=artifact('data.csv',b'x\n42\n')
    evidence={'python':[result(a,artifact('../escape',b'x'),{**a,'sha256':'wrong'}),
                        result(a,exit_code=1),result(a,plugin={'key':'x'}),
                        result(artifact('chart.png',b'png'))]}
    inputs,manifest=p.workspace(evidence,[])
    assert inputs==[{'name':'generated-1-data.csv','data':b'x\n42\n'},
                    {'name':'generated-4-chart.png','data':b'png'}]
    assert manifest[0]['path']=='/work/input/generated-1-data.csv'
    assert manifest[0]['sha256']==a['sha256']
    inputs,_=p.workspace(evidence,[{'name':'generated-1-data.csv','data':b'user'}])
    assert [f['name'] for f in inputs]==['generated-4-chart.png']
    assert p.workspace(evidence,[{'name':'big.csv','data':b'x'*1024}])==([],[])
    assert p.fingerprint('run_python',{'code':'x'},manifest)!=p.fingerprint('run_python',{'code':'x'},[])

def test_failure_hint_uses_tail():
    hint=p.failure_hint({'exit_code':1,'stderr':'A'*3000+'FileNotFoundError: output'})
    assert hint['failed'] and hint['exception_tail'].endswith('FileNotFoundError: output')
    assert len(hint['exception_tail'])==2000


def test_auto_progress_policy_has_no_low_call_or_model_round_ceiling(monkeypatch):
    monkeypatch.delenv('CREW_PYTHON_CALLS',raising=False)
    monkeypatch.delenv('CREW_EXECUTION_POLICY',raising=False)
    request=req('Research and analyze',True);request.tool_mode='auto'
    b=p.plan(request,[schema('search_web'),schema('run_python')],[],3)
    assert b['policy']=='progress' and b['model_limit'] is None
    assert b['limits']=={'web':None,'python':None,'github':0,'plugin':0}
    for i in range(40):
        assert p.charge(b,'search_web')
        assert p.model_available(b,i)
        p.success(b,'search_web',str(i))
    assert not p.charge(b,'github_read')
    for i in range(10):
        assert p.repair(b,'run_python')
        p.success(b,'run_python','different'+str(i))
    for i in range(b['repair_limit']):p.repair(b,'run_python')
    assert not p.charge(b,'run_python') and p.charge(b,'search_web')
    assert p.plan(request,[schema('run_python')],[],1)['limits']['python']==1
