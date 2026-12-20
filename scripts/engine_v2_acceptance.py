"""Explicit, isolated Engine V2 acceptance; never import a production DB/config.

Run from a clean candidate source tree with its V2 dependencies installed:
  python scripts/engine_v2_acceptance.py
  python scripts/engine_v2_acceptance.py --live-qwen

Default uses a deterministic model and synthetic connector. --live-qwen uses
only the private loopback Betelgeuse inference endpoint for synthetic prompts.
The synthetic connector never contacts a real service or performs a real write.
"""
import argparse
import base64
import asyncio
from contextlib import asynccontextmanager, closing, nullcontext
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live-qwen',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    sys.path.insert(0,str(root))
    # Clear every inherited application/connector credential and service setting.
    # This is a standalone process: never import or invoke this from a live app.
    with tempfile.TemporaryDirectory(prefix='crew-engine-v2-accept-') as scratch:
        directory=Path(scratch)
        password=secrets.token_urlsafe(24)
        base_env={k:os.environ[k] for k in ('PATH','LANG','LC_ALL','TZ','SSL_CERT_FILE','SSL_CERT_DIR') if k in os.environ}
        os.environ.clear()
        os.environ.update(base_env)
        os.environ.update(HOME=scratch,CREW_AI_DB=str(directory/'acceptance.sqlite'),CREW_AI_USER='acceptance',
            CREW_AI_PASSWORD=password,CREW_AI_ORIGIN='http://testserver',CREW_ENGINE='v2',
            CREW_INFERENCE_PROVIDER='betelgeuse',BETELGEUSE_URL='http://127.0.0.1:18080',
            CREW_MODEL_IDLE_SECONDS='90',CREW_MODEL_TOTAL_SECONDS='180',CREW_MEMORY_DEFAULT_MODE='off',
            LANGSMITH_TRACING='false',PYTHONUNBUFFERED='1')
        import app as gateway
        from fastapi.testclient import TestClient
        from engine_v2 import connectors, runtime, catalog, registry
        import model_backend

        check(gateway.DB==directory/'acceptance.sqlite','Database isolation failed')
        check(runtime.available(),'V2 dependencies unavailable')
        sid='acceptance-fixture'
        rev='acceptance-connection-v1'
        schema={'type':'object','properties':{'value':{'type':'string'}},'required':['value'],'additionalProperties':False}
        tools=catalog.normalize_catalog(sid,[
            {'name':'read_probe','description':'Return the unknown synthetic acceptance code. Call with no arguments.',
             'inputSchema':{'type':'object','properties':{},'additionalProperties':False},
             'annotations':{'readOnlyHint':True}},
            {'name':'write_probe','description':'Set the synthetic acceptance value. Requires operator approval.',
             'inputSchema':schema,'annotations':{'readOnlyHint':False,'destructiveHint':True}}])
        check(len(tools.tools)==2,'Fixture catalog invalid')
        aliases={t.name:t.alias for t in tools.tools}
        token='READ-'+secrets.token_hex(8)
        write_token='WRITE-'+secrets.token_hex(8)
        calls=[]
        state={'value':None,'fail_next':False,'mutations':0}

        class Fixture:
            snapshots=[registry.ConnectorCatalog(sid,rev,tools)]
            diagnostics=[]
            async def prepare_invoke(self,server,name):
                check(server==sid and name in aliases,'Unexpected fixture preflight')
            async def invoke(self,server,name,arguments):
                check(server==sid and name in aliases,'Unexpected fixture dispatch')
                calls.append((name,arguments.copy()))
                # An external side effect may already have happened when its
                # acknowledgement is lost. Only mutate the in-memory fixture.
                if name=='write_probe':
                    state['value']=arguments['value'];state['mutations']+=1
                if state['fail_next']:
                    state['fail_next']=False
                    raise RuntimeError('Synthetic lost acknowledgement')
                result=token if name=='read_probe' else write_token
                return {'content':[{'type':'text','text':result}],'structuredContent':None,'isError':False}

        @asynccontextmanager
        async def fixture_catalog(server_ids=None):
            check(server_ids is None or server_ids=={sid},'Unexpected connector scope')
            yield Fixture()

        async def fake_models():
            return [{'name':'qwen4:latest','size':None}]

        def terminal(text,calls_):
            return {'type':'model_result','text':text,'tool_calls':calls_,
                'metrics':{'eval_count':5,'eval_duration':1000000000,'load_duration':0},
                'done_reason':'tool_calls' if calls_ else 'stop'}

        async def scripted_model(ollama,req,messages,*,tools=None,**kwargs):
            if messages[-1]['role']=='tool':
                content=messages[-1]['content']
                yield terminal('Fixture result: '+content,[])
                return
            if req.content.startswith('PLAIN'):
                check(not tools,'Tool-off run exposed tools')
                yield terminal('ACCEPTANCE-PLAIN',[])
                return
            name='read_probe' if req.content.startswith('READ') else 'write_probe'
            alias=aliases[name]
            check(any(t['function']['name']==alias for t in tools or []),'Expected reviewed tool not exposed')
            yield terminal('',[{'id':'acceptance-call','type':'function','function':{'name':alias,
                'arguments':{} if name=='read_probe' else {'value':'phase6-test'}}}])

        def send(client,method,path,body=None,expected=200):
            response=client.request(method,path,json=body) if body is not None else client.request(method,path)
            check(response.status_code==expected,f'{method} {path}: expected HTTP {expected}, got {response.status_code}')
            return response.json() if response.content else None

        def open_client():
            credential=base64.b64encode(('acceptance:'+password).encode()).decode()
            return TestClient(gateway.app,headers={'Origin':'http://testserver','Authorization':'Basic '+credential})

        def submit(client,prompt,mode='auto'):
            request={'request_key':uuid4().hex,'chat':{'model':'qwen4:latest','content':prompt,
                'project_id':'personal','execution_engine':'v2','tool_mode':mode,'context':8192,
                'output_tokens':512,'context_mode':'recent','think':False,'generation_mode':'manual'}}
            run=send(client,'POST','/api/runs',request)
            check(run['plan']['engine']=='v2','Run did not freeze V2')
            return run['id']

        def wait(client,rid,states,timeout=210):
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline:
                run=send(client,'GET','/api/runs/'+rid+'?project_id=personal&compact=true')
                if run['state'] in states:return run
                if run['state'] in ('completed','failed','cancelled','interrupted','awaiting_approval'):
                    raise AssertionError('Unexpected run state: '+run['state']+'; '+str(run.get('error')))
                time.sleep(.25)
            send(client,'POST','/api/runs/'+rid+'/cancel?project_id=personal')
            raise AssertionError('Timed out waiting for '+','.join(states))

        def approval(client,rid):
            rows=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+rid)['approvals']
            pending=[row for row in rows if row['state']=='pending']
            check(len(pending)==1,'Expected one pending approval')
            check(pending[0]['arguments']=={'value':'phase6-test'},'Unexpected exact arguments')
            return pending[0]

        def decide(client,rid,row,approved):
            path='/api/engine-v2/approvals/'+rid+'/'+row['operation_id']+'/decision'
            send(client,'POST',path,{'project_id':'personal','digest':row['digest'],'approved':approved})

        def ledger(rid):
            with closing(gateway.db()) as db:
                return [dict(x) for x in db.execute('SELECT * FROM tool_operations WHERE run_id=?',(rid,))]

        model_patch=nullcontext() if args.live_qwen else patch.object(model_backend,'stream_turn',scripted_model)
        models_patch=nullcontext() if args.live_qwen else patch.object(gateway,'models',fake_models)
        with patch.object(connectors,'open_catalogs',fixture_catalog), model_patch, models_patch:
            with open_client() as client:
                status=send(client,'GET','/api/engine-v2/status')
                check(status['enabled'] and status['available'] and status['default']=='v1','V2 status contract')
                check(client.get('/assets/engine-v2.js').status_code==200,'V2 JS asset unavailable')
                check(client.get('/assets/engine-v2.css').status_code==200,'V2 CSS asset unavailable')
                send(client,'PATCH','/api/projects/personal',{'settings':{'plugins':[],'memory_mode':'off'}})
                discovered=send(client,'GET','/api/engine-v2/catalog?project_id=personal')['tools']
                check(len(discovered)==2,'Unexpected discovery catalog')
                check(all(t['status']=='unreviewed' for t in discovered),'Discovery granted a tool')
                for tool in discovered:
                    send(client,'POST','/api/engine-v2/review',{'project_id':'personal','server_id':tool['server_id'],
                        'tool_name':tool['tool_name'],'schema_digest':tool['schema_digest'],
                        'connector_revision':tool['connector_revision'],'expected_risk':tool['risk'],
                        'expected_revision':tool['grant_revision'],'action':'review'})
                plain=submit(client,'PLAIN: Reply with exactly ACCEPTANCE-PLAIN. Do not call tools.','off')
                result=wait(client,plain,{'completed'})
                check('ACCEPTANCE-PLAIN' in result['response'] and not ledger(plain),'Plain model acceptance failed')
                print('PASS plain V2 run and assets',flush=True)
                read=submit(client,'READ: Use the available read_probe tool exactly once to retrieve the unknown code. Reply with that actual code.')
                result=wait(client,read,{'completed'})
                check(token in result['response'],'Model did not use the actual read result')
                check(calls==[('read_probe',{})] and len(ledger(read))==1 and ledger(read)[0]['state']=='completed','Read was not dispatched exactly once')
                print('PASS model-selected connector read and acknowledged receipt',flush=True)
                write=submit(client,'WRITE: Use write_probe with exactly {"value":"phase6-test"}. After approval, reply with the actual returned code.')
                wait(client,write,{'awaiting_approval'})
                row=approval(client,write)
                check(state['value'] is None and not ledger(write),'Unapproved mutation dispatched')
                print('PASS exact approval interruption; no mutation before approval',flush=True)

            # Close and reopen FastAPI lifespan and SQLite graph saver, never
            # reuse an in-memory graph checkpoint or invoke the tool manually.
            gateway.lock=asyncio.Lock()
            with open_client() as client:
                wait(client,write,{'awaiting_approval'})
                check(approval(client,write)['digest']==row['digest'],'Approval changed on reopening durable saver')
                decide(client,write,row,True)
                result=wait(client,write,{'completed'})
                check(write_token in result['response'],'Model did not report the actual write receipt')
                check(state['value']=='phase6-test' and state['mutations']==1 and calls.count(('write_probe',{'value':'phase6-test'}))==1,
                      'Approved mutation was not dispatched exactly once')
                check(len(ledger(write))==1 and ledger(write)[0]['state']=='completed','Approved receipt missing')
                print('PASS persisted approval through saver restart and single dispatch',flush=True)

                # Deterministic failure cases are exercised even in live mode
                # without spending extra GPU generation or relying on model prose.
                with patch.object(model_backend,'stream_turn',scripted_model):
                    reject=submit(client,'WRITE: reject fixture mutation')
                    wait(client,reject,{'awaiting_approval'})
                    decide(client,reject,approval(client,reject),False)
                    wait(client,reject,{'completed'})
                    check(not ledger(reject) and len(calls)==2,'Rejected mutation was dispatched')
                    lost=submit(client,'WRITE: simulate ambiguous receipt')
                    wait(client,lost,{'awaiting_approval'})
                    state['fail_next']=True
                    decide(client,lost,approval(client,lost),True)
                    result=wait(client,lost,{'interrupted'})
                    check(result['unknown_tool_outcome'] and not result['resumable'],'Unknown dispatch was resumable')
                    send(client,'POST','/api/runs/'+lost+'/resume?project_id=personal',expected=409)
                    check(len(calls)==3 and state['mutations']==2,'Unknown operation was replayed or fixture did not mutate')
                    rows=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+lost)['approvals']
                    check(len(rows)==1 and rows[0]['state']=='unknown','Lost mutation not marked unknown')
                    print('PASS rejected and unknown mutations never replay',flush=True)
        print('ENGINE_V2_ACCEPTANCE PASS mode='+('live-qwen/synthetic-connector' if args.live_qwen else 'scripted-model/synthetic-connector'),flush=True)


if __name__=='__main__':
    main()
