"""Dependency-free reviewed grant shared by SQLite persistence and policy."""
from dataclasses import dataclass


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
