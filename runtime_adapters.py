"""Narrow extraction of current adapter dispatch bodies into isolated runtime adapters."""

from contextlib import closing
from dataclasses import dataclass
from types import MappingProxyType
from typing import Awaitable, Callable, Mapping

import agent_ledger
import mcp_registry
import mcp_write
from fastapi import HTTPException
import mcp_transport
import github_tools
import httpx
import python_tools
import research_chat
import source_contract
import workspace_store

import runtime_adapter_policy
from web_research import SearchUnavailable

@dataclass(frozen=True)
class DispatchRequest:
    args: dict
    project_id: str | None
    frozen_repos: tuple
    code: str | None = None
    inputs: tuple = ()
    provenance: dict | None = None
    mcp_tool: dict | None = None
    write_proposal: dict | None = None
    run_id: str | None = None
    operation_id: str | None = None
    search_context_bytes: int | None = None


async def _handle_search(request: DispatchRequest, *, writer, db) -> dict:
    writer({'type': 'workflow', 'step': 'Searching the web'})
    try:
        options={}
        if request.args.get('category'):options['category']=request.args['category']
        if request.search_context_bytes is not None:options['context_bytes']=request.search_context_bytes
        results = await research_chat.search(research_chat.SEARCH_URL, request.args['query'], **options)
        warnings = [] if any(source_contract.usable(item) for item in results) else [
            'Web search returned no usable results.'
        ]
        receipt={'kind':'search','sources':list(results),'warnings':warnings}
        if getattr(results,'attempts',None):receipt['search_attempts']=results.attempts
        return receipt
    except SearchUnavailable as error:
        receipt={'kind':'search','sources':[],'warnings':[str(error)]}
        if error.attempts:receipt['search_attempts']=error.attempts
        return receipt


async def _handle_github_read(request: DispatchRequest, *, writer, db) -> dict:
    writer({'type': 'workflow', 'step': 'Reading authorized GitHub repository'})
    with closing(db()) as c:
        project = workspace_store.project(c, request.project_id)
    if 'github' not in project['settings']['plugins']:
        result = {'error': 'GitHub permission was revoked for this project.'}
    else:
        result = await github_tools.execute(
            request.args, project['id'], list(request.frozen_repos)
        )
    return {'kind': 'github', 'result': result}


async def _handle_isolated_python(request: DispatchRequest, *, writer, db) -> dict:
    code = request.code
    provenance = request.provenance
    writer({'type': 'workflow', 'step': 'Executing Python in the offline sandbox'})
    writer({'type': 'tool_start', 'code': code, 'plugin': provenance})
    try:
        result = await python_tools.run(code, list(request.inputs))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        # A lost response is ambiguous. Never replay it; durable runs retain
        # the unresolved intent.
        raise agent_ledger.UnknownToolOutcome(
            'Python dispatch result was not acknowledged. '
            'It will not be retried automatically; inspect before retrying.'
        ) from None
    if not isinstance(result,dict):
        raise agent_ledger.UnknownToolOutcome('Python dispatch returned a malformed receipt. Inspect before retrying.')
    if provenance:
        result['plugin'] = provenance
    return {'kind': 'python', 'result': result}


async def _handle_mcp(request: DispatchRequest, *, writer, db) -> dict:
    writer({'type':'workflow','step':'Verifying authorized MCP tool schema'})
    frozen=request.mcp_tool
    if not frozen:
        return {'kind':'mcp','result':{'error':'Missing pinned MCP tool'}}
    try:
        with closing(db()) as c:project_id=workspace_store.project(c,request.project_id)['id']
        server=await mcp_registry.prepare_call(frozen,request.args,project_id=project_id)
    except (ValueError,TypeError):
        return {'kind':'mcp','result':{'error':'MCP tool unavailable or schema changed'}}
    with closing(db()) as c:
        grants=workspace_store.project(c,request.project_id)['settings']['plugins']
    if frozen['key'] not in grants:
        return {'kind':'mcp','result':{'error':'MCP grant revoked'}}
    writer({'type':'workflow','step':'Calling authorized MCP connector'})
    try:
        result=await mcp_registry.call(server,frozen,request.args,project_id=project_id)
    except mcp_registry.McpUnavailable:
        result={'error':'MCP configuration or credential changed'}
    except mcp_transport.McpTransportError:
        raise agent_ledger.UnknownToolOutcome('MCP result not acknowledged; inspect before retrying.') from None
    return {'kind':'mcp','result':result}


