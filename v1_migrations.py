"""Additive v1 contract storage. The existing project and operation ledger remain authoritative."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from crew_core.contracts import RunEvent, RunRef, Scope, TurnRequest, canonical_digest


class MigrationError(RuntimeError):
    pass


class Conflict(ValueError):
    status_code = 409


class ScopeDenied(LookupError):
    status_code = 404


_MIGRATIONS = {
    1: (
        """CREATE TABLE bai_turn_requests (
            profile_id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, actor_id TEXT NOT NULL,
            client_request_id TEXT NOT NULL, permission_version TEXT NOT NULL,
            request_digest TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            PRIMARY KEY(profile_id, project_id, actor_id, client_request_id))""",
        """CREATE TABLE bai_run_events (
            run_id TEXT NOT NULL REFERENCES bai_turn_requests(run_id) ON DELETE CASCADE,
            seq INTEGER NOT NULL CHECK(seq>0), event_id TEXT NOT NULL,
            event_digest TEXT NOT NULL, event_json TEXT NOT NULL,
            PRIMARY KEY(run_id, seq), UNIQUE(run_id, event_id))""",
    ),
    2: (
        """CREATE TABLE bai_objectives (
            objective_id TEXT PRIMARY KEY,
            profile_id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            actor_id TEXT NOT NULL, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            version INTEGER NOT NULL CHECK(version>0),
            status TEXT NOT NULL CHECK(status IN ('active','paused','complete','superseded')),
            objective_json TEXT NOT NULL)""",
        """CREATE UNIQUE INDEX bai_active_objective ON bai_objectives
            (profile_id, project_id, actor_id, conversation_id) WHERE status='active'""",
    ),
    3: (
        """CREATE TABLE bai_artifacts (
            artifact_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES bai_turn_requests(run_id) ON DELETE CASCADE,
            operation_id TEXT NOT NULL,
            block_index INTEGER NOT NULL CHECK(block_index>=0),
            profile_id TEXT NOT NULL, project_id TEXT NOT NULL, actor_id TEXT NOT NULL,
            raw_hash TEXT NOT NULL, artifact_json TEXT NOT NULL,
            UNIQUE(run_id,operation_id,block_index))""",
    ),
    4: (
        """CREATE TABLE bai_knowledge (
            profile_id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            actor_id TEXT NOT NULL, file_id TEXT NOT NULL REFERENCES research_files(id) ON DELETE CASCADE,
            version INTEGER NOT NULL CHECK(version>0), sha256 TEXT NOT NULL, parser TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('indexed','removed')),
            PRIMARY KEY(profile_id,project_id,actor_id,file_id))""",
        """CREATE TABLE bai_artifact_reuse (
            artifact_id TEXT PRIMARY KEY REFERENCES bai_artifacts(artifact_id) ON DELETE CASCADE,
            file_id TEXT REFERENCES research_files(id) ON DELETE SET NULL)""",
    ),
    5: (
        """CREATE TABLE bai_subscriptions (
            profile_id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            actor_id TEXT NOT NULL, kind TEXT NOT NULL, permission_version TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
            PRIMARY KEY(profile_id,project_id,actor_id,kind))""",
        """CREATE TABLE bai_inbox (
            id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            actor_id TEXT NOT NULL, kind TEXT NOT NULL, created REAL NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0 CHECK(acknowledged IN (0,1)))""",
        """CREATE INDEX bai_inbox_scope ON bai_inbox(profile_id,project_id,actor_id,created DESC,id)""",
    ),
    6: (
        """CREATE TABLE bai_run_claims (
            run_id TEXT PRIMARY KEY REFERENCES bai_turn_requests(run_id) ON DELETE CASCADE,
            token TEXT NOT NULL)""",
    ),
}


def _now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _atomic(conn):
    """Own a write transaction unless the caller already owns its unit of work."""
    if conn.in_transaction:
        # Serialize writes within the caller's transaction, rollback only this operation.
        name = "bai_" + uuid4().hex
        conn.execute("SAVEPOINT " + name)
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK TO " + name)
            conn.execute("RELEASE " + name)
            raise
        else:
            conn.execute("RELEASE " + name)
    else:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def migrate(conn: sqlite3.Connection) -> int:
    """At startup, atomically apply known migrations or refuse incompatible state."""
    with _atomic(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS bai_schema_migrations (
            migration_id INTEGER PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)""")
        recorded = {row[0]: row[1] for row in conn.execute(
            "SELECT migration_id,checksum FROM bai_schema_migrations")}
        expected = {i: canonical_digest(sql) for i, sql in _MIGRATIONS.items()}
        if any(expected.get(i) != checksum for i, checksum in recorded.items()):
            raise MigrationError("unknown migration or checksum mismatch")
        if recorded and set(recorded) != set(range(1, max(recorded)+1)):
            raise MigrationError("migration sequence has a gap")
        for i, statements in _MIGRATIONS.items():
            if i in recorded:
                continue
            for statement in statements:
                conn.execute(statement)
            conn.execute("INSERT INTO bai_schema_migrations VALUES (?,?,?)", (i, expected[i], _now()))
        # At minimum detect removed tables after an earlier incomplete/manual migration.
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"bai_turn_requests", "bai_run_events", "bai_objectives", "bai_artifacts", "bai_knowledge", "bai_artifact_reuse",
                "bai_subscriptions", "bai_inbox", "bai_run_claims"}.issubset(names):
            raise MigrationError("migration recorded but required tables are missing")
    return max(_MIGRATIONS)


