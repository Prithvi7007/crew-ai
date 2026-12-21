#!/usr/bin/env python3
"""Actual Qwen4 coverage repair on a synthetic, independently known receipt.

The fixture seeds one known fact, deliberately withholds a second and exposes
one reviewed-style read capability only on continuation. Initial model,
coverage review, follow-up tool selection and final synthesis are real Qwen4.
The dispatch is an in-process fixture; hosted/native live gates run separately.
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

from live_release_acceptance import MODEL, MODEL_FILENAME, PROVIDER, LOCK, check, status, model_check, evaluation_active
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
os.environ.update(CREW_INFERENCE_PROVIDER='betelgeuse',BETELGEUSE_URL=PROVIDER,
    BETELGEUSE_MODEL_FILENAME=MODEL_FILENAME,CREW_ENGINE='v2',
    LANGSMITH_TRACING='false',CREW_MODEL_IDLE_SECONDS='120',CREW_MODEL_TOTAL_SECONDS='240')

from live_evaluation import scenario
import answer_grounding
import memory_store
import workspace_store
from engine_v2 import runtime, workflow
from engine_v2.registry import RegistryView
from langgraph.checkpoint.memory import InMemorySaver


async def run(root,available):
    def db():
        c=sqlite3.connect(root/'fixture.sqlite');c.row_factory=sqlite3.Row
        return c
    with closing(db()) as c,c:
        c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        workspace_store.schema(c);memory_store.schema(c)
        mode=workspace_store.project(c,'personal')['settings']['memory_mode']
        revision=memory_store.epoch(c,'personal')
    alpha='ALPHA-'+secrets.token_hex(5);beta='BETA-'+secrets.token_hex(5)
    first={'kind':'mcp','label':'M1','name':'alpha_fixture','text':'Alpha calibration identifier: '+alpha}
    second={'kind':'mcp','label':'M2','name':'beta_fixture','text':'Beta calibration identifier: '+beta}
    question=('What are the exact Alpha and Beta calibration identifiers from these fixture records? '
              'Give both separately with actual source evidence; never guess. If only one is available, state the missing one.')
    req=SimpleNamespace(project_id='personal',conversation_id=None,file_ids=[],content=question,model=MODEL,
        tool_mode='auto',context=16384,output_tokens=1024,think=False)
    schema={'type':'function','function':{'name':'read_beta_fixture',
        'description':'Retrieve the authoritative Beta calibration identifier from its fixture record.',
        'parameters':{'type':'object','properties':{},'additionalProperties':False}}}
    capability=SimpleNamespace(name='read_beta_fixture',adapter='search',schema=schema)
    port=runtime.Ports.__new__(runtime.Ports);port.b={'db':db,'OLLAMA':PROVIDER};port.req=req
    port.plan={'files':[],'history':[]};port.capacity=(req.context-req.output_tokens)*3;port.project='personal'
    port.current_builtins=lambda c:[capability];port.view=lambda c:RegistryView((),())
    finalized=[];dispatches=[]
    async def prepare():
        return {'messages':[{'role':'system','content':'Use only actual fixture evidence. Never guess a calibration identifier. '
                            'Current returned record: '+json.dumps(first)},{'role':'user','content':question}],
                'evidence':{'sources':[first],'python':[],'tool_receipts':[],'warnings':[],'external_attempts':[],
                            'memory':{'mode':mode,'used':[],'episodes':[]}},
                'memory_revision':revision,'metrics':{'eval_count':0,'eval_duration':0,'load_duration':0},
                'generation':0,'pending':[]}
    real_model=port.model
    async def model(state):
        if not state.get('assessment'):
            # Force the initial incomplete *evidence*, not model output; the
            # actual model cannot access the withheld record until reassessment.
            original=port.current_builtins;port.current_builtins=lambda c:[]
            try:return await real_model(state)
            finally:port.current_builtins=original
        return await real_model(state)
    async def dispatch(state,pending):
        call=pending['call'];f=call['function']
        check(state['assessment']['continue'] and 'read_beta_fixture' in state['offered'] and
              f['name']=='read_beta_fixture' and f['arguments']=={},'Unexpected coverage repair operation')
        dispatches.append(f['name'])
        evidence=state['evidence'];sources=list(evidence['sources'])
        if available and second not in sources:sources.append(second)
        result={'label':'M2','text':second['text']} if available else {'error':'Beta fixture has no available record'}
        return {'message':{'role':'tool','tool_name':'read_beta_fixture','tool_call_id':call['id'],
                           'content':json.dumps(result)},'evidence':{**evidence,'sources':sources}}
    async def finalize(state):finalized.append(state)
    port.prepare=prepare;port.model=model;port.dispatch=dispatch;port.finalize=finalize
    graph=workflow.build(port,InMemorySaver())
    result=await graph.ainvoke({}, {'configurable':{'thread_id':'coverage-live'},'recursion_limit':req.context*3},durability='sync')
    history=result['evidence'].get('coverage_history',[])
    check(len(finalized)==1 and result['metrics']['eval_count']>0,'Coverage graph did not finalize exactly once with actual inference')
    check(len({row['basis'] for row in history})==len(history),'Repeated evidence state consumed another assessment')
    model_check(history and history[0]['continue'] and not history[0]['complete'],
          'Actual Qwen4 did not identify the initially missing requirement')
    model_check(dispatches,'Actual Qwen4 did not retrieve missing evidence')
    check(not result['assessment']['continue'],'Coverage graph finalized while requesting continuation')
    model_check(result['assessment']['complete'] is available,
          'Actual Qwen4 did not terminate at the correct coverage boundary')
    answer=result['answer'];review=result['evidence']['grounding_review']
    check(available or beta not in answer,'Unavailable fixture value was invented')
    model_check(alpha in answer and (beta in answer)==available,'Fixture values missing or invented')
    if not evaluation_active() or review.get('status') in ('source_anchors_checked','partial_source_sections'):
        check(answer_grounding.verify_section_receipt(answer,review,result['evidence']['sources']),'Invalid coverage source receipt')
    else:
        check(review.get('status')=='review_unavailable' and not review.get('complete')
              and 'could not produce' in answer.casefold(),'Unverified fixture synthesis was not honest')
    model_check(available or ('Still unverified' in answer and len(history)==1),'Unavailable evidence did not stop honestly')
    print('LIVE_COVERAGE_RESULT',json.dumps({'available':available,'review_states':[
        {'complete':r['complete'],'continue':r['continue'],'basis':r['basis']} for r in history],
        'reason':result['assessment']['stop_reason'],'read_calls':len(dispatches)}),flush=True)


def main():
    start=time.monotonic()
    with open(LOCK,'rb') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='crew-v0188-coverage-') as d:
            with scenario("available missing evidence"):
                asyncio.run(run(Path(d),True))
        with tempfile.TemporaryDirectory(prefix='crew-v0188-coverage-') as d:
            with scenario("unavailable missing evidence"):
                asyncio.run(run(Path(d),False))
    status('actual Qwen4 coverage gap repair and honest no-progress partial answer',start)


if __name__=='__main__':main()
