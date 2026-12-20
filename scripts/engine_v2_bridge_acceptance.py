"""Opt-in live acceptance of one read-only CREW Development Bridge operation.

Call only after explicit approval of the exact isolated command and repository
scope. No production credential, write tool, deployment or arbitrary command.
The real SDK transport/discovery/review/dispatch pipeline is not mocked.
Model selection is deterministic to isolate connector compatibility.
"""
import base64
from contextlib import closing
import json
import secrets
import time
from unittest.mock import patch
from uuid import uuid4

TOOL='crew_repo_status'
ARGUMENTS={'repository':'crew-ai'}
ACK='BRIDGE-READ-ACK'


def run_bridge_read(gateway,password):
    import mcp_direct
    import model_backend
    from engine_v2 import catalog
    from fastapi.testclient import TestClient

    # The runner cleared inherited environment and uses a fresh database.
    assert not mcp_direct.records(),'Expected empty isolated connector storage'
    sid='direct-'+secrets.token_hex(8)
    # This one pre-existing local endpoint is explicitly allowed by the
    # normal direct endpoint validator. Never probe a different endpoint.
    mcp_direct.save({'id':sid,'endpoint':mcp_direct.LOCAL,'token':'',
                     'epoch':secrets.token_hex(32),'tools':[],'reviews':{}})
    alias=catalog.model_alias(sid,TOOL)
    proposals=[]

    async def models():
        return [{'name':'qwen4:latest','size':None}]

    async def model(ollama,req,messages,*,tools=None,**kwargs):
        if messages[-1]['role']=='tool':
            text=ACK
            calls=[]
        else:
            offered={tool['function']['name'] for tool in tools or []}
            assert offered=={alias},'Only the reviewed repository-status tool may be offered'
            assert not proposals,'Refusing a second external proposal'
            proposals.append(1)
            text=''
            calls=[{'id':'bridge-read-acceptance','type':'function',
                    'function':{'name':alias,'arguments':ARGUMENTS.copy()}}]
        yield {'type':'model_result','text':text,'tool_calls':calls,
               'metrics':{'eval_count':1,'eval_duration':1,'load_duration':0},
               'done_reason':'tool_calls' if calls else 'stop'}

    def send(client,method,path,body=None):
        result=client.request(method,path,json=body) if body is not None else client.request(method,path)
        assert result.status_code==200,f'Unexpected HTTP {result.status_code} for {method} {path}'
        return result.json()

    def ledger(rid):
        with closing(gateway.db()) as db:
            return [dict(row) for row in db.execute('SELECT * FROM tool_operations WHERE run_id=?',(rid,))]

    credential=base64.b64encode(('acceptance:'+password).encode()).decode()
    with patch.object(gateway,'models',models),patch.object(model_backend,'stream_turn',model):
        with TestClient(gateway.app,headers={'Origin':'http://testserver','Authorization':'Basic '+credential}) as client:
            send(client,'PATCH','/api/projects/personal',{'settings':{'plugins':[],'memory_mode':'off'}})
            data=send(client,'GET','/api/engine-v2/catalog?project_id=personal')
            rows=[row for row in data['tools'] if row['server_id']==sid and row['tool_name']==TOOL]
            if len(rows)!=1:
                print('BRIDGE_DISCOVERY_BLOCKED '+json.dumps({'catalog_count':len(data['tools']),
                    'diagnostic_count':len(data['diagnostics'])}),flush=True)
                raise AssertionError('Real local Bridge repository-status tool not discovered')
            row=rows[0]
            assert row['status']=='unreviewed'
            catalog.schema_validator(row['input_schema']).validate(ARGUMENTS)
            print('PASS actual Bridge SDK catalog discovery; repository-status risk='+row['risk'],flush=True)
            send(client,'POST','/api/engine-v2/review',{'project_id':'personal','server_id':sid,
                'tool_name':TOOL,'schema_digest':row['schema_digest'],'connector_revision':row['connector_revision'],
                'expected_risk':row['risk'],'expected_revision':row['grant_revision'],'action':'review'})
            run=send(client,'POST','/api/runs',{'request_key':uuid4().hex,'chat':{
                'model':'qwen4:latest','content':'Retrieve the isolated CREW AI development repository status.',
                'project_id':'personal','execution_engine':'v2','tool_mode':'auto','context':8192,
                'output_tokens':512,'context_mode':'recent','think':False,'generation_mode':'manual'}})
            assert run['plan']['engine']=='v2'
            rid=run['id']
            approved=False
            deadline=time.monotonic()+210
            while time.monotonic()<deadline:
                run=send(client,'GET','/api/runs/'+rid+'?project_id=personal&compact=true')
                if run['state']=='completed':
                    break
                if run['state']=='awaiting_approval' and not approved:
                    approvals=send(client,'GET','/api/engine-v2/approvals?project_id=personal&run_id='+rid)['approvals']
                    pending=[entry for entry in approvals if entry['state']=='pending']
                    assert len(pending)==1 and pending[0]['server_id']==sid and pending[0]['tool_name']==TOOL
                    assert pending[0]['arguments']==ARGUMENTS and not ledger(rid)
                    # This is the one explicitly approved harmless status read,
                    # even if the external server lacks read-only annotations.
                    entry=pending[0]
                    send(client,'POST','/api/engine-v2/approvals/'+rid+'/'+entry['operation_id']+'/decision',
                         {'project_id':'personal','digest':entry['digest'],'approved':True})
                    approved=True
                elif run['state'] in ('failed','cancelled','interrupted'):
                    raise AssertionError('External read ended in '+run['state'])
                time.sleep(.25)
            else:
                send(client,'POST','/api/runs/'+rid+'/cancel?project_id=personal')
                raise AssertionError('Timed out waiting for external read; do not retry')
            entries=ledger(rid)
            assert ACK in run['response'] and proposals==[1] and len(entries)==1
            assert entries[0]['state']=='completed','Expected acknowledged external operation'
            receipt=json.loads(entries[0]['result_json'])
            assert receipt['kind']=='mcp' and receipt['result']['isError'] is False
            assert receipt['result']['content'] or receipt['result']['structuredContent'] is not None
            assert approved==(row['risk']=='approval_required'),'Unexpected approval behavior'
            print('PASS actual Bridge single read-only operation and durable receipt; no result contents logged',flush=True)
    print('ENGINE_V2_BRIDGE_READ_ACCEPTANCE PASS',flush=True)