def _identity(scope: Scope):
    return scope.profile_id, scope.project_id, scope.actor_id


def _assert_ref_scope(scope, ref):
    if ref is not None and ref.scope != scope:
        raise ScopeDenied("reference not available")


def _assert_run(conn, scope, run_id):
    row = conn.execute("""SELECT profile_id, project_id, actor_id, permission_version
                          FROM bai_turn_requests WHERE run_id=?""", (run_id,)).fetchone()
    if row is None or tuple(row) != (*_identity(scope), scope.permission_version):
        raise ScopeDenied("run not available")


def accept_turn(conn: sqlite3.Connection, scope: Scope, req: TurnRequest,
                *, existing_run_id: str | None = None) -> RunRef:
    """Bind an idempotent ref to the existing host run, or allocate for v1 ingress.

    The host's durable analysis_runs row remains the execution authority.
    """
    if existing_run_id is not None:
        RunRef(run_id=existing_run_id, scope=scope)
    for ref in req.attachments:
        _assert_ref_scope(scope, ref)
    fingerprint = canonical_digest({"scope": scope.model_dump(mode="json"),
                                    "request": req.model_dump(mode="json")})
    with _atomic(conn):
        row = conn.execute("""SELECT request_digest,run_id FROM bai_turn_requests
            WHERE profile_id=? AND project_id=? AND actor_id=? AND client_request_id=?""",
            (*_identity(scope), req.client_request_id)).fetchone()
        if row:
            if row[0] != fingerprint:
                raise Conflict("request key already has a different payload or permission version")
            run_id = row[1]
            if existing_run_id is not None and existing_run_id != run_id:
                raise Conflict("request key already binds a different run")
        else:
            run_id = existing_run_id if existing_run_id is not None else str(uuid4())
            if conn.execute("SELECT 1 FROM bai_turn_requests WHERE run_id=?", (run_id,)).fetchone():
                raise Conflict("run already binds a different request")
            conn.execute("""INSERT INTO bai_turn_requests VALUES (?,?,?,?,?,?,?,?)""",
                (*_identity(scope), req.client_request_id, scope.permission_version,
                 fingerprint, run_id, _now()))
    return RunRef(run_id=run_id, scope=scope)


def accepted_ref(conn: sqlite3.Connection, current_scope: Scope, run_id: str) -> RunRef | None:
    """Recover the accepted permission snapshot as provenance, not current authority.

    Only the trusted host identity can access this metadata. All live grants,
    resource access and approval checks remain the dispatcher's responsibility.
    """
    row = conn.execute("""SELECT profile_id,project_id,actor_id,permission_version
                          FROM bai_turn_requests WHERE run_id=?""", (run_id,)).fetchone()
    if row is None:
        return None
    if tuple(row[:3]) != _identity(current_scope):
        raise ScopeDenied("run not available")
    accepted_scope = current_scope.model_copy(update={"permission_version": row[3]})
    return RunRef(run_id=run_id, scope=accepted_scope)


def append_event(conn: sqlite3.Connection, scope: Scope, event: RunEvent) -> int:
    """Persist exactly once per run/event id. Publish only after caller commits."""
    if event.seq is not None:
        raise Conflict("event sequence is allocated by storage")
    _assert_ref_scope(scope, event.object_ref)
    fingerprint = canonical_digest(event)
    with _atomic(conn):
        _assert_run(conn, scope, event.run_id)
        row = conn.execute("SELECT seq,event_digest FROM bai_run_events WHERE run_id=? AND event_id=?",
                           (event.run_id, event.event_id)).fetchone()
        if row:
            if row[1] != fingerprint:
                raise Conflict("event id already has a different payload")
            return row[0]
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM bai_run_events WHERE run_id=?",
                           (event.run_id,)).fetchone()[0]
        stored_event = event.model_copy(update={"seq": seq})
        conn.execute("INSERT INTO bai_run_events VALUES (?,?,?,?,?)",
                     (event.run_id, seq, event.event_id, fingerprint, stored_event.model_dump_json()))
        return seq


def read_events(conn: sqlite3.Connection, scope: Scope, run_id: str,
                *, after: int = 0) -> list[RunEvent]:
    if type(after) is not int or after < 0:
        raise ValueError("invalid replay cursor")
    _assert_run(conn, scope, run_id)
    return [RunEvent.model_validate_json(row[0]) for row in conn.execute(
        "SELECT event_json FROM bai_run_events WHERE run_id=? AND seq>? ORDER BY seq",
        (run_id, after))]


def install(app, db_factory):
    """Compose with the host's lifespan; register before background workers."""
    from contextlib import asynccontextmanager, closing

    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        with closing(db_factory()) as conn, conn:
            migrate(conn)
        async with previous(application):
            yield

    app.router.lifespan_context = lifespan
