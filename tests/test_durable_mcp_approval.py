"""Run-level approval uses live exact receipts and never repeats a write."""
import asyncio
import time
from uuid import uuid4
import pytest
import app as a
import mcp_write
import model_backend
from test_mcp_write import setup, ARGS, TOKEN, writes, approval, ORIGIN, BASE
from test_research_api import research_client


def wait(client, identifier, expected, timeout=12):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        run=client.get('/api/runs/'+identifier,params={'project_id':'personal'}).json()
        if run['state'] in expected:return run
        if run['state'] in ('failed','interrupted','cancelled','completed'):pytest.fail(str(run.get('error') or run['state']))
        time.sleep(.1)
    pytest.fail('Run did not reach '+str(expected))


@pytest.mark.parametrize('decision',['approve','reject','expire'])
def test_durable_approval_continuity(setup,monkeypatch,decision):
    client,calls=setup
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}})
    name=mcp_write.proposal_alias(mcp_write.proposal_snapshot('personal')[0])
    async def stream(ollama,req,messages,**kwargs):
        received=[m['content'] for m in messages if m['role']=='user' and 'approved operation returned' in m['content']]
        if received:
            assert decision=='approve' and len(writes(calls))==1
            assert TOKEN not in received[-1] and 'changed' in received[-1]
            text='The provider acknowledged the operation [A1].'
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        assert not writes(calls)
        yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':ARGS}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/runs',json={'request_key':str(uuid4()),'chat_view':True,'chat':{'model':'test','content':'Prepare the requested scoped file edit','tool_mode':'auto','context':8192,'project_id':'personal'}})
    assert r.status_code==200,r.text
    rid=r.json()['id'];run=wait(client,rid,{'awaiting_approval'})
    proposal,=client.get(BASE,params={'project_id':'personal'}).json()
    assert proposal['state']=='pending' and not writes(calls)
    assert run['evidence']['write_proposals'][0]['proposal_id']==proposal['id']
    assert not a.lock.locked()
    if decision=='approve':
        assert approval(client,proposal).json()['state']=='acknowledged'
        assert approval(client,proposal).status_code==409
    elif decision=='reject':
        assert client.post(BASE+'/'+proposal['id']+'/reject',params={'project_id':'personal'},headers=ORIGIN,json={'digest':proposal['digest']}).json()['state']=='rejected'
    else:
        from contextlib import closing
        with closing(a.db()) as c,c:c.execute('UPDATE mcp_write_proposals SET expires=? WHERE id=?',(time.time()-1,proposal['id']))
    result=wait(client,rid,{'completed'})
    assert len(writes(calls))==(1 if decision=='approve' else 0)
    assert result['evidence']['write_proposals'][0]['state']=={'approve':'acknowledged','reject':'rejected','expire':'expired'}[decision]
    if decision!='approve':assert 'Workflow stopped at approval checkpoint' in result['response']
    else:assert 'A1' in result['response']
    assert TOKEN not in str(result)
