"""Pure invocation policy; not a dispatcher or substitute for the durable ledger."""
from dataclasses import dataclass
import math

from .catalog import ToolRecord, APPROVAL_REQUIRED, READ, canonical_digest, classify_risk, schema_validator


@dataclass(frozen=True)
class ReviewedGrant:
    project_id: str
    server_id: str
    tool_name: str
    schema_digest: str
    risk: str
    revision: str
    active: bool = True
    risk_override: str | None = None


@dataclass(frozen=True)
class ApprovalReceipt:
    project_id: str
    server_id: str
    tool_name: str
    schema_digest: str
    grant_revision: str
    arguments_digest: str
    operation_id: str
    state: str


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    arguments_digest: str | None = None


def _json_value(value) -> bool:
    if value is None or type(value) in (str, int, bool):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_json_value(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _json_value(item) for key, item in value.items())
    return False


def authorize(tool: ToolRecord, grant: ReviewedGrant | None, args: dict,
              approval: ApprovalReceipt | None = None, *, project_id: str,
              operation_id: str) -> Decision:
    """Authorize one operation from trusted grant/approval database snapshots.

    An approval verdict only means eligible for the DURABLE atomic claim.
    A caller must revalidate current grant and receipt, then claim once in its
    database transaction before dispatch. No operation is dispatched here.
    """
    if not project_id or not operation_id:
        return Decision("denied", "missing invocation scope")
    if not isinstance(grant, ReviewedGrant) or grant.active is not True or not grant.revision:
        return Decision("denied", "no active reviewed grant")
    if (grant.project_id, grant.server_id, grant.tool_name) != (project_id, tool.server_id, tool.name):
        return Decision("denied", "grant does not match invocation scope")
    try:
        if not (canonical_digest(tool.input_schema) == tool.schema_digest == grant.schema_digest):
            return Decision("denied", "tool schema changed since review")
        risk = classify_risk(tool.annotations, grant.risk_override)
        if grant.risk not in (READ, APPROVAL_REQUIRED) or risk != grant.risk:
            return Decision("denied", "tool risk changed since review")
        if type(args) is not dict or not _json_value(args):
            return Decision("denied", "arguments must be a finite JSON object")
        schema_validator(tool.input_schema).validate(args)
        digest = canonical_digest(args)
    except Exception:
        # Schema validation, reference resolution, serialization and recursion
        # failures must fail closed. Do not leak argument or schema contents.
        return Decision("denied", "invalid arguments or tool schema")
    if risk == READ:
        return Decision("read_allowed", "active reviewed read grant", digest)
    if isinstance(approval, ApprovalReceipt) and (
        approval.project_id, approval.server_id, approval.tool_name,
        approval.schema_digest, approval.grant_revision, approval.arguments_digest,
        approval.operation_id, approval.state
    ) == (project_id, tool.server_id, tool.name, tool.schema_digest, grant.revision,
          digest, operation_id, "approved"):
        return Decision("ready_for_atomic_claim", "exact approval must be claimed once", digest)
    return Decision("approval_required", "exact user approval is required", digest)