async def _handle_proposal(request: DispatchRequest, *, writer, db) -> dict:
    writer({'type':'workflow','step':'Preparing exact write proposal for human review'})
    frozen=request.write_proposal
    try:
        if not frozen or not request.project_id:raise mcp_write.Denied('Missing pinned proposal scope')
        row=await mcp_write.create_proposal(db,request.project_id,frozen['grant_key'],request.args,
                                           expected_revision=frozen['digest'],run_id=request.run_id,operation_id=request.operation_id)
        # Never return credentials, mutation receipts or source content; this is only a pending record.
        result={'proposal_id':row['id'],'digest':row['digest'],'state':'pending',
                'message':'No write executed. Review the exact arguments in the chat approval card or Plugins → Write approvals.'}
    except (mcp_write.Denied,HTTPException) as exc:
        result={'error':str(exc.detail) if isinstance(exc,HTTPException) else str(exc)}
    return {'kind':'mcp_proposal','result':result}


_REGISTRY: Mapping[str, Callable[..., Awaitable[dict]]] = MappingProxyType({
    'search': _handle_search,
    'mcp_read': _handle_mcp,
    'mcp_proposal': _handle_proposal,
    'github_read': _handle_github_read,
    'isolated_python': _handle_isolated_python,
})


def supported_adapter_names() -> frozenset[str]:
    """Return the immutable set of supported adapter names."""
    return frozenset(_REGISTRY)


async def dispatch(adapter: str, request: DispatchRequest, *, writer, db) -> dict:
    """Dispatch a single tool call to the named adapter handler.

    The caller is responsible for permission checks and ledger claim/complete
    before and after this call.  Unknown adapters raise ``ValueError`` before
    any I/O.  No default or fallback path exists.
    """
    policy = runtime_adapter_policy.policy(adapter)
    if policy is None or adapter not in _REGISTRY:
        raise ValueError("No registered execution adapter for this tool")
    receipt = await _REGISTRY[adapter](request, writer=writer, db=db)
    validate_receipt(adapter, receipt)
    return receipt


def validate_receipt(adapter: str, receipt: dict) -> None:
    """Do not reinterpret a corrupt or mismatched persisted receipt."""
    policy = runtime_adapter_policy.policy(adapter)
    valid = policy is not None and isinstance(receipt,dict) and receipt.get('kind') == policy.receipt_kind
    if valid and policy.receipt_kind == 'search':
        valid = isinstance(receipt.get('sources'),list) and isinstance(receipt.get('warnings'),list)
    elif valid:
        valid = isinstance(receipt.get('result'),dict)
        if valid and policy.receipt_kind == 'python':
            valid = isinstance(receipt['result'].get('artifacts'),list)
        if valid and policy.receipt_kind == 'mcp_proposal':
            result=receipt['result']
            valid=(set(result)=={'error'} and isinstance(result['error'],str) or
                   set(result)=={'proposal_id','digest','state','message'} and result['state']=='pending'
                   and all(isinstance(v,str) and v for v in result.values())
                   and len(result['proposal_id'])==48 and mcp_write.HEX.fullmatch(result['digest']) is not None)
        if valid and policy.receipt_kind == 'mcp':
            result=receipt['result']
            valid=set(result) in ({'text'},{'error'}) and all(isinstance(v,str) and bool(v.strip()) for v in result.values())
    if not valid:
        raise agent_ledger.UnknownToolOutcome('Tool receipt does not match its registered adapter. Inspect before retrying.')


if supported_adapter_names() != runtime_adapter_policy.supported_adapter_names():
    raise RuntimeError("Adapter implementations do not match server policy")
