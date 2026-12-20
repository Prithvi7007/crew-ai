"""Durable, single-use approval ledger for Engine V2 write invocations.

Only trusted run/approval code may call this module. The caller owns the
transaction, verifies ownership of the run and the current reviewed grant,
and MUST commit a successful claim before any external mutation is attempted.
After an ambiguous dispatch, mark the in-flight operation unknown; never retry
it automatically.

Connector configuration and authentication are not part of ledger records.
Persist only the exact user-reviewable invocation arguments (not injected
credentials) and a JSON-safe, sanitized result supplied by the trusted caller.
This module does not infer secrets inside arbitrary tool arguments or outputs.
"""
import hashlib
import json
import math
import re


class Conflict(ValueError):
    """An operation's binding, digest or current state does not match."""


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS engine_v2_approvals (
        run_id TEXT NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        operation_id TEXT NOT NULL,
        server_id TEXT NOT NULL,
        tool_name TEXT NOT NULL,
        schema_digest TEXT NOT NULL,
        grant_revision TEXT NOT NULL,
        connector_revision TEXT NOT NULL,
        arguments TEXT NOT NULL,
        arguments_digest TEXT NOT NULL,
        digest TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN
            ('pending','approved','rejected','in_flight','completed','unknown')),
        result TEXT,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        CHECK((state='completed' AND result IS NOT NULL)
              OR (state<>'completed' AND result IS NULL)),
        PRIMARY KEY(run_id,project_id,operation_id))""")
    db.execute("""CREATE INDEX IF NOT EXISTS engine_v2_approvals_project_idx
        ON engine_v2_approvals(project_id,run_id)""")


_KEYS = ("run_id", "project_id", "operation_id", "server_id", "tool_name",
         "schema_digest", "grant_revision", "connector_revision", "arguments",
         "arguments_digest", "digest", "state", "result", "created_at", "updated_at")
_COLUMNS = ",".join("a." + key for key in _KEYS)
_FROM = " FROM engine_v2_approvals a JOIN projects p ON p.id=a.project_id"
_SCOPE = "run_id=? AND project_id=? AND operation_id=?"
_UPDATE_TIME = "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_EXISTS = " AND EXISTS (SELECT 1 FROM projects p WHERE p.id=engine_v2_approvals.project_id)"


def _is_json(value):
    if value is None or type(value) in (str, int, bool):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_is_json(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _is_json(item) for key, item in value.items())
    return False


def _canonical(value) -> str:
    """Same canonical argument encoding as catalog.canonical_digest."""
    try:
        if not _is_json(value):
            raise ValueError("not JSON")
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False)
        # Validate UTF-8 here so invalid strings never reach SQLite/hash code.
        encoded.encode("utf-8")
        return encoded
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("approval data must be finite JSON") from None


def _digest(encoded: str) -> str:
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _record(row):
    if row is None:
        return None
    record = dict(zip(_KEYS, row))
    record["arguments"] = json.loads(record["arguments"])
    if record["result"] is not None:
        record["result"] = json.loads(record["result"])
    return record


def get(db, run_id, project_id, operation_id):
    """Fetch a fresh copy scoped to both project and run."""
    return _record(db.execute("SELECT " + _COLUMNS + _FROM +
        " WHERE a.run_id=? AND a.project_id=? AND a.operation_id=?",
        (run_id, project_id, operation_id)).fetchone())


def list_for_project(db, project_id, run_id=None):
    query = "SELECT " + _COLUMNS + _FROM + " WHERE a.project_id=?"
    values = (project_id,)
    if run_id is not None:
        query += " AND a.run_id=?"
        values += (run_id,)
    query += " ORDER BY a.created_at,a.run_id,a.operation_id"
    return [_record(row) for row in db.execute(query, values)]


def ensure_pending(db, *, run_id, project_id, operation_id, server_id, tool_name,
                   schema_digest, grant_revision, arguments, connector_revision):
    """Create an immutable request or return its identical existing record.

    Repeated delivery of the same operation is safe in any state. Changed
    arguments, connector, grant or schema for that operation are never a new
    request and cannot replace a prior user decision.
    """
    if not all(type(value) is str and value for value in
               (run_id, project_id, operation_id, server_id, tool_name,
                connector_revision, grant_revision)):
        raise ValueError("invalid approval scope or binding")
    if type(schema_digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", schema_digest):
        raise ValueError("invalid approval schema digest")
    if type(arguments) is not dict:
        raise ValueError("approval arguments must be a JSON object")
    encoded = _canonical(arguments)
    args_digest = _digest(encoded)
    # Freeze a detached copy before calculating the full digest; caller
    # mutations after insertion cannot alter the approval.
    binding = dict(run_id=run_id, project_id=project_id, operation_id=operation_id,
                   server_id=server_id, tool_name=tool_name, schema_digest=schema_digest,
                   grant_revision=grant_revision, connector_revision=connector_revision,
                   arguments=json.loads(encoded))
    digest = _digest(_canonical(binding))
    if not db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise ValueError("project not found")
    db.execute("""INSERT INTO engine_v2_approvals
        (run_id,project_id,operation_id,server_id,tool_name,schema_digest,
         grant_revision,connector_revision,arguments,arguments_digest,digest,state)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,'pending')
        ON CONFLICT(run_id,project_id,operation_id) DO NOTHING""",
        (run_id, project_id, operation_id, server_id, tool_name, schema_digest,
         grant_revision, connector_revision, encoded, args_digest, digest))
    record = get(db, run_id, project_id, operation_id)
    if (record is None or record["digest"] != digest or record["arguments_digest"] != args_digest
            or _canonical({key: record[key] for key in binding}) != _canonical(binding)):
        raise Conflict("approval operation binding changed")
    return record


def _transition(db, run_id, project_id, operation_id, digest, source, target):
    if type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise Conflict("approval digest does not match")
    changed = db.execute("UPDATE engine_v2_approvals SET state=?," + _UPDATE_TIME +
        " WHERE " + _SCOPE + " AND digest=? AND state=?" + _EXISTS,
        (target, run_id, project_id, operation_id, digest, source))
    if changed.rowcount != 1:
        raise Conflict("approval digest, scope or state no longer current")
    return get(db, run_id, project_id, operation_id)


def decide(db, run_id, project_id, operation_id, digest, approved: bool):
    """Compare-and-swap an exact pending request into an operator decision."""
    if type(approved) is not bool:
        raise ValueError("approval decision must be boolean")
    return _transition(db, run_id, project_id, operation_id, digest, "pending",
                       "approved" if approved else "rejected")


def claim(db, run_id, project_id, operation_id, digest):
    """Consume the approval exactly once; caller must commit before dispatch."""
    return _transition(db, run_id, project_id, operation_id, digest, "approved", "in_flight")


def complete(db, run_id, project_id, operation_id, result):
    """Store the known result of an in-flight invocation; never reopen it."""
    encoded = _canonical(result)
    changed = db.execute("UPDATE engine_v2_approvals SET state='completed',result=?," +
        _UPDATE_TIME + " WHERE " + _SCOPE + " AND state='in_flight'" + _EXISTS,
        (encoded, run_id, project_id, operation_id))
    if changed.rowcount != 1:
        raise Conflict("approval is not in flight")
    return get(db, run_id, project_id, operation_id)


def reject_run(db, run_id):
    """Invalidate unused approvals for a trusted, globally identified run."""
    return db.execute("UPDATE engine_v2_approvals SET state='rejected'," + _UPDATE_TIME +
        " WHERE run_id=? AND state IN ('pending','approved')", (run_id,)).rowcount


def mark_unknown(db, run_id):
    """Recover/cancel ambiguous mutations; unknown is terminal and not retryable."""
    return db.execute("UPDATE engine_v2_approvals SET state='unknown'," + _UPDATE_TIME +
        " WHERE run_id=? AND state='in_flight'", (run_id,)).rowcount
