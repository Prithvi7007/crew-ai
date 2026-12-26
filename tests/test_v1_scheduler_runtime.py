"""Integration of the queue worker with the real inference lease."""
import asyncio
import json
import sqlite3
from contextlib import closing, suppress

import pytest
from analysis_runs import Runs
from engine_v2.operations import InferenceLease


def test_parked_external_wait_allows_other_conversation(tmp_path):
    async def scenario():
        path=tmp_path/'queue.sqlite3'
        def db():
            c=sqlite3.connect(path)
            c.row_factory=sqlite3.Row
            return c
        with closing(db()) as c,c:
            c.execute('''CREATE TABLE analysis_runs(id TEXT PRIMARY KEY,request_key TEXT,
                request_json TEXT,plan_json TEXT,project_id TEXT,state TEXT,created REAL,
                updated REAL,application_revision TEXT,error TEXT)''')
            for i in ('first','second'):
                c.execute('INSERT INTO analysis_runs VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (i,i,json.dumps({'conversation_id':i}),json.dumps({'engine':'v2'}),'personal','queued',1,1,'rev',None))
        manager=Runs({'db':db,'REVISION':'rev'})
        lock=asyncio.Lock()
        parked=asyncio.Event();resume=asyncio.Event();second_completed=asyncio.Event()
        holders=0;peak=0
        async def simulate(identifier):
            nonlocal holders,peak
            with closing(db()) as c,c:
                c.execute("UPDATE analysis_runs SET state='running' WHERE id=?",(identifier,))
            async with InferenceLease(lock,{}) as lease:
                holders+=1;peak=max(peak,holders)
                if identifier=='first':
                    holders-=1;lease.park();parked.set()
                    await resume.wait()
                    await lease.acquire();holders+=1;peak=max(peak,holders)
                holders-=1
            with closing(db()) as c,c:
                c.execute("UPDATE analysis_runs SET state='completed' WHERE id=?",(identifier,))
            if identifier=='second':second_completed.set()
        manager.execute=simulate
        worker=asyncio.create_task(manager.worker())
        try:
            await asyncio.wait_for(parked.wait(),2)
            await asyncio.wait_for(second_completed.wait(),2)
            assert not resume.is_set()
            assert peak==1
            resume.set()
            for _ in range(100):
                with closing(db()) as c:
                    if c.execute("SELECT state FROM analysis_runs WHERE id='first'").fetchone()[0]=='completed':break
                await asyncio.sleep(.01)
            else:pytest.fail('First run failed to resume')
        finally:
            manager.stopping=True;worker.cancel()
            with suppress(asyncio.CancelledError):await worker
        assert not lock.locked()
    asyncio.run(scenario())
