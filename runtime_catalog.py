"""Versioned capability catalog for the model-facing Auto runtime.

Declarations govern availability, not intent. A grant offers a capability;
only a model tool call (or an explicit legacy request) dispatches it.
"""
from dataclasses import dataclass

import github_tools
import python_tools
import plugin_registry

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
    'description':'Search public web information when it helps answer the current question, especially current or externally verifiable facts. Use a minimal search query; never include credentials, private files, repository contents or sensitive memory. Results are search excerpts, not full pages.',
    'parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}}}

BUILTINS = (
    Capability('run_python', 'python', 'python', 'isolated_python', python_tools.TOOL),
    Capability('github_read', 'github', 'github', 'github_read', github_tools.TOOL, 'github_repos'),
    Capability('search_web', 'web', 'web_search', 'search', SEARCH_TOOL),
)

def capabilities(plugins=()):
    customs=tuple(Capability(plugin_registry.tool_name(p),p['key'],None,'isolated_python',
                             plugin_registry.tools([p])[0]) for p in plugins)
    return (*BUILTINS,*customs)

def schemas(req,plan):
    selected=set(plan.get('routing',{}).get('semantic_candidates',[]))
    result=[]
    for item in capabilities(plan.get('plugins',[])):
        if item.grant not in plan['enabled']:
            continue
        if item.frozen_scope:
            if not plan.get(item.frozen_scope):continue
        elif not (item.name in selected or getattr(req,item.explicit_flag or 'python',False)):
            continue
        result.append(item.schema)
    return result

def optional(enabled, routing, blocked=(), plugins=()):
    if routing.get('mode') != 'auto':
        return []
    return [item.name for item in capabilities(plugins)
            if item.grant in enabled and item.grant not in blocked
            and not (item.explicit_flag and routing.get(item.explicit_flag))]

def declaration(name, plugins=()):
    return next((item for item in capabilities(plugins) if item.name == name), None)
