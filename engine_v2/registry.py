"""Intersect trusted connector snapshots with live project grant rows."""
from collections import Counter
from dataclasses import dataclass

from . import grant_store
from .catalog import Catalog, ToolRecord, canonical_digest, classify_risk
from .grant_types import ReviewedGrant


@dataclass(frozen=True)
class ConnectorCatalog:
    server_id: str
    connection_revision: str
    catalog: Catalog
    wire_digests: dict[str, str] | None = None


@dataclass(frozen=True)
class RegistryDiagnostic:
    server_id: str
    name: str
    reason: str


@dataclass(frozen=True)
class GrantedTool:
    tool: ToolRecord
    grant: ReviewedGrant
    connection_revision: str


@dataclass(frozen=True)
class RegistryView:
    tools: tuple[GrantedTool, ...]
    diagnostics: tuple[RegistryDiagnostic, ...]


def index_catalogs(snapshots: list[ConnectorCatalog]):
    """Index unique, intact identities; ambiguity fails closed per connector/tool."""
    server_counts = Counter(s.server_id for s in snapshots)
    rows = []
    diagnostics = []
    for snapshot in snapshots:
        sid = snapshot.server_id
        if server_counts[sid] != 1 or not snapshot.connection_revision:
            diagnostics.append(RegistryDiagnostic(sid, "", "ambiguous or unbound connector"))
            continue
        diagnostics.extend(RegistryDiagnostic(sid, d.name, d.reason) for d in snapshot.catalog.diagnostics)
        for tool in snapshot.catalog.tools:
            try:
                intact = canonical_digest(tool.input_schema) == tool.schema_digest
            except (ValueError, TypeError, RecursionError, UnicodeError):
                intact = False
            if tool.server_id != sid or not intact:
                diagnostics.append(RegistryDiagnostic(sid, tool.name, "tool identity or schema invalid"))
                continue
            revision=snapshot.connection_revision
            if snapshot.wire_digests is not None:
                # Bind the operator review to the exact per-tool advertised
                # contract as well as the credential connection. A new sibling
                # tool does not invalidate unchanged reviewed tools.
                wire=snapshot.wire_digests.get(tool.name)
                if not isinstance(wire,str) or len(wire)!=64:
                    diagnostics.append(RegistryDiagnostic(sid,tool.name,"exact wire contract unavailable"))
                    continue
                revision=canonical_digest([revision,wire])
            rows.append((tool, revision))
    identities = Counter((tool.server_id, tool.name) for tool, _ in rows)
    aliases = Counter(tool.alias for tool, _ in rows)
    result = {}
    for tool, revision in rows:
        key = tool.server_id, tool.name
        if identities[key] != 1 or aliases[tool.alias] != 1:
            diagnostics.append(RegistryDiagnostic(*key, "ambiguous tool identity or model alias"))
        else:
            result[key] = (tool, revision)
    return result, diagnostics


def available(db, project_id: str, snapshots: list[ConnectorCatalog]) -> RegistryView:
    """One current project-grant query; never a substitute for dispatch recheck."""
    live, diagnostics = index_catalogs(snapshots)
    grants = {(g.review.server_id, g.review.tool_name): g for g in grant_store.list_grants(db, project_id)}
    tools = []
    for key, (tool, revision) in live.items():
        bound = grants.get(key)
        if not bound or not bound.review.active:
            diagnostics.append(RegistryDiagnostic(*key, "no active project review"))
        elif (bound.connector_revision != revision or bound.review.schema_digest != tool.schema_digest
              or bound.review.risk != classify_risk(tool.annotations, bound.review.risk_override)):
            diagnostics.append(RegistryDiagnostic(*key, "connection, schema or risk changed; review required"))
        else:
            tools.append(GrantedTool(tool, bound.review, revision))
    for key, bound in grants.items():
        if bound.review.active and key not in live:
            diagnostics.append(RegistryDiagnostic(*key, "reviewed tool not in current catalog"))
    return RegistryView(tuple(tools), tuple(diagnostics))


def review_tool(db, snapshots: list[ConnectorCatalog], *, project_id: str, server_id: str,
                tool_name: str, schema_digest: str, connection_revision: str,
                expected_risk: str, risk_override: str | None = None,
                expected_revision: str | None = None) -> grant_store.BoundGrant:
    """Trusted operator path after displaying the exact current review inputs.

    A UI/API must authenticate the user and obtain fresh trusted snapshots.
    The model and discovered tool metadata cannot call this function.
    """
    live, _ = index_catalogs(snapshots)
    return _review_indexed(db,live,project_id=project_id,server_id=server_id,tool_name=tool_name,
                           schema_digest=schema_digest,connection_revision=connection_revision,expected_risk=expected_risk,
                           risk_override=risk_override,expected_revision=expected_revision)


def _review_indexed(db,live,*,project_id,server_id,tool_name,schema_digest,connection_revision,
                    expected_risk,risk_override=None,expected_revision=None):
    match = live.get((server_id, tool_name))
    if not match:
        raise ValueError("tool no longer in verified catalog")
    tool, revision = match
    risk = classify_risk(tool.annotations, risk_override)
    if (schema_digest != tool.schema_digest or connection_revision != revision
            or expected_risk != risk):
        raise ValueError("tool changed since presented review")
    return grant_store.review(db, project_id=project_id, server_id=server_id,
                              tool_name=tool_name, schema_digest=schema_digest,
                              connector_revision=connection_revision, risk=risk,
                              risk_override=risk_override, expected_revision=expected_revision)


def review_tools(db, snapshots: list[ConnectorCatalog], *, project_id: str,
                 server_id: str, tools: list[dict]) -> list[grant_store.BoundGrant]:
    """One explicit batch, transaction owned by the caller. Never grant merely
    discovered siblings or silently reconcile concurrent reviews."""
    if not tools or len(tools)>256 or len({t['tool_name'] for t in tools})!=len(tools):
        raise ValueError("review must contain distinct selected tools")
    live,_=index_catalogs(snapshots)
    return [_review_indexed(db,live,project_id=project_id,server_id=server_id,**t) for t in tools]
