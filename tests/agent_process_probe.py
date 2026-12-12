"""Subprocess-only crash probe. Providers and Python execution are synthetic; checkpoints are real."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import aiosqlite
import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langsmith.run_helpers import tracing_context
import app as a
import agent_workflow as w
import agent_ledger
import python_tools

path,phase=sys.argv[1:];a.DB=Path(path);trace=a.DB.with_suffix('.trace')

def record(kind):
    with trace.open('a') as f:f.write(kind+'\n');f.flush();os.fsync(f.fileno())

real=httpx.AsyncClient

def provider(request):
    body=json.loads(request.content);record('model')
    if any(m['role']=='tool' for m in body['messages']):event={'message':{'content':'The result is 42.'},'done':True,'eval_count':5}
    else:event={'message':{'tool_calls':[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}]},'done':True,'eval_count':3}
    return httpx.Response(200,text=json.dumps(event)+'\n')

httpx.AsyncClient=lambda *args,**kwargs:real(transport=httpx.MockTransport(provider))
async def ready():return True
async def python(code,inputs):
    record('python')
    if phase=='unknown':os._exit(42)
    return {'code':code,'stdout':'42\n','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
python_tools.ready=ready;python_tools.run=python

if phase=='receipt':
    original=agent_ledger.complete
    def complete(c,*args):original(c,*args);c.commit();os._exit(43)
    agent_ledger.complete=complete

async def main():
    with closing(a.db()) as c,c:
        row=c.execute("SELECT * FROM analysis_runs WHERE id='run'").fetchone()
        if row is None:
            req=a.Chat(model='fixture',content='Calculate 6 * 7',python=True)
            plan={'project_id':'personal','project_name':'Personal','instructions':'','enabled':['files','web','python'],
                  'plugins':[],'files':[],'memory_mode':'explicit','workflow_version':1,'conversation_id':'saved',
                  'history':[],'history_omitted':0,'history_through':0}
            c.execute('''INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated,application_revision)
                VALUES('run','run','fixture','personal',?,?,'running',0,0,?)''',(req.model_dump_json(),json.dumps(plan),a.REVISION))
        else:req=a.Chat.model_validate_json(row['request_json']);plan=json.loads(row['plan_json'])
    async with aiosqlite.connect(str(a.DB.with_suffix('.graph.sqlite3'))) as conn:
        saver=AsyncSqliteSaver(conn,serde=JsonPlusSerializer(allowed_msgpack_modules=[]));await saver.setup()
        graph=w.build(vars(a),req,plan,'run',saver)
        with tracing_context(enabled=False):
            snap=await graph.aget_state(w.config('run'))
            async for item in graph.astream(None if snap.values else {},w.config('run'),stream_mode='custom',durability='sync',
                                           interrupt_after=['tools'] if phase=='checkpoint' else None):
                if item['type']=='done' and phase=='commit':os._exit(44)
    print('completed probe')

asyncio.run(main())
