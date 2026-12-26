"""Explicit, isolated Engine V2 acceptance; never import a production DB/config.

Run from a clean candidate source tree with its V2 dependencies installed:
  python scripts/engine_v2_acceptance.py
  python scripts/engine_v2_acceptance.py --live-qwen --thinking standard --lock-path /run/crew-ai-inference/model.lock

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


def verify_receipt(row, expected_code):
    """Match the actual connector receipt, not just the existence of a row."""
    check(row.get('state')=='completed', 'Expected acknowledged receipt')
    try:
        receipt=json.loads(row['result_json'])
        result=receipt['result']
        valid=(receipt['kind']=='mcp' and result['isError'] is False
               and result['content']==[{'type':'text','text':expected_code}]
               and result['structuredContent'] is None)
    except (KeyError,TypeError,ValueError):
        valid=False
    check(valid, 'Receipt does not match the expected synthetic connector result')


def verify_pending_write(approval, calls, rows, state, read_code):
    """Reads before an interrupted write are valid; the exact write must not be claimed."""
    # Only synthetic names and ledger states are logged; no token or arguments.
    diagnostic={'pending_operation':approval.get('operation_id'),
                'calls':[name for name,_ in calls],
                'ledger':[(row.get('operation'),row.get('state')) for row in rows],
                'mutations':state['mutations'],'fixture_changed':state['value'] is not None}
    print('WRITE_GATE_DIAGNOSTIC '+json.dumps(diagnostic,sort_keys=True),flush=True)
    check(approval.get('state')=='pending' and approval.get('tool_name')=='write_probe',
          'Expected pending write approval')
    check(state['mutations']==0 and state['value'] is None,'Unapproved mutation changed fixture')
    check(all(call==('read_probe',{}) for call in calls),'Unapproved mutation invocation detected')
    check(all(row['operation']!=approval['operation_id'] for row in rows),
          'Pending write already has a dispatch claim')
    check(len(rows)==len(calls),'Unaccounted pre-approval dispatch receipt')
    for row in rows:
        verify_receipt(row,read_code)


def verify_completed_write(approval, calls, rows, state, read_code, write_code):
    """The exact approved operation must have its own completed write receipt."""
    write_call=('write_probe',{'value':'phase6-test'})
    check(calls.count(write_call)==1 and all(call in (write_call,('read_probe',{})) for call in calls),
          'Approved write did not dispatch exactly once')
    check(state['mutations']==1 and state['value']=='phase6-test','Unexpected mutation count or value')
    writes=[row for row in rows if row['operation']==approval['operation_id']]
    check(len(writes)==1 and len(rows)==len(calls),'Approved receipt missing or unaccounted dispatch')
    verify_receipt(writes[0],write_code)
    for row in rows:
        if row['operation']!=approval['operation_id']:
            verify_receipt(row,read_code)


def describe_model_result(item, offered, secret_values):
    """Report synthetic model selections without logging argument values or tokens."""
    def safe(value):
        value=str(value)
        for secret in secret_values:
            if secret:
                value=value.replace(secret,'[redacted]')
        return value[:300]

    selected=[]
    for call in item.get('tool_calls') or []:
        function=call.get('function',{}) if isinstance(call,dict) else {}
        if not isinstance(function,dict):
            function={}
        arguments=function.get('arguments')
        selected.append({'name':safe(function.get('name','')),
                         'argument_keys':sorted(safe(key) for key in arguments) if isinstance(arguments,dict) else None,
                         'matches_write_args':arguments=={'value':'phase6-test'},
                         'matches_read_args':arguments=={}})
    return {'offered':[safe(tool['function']['name']) for tool in offered or []],
            'selected':selected,'done_reason':safe(item.get('done_reason','')),
            'answer_preview':safe(item.get('text',''))}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--live-qwen',action='store_true')
    mode.add_argument('--browser',action='store_true')
    mode.add_argument('--bridge-read',action='store_true')
    parser.add_argument('--thinking',choices=('standard','smart'),default='standard')
    parser.add_argument('--omit-write-in-synthesis',action='store_true',
                        help='Scripted regression: omit a known write result from model synthesis.')
    parser.add_argument('--lock-path',help='Existing shared inference lock; required for real model runs')
    parser.add_argument('--browser-executable',help='Optional installed Chromium executable for --browser')
    args=parser.parse_args()
    if args.live_qwen and not args.lock_path:parser.error('Live qualification requires the existing shared inference lock.')
    if args.omit_write_in_synthesis and (args.live_qwen or args.browser or args.bridge_read):
        parser.error('The omission regression is only for the scripted fixture.')
    if args.bridge_read:
        parser.error('In-product Development Bridge acceptance is retired in CREW AI 0.18. Use the synthetic connector acceptance instead.')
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
        origin='https://testserver' if args.browser else 'http://testserver'
        os.environ.update(HOME=scratch,CREW_AI_DB=str(directory/'acceptance.sqlite'),CREW_AI_USER='acceptance',
            CREW_AI_PASSWORD=password,CREW_AI_ORIGIN=origin,CREW_ENGINE='v2',
            CREW_INFERENCE_PROVIDER='betelgeuse',BETELGEUSE_URL='http://127.0.0.1:18080',
            CREW_MODEL_IDLE_SECONDS='90',CREW_MODEL_TOTAL_SECONDS='180',CREW_MEMORY_DEFAULT_MODE='off',
            LANGSMITH_TRACING='false',PYTHONUNBUFFERED='1')
        if args.live_qwen:
            os.environ.update(CREW_AI_INFERENCE_LOCK=args.lock_path,CREW_MODEL_IDLE_SECONDS='120',CREW_MODEL_TOTAL_SECONDS='600')
        import app as gateway
        from fastapi.testclient import TestClient
        from engine_v2 import connectors, runtime, catalog, registry
        import model_backend
        import answer_grounding
        model_trace=directory/'actual_model.jsonl'
        from scripts.live_model_contract import install_observer,cursor,evidence_since
        if args.live_qwen:
            import betelgeuse_backend
            install_observer(betelgeuse_backend,model_trace,'Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf')
        def verify_live(offset,case,native=False):
            if not args.live_qwen:return
            evidence=evidence_since(model_trace,offset,args.thinking=='smart')
            check(not native or evidence['native_tool_requests']>0,'Actual native model tool request not observed')
            print('ACTUAL_MODE_EVIDENCE '+json.dumps({'case':case,**evidence},sort_keys=True),flush=True)

        check(gateway.DB==directory/'acceptance.sqlite','Database isolation failed')
        check(runtime.available(),'V2 dependencies unavailable')
        sid='acceptance-fixture'
        rev='acceptance-connection-v1'
        schema={'type':'object','properties':{'value':{'type':'string'}},'required':['value'],'additionalProperties':False}
        tools=catalog.normalize_catalog(sid,[
            {'name':'read_probe','description':'Return the unknown synthetic acceptance code. Call with no arguments.',
             'inputSchema':{'type':'object','properties':{},'additionalProperties':False},
             'annotations':{'readOnlyHint':True}},
            {'name':'write_probe','description':'Request setting the synthetic acceptance value. Calling this function initiates a gateway-managed approval request; the gateway waits for operator approval before dispatching any mutation.',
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
            def validate_arguments(self,server,name,arguments):
                check(server==sid and name in aliases,'Unexpected connector argument scope')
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
            if kwargs.get('format_schema') is not None:
                check(not tools,'Structured planning or synthesis exposed native tools')
                schema=kwargs['format_schema']
                request=json.loads(messages[-1]['content'])
                # The deterministic model fixture must answer every structured
                # stage of the real adaptive graph; it never invokes tools itself.
                names=['read_probe'] if req.content.startswith('READ') else ['write_probe']
                if req.content.startswith('WRITE: Use write_probe') and 'read_probe' in req.content:names=['read_probe','write_probe']
                objectives={name:('Retrieve synthetic acceptance code' if name=='read_probe'
                                 else 'Set synthetic acceptance value') for name in names}
                if 'objectives' in schema['properties']:
                    check(request['request']==req.content,'Planning did not use the current request')
                    keys=['g'+str(i+1) for i in range(len(names))]
                    reviewed={row['alias'] for row in request['reviewed_tools']}
                    check(all(aliases[name] in reviewed for name in names),'Planner lacks reviewed fixture tools')
                    rows=[{'id':key,'source':name if name in req.content else req.content.split(': ',1)[1].rstrip('.'),
                           'goal':objectives[name],'alias':aliases[name],
                           'arguments':{} if name=='read_probe' else {'value':'phase6-test'},
                           'depends_on':keys[:i]} for i,(key,name) in enumerate(zip(keys,names))]
                    deliverables=[clause for clause in
                        ('Reply with that actual code','reply with the actual returned code')
                        if clause in req.content]
                    yield terminal(json.dumps({'objectives':rows,'answer_requirements':deliverables,
                        'scope':{'servers':[],'read_only':False,'wait_for_jobs':True}}),[])
                    return
                rows=request['sources']
                check(bool(rows),'Synthesis did not receive current sources')
                check(set(schema['properties'])=={'sections','next_read'},'Unexpected synthesis schema')
                choices=schema['properties']['sections']['items']['properties']['sources']['items']['enum']
                check(choices==[source['id'] for source in rows],'Schema did not constrain source IDs to current receipts')
                sections=[]
                for source in rows:
                    expected={'read_probe':token,'write_probe':write_token}.get(source['name'])
                    check(source['kind']=='mcp' and expected is not None and source['text']==expected,
                          'Synthesis did not receive the actual decoded connector evidence')
                    if (args.omit_write_in_synthesis and source['name']=='write_probe'
                            and any(r['name']=='read_probe' for r in rows)):
                        # Reproduce the failure: the selected read is valid,
                        # but the write receipt was never selected by the model.
                        continue
                    sections.append({'text':'Fixture result: '+expected,'sources':[source['id']]})
                yield terminal(json.dumps({'sections':sections,'next_read':''}),[])
                return
            if messages[-1]['role']=='tool':
                content=messages[-1]['content']
                yield terminal('Fixture result: '+content,[])
                return
            if req.content.startswith('PLAIN'):
                check(not tools,'Tool-off run exposed tools')
                yield terminal('ACCEPTANCE-PLAIN',[])
                return
            names=['read_probe'] if req.content.startswith('READ') else ['write_probe']
            # Deliberately reproduce a read followed by an approval-bound write
            # in the same batch; the waiting write must not invalidate the read.
            if req.content.startswith('WRITE: Use write_probe') and 'read_probe' in req.content:
                names=['read_probe','write_probe']
            offered={t['function']['name'] for t in tools or []}
            check(all(aliases[name] in offered for name in names),'Expected reviewed tool not exposed')
            yield terminal('',[{'id':f'acceptance-call-{i}','type':'function','function':{'name':aliases[name],
                'arguments':{} if name=='read_probe' else {'value':'phase6-test'}}}
                for i,name in enumerate(names)])

        def send(client,method,path,body=None,expected=200):
            response=client.request(method,path,json=body) if body is not None else client.request(method,path)
            check(response.status_code==expected,f'{method} {path}: expected HTTP {expected}, got {response.status_code}')
            return response.json() if response.content else None

        def open_client():
            credential=base64.b64encode(('acceptance:'+password).encode()).decode()
            return TestClient(gateway.app,base_url=origin,headers={'Origin':origin,'Authorization':'Basic '+credential})

        def submit(client,prompt,mode='auto'):
            request={'request_key':uuid4().hex,'chat':{'model':'qwen4:latest','content':prompt,
                'project_id':'personal','execution_engine':'v2','tool_mode':mode,'context':16384 if args.live_qwen else 8192,
                'output_tokens':2048 if args.live_qwen else 512,'context_mode':'recent','think':args.thinking=='smart','generation_mode':'manual'}}
            run=send(client,'POST','/api/runs',request)
            check(run['plan']['engine']=='v2','Run did not freeze V2')
            return run['id']

        def wait(client,rid,states,timeout=210):
            deadline=time.monotonic()+(1200 if args.live_qwen else timeout)
            while time.monotonic()<deadline:
                run=send(client,'GET','/api/runs/'+rid+'?project_id=personal&compact=true')
                if run['state'] in states:return run
                if run['state'] in ('completed','failed','cancelled','interrupted','awaiting_approval'):
                    rows=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+rid)['approvals']
                    diagnostic={'state':run['state'],'expected':sorted(states),
                                'fixture_calls':[name for name,_ in calls],
                                'mutations':state['mutations'],'fixture_changed':state['value'] is not None,
                                'ledger':[(entry['operation'],entry['state']) for entry in ledger(rid)],
                                'approvals':[(entry['operation_id'],entry['tool_name'],entry['state']) for entry in rows]}
                    print('UNEXPECTED_RUN_DIAGNOSTIC '+json.dumps(diagnostic,sort_keys=True),flush=True)
                    raise AssertionError('Unexpected run state: '+run['state'])
                time.sleep(.25)
            send(client,'POST','/api/runs/'+rid+'/cancel?project_id=personal')
            raise AssertionError('Timed out waiting for '+','.join(states))

        def verify_synthesis(run,code):
            evidence=run['evidence']
            review=evidence.get('grounding_review',{})
            check(review.get('status')=='source_anchors_checked','Final answer did not pass source synthesis')
            check(review.get('method')=='structured_source_sections' and answer_grounding.verify_section_receipt(run['response'],review,evidence['sources']),
                  'Final answer lacks valid server evidence ID provenance')
            check(any(code in a['quote'] for a in review['anchors']),'Final answer lacks actual code anchor')
            check(not evidence['verification']['synthesis_fallback'],'Final answer fell back to raw excerpts')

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

        real_stream_turn=model_backend.stream_turn

        async def observed_model(*args,**kwargs):
            async for item in real_stream_turn(*args,**kwargs):
                if item.get('type')=='model_result':
                    trace=describe_model_result(item,kwargs.get('tools'),(password,token,write_token))
                    print('LIVE_MODEL_TRACE '+json.dumps(trace,sort_keys=True),flush=True)
                yield item

        model_patch=patch.object(model_backend,'stream_turn',observed_model if args.live_qwen else scripted_model)
        async def fake_health():
            return {'state':'ready','reason':None,'checked_at':time.time(),'last_success_at':time.time(),
                    'models':await fake_models()}

        models_patch=nullcontext() if args.live_qwen else patch.object(gateway,'models',fake_models)
        with patch.object(connectors,'open_catalogs',fixture_catalog), model_patch, models_patch:
            if args.browser:
                from scripts.engine_v2_browser_acceptance import run_browser
                with patch.object(gateway.health_probe,'snapshot',fake_health),open_client() as client:
                    run_browser(client,calls=calls,state=state,read_code=token,write_code=write_token,
                                ledger=ledger,executable=args.browser_executable)
                return
            with open_client() as client:
                status=send(client,'GET','/api/engine-v2/status')
                check(status['enabled'] and status['available'] and status['default']=='v2','V2 status contract')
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
                plain_offset=cursor(model_trace)
                plain=submit(client,'PLAIN: Reply with exactly ACCEPTANCE-PLAIN. Do not call tools.','off')
                result=wait(client,plain,{'completed'})
                check('ACCEPTANCE-PLAIN' in result['response'] and not ledger(plain),'Plain model acceptance failed')
                verify_live(plain_offset,'plain')
                print('PASS plain V2 run and assets',flush=True)
                read_offset=cursor(model_trace)
                read=submit(client,'READ: Use the available read_probe tool exactly once to retrieve the unknown code. Reply with that actual code.')
                result=wait(client,read,{'completed'})
                check(token in result['response'],'Model did not use the actual read result')
                verify_synthesis(result,token)
                check(calls==[('read_probe',{})] and len(ledger(read))==1 and ledger(read)[0]['state']=='completed','Read was not dispatched exactly once')
                verify_live(read_offset,'native-read',native=True)
                print('PASS model-selected connector read and acknowledged receipt',flush=True)
                write_offset=cursor(model_trace)
                write_start=len(calls)
                write=submit(client,'WRITE: Use write_probe with exactly {"value":"phase6-test"} after calling read_probe once to retrieve the unknown code. Initiate the native tool calls now. The gateway will pause before executing the write and request operator approval. Do not wait for a separate chat approval before proposing the tool call. After the gateway resumes, reply with the actual returned code.')
                wait(client,write,{'awaiting_approval'})
                row=approval(client,write)
                pre_calls=list(calls[write_start:])
                pre_ledger={entry['operation']:entry for entry in ledger(write)}
                verify_pending_write(row,pre_calls,list(pre_ledger.values()),state,token)
                print('PASS exact approval interruption; no mutation before approval',flush=True)

            # Close and reopen FastAPI lifespan and SQLite graph saver, never
            # reuse an in-memory graph checkpoint or invoke the tool manually.
            if args.live_qwen:
                from inference_slot import SharedInferenceSlot
                gateway.lock=SharedInferenceSlot(args.lock_path)
            else:gateway.lock=asyncio.Lock()
            with open_client() as client:
                wait(client,write,{'awaiting_approval'})
                restored=approval(client,write)
                check(restored['digest']==row['digest'],'Approval changed on reopening durable saver')
                check(calls[write_start:]==pre_calls and
                      {entry['operation']:entry for entry in ledger(write)}==pre_ledger,
                      'A completed read or pending write replayed during saver restart')
                verify_pending_write(restored,calls[write_start:],ledger(write),state,token)
                decide(client,write,row,True)
                result=wait(client,write,{'completed'})
                # Record independent post-decision diagnostics even when
                # the answer assertion fails. Never log arguments, prose, or
                # fixture token values.
                post_rows=ledger(write)
                post_approvals=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+write)['approvals']
                try:
                    verify_completed_write(row,calls[write_start:],post_rows,state,token,write_token)
                    effect_verified=True
                except AssertionError:effect_verified=False
                review=result['evidence'].get('grounding_review',{})
                print('POST_DECISION_DIAGNOSTIC '+json.dumps({
                    'state':result['state'],'effect_verified':effect_verified,
                    'fixture_calls':[name for name,_ in calls[write_start:]],
                    'mutations':state['mutations'],
                    'ledger_states':[r['state'] for r in post_rows],
                    'approval_states':[a['state'] for a in post_approvals],
                    'answer_contains_receipt':write_token in result['response'],
                    'anchor_contains_receipt':any(write_token in a['quote'] for a in review.get('anchors',[])),
                    'operation_outcome_states':[r['status'] for r in result['evidence'].get('operation_outcome_receipt',{}).get('rows',[])],
                },sort_keys=True),flush=True)
                check(write_token in result['response'],'Model did not report the actual write receipt')
                verify_synthesis(result,write_token)
                verify_completed_write(row,calls[write_start:],ledger(write),state,token,write_token)
                final_approvals=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+write)['approvals']
                check(len(final_approvals)==1 and final_approvals[0]['operation_id']==row['operation_id']
                      and final_approvals[0]['state']=='completed','Exact approval was not completed')
                verify_live(write_offset,'native-approved-fixture',native=True)
                print('PASS persisted approval through saver restart and single dispatch',flush=True)

                # Deterministic failure cases are exercised even in live mode
                # without spending extra GPU generation or relying on model prose.
                with patch.object(model_backend,'stream_turn',scripted_model):
                    reject_start=len(calls)
                    reject=submit(client,'WRITE: reject fixture mutation')
                    wait(client,reject,{'awaiting_approval'})
                    decide(client,reject,approval(client,reject),False)
                    wait(client,reject,{'completed'})
                    check(not ledger(reject) and len(calls)==reject_start and state['mutations']==1,'Rejected mutation was dispatched')
                    lost_start=len(calls)
                    lost=submit(client,'WRITE: simulate ambiguous receipt')
                    wait(client,lost,{'awaiting_approval'})
                    state['fail_next']=True
                    lost_approval=approval(client,lost)
                    decide(client,lost,lost_approval,True)
                    result=wait(client,lost,{'interrupted'})
                    check(result['unknown_tool_outcome'] and not result['resumable'],'Unknown dispatch was resumable')
                    send(client,'POST','/api/runs/'+lost+'/resume?project_id=personal',expected=409)
                    check(calls[lost_start:]==[('write_probe',{'value':'phase6-test'})] and state['mutations']==2,
                          'Unknown operation was replayed or fixture did not mutate')
                    unknown_ledger=ledger(lost)
                    check(len(unknown_ledger)==1 and unknown_ledger[0]['operation']==lost_approval['operation_id']
                          and unknown_ledger[0]['state']=='started','Unknown write ledger was not retained')
                    rows=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+lost)['approvals']
                    check(len(rows)==1 and rows[0]['state']=='unknown','Lost mutation not marked unknown')
                    print('PASS rejected and unknown mutations never replay',flush=True)
        print('ENGINE_V2_ACCEPTANCE PASS mode='+('live-qwen/'+args.thinking+'/synthetic-connector' if args.live_qwen else 'scripted-model/synthetic-connector'),flush=True)


if __name__=='__main__':
    main()
