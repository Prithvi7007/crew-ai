"""Authenticated project memory management; all writes are explicit user actions here."""
from contextlib import closing
import json
from typing import Literal
from fastapi import Depends,HTTPException,Query,Response
from pydantic import BaseModel,ConfigDict,Field
import memory_store as store
import workspace_store

class Note(BaseModel):
    model_config=ConfigDict(extra='forbid')
    key:str=Field(min_length=1,max_length=120)
    text:str=Field(min_length=1,max_length=4000)
    kind:Literal['fact','preference','decision','constraint']='fact'

class Correction(BaseModel):
    model_config=ConfigDict(extra='forbid')
    version:int=Field(ge=1,strict=True)
    text:str=Field(min_length=1,max_length=4000)
    kind:Literal['fact','preference','decision','constraint']|None=None


def install(app,gateway):
    protected=[Depends(gateway['auth'])]
    @app.get('/api/memory',dependencies=protected)
    async def listing(project_id:str|None=None,q:str='',after:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=100)):
        with closing(gateway['db']()) as c:return store.listing(c,project_id,query=q,after=after,limit=limit)
    @app.post('/api/memory',dependencies=protected)
    async def create(req:Note,project_id:str|None=None):
        try:
            with closing(gateway['db']()) as c,c:return store.save(c,project_id,req.key,req.text,kind=req.kind)
        except ValueError as e:raise HTTPException(422,str(e)) from None
    @app.patch('/api/memory/{identifier}',dependencies=protected)
    async def correct(identifier:int,req:Correction,project_id:str|None=None):
        try:
            with closing(gateway['db']()) as c,c:return store.edit(c,project_id,identifier,req.version,req.text,req.kind)
        except ValueError as e:raise HTTPException(422,str(e)) from None
    @app.delete('/api/memory',dependencies=protected)
    async def clear(project_id:str|None=None):
        with closing(gateway['db']()) as c,c:store.clear(c,project_id)
        return Response(status_code=204)
    @app.delete('/api/memory/{identifier}',dependencies=protected)
    async def forget(identifier:int,version:int=Query(ge=1),project_id:str|None=None):
        with closing(gateway['db']()) as c,c:store.remove(c,project_id,identifier,version)
        return Response(status_code=204)
    @app.get('/api/conversation-memory/{cid}',dependencies=protected)
    async def summary(cid:str,project_id:str|None=None):
        with closing(gateway['db']()) as c:
            workspace_store.owns(c,'conversation',cid,project_id)
            row=c.execute('SELECT * FROM conversation_summaries WHERE conversation_id=?',(cid,)).fetchone()
            return dict(row) if row else {'conversation_id':cid,'summary':None}

    @app.get('/api/conversation-memory/{cid}/captures/{message_id}',dependencies=protected)
    async def capture_status(cid:str,message_id:int,project_id:str|None=None):
        with closing(gateway['db']()) as c:
            workspace_store.owns(c,'conversation',cid,project_id)
            row=c.execute("""SELECT json_extract(e.evidence,'$.memory') AS memory
                FROM memory_capture_jobs j JOIN research_evidence e ON e.message_id=j.assistant_id
                WHERE j.assistant_id=? AND j.conversation_id=? AND j.project_id=?""",
                (message_id,cid,workspace_store.key(project_id))).fetchone()
            if not row or not row['memory']:raise HTTPException(404,'Memory capture not found in this conversation')
            return json.loads(row['memory'])
