#!/usr/bin/env python3
"""Actual Qwen4 >32 sequential native tool rounds through V2 Ports.model.

Only deterministic in-process fixture tool dispatch is synthetic. The model,
native tool-call parsing, graph, checkpoint, context fitting and stop
policy are real. Full hosted MCP/synthesis gates are run separately using
live_v0186_acceptance.py unchanged.
"""
import asyncio
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace

from live_release_acceptance import MODEL, MODEL_FILENAME, PROVIDER, LOCK, check, status, model_check
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ.update(CREW_INFERENCE_PROVIDER='betelgeuse',BETELGEUSE_URL=PROVIDER,
                  BETELGEUSE_MODEL_FILENAME=MODEL_FILENAME,CREW_ENGINE='v2',
                  LANGSMITH_TRACING='false',CREW_MODEL_IDLE_SECONDS='120',CREW_MODEL_TOTAL_SECONDS='240')

from engine_v2 import runtime, workflow
from engine_v2.registry import RegistryView
from langgraph.checkpoint.memory import InMemorySaver
import workspace_store

RECORDS=35  # fixture size, deliberately exceeds the former production cap


async def traverse(root):
    def db():
        connection=sqlite3.connect(root/'fixture.sqlite')
        connection.row_factory=sqlite3.Row
        return connection
    with closing(db()) as c,c:workspace_store.schema(c)
    keys=[secrets.token_hex(4) for _ in range(RECORDS)]
    at=0;completed=[]
    prompt=('Traverse the linked record chain by calling lookup_record exactly once per turn. '
            'Start with key '+keys[0]+'. Use only the next_key returned by each tool result. '
            'Do not guess or stop early; when next_key is null, answer with the completion marker '
            'CHAIN_COMPLETE and a brief confirmation.')
    req=SimpleNamespace(project_id='personal',conversation_id=None,file_ids=[],content=prompt,
                        model=MODEL,tool_mode='auto',context=32768,output_tokens=512,think=False)
    schema={'type':'function','function':{'name':'lookup_record','description':
        'Retrieve one record by its exact key. Its next_key is required to retrieve the next record.',
        'parameters':{'type':'object','properties':{'key':{'type':'string'}},
                      'required':['key'],'additionalProperties':False}}}
    port=runtime.Ports.__new__(runtime.Ports)
    port.b={'db':db,'OLLAMA':PROVIDER};port.req=req;port.plan={'files':[]}
    port.capacity=(req.context-req.output_tokens)*3;port.project='personal'
    port.current_builtins=lambda c:[SimpleNamespace(name='lookup_record',schema=schema)]
    port.view=lambda c:RegistryView((),())
    async def prepare():
        return {'messages':[{'role':'system','content':'Follow the current user request using the supplied tool. '
            'Retrieve every linked record before the final response.'},{'role':'user','content':prompt}],
            'evidence':{'sources':[],'python':[],'tool_receipts':[],'warnings':[],'external_attempts':[]},
            'metrics':{'eval_count':0,'eval_duration':0,'load_duration':0},'generation':0,'pending':[]}
    async def dispatch(state,pending):
        nonlocal at
        call=pending['call'];f=call['function']
        check('lookup_record' in state['offered'] and f['name']=='lookup_record'
              and at<RECORDS and f['arguments']=={'key':keys[at]},'Unexpected fixture call or repeated key')
        result={'record':at+1,'next_key':keys[at+1] if at+1<RECORDS else None}
        at+=1
        evidence={**state['evidence'],'sources':state['evidence']['sources']+[
            {'kind':'mcp','label':'M'+str(at),'name':'lookup_record','text':json.dumps(result)}]}
        return {'message':{'role':'tool','tool_name':'lookup_record','tool_call_id':call['id'],
                           'content':json.dumps(result)},'evidence':evidence}
    async def finalize(state):completed.append(state)
    async def assess(state):return {}  # separate live coverage fixture exercises the real assessment
    port.prepare=prepare;port.dispatch=dispatch;port.assess=assess;port.finalize=finalize
    graph=workflow.build(port,InMemorySaver())
    await graph.ainvoke({}, {'configurable':{'thread_id':'adaptive-live-fixture'},
                             'recursion_limit':req.context*3}, durability='sync')
    check(len(completed)==1,'Traversal graph did not finalize exactly once')
    result=completed[0]
    check(result['metrics']['eval_count']>0,'Traversal did not use actual Qwen4 inference')
    model_check(at==RECORDS,'Actual Qwen4 traversal ended before every record')
    model_check(result['generation']>32 and not result['evidence'].get('execution_limit')
          and 'CHAIN_COMPLETE' in result['answer'],'Actual Qwen4 did not finalize the long traversal')
    print('ACTUAL_QWEN4_ROUNDS',result['generation'],'FIXTURE_READS',at,flush=True)


def main():
    started=time.monotonic()
    # Share the real existing model lock, but never use production account data.
    with open(LOCK,'rb') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='crew-v0187-adaptive-') as d:
            asyncio.run(traverse(Path(d)))
    status('actual Qwen4 adaptive native tool traversal beyond 32 rounds',started)


if __name__=='__main__':main()
