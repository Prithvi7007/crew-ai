"""Regression: reserve tool overhead before selecting memory/history."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

import agent_workflow
import memory_context
import research_chat

PLAN = {'instructions':'', 'enabled':['files','web','python'], 'plugins':[]}


def request(mode='recent', **kwargs):
    values = dict(context=4096, output_tokens=1024, context_mode=mode,
                  project_id='personal', conversation_id=None, content='Create a PDF',
                  file_ids=[], python=True, web_search=False, _plan=PLAN)
    return SimpleNamespace(**(values | kwargs))


def setup(monkeypatch):
    monkeypatch.setattr(memory_context, 'policy', lambda c,p: 'off')
    monkeypatch.setattr(memory_context.memory_store, 'epoch', lambda c,p: 0)
    monkeypatch.setattr(research_chat.research_store, 'selected', lambda *a,**kw: ([], []))
    return {'db':lambda:sqlite3.connect(':memory:')}


def history():
    return [
        {'role':'user','content':'Earlier request'},
        {'role':'assistant','content':'a' * 2700},
        {'role':'user','content':'Recent request'},
        {'role':'assistant','content':'b' * 4700},
    ]


@pytest.mark.parametrize('mode', ['recent','summary'])
def test_research_budget_retains_complete_recent_turns(monkeypatch, mode):
    gateway = setup(monkeypatch)
    req = request(mode)
    previous = history()
    selected, note, metadata, allocation = asyncio.run(
        memory_context.assemble(gateway, req, PLAN, previous))
    assert selected == previous[-2:]
    assert allocation['omitted_messages'] == 2
    assert allocation['tool_reserve_bytes'] == research_chat.context_reserve(req, PLAN)
    assert allocation['tool_reserve_bytes'] > 0
    with sqlite3.connect(':memory:') as connection:
        evidence, inputs, messages = asyncio.run(research_chat.prepare(req, connection, selected))
    assert messages[-1]['content'] == req.content
    assert agent_workflow.request_size(messages, agent_workflow.tools(req, PLAN)) <= (req.context-req.output_tokens)*3


def test_strict_history_does_not_silently_drop_turns(monkeypatch):
    gateway = setup(monkeypatch)
    with pytest.raises(ValueError, match='remaining budget'):
        asyncio.run(memory_context.assemble(gateway, request('strict'), PLAN, history()))


def test_chat_without_tools_preserves_previous_budget(monkeypatch):
    gateway = setup(monkeypatch)
    req = request('strict', python=False)
    selected, _, _, allocation = asyncio.run(memory_context.assemble(gateway, req, PLAN, history()))
    assert selected == history()
    assert allocation['tool_reserve_bytes'] == 0


def test_shared_schema_reserves_enabled_tools_only():
    req = request(web_search=True)
    assert [x['function']['name'] for x in agent_workflow.tools(req, PLAN)] == ['run_python','search_web']
    assert research_chat.tool_schema_bytes(req, PLAN) > research_chat.tool_schema_bytes(request(), PLAN)
    denied = dict(PLAN, enabled=[])
    assert agent_workflow.tools(req, denied) == []
    assert research_chat.tool_schema_bytes(req, denied) == 0
