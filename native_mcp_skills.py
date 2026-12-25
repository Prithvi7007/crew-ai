"""Optional operator-installed guidance for currently reviewed MCP capabilities.

The association is never used for authorization, dispatch or receipt success.
"""
import json
from urllib.parse import urlsplit

PIN = ("name", "version", "sha256")
BINDING = ("server_id", "tool_name", "schema_digest", "connector_revision", "grant_revision")


def connector_key(endpoint):
    # A package worker is identified by its complete operator-pinned artifact.
    if isinstance(endpoint, str) and endpoint.startswith("package:"):
        from engine_v2.package_worker import is_endpoint
        return endpoint if is_endpoint(endpoint) else None
    try:
        u = urlsplit(endpoint)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None
        host = u.hostname
        if ":" in host:
            host = "[" + host + "]"
        return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else 80)}"
    except (ValueError, TypeError, AttributeError):
        return None


def load_bindings(path):
    if path.is_symlink() or path.stat().st_size > 128 * 1024:
        raise ValueError("Invalid MCP skill manifest")
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("bindings"), list) or not isinstance(data.get("deferred"), list):
        raise ValueError("Invalid MCP skill manifest")
    managed, identities = set(), set()
    for row in data["bindings"]:
        if not isinstance(row, dict) or not set((*PIN,"connector","tools","hint")) <= row.keys():
            raise ValueError("Invalid MCP skill binding")
        name, connector, tools, hint = (row[k] for k in ("name","connector","tools","hint"))
        if (not all(isinstance(row[k], str) and row[k] for k in PIN)
                or not isinstance(connector, str) or connector_key(connector) != connector
                or name in managed or not isinstance(tools, list) or not tools
                or not all(isinstance(t, str) and t for t in tools)
                or not isinstance(hint, str) or not 0 < len(hint) <= 256):
            raise ValueError("Invalid MCP skill binding")
        endpoint = row.get("setup_endpoint")
        if endpoint is not None:
            if not isinstance(endpoint, str) or connector_key(endpoint) != connector:
                raise ValueError("Invalid setup endpoint")
            parsed = urlsplit(endpoint)
            if parsed.query or parsed.fragment or parsed.username or parsed.password:
                raise ValueError("Invalid setup endpoint")
        if "setup_hint" in row and (not isinstance(row["setup_hint"], str) or len(row["setup_hint"]) > 400):
            raise ValueError("Invalid setup hint")
        for tool in tools:
            key = connector, tool
            if key in identities:
                raise ValueError("Ambiguous MCP skill binding")
            identities.add(key)
        managed.add(name)
    for name in data["deferred"]:
        if not isinstance(name, str) or not name or name in managed:
            raise ValueError("Invalid deferred skill")
        managed.add(name)
    deferred_setup = data.get("deferred_setup", {})
    if (not isinstance(deferred_setup, dict) or not set(deferred_setup) <= set(data["deferred"])
            or not all(isinstance(v, str) and 0 < len(v) <= 400 for v in deferred_setup.values())):
        raise ValueError("Invalid deferred setup hints")
    return {**data, "managed": managed}


def associations(manifest, registry, tools, connector_keys):
    """Only associate live reviewed tools with a verified installed package."""
    from skill_engine import SkillError
    by_identity = {}
    for row in manifest["bindings"]:
        try:
            skill = registry.get(row["name"])
            if any(skill.metadata()[k] != row[k] for k in PIN):
                continue
        except SkillError:
            continue
        for name in row["tools"]:
            by_identity[row["connector"], name] = row
    result = {}
    for item in tools:
        tool = item.tool
        row = by_identity.get((connector_keys.get(tool.server_id), tool.name))
        if row:
            result[tool.alias] = {**{k:row[k] for k in PIN}, "hint":row["hint"],
                                  "server_id":tool.server_id, "tool_name":tool.name,
                                  "schema_digest":tool.schema_digest,
                                  "connector_revision":item.connection_revision,
                                  "grant_revision":item.grant.revision}
    return result


def record_activity(evidence, alias, receipt):
    """Record a skill only from the runtime's own exact native binding receipt."""
    candidate = evidence.get("mcp_skill_candidates", {}).get(alias)
    if receipt.get("kind") != "mcp" or not candidate:
        return
    if not all(k in receipt and receipt[k] == candidate[k] for k in BINDING):
        return
    pin = {k:candidate[k] for k in PIN}
    rows = evidence.setdefault("mcp_skill_activity", [])
    if pin not in rows:
        rows.append(pin)


def management_inventory(manifest, registry, catalog, live_keys, configured_keys):
    """Display only project-visible verified packages and exact current catalog state.

    This view is informational; it never grants access or invokes a tool.
    """
    result = []
    bindings = {row["name"]: row for row in manifest["bindings"]}
    available = {"reviewed", "unreviewed", "review_required", "revoked"}
    for skill in registry.metadata():
        name = skill["name"]
        base = {**skill, "kind": "general", "status": "available", "connections": []}
        if name not in manifest["managed"]:
            result.append(base)
            continue
        base.update(kind="mcp", status="unbound")
        binding = bindings.get(name)
        if not binding:
            base["setup_hint"] = manifest.get("deferred_setup", {}).get(name)
            result.append(base)
            continue
        if any(skill[k] != binding[k] for k in PIN):
            base["status"] = "pin_mismatch"
            result.append(base)
            continue
        for key in ("setup_endpoint", "setup_hint"):
            if key in binding:
                base[key] = binding[key]
        ids = sorted({sid for sid, key in {**configured_keys, **live_keys}.items()
                      if key == binding["connector"]})
        for sid in ids:
            live = live_keys.get(sid) == binding["connector"]
            rows = [{"name": row["tool_name"], "status": row["status"], "risk": row["risk"]}
                    for row in catalog if live and row.get("live") is True and row["server_id"] == sid
                    and row["tool_name"] in binding["tools"] and row["status"] in available]
            rows.sort(key=lambda row: row["name"])
            base["connections"].append({"server_id": sid, "live": live, "tools": rows})
        base["expected_tools"] = len(binding["tools"])
        if not ids:
            base["status"] = "not_connected"
        elif not any(conn["live"] and conn["tools"] for conn in base["connections"]):
            base["status"] = "unavailable"
        elif any(t["status"] == "reviewed" for conn in base["connections"] for t in conn["tools"]):
            base["status"] = "reviewed"
        else:
            base["status"] = "review_required"
        result.append(base)
    return result
