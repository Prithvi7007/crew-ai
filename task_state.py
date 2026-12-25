"""Versioned task/context boundary; existing message storage remains authoritative."""
from fastapi import HTTPException

import workspace_store


def conversation_version(conn, project_id, conversation_id):
    """A conversation-scoped, monotonic append boundary, not a global message count."""
    workspace_store.owns(conn, "conversation", conversation_id, project_id)
    return conn.execute(
        "SELECT COALESCE(MAX(id),0) FROM messages WHERE conversation_id=?",
        (conversation_id,),
    ).fetchone()[0]


def assert_conversation_version(conn, project_id, conversation_id, expected_version):
    """Reject stale context; check again under the final publication transaction."""
    if type(expected_version) is not int or expected_version < 0:
        raise HTTPException(422, "Invalid conversation version.")
    if conversation_version(conn, project_id, conversation_id) != expected_version:
        raise HTTPException(409, "Conversation changed since this turn was submitted. "
                                 "Open the latest conversation before retrying.")
