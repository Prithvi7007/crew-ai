"""Permission and replay checks for the first automatic routing policy."""
from types import SimpleNamespace
from pydantic import BaseModel
import pytest
import tool_routing


def request(content, mode='auto', **kwargs):
    return SimpleNamespace(content=content, tool_mode=mode, python=False, web_search=False, **kwargs)


@pytest.mark.parametrize('text', ['Can you create a PDF?', 'Generate an Excel spreadsheet',
                                 'Calculate the total', 'Run Python', 'Analyze this dataset'])
def test_explicit_artifact_and_compute_intent(text):
    decision=tool_routing.route(request(text), ['python','web'])
    assert decision['python'] and decision['auto_python']
    assert not decision['web_search']


@pytest.mark.parametrize('text', ['What is a PDF?', 'How to create a PDF?',
                                 "Don't generate a PDF", 'Create a PDF without Python', 'Hello'])
def test_no_unnecessary_python(text):
    assert not tool_routing.route(request(text), ['python'])['python']


def test_followup_is_bounded_to_previous_user_intent():
    assert tool_routing.route(request('Can you do it now?'), ['python'], 'Can you create a PDF?')['python']
    assert not tool_routing.route(request('Can you do it now?'), ['python'], 'What is Python?')['python']
    assert not tool_routing.route(request('Do it now'), ['web'], 'Search the web')['web_search']


def test_web_requires_current_request_and_permission():
    assert tool_routing.route(request('Search the web for documentation'), ['web'])['web_search']
    assert not tool_routing.route(request('Search the web for documentation'), [])['web_search']
    assert not tool_routing.route(request("Don't search the web"), ['web'])['web_search']
    assert not tool_routing.route(request('Create a PDF'), ['web'])['python']


def test_manual_is_not_automatic_and_off_overrides_switches():
    assert not tool_routing.route(request('Create a PDF','manual'), ['python'])['python']
    req=request('Create a PDF','manual')
    req.python=True
    assert tool_routing.route(req, ['python'])['python']
    req.tool_mode='off'
    req.web_search=True
    decision=tool_routing.route(req,['python','web'])
    assert not decision['python'] and not decision['web_search']


class Chat(BaseModel):
    content:str
    python:bool=False
    web_search:bool=False
    tool_mode:str='auto'
    file_ids:list[str]=[]


def test_frozen_route_applies_without_mutating_original_request():
    req=Chat(content='Create a PDF',file_ids=['file1'])
    frozen={'routing':tool_routing.route(req,['python'])}
    effective=tool_routing.effective(req,frozen)
    assert effective.python and not req.python
    assert effective.file_ids==['file1']
    assert tool_routing.effective(req,{}) is req
    req.tool_mode='off'
    frozen={'routing':tool_routing.route(req,['python'])}
    assert not tool_routing.effective(req,frozen).file_ids


def test_chart_generation_requires_png_without_overriding_document_types():
    assert tool_routing.route(request('Create a weather forecast chart'),['python'])['expected_artifacts']==['png']
    assert tool_routing.route(request('Create an Excel chart'),['python'])['expected_artifacts']==['xlsx']
    assert not tool_routing.route(request('How to create a chart?'),['python'])['expected_artifacts']
