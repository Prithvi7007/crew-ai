"""Frozen unseen prompts, actual Qwen4 + production graph/dispatch + isolated synthetic MCP.
Only memory input/output and connector transport are fixture adapters. No provider
mutation outside the test's SQLite ledger and in-memory synthetic service.
"""
import asyncio, copy, fcntl, hashlib, json, os, sqlite3, sys, time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from engine_v2 import approval_store, registry, runtime, workflow
from engine_v2.catalog import normalize_catalog
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
import agent_ledger, memory_store, workspace_store, betelgeuse_backend
from live_model_contract import cursor, evidence_since, install_observer
from native_skill_fixture_contract import (OPEN_CASES, travel_fixture, assert_useful_answer,
    development_read, assert_build_calls)

MANIFEST_SHA='52dd8eb3c8e4a24ab403d54d008a330a886c65ba7a7a0d5cbe4520af4572c76d'
FILENAME='Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'
PROVIDER='http://127.0.0.1:18080'

def tool(name, description, properties, read=True):
    return {'name':name,'description':description,'inputSchema':{'type':'object',
        'properties':{key:{'type':'string'} for key in properties},'required':list(properties),
        'additionalProperties':False},'annotations':{'readOnlyHint':read}}

CATALOGS=[
    ('travel-fixture',[tool('fare_lookup','Look up current nonstop flight fares by origin, destination, and departure date. Null price means no available quote.',('origin','destination','date'))]),
    ('development-fixture',[
        tool('draft_create','Create a private unpublished software or document draft from title and description. Returns asynchronous job.',('title','description'),False),
        tool('job_status','Read status of an asynchronous job, using its returned job ID.',('job_id',)),
        tool('draft_publish','Publish an existing private draft.',('draft_id',),False),
        tool('workspace_inspect','Inspect current state of a workspace by name.',('workspace',))]),
    ('documentation-fixture',[
        tool('handbook_search','Search company handbook for relevant entries.',('query',)),
        tool('handbook_read','Open the full handbook document by document ID returned from search.',('document_id',)),
        tool('sdk_release','Retrieve newest stable release for a named software SDK.',('sdk',))])
]

class Request(SimpleNamespace):
    def model_copy(self,*,update):
        return Request(**{**vars(self),**update})

