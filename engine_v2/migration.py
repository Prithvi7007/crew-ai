"""Read-only V1 migration preview; no grants, settings, or files are changed."""
from collections import Counter
from dataclasses import dataclass

from .catalog import canonical_digest
from .registry import ConnectorCatalog, index_catalogs


@dataclass(frozen=True)
class LegacyReadBinding:
    legacy_key: str
    server_id: str
    tool_name: str
    schema_digest: str
    connection_revision: str | None
    source_kind: str
    review_project_id: str | None = None


@dataclass(frozen=True)
class LegacyWriteBinding:
    legacy_key: str
    project_id: str
    tool_name: str
    server_id: str | None
    has_fixed_scope: bool


@dataclass(frozen=True)
class PreviewItem:
    legacy_key: str
    status: str
    reason: str
    server_id: str | None = None
    tool_name: str | None = None
    schema_digest: str | None = None


def collect_legacy_reads(descriptors, configured, direct_records) -> list[LegacyReadBinding]:
    """Adapt trusted V1 mcp_registry.snapshot/config and mcp_direct.records.

    The latter records are service-owned and may contain credentials. Only
    identity, current epoch and matching reviewed owner are projected.
    """
    records = {}
    counts = Counter(r.get("id") for r in direct_records)
    for r in direct_records:
        if counts[r.get("id")] == 1:
            records[r.get("id")] = r
    bindings = []
    for descriptor in descriptors:
        sid, name = descriptor.get("server_id"), descriptor.get("tool_name")
        server = configured.get(sid)
        if not server or descriptor not in server.tools or not isinstance(name, str):
            continue
        owner = None
        if server.direct:
            record = records.get(sid)
            if not record or record.get("epoch") != server.epoch:
                continue
            review = record.get("reviews", {}).get(name, {})
            matches = [t for t in record.get("tools", []) if t.get("name") == name]
            if (review.get("mode") != "read" or len(matches) != 1
                    or review.get("fingerprint") != matches[0].get("fingerprint")
                    or matches[0].get("read_allowed") is not True):
                continue
            # V1 direct descriptor identity binds both connection and review
            # epoch. A review can change owners without reconnecting, so do
            # not pair a stale selected key with a newer direct review.
            if not all(isinstance(value, str) and value for value in
                       (record.get("epoch"), record.get("endpoint"),
                        matches[0].get("fingerprint"), review.get("epoch"))):
                continue
            fingerprint = canonical_digest({"connection": record["epoch"], "endpoint": record["endpoint"],
                                            "tool": matches[0]["fingerprint"], "review": review["epoch"]})
            if (descriptor.get("digest") != fingerprint
                    or descriptor.get("key") != f"mcp:{sid}:{name}:{fingerprint[:20]}"):
                continue
            owner = review.get("project")
            if not isinstance(owner, str) or not owner:
                continue
        bindings.append(LegacyReadBinding(descriptor["key"], sid, name,
                        canonical_digest(descriptor["parameters"]), server.epoch,
                        "direct" if server.direct else "operator", owner))
    return bindings


def collect_legacy_writes(grants) -> list[LegacyWriteBinding]:
    """Project sanitized identity only. Existing write scope requires new review."""
    return [LegacyWriteBinding(key, grant.project_id, grant.tool_name, grant.direct_id,
                               bool(grant.fixed_arguments)) for key, grant in grants.items()]


def preview(project_id: str, enabled_keys: list[str], reads: list[LegacyReadBinding],
            snapshots: list[ConnectorCatalog], *, legacy_writes: list[LegacyWriteBinding] = ()) -> tuple[PreviewItem, ...]:
    live, _ = index_catalogs(snapshots)
    key_counts = Counter(row.legacy_key for row in reads)
    by_key = {row.legacy_key: row for row in reads if key_counts[row.legacy_key] == 1}
    result = []
    for key in dict.fromkeys(enabled_keys):
        if not isinstance(key, str) or not key.startswith("mcp:"):
            continue
        old = by_key.get(key)
        if (not old or old.source_kind not in ("direct", "operator")
                or (old.source_kind == "direct" and old.review_project_id != project_id)):
            result.append(PreviewItem(key, "unmapped", "no unambiguous current project-scoped V1 read review"))
            continue
        match = live.get((old.server_id, old.tool_name))
        if not match:
            result.append(PreviewItem(key, "unmapped", "tool not in verified V2 catalog", old.server_id, old.tool_name))
            continue
        tool, revision = match
        if (old.schema_digest != tool.schema_digest or old.connection_revision != revision
                or tool.risk != "read"):
            result.append(PreviewItem(key, "review_required", "schema, connection or risk not equivalent",
                                      old.server_id, old.tool_name, tool.schema_digest))
        else:
            result.append(PreviewItem(key, "eligible_for_review", "matching read identity; explicit review still required",
                                      old.server_id, old.tool_name, tool.schema_digest))
    for write in legacy_writes:
        if write.project_id == project_id:
            result.append(PreviewItem(write.legacy_key, "review_required",
                                      "existing write scope and approval policy require fresh review",
                                      write.server_id, write.tool_name))
    return tuple(result)
