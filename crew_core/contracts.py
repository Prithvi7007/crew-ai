"""Portable, closed contracts for versioned BAI run, evidence and artifact state.

These records describe trusted server state. A valid record is not authorization:
callers must resolve authenticated scope, references and permissions separately.
Provider payloads stay outside the canonical contract.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints,
    field_validator, model_validator,
)

Identifier = Annotated[str, StringConstraints(min_length=1, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Nonnegative = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(ge=1)]
Fraction = Annotated[float, Field(ge=0, le=1)]
UTCDateTime = AwareDatetime
Mode = Literal["standard", "smart"]
Depth = Literal["auto", "quick", "normal", "deep"]
Primitive = str | int | float | bool | None
Outcome = Literal["completed", "partial", "blocked", "pending", "failed", "cancelled"]
Risk = Literal["read", "approval_required"]

def canonical_digest(value: object) -> str:
    """Hash a deterministic JSON value; malformed/non-finite values fail closed."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class Canonical(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True,
                              allow_inf_nan=False, validate_default=True)
    schema_version: Literal[1] = 1

    @field_validator("*", mode="after")
    @classmethod
    def utc_timestamps(cls, value):
        if isinstance(value, datetime) and value.utcoffset() != timedelta(0):
            raise ValueError("timestamp must use UTC")
        return value


class Scope(Canonical):
    profile_id: Identifier
    project_id: Identifier
    actor_id: Identifier
    permission_version: Identifier


class ObjectRef(Canonical):
    object_id: Identifier
    scope: Scope
    version: Positive
    run_id: Identifier | None = None


class TurnRequest(Canonical):
    client_request_id: Identifier
    conversation_id: Identifier | None = None
    expected_conversation_version: Nonnegative | None = None
    user_text: str
    attachments: tuple[ObjectRef, ...] = ()
    mode: Mode
    selected_tools: tuple[Identifier, ...] = ()
    disabled_tools: tuple[Identifier, ...] = ()
    objective_id: Identifier | None = None
    requested_depth: Depth = "auto"

    @model_validator(mode="after")
    def valid_request(self):
        if (self.conversation_id is None) != (self.expected_conversation_version is None):
            raise ValueError("existing conversation requires its expected version")
        if not self.user_text.strip() and not self.attachments:
            raise ValueError("a message or attachment is required")
        if set(self.selected_tools).intersection(self.disabled_tools):
            raise ValueError("a capability cannot be selected and disabled")
        return self


class RunRef(Canonical):
    run_id: Identifier
    scope: Scope


class Criterion(Canonical):
    criterion_id: Identifier
    requirement: str
    state: Literal["unmet", "partial", "met", "blocked"] = "unmet"
    support_refs: tuple[ObjectRef, ...] = ()


class EntityRef(Canonical):
    kind: Identifier
    label: str
    source: ObjectRef