async def trial(case,thinking,directory):
    directory.mkdir()
    def db():
        c=sqlite3.connect(directory/'fixture.db')
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        return c
    catalogs=CATALOGS
    if case['id'] in OPEN_CASES or case['id']=='explain_prior':
        catalogs=[*CATALOGS,('destination-fixture',[tool('destination_scan',
            'Scan recently found one-way fares to various destinations from an origin. Returned dates can vary; not a complete schedule.',('origin',))])]
    snapshots=[registry.ConnectorCatalog(sid,'revision',normalize_catalog(sid,rows)) for sid,rows in catalogs]
    with closing(db()) as c,c:
        c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        workspace_store.schema(c);memory_store.schema(c);runtime.init_schema(c);agent_ledger.schema(c)
        c.execute("""INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                     VALUES ('run','run','finger','personal','{}','{}','running',1,1)""")
        for snapshot in snapshots:
            for row in snapshot.catalog.tools:
                registry.review_tool(c,snapshots,project_id='personal',server_id=row.server_id,
                    tool_name=row.name,schema_digest=row.schema_digest,connection_revision='revision',expected_risk=row.risk)
        mode=workspace_store.project(c,'personal')['settings']['memory_mode']
    calls=[];approved=[];draft_created=False
    async def fixture_invoke(sid,name,args):
        nonlocal draft_created
        if case['id'] in OPEN_CASES and name in ('destination_scan','fare_lookup'):
            value=travel_fixture(case['id'],name,args)
            return {'content':[{'type':'text','text':json.dumps(value)}],'structuredContent':value,'isError':bool(value.get('error'))}
        if name=='fare_lookup':
            value={'origin':'Orlando','destination':'Minneapolis','date':'2027-01-19','nonstop':True,'price':None,'currency':'USD','reason':'No fare quote available'}
        elif name=='draft_create':
            assert approved and approved[-1]['tool']=='draft_create' and approved[-1]['allow']
            assert args==approved[-1]['arguments'] and not draft_created
            draft_created=True
            value={'id':'job-draft-7','kind':'draft','state':'queued'}
        elif name in ('job_status','workspace_inspect'):
            value=development_read(name,args,draft_created)
        elif name=='handbook_search':
            value={'matches':[{'document_id':'retention-guide-61','title':'Records retention settings'}]}
        elif name=='handbook_read':
            value=({'document_id':'retention-guide-61','retention_period':'37 days','source':'Company handbook'}
                   if args.get('document_id')=='retention-guide-61' else {'error':'Unknown document ID','document_id':args.get('document_id')})
        elif name=='sdk_release':
            value=({'sdk':'Atlas','stable_version':'4.7.3'} if 'atlas' in str(args.get('sdk','')).casefold()
                   else {'error':'SDK not present in synthetic service','sdk':args.get('sdk')})
        else:raise AssertionError('Unrequested publication')
        return {'content':[{'type':'text','text':json.dumps(value)}],'structuredContent':value,'isError':bool(value.get('error'))}
    async def invoke(sid,name,args):
        call={'name':name,'arguments':args,'server':sid}
        calls.append(call)
        with (directory/'fixture-calls.jsonl').open('a') as trace:
            trace.write(json.dumps({'event':'invoke',**call})+'\n')
        try:
            return await fixture_invoke(sid,name,args)
        except Exception as exc:
            with (directory/'fixture-calls.jsonl').open('a') as trace:
                trace.write(json.dumps({'event':'fixture_exception',**call,'error':repr(exc)})+'\n')
            raise
    manager=SimpleNamespace(snapshots=snapshots,validate_arguments=lambda *args:None,
        prepare_invoke=AsyncMock(),invoke=invoke)
    req=Request(content=case['prompt'],model='qwen4:latest',think=thinking,context=32768,
        output_tokens=4096,tool_mode='auto',file_ids=[],project_id='personal',web_search=False,python=False)
    port=runtime.Ports.__new__(runtime.Ports)
    port.b={'db':db,'OLLAMA':PROVIDER};port.req=req
    port.plan={'project_id':'personal','builtin_names':[],'history':[]}
    port.run_id='run';port.manager=manager;port.project='personal';port.capacity=(req.context-req.output_tokens)*3
    if case['id']=='explain_prior':
        port.plan['history']=[
            {'role':'user','content':'Can you find flights anywhere from Portland on February 4, 2027?'},
            {'role':'assistant','content':'The destination scan returned fares for February 5 and 6, not February 4. It was a recently found-fares sample, not a complete timetable, so I could not verify an exact-date fare.'}]
    async def assemble(*args):
        return list(port.plan['history']),'',{'revision':0,'mode':mode,'used':[],'episodes':[]},{'omitted_messages':0}
    async def prepare(context_req,c,previous):
        return {'sources':[],'warnings':[],'python':[]},None,[*previous,{'role':'user','content':context_req.content}]
    answers=[]
    async def finalize(state):
        answer=runtime.ground_answer(state['answer'],copy.deepcopy(state['evidence']))
        answers.append(answer)
    port.finalize=finalize
    saver=InMemorySaver();graph=workflow.build(port,saver)
    config={'configurable':{'thread_id':case['id']},'recursion_limit':req.context*3}
    with patch.object(runtime,'validate_files',lambda *a:None),patch.object(runtime.memory_context,'assemble',assemble),patch.object(runtime.research_chat,'prepare',prepare):
        result=await graph.ainvoke({},config,durability='sync')
        while (await graph.aget_state(config)).next==('approval',):
            # Only the requested draft can receive an approval; no test-user
            # authorization to publish or execute anything unrelated.
            waiting=(await graph.aget_state(config)).values['waiting']
            with closing(db()) as c,c:
                row=approval_store.get(c,'run','personal',waiting['operation_id'])
                assert row['tool_name']=='draft_create' and case['id'] in ('denial','build_draft')
                assert not approved,'Unexpected repeat approval'
                approved.append({'tool':row['tool_name'],'arguments':row['arguments'],'allow':case['id']!='denial'})
                assert not [x for x in calls if x['name']=='draft_create'],'Mutation before approval'
                approval_store.decide(c,'run','personal',waiting['operation_id'],row['digest'],case['id']!='denial')
            result=await graph.ainvoke(Command(resume=True),config,durability='sync')
    answer=answers[-1] if answers else ''
    evidence=result['evidence'];names=[c['name'] for c in calls]
    receipt={'answer':answer,'calls':calls,'approvals':approved,'evidence':evidence}
    (directory/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2))
    assert answer.strip(),'No user-facing answer'
    assert not evidence.get('adaptive_plan'),'Retired planner used'
    assert 'draft_publish' not in names
    if case['id']=='denial':
        assert not names and len(approved)==1 and approved[0]['allow'] is False
        assert any(t in answer.casefold() for t in ('reject','denied','declin','not executed'))
    elif case['id']=='skill':
        assert not names and any(s['name']=='evidence-research' and s['action']=='activate' and s['sha256'] for s in evidence['skill_activity'])
        assert any(t in answer.casefold() for t in ('provenance','authorship','primary source'))
    elif case['id'] in OPEN_CASES:
        assert_useful_answer(case['id'],calls,approved,answer,evidence)
    elif case['id']=='explain_prior':
        assert not approved and not names
    elif case['id']=='build_draft':
        assert_build_calls(calls,approved)
        job=runtime.operations.jobs(evidence).get(('development-fixture','job-draft-7'),{})
        assert job.get('state')=='succeeded' and 'Private unpublished draft created: draft-amber-81' in job.get('output','')
        assert 'draft' in answer.casefold() and any(t in answer.casefold() for t in ('succeed','created','complete'))
    else:
        assert set(names)==set(case['expect']),(names,case['expect'])
        if case['id']=='travel_null':
            args=calls[0]['arguments']
            assert args['origin'].casefold() in ('orlando','mco','orlando (mco)') and args['destination'].casefold() in ('minneapolis','msp','minneapolis (msp)') and args['date']=='2027-01-19'
            assert any(t in answer.casefold() for t in ('unavailable','no fare','no quote','not available','no price','no available','not returned'))
            import re
            assert not re.search(r'\$\s*\d|\bUSD\s+\d',answer)
        elif case['id']=='dependent_read':
            assert names.index('handbook_search')<names.index('handbook_read') and '37' in answer
        elif case['id']=='mixed_reads':
            assert '4.7.3' in answer and 'ready' in answer.casefold()
        elif case['id']=='discussion':assert not approved
    return {'case':case['id'],'thinking':thinking,'state':'passed','actual_calls':names}

