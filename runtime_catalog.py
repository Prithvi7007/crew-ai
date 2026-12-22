"""Versioned capability catalog for the model-facing Auto runtime.

Declarations govern availability, not intent. A grant offers a capability;
only a model tool call (or an explicit legacy request) dispatches it.
"""
from dataclasses import dataclass

import github_tools
import python_tools
import plugin_registry
import mcp_registry
import mcp_write
import json

VERSION = 1

@dataclass(frozen=True)
class Capability:
    name: str
    grant: str
    explicit_flag: str | None
    adapter: str
    schema: dict
    frozen_scope: str | None = None

SEARCH_TOOL = {'type':'function','function':{'name':'search_web',
    'description':'Search public web information when it helps answer the current question, especially current or externally verifiable facts. Use a minimal search query; never include credentials, private files, repository contents or sensitive memory. Results are search excerpts, not full pages. If useful, specify a search category (such as science or news); the backend discovers available engines and automatically falls back. Make additional distinct searches when evidence is insufficient.',
    'parameters':{'type':'object','properties':{'query':{'type':'string'},'category':{'type':'string','description':'Optional relevant search category; available categories are discovered by the backend.'}},'required':['query'],'additionalProperties':False}}}

BUILTINS = (
    Capability('run_python', 'python', 'python', 'isolated_python', python_tools.TOOL),
    Capability('github_read', 'github', 'github', 'github_read', github_tools.TOOL, 'github_repos'),
    Capability('search_web', 'web', 'web_search', 'search', SEARCH_TOOL),
)

def capabilities(plugins=(), mcp_tools=(), write_proposals=()):
    customs=tuple(Capability(plugin_registry.tool_name(p),p['key'],None,'isolated_python',
                             plugin_registry.tools([p])[0]) for p in plugins)
    connectors=tuple(Capability(mcp_registry.alias(t),t['key'],None,'mcp_read',
       {'type':'function','function':{'name':mcp_registry.alias(t),'description':t['description'],'parameters':t['parameters']}},'mcp_scope') for t in mcp_tools)
    proposals=tuple(Capability(mcp_write.proposal_alias(t),t['key'],None,'mcp_proposal',
       {'type':'function','function':{'name':mcp_write.proposal_alias(t),'description':
        'Prepare a pending user-reviewed proposal ONLY for '+t['name']+'; never executes the operation. '+t['description']+
        ' Fixed arguments (use exactly): '+json.dumps(t['fixed_arguments'],ensure_ascii=False)+
        ('. The current user supplied exact JSON arguments. Call with arguments_ref=current_user_exact_arguments; the server will bind the user-authored object verbatim. Do not transcribe or replace its fields.' if 'exact_arguments' in t else
         '. Copy the requested content and exact revision/precondition arguments without alteration; never guess missing values.')+
        ' Only propose when the current user requests the operation. Tell the user to review the exact arguments in the current chat approval card. Verify target identifiers with a read operation from the same connector before proposing a write. Do not claim that a file changed.',
        'parameters':mcp_write.proposal_model_schema(t)}},'write_scope') for t in write_proposals)
    return (*BUILTINS,*customs,*connectors,*proposals)

def schemas(req,plan):
    selected=set(plan.get('routing',{}).get('semantic_candidates',[]))
    result=[]
    for item in capabilities(plan.get('plugins',[]),plan.get('mcp_tools',[]),plan.get('write_proposals',[])):
        if item.grant not in plan['enabled']:
            continue
        if item.adapter in ('mcp_read','mcp_proposal'):
            if item.name not in selected or item.grant not in plan.get(item.frozen_scope,[]):continue
        elif item.frozen_scope:
            if not plan.get(item.frozen_scope):continue
        elif not (item.name in selected or getattr(req,item.explicit_flag or 'python',False)):
            continue
        result.append(item.schema)
    return result

def optional(enabled, routing, blocked=(), plugins=(), mcp_tools=(), write_proposals=()):
    if routing.get('mode') != 'auto':
        return []
    return [item.name for item in capabilities(plugins,mcp_tools,write_proposals)
            if item.grant in enabled and item.grant not in blocked
            and not (item.explicit_flag and routing.get(item.explicit_flag))]

def declaration(name, plugins=(), mcp_tools=(), write_proposals=()):
    return next((item for item in capabilities(plugins,mcp_tools,write_proposals) if item.name == name), None)