class Objective(Canonical):
    objective_id: Identifier
    conversation_id: Identifier
    version: Positive
    status: Literal["active", "paused", "complete", "superseded"]
    user_goal: str
    criteria: tuple[Criterion, ...] = ()
    constraints: tuple[str, ...] = ()
    entities: tuple[EntityRef, ...] = ()
    selected_refs: tuple[ObjectRef, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    latest_turn: ObjectRef
    updated_at: UTCDateTime

    @model_validator(mode="after")
    def unique_criteria(self):
        if len({c.criterion_id for c in self.criteria}) != len(self.criteria):
            raise ValueError("duplicate criterion identity")
        return self


class ContextItem(Canonical):
    source: Literal["user", "assistant", "project", "memory", "document", "receipt", "skill", "tool"]
    trust: Literal["user_instruction", "reviewed_policy", "untrusted_data"]
    ref: ObjectRef | None = None
    text: str | None = None
    observed_at: UTCDateTime | None = None
    freshness: Literal["current", "past", "unknown"] = "unknown"


class ResourceBudget(Canonical):
    requested_depth: Depth
    verified_input_context: Positive
    output_allocation: Positive
    deadline: UTCDateTime | None = None
    actual_input_tokens: Nonnegative | None = None
    actual_output_tokens: Nonnegative | None = None
    estimated_input_tokens: Nonnegative | None = None
    connector_budget: Nonnegative | None = None
    cpu_seconds: Nonnegative | None = None
    disk_bytes: Nonnegative | None = None
    remaining_coverage: Fraction = 1.0

    @model_validator(mode="after")
    def valid_capacity(self):
        if self.output_allocation >= self.verified_input_context:
            raise ValueError("output allocation leaves no input context")
        return self


class ContextPacket(Canonical):
    scope: Scope
    run_id: Identifier
    objective: ObjectRef | None = None
    recent_turns: tuple[ContextItem, ...] = ()
    project_instructions: tuple[ContextItem, ...] = ()
    relevant_items: tuple[ContextItem, ...] = ()
    capability_refs: tuple[Identifier, ...] = ()
    skill_refs: tuple[ObjectRef, ...] = ()
    observed_at: UTCDateTime
    budget: ResourceBudget
    omitted_reasons: tuple[str, ...] = ()


class Capability(Canonical):
    connector_id: Identifier
    tool_name: Identifier
    schema_digest: Digest
    input_schema_ref: ObjectRef
    output_schema_ref: ObjectRef | None = None
    connection_revision: Identifier
    grant_revision: Identifier | None = None
    risk: Risk
    effect_class: Literal["read", "mutation", "job", "artifact", "unknown"]
    allowed_data_routes: tuple[Identifier, ...] = ()
    skill_pin: Digest | None = None
    job_mapping_ref: ObjectRef | None = None
    artifact_mapping_ref: ObjectRef | None = None


class CapabilityRef(Canonical):
    connector_id: Identifier
    tool_name: Identifier
    schema_digest: Digest
    connection_revision: Identifier
    grant_revision: Identifier


class OperationRef(Canonical):
    run_id: Identifier
    operation_id: Identifier
    capability: CapabilityRef
    args_digest: Digest
    args_ref: ObjectRef
    approval_ref: ObjectRef | None = None
    state: Literal["proposed", "approved", "dispatched", "acknowledged", "verified",
                   "denied", "failed", "unknown", "pending", "cancelled"]
    idempotency_key: Identifier | None = None
    receipts: tuple[ObjectRef, ...] = ()
    created_at: UTCDateTime
    dispatched_at: UTCDateTime | None = None
    acknowledged_at: UTCDateTime | None = None
    error_kind: Identifier | None = None


class ResultEnvelope(Canonical):
    result_id: Identifier
    run_id: Identifier
    operation_id: Identifier
    capability: CapabilityRef
    raw_receipt: ObjectRef
    raw_hash: Digest
    observed_at: UTCDateTime
    status: Literal["read_returned", "acknowledged", "verified_effect", "error", "denied", "unknown", "pending"]
    data_refs: tuple[ObjectRef, ...] = ()
    evidence_refs: tuple[ObjectRef, ...] = ()
    job_refs: tuple[ObjectRef, ...] = ()
    artifact_refs: tuple[ObjectRef, ...] = ()
    warnings: tuple[str, ...] = ()
    complete: bool | None = None
    pagination_cursor: Identifier | None = None
    freshness: Literal["current", "past", "unknown"] = "unknown"


class Evidence(Canonical):
    evidence_id: Identifier
    scope: Scope
    source_type: Literal["external", "user", "document", "memory", "operation", "python"]
    source: ObjectRef
    source_hash: Digest
    origin: str
    title: str
    locator: str | None = None
    observed_at: UTCDateTime
    effective_at: UTCDateTime | None = None
    excerpt_ref: ObjectRef | None = None
    data_ref: ObjectRef | None = None
    freshness: Literal["current", "past", "unknown"] = "unknown"
    coverage: str | None = None
    cursor: Identifier | None = None


class Job(Canonical):
    job_id: Identifier
    scope: Scope
    provider: Identifier
    provider_job_id: Identifier
    status_mapping: ObjectRef
    state: Literal["queued", "running", "succeeded", "failed", "cancelled", "unknown"]
    due_at: UTCDateTime | None = None
    last_receipt: ObjectRef | None = None
    next_poll: UTCDateTime | None = None
    attempts: Nonnegative = 0
    backoff_seconds: Nonnegative = 0
    deadline: UTCDateTime | None = None
    cancel_mapping: ObjectRef | None = None


class Artifact(Canonical):
    artifact_id: Identifier
    scope: Scope
    logical_file_id: Identifier
    version: Positive
    filename: str
    media_type: str | None = None
    byte_size: Nonnegative | None = None
    sha256: Digest | None = None
    store_key: Identifier | None = None
    source_result: ObjectRef | None = None
    origin: Literal["upload", "python", "mcp", "generated", "legacy"]
    created_at: UTCDateTime
    verified_at: UTCDateTime | None = None
    lifecycle: Literal["pending", "ready", "unavailable", "quarantined", "deleted"]
    availability_reason: str | None = None
    lineage: tuple[ObjectRef, ...] = ()

    @model_validator(mode="after")
    def ready_requires_verified_storage(self):
        if self.lifecycle == "ready" and any(v is None for v in
                (self.media_type, self.byte_size, self.sha256, self.store_key, self.verified_at)):
            raise ValueError("ready artifact requires verified byte metadata")
        return self


class Claim(Canonical):
    text: str
    evidence_refs: tuple[ObjectRef, ...] = ()
    support: Literal["supported", "partial", "uncertain", "not_required"]
    uncertainty: str | None = None

    @model_validator(mode="after")
    def supported_requires_evidence(self):
        if self.support == "supported" and not self.evidence_refs:
            raise ValueError("supported claim needs evidence")
        return self


class TextBlock(Canonical):
    type: Literal["text"]
    text: str
    claims: tuple[Claim, ...] = ()


class CitationBlock(Canonical):
    type: Literal["citations"]
    refs: tuple[ObjectRef, ...]


class TableBlock(Canonical):
    type: Literal["table"]
    columns: tuple[str, ...]
    rows: tuple[tuple[Primitive, ...], ...]
    evidence_refs: tuple[ObjectRef, ...] = ()

    @model_validator(mode="after")
    def rectangular(self):
        if not self.columns or any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("table rows must match columns")
        return self


class ChartBlock(Canonical):
    type: Literal["chart"]
    chart_type: Literal["bar", "line", "scatter", "pie"]
    data: ObjectRef
    x_key: Identifier
    y_keys: tuple[Identifier, ...]
    evidence_refs: tuple[ObjectRef, ...] = ()


class ArtifactBlock(Canonical):
    type: Literal["artifact"]
    artifact: ObjectRef


class OperationBlock(Canonical):
    type: Literal["operation"]
    operation: ObjectRef


class ApprovalBlock(Canonical):
    type: Literal["approval"]
    approval: ObjectRef


class JobBlock(Canonical):
    type: Literal["job"]
    job: ObjectRef


class ClarificationBlock(Canonical):
    type: Literal["clarification"]
    question: str
    options: tuple[str, ...] = ()


class NoticeBlock(Canonical):
    type: Literal["notice"]
    message: str
    severity: Literal["info", "warning", "error"] = "info"


ResponseBlock = Annotated[TextBlock | CitationBlock | TableBlock | ChartBlock |
                          ArtifactBlock | OperationBlock | ApprovalBlock | JobBlock |
                          ClarificationBlock | NoticeBlock, Field(discriminator="type")]


class Response(Canonical):
    response_id: Identifier
    run_id: Identifier
    outcome: Outcome
    blocks: tuple[ResponseBlock, ...]


class RunEvent(Canonical):
    event_id: Identifier
    run_id: Identifier
    seq: Positive | None = None
    type: Identifier
    stage: Identifier
    state: Identifier | None = None
    object_ref: ObjectRef | None = None
    event_time: UTCDateTime
    safe_summary: str = ""
    correlation_id: Identifier


class Trigger(Canonical):
    trigger_id: Identifier
    scope: Scope
    source: Literal["schedule", "file", "job", "approved_poll"]
    schedule: str | None = None
    event_filter: ObjectRef | None = None
    approved_read: CapabilityRef | None = None
    cursor: Identifier | None = None
    dedup_key: Identifier | None = None
    next_due: UTCDateTime | None = None
    expires_at: UTCDateTime | None = None
    notify_channel: Literal["local_inbox"] = "local_inbox"
    enabled: bool = True


class Trace(Canonical):
    run_id: Identifier
    scope: Scope
    stage: Identifier
    actor: Identifier
    model_fingerprint: Digest | None = None
    candidate_ids: tuple[Identifier, ...] = ()
    offered_schema_digests: tuple[Digest, ...] = ()
    operation_refs: tuple[ObjectRef, ...] = ()
    receipt_refs: tuple[ObjectRef, ...] = ()
    elapsed_ms: Nonnegative | None = None
    actual_tokens: Nonnegative | None = None
    estimated_tokens: Nonnegative | None = None
    status: Identifier
    error_code: Identifier | None = None
    fallback_code: Identifier | None = None
    revision: Identifier
