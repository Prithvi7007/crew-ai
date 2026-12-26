"""Authenticated app-local inbox and explicitly enabled subscriptions."""
from contextlib import closing
from fastapi import Depends
from fastapi.responses import Response
from pydantic import BaseModel,ConfigDict
import trigger_engine
import workspace_store


class Subscription(BaseModel):
    model_config=ConfigDict(strict=True,extra='forbid')
    enabled:bool


def install(app,gateway):
    dependencies=[Depends(gateway['auth'])]
    def scope(c,project_id):
        return workspace_store.host_v1_scope(c,workspace_store.key(project_id),gateway['USERNAME'])

    @app.get('/api/activity/inbox',dependencies=dependencies)
    async def list_inbox(project_id:str|None=None):
        with closing(gateway['db']()) as c:
            current=scope(c,project_id)
            return {'subscriptions':trigger_engine.subscriptions(c,current),'notifications':trigger_engine.inbox(c,current)}

    @app.post('/api/activity/subscriptions/{kind}',dependencies=dependencies)
    async def subscribe(kind:str,body:Subscription,project_id:str|None=None):
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            current=scope(c,project_id)
            trigger_engine.register(c,current,kind,body.enabled)
            return {'subscriptions':trigger_engine.subscriptions(c,current)}

    @app.post('/api/activity/inbox/{identifier}/ack',dependencies=dependencies)
    async def ack(identifier:str,project_id:str|None=None):
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            trigger_engine.ack(c,scope(c,project_id),identifier)
        return Response(status_code=204)

    @app.get('/api/activity/runs/{identifier}/trace',dependencies=dependencies)
    async def run_trace(identifier:str,project_id:str|None=None):
        from trace_store import safe_trace
        with closing(gateway['db']()) as c:
            return safe_trace(c,scope(c,project_id),identifier)
