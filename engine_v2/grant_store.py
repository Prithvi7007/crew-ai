"""Additive project-scoped persistence. Call only from trusted review code.

The caller owns transactions and the existing project's database connection.
No connector credentials, endpoint URLs, V1 settings or tool calls live here.
A review binds a current configured connector revision and schema fingerprint.
"""
from dataclasses import dataclass
import re
from uuid import uuid4

from .grant_types import ReviewedGrant


class Conflict(ValueError):
    """Review was replaced, revoked, or created concurrently."""


@dataclass(frozen=True)
class BoundGrant:
    review: ReviewedGrant
    connector_revision: str


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS engine_v2_grants (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        server_id TEXT NOT NULL, tool_name TEXT NOT NULL,
        schema_digest TEXT NOT NULL, connector_revision TEXT NOT NULL,
        risk TEXT NOT NULL CHECK(risk IN ('read','approval_required')),
        risk_override TEXT CHECK(risk_override IN ('read','approval_required')),
        revision TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
        PRIMARY KEY(project_id,server_id,tool_name))""")


_COLUMNS = """g.project_id,g.server_id,g.tool_name,g.schema_digest,g.risk,
g.revision,g.active,g.risk_override,g.connector_revision"""
_FROM = """ FROM engine_v2_grants g JOIN projects p ON p.id=g.project_id"""


def _record(row):
    return BoundGrant(ReviewedGrant(*row[:6], active=bool(row[6]), risk_override=row[7]), row[8])


def list_grants(db, project_id: str) -> list[BoundGrant]:
    return [_record(row) for row in db.execute(
        "SELECT " + _COLUMNS + _FROM + " WHERE g.project_id=? ORDER BY g.server_id,g.tool_name",
        (project_id,))]


def _get(db, project_id, server_id, tool_name):
    row = db.execute("SELECT " + _COLUMNS + _FROM +
                     " WHERE g.project_id=? AND g.server_id=? AND g.tool_name=?",
                     (project_id, server_id, tool_name)).fetchone()
    return _record(row) if row else None


def resolve(db, project_id: str, server_id: str, tool_name: str,
            schema_digest: str, connector_revision: str) -> ReviewedGrant | None:
    bound = _get(db, project_id, server_id, tool_name)
    if (bound and bound.review.active and bound.review.schema_digest == schema_digest
            and bound.connector_revision == connector_revision):
        return bound.review
    return None


def review(db, *, project_id: str, server_id: str, tool_name: str,
           schema_digest: str, connector_revision: str, risk: str,
           risk_override: str | None = None, expected_revision: str | None = None) -> BoundGrant:
    """Record an explicit operator review; never call from discovery/model output.

    An existing row requires its exact current revision, even if revoked.
    A stale review cannot overwrite a newer grant.
    """
    if not all(isinstance(v, str) and v for v in (project_id, server_id, tool_name, connector_revision)):
        raise ValueError("invalid project or connector scope")
    if not isinstance(schema_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", schema_digest):
        raise ValueError("invalid reviewed schema digest")
    if risk not in ("read", "approval_required") or risk_override not in (None, risk):
        raise ValueError("invalid reviewed risk")
    if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise ValueError("project not found")
    revision = uuid4().hex
    if expected_revision is None:
        result = db.execute("""INSERT INTO engine_v2_grants
            (project_id,server_id,tool_name,schema_digest,connector_revision,risk,risk_override,revision,active)
            VALUES (?,?,?,?,?,?,?,?,1) ON CONFLICT(project_id,server_id,tool_name) DO NOTHING""",
            (project_id, server_id, tool_name, schema_digest, connector_revision, risk, risk_override, revision))
    else:
        result = db.execute("""UPDATE engine_v2_grants
            SET schema_digest=?,connector_revision=?,risk=?,risk_override=?,revision=?,active=1
            WHERE project_id=? AND server_id=? AND tool_name=? AND revision=?""",
            (schema_digest, connector_revision, risk, risk_override, revision,
             project_id, server_id, tool_name, expected_revision))
    if result.rowcount != 1:
        raise Conflict("review revision no longer current")
    return _get(db, project_id, server_id, tool_name)


def revoke(db, project_id: str, server_id: str, tool_name: str, expected_revision: str) -> BoundGrant:
    result = db.execute("""UPDATE engine_v2_grants SET active=0,revision=?
        WHERE project_id=? AND server_id=? AND tool_name=? AND revision=? AND active=1""",
        (uuid4().hex, project_id, server_id, tool_name, expected_revision))
    if result.rowcount != 1:
        raise Conflict("review revision no longer active")
    return _get(db, project_id, server_id, tool_name)