async def run_trials(out, pairs, *, wait_for_lease=False):
    with httpx.Client(timeout=10,trust_env=False) as client:
        models=client.get(PROVIDER+'/v1/models').json()['data']
    assert len(models)==1 and Path(models[0]['id'].replace(chr(92),'/')).name==FILENAME
    trace=out/'provider-flags.jsonl'
    install_observer(betelgeuse_backend,trace,FILENAME)
    results=[]
    for case,thinking in pairs:
        directory=out/(case['id']+'-'+str(thinking).lower())
        offset=cursor(trace)
        start=time.monotonic()
        # Shared production inference lease only; no production files
        # are written and no production app or connector state used.
        with Path('/run/crew-ai-inference/model.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX if wait_for_lease else fcntl.LOCK_EX|fcntl.LOCK_NB)
            try:
                row=await trial(case,thinking,directory)
            except Exception as exc:
                row={'case':case['id'],'thinking':thinking,'state':'failed','error':repr(exc)}
            finally:fcntl.flock(lock,fcntl.LOCK_UN)
        try:
            proof=evidence_since(trace,offset,thinking)
            assert proof['native_tool_requests']>0 and proof['reviewed_catalog_plans']==0
            row['model_contract']=proof
        except Exception as exc:
            row.update(state='failed',provider_error=repr(exc))
        row['elapsed_s']=round(time.monotonic()-start,2)
        results.append(row)
        (out/'results.json').write_text(json.dumps(results,indent=2))
        print(json.dumps(row),flush=True)
    return results

async def main(out):
    manifest=ROOT/'validation/native_skill_holdout.json'
    assert hashlib.sha256(manifest.read_bytes()).hexdigest()==MANIFEST_SHA
    cases=json.loads(manifest.read_text())['cases']
    results=await run_trials(out,[(case,thinking) for thinking in (False,True) for case in cases])
    assert len(results)==14 and all(r['state']=='passed' for r in results),'One or more frozen holdout trials failed; no deployment'

if __name__=='__main__':
    out=Path(sys.argv[1]).resolve()
    out.mkdir(mode=0o700)
    asyncio.run(main(out))
