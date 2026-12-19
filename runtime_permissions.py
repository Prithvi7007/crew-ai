"""runtime_permissions.py — deterministic permission engine (v0.12).

Pure decision logic; no DB, network, or model dependencies.
All I/O and live per-repo intersection remain in existing adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence, Mapping

import runtime_adapter_policy

VERSION = 1

_BUILTIN_ADAPTERS = runtime_adapter_policy.BUILTIN_ADAPTERS


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason: str


def decide(
    name: str,
    *,
    offered_names: Iterable[str],
    frozen_grants: Iterable[str],
    live_grants: Iterable[str],
    declaration: Any,
    frozen_plugins: Sequence[Any] = (),
    live_plugins: Sequence[Any] = (),
    frozen_scope: Sequence[str] = (),
) -> PermissionDecision:
    """Return a deterministic PermissionDecision for *name*.

    Parameters
    ----------
    name:
        The capability tool name requested.
    offered_names:
        Tool names available in the current plan / schema set.
    frozen_grants:
        Grant identifiers the project has frozen (enabled).
    live_grants:
        Current project grant identifiers, re-read at dispatch.
    declaration:
        A Capability-like object with attributes: name, grant, adapter,
        frozen_scope.  Must not be None.
    frozen_plugins:
        Plugin descriptors (key, digest) from the frozen plan snapshot.
    live_plugins:
        Plugin descriptors (key, digest) from the live DB.
    frozen_scope:
        Frozen scope values from the request (e.g. repo list for GitHub).
    """
    # --- 1. Declaration must exist and be well-formed ----------------------
    if declaration is None:
        return _deny("no_declaration")

    try:
        decl_name: str = declaration.name
        decl_grant: str = declaration.grant
        decl_adapter: str = declaration.adapter
        decl_scope: str | None = declaration.frozen_scope
    except AttributeError:
        return _deny("malformed_declaration")

    if not isinstance(name, str) or not name or not isinstance(decl_name, str):
        return _deny("malformed_declaration")
    if not isinstance(decl_grant, str) or not isinstance(decl_adapter, str):
        return _deny("malformed_declaration")
    if decl_scope is not None and (not isinstance(decl_scope, str) or not decl_scope):
        return _deny("malformed_declaration")
    if decl_name != name:
        return _deny("declaration_name_mismatch")

    if not decl_grant:
        return _deny("empty_grant")

    # --- 2. Adapter must be supported -------------------------------------
    policy = runtime_adapter_policy.policy(decl_adapter)
    if policy is None:
        return _deny("unsupported_adapter")

    # A malformed grant/container must not accidentally authorize substrings.
    offered_names = _strings(offered_names)
    frozen_grants = _strings(frozen_grants)
    live_grants = _strings(live_grants)
    if offered_names is None or frozen_grants is None or live_grants is None:
        return _deny("malformed_grants")
    if name not in offered_names:
        return _deny("not_offered")

    # --- 4. Grant must be frozen (project-enabled) ------------------------
    if decl_grant not in frozen_grants:
        return _deny("grant_not_frozen")

    if decl_grant not in live_grants:
        return _deny("grant_revoked")

    # Capability metadata, not prompt text, governs dispatch.
    if decl_grant.startswith('write-proposal:') != (decl_adapter == 'mcp_proposal'):
        return _deny("adapter_grant_mismatch")
    if decl_grant.startswith('mcp:') != (decl_adapter == 'mcp_read'):
        return _deny("adapter_grant_mismatch")
    if decl_grant in _BUILTIN_ADAPTERS:
        if decl_adapter != _BUILTIN_ADAPTERS[decl_grant]:
            return _deny("adapter_grant_mismatch")
    elif not policy.custom_plugins:
        return _deny("adapter_grant_mismatch")
    if decl_scope != policy.frozen_scope:
        return _deny("malformed_declaration")
    if decl_scope:
        scope = _strings(frozen_scope)
        if decl_adapter in ('mcp_read','mcp_proposal') and (not scope or decl_grant not in scope):
            return _deny("mcp_scope_mismatch")
        if not scope:
            return _deny("empty_frozen_scope")

    # --- 6. Custom (plugin) grant resolution ------------------------------
    if decl_grant not in _BUILTIN_ADAPTERS:
        return _resolve_custom(decl_grant, frozen_plugins, live_plugins)

    return PermissionDecision(True, "allowed")


def _resolve_custom(
    grant: str,
    frozen_plugins: Sequence[Any],
    live_plugins: Sequence[Any],
) -> PermissionDecision:
    """Resolve a custom plugin grant against frozen and live plugin records."""
    # Collect frozen records matching this grant.
    frozen_matches = _match_plugins(grant, frozen_plugins)
    if len(frozen_matches) != 1:
        return _deny("frozen_plugin_missing_or_ambiguous")

    frozen_key, frozen_digest = frozen_matches[0]
    if not isinstance(frozen_digest, str) or not frozen_digest.strip():
        return _deny("empty_frozen_digest")

    # Collect live records matching this grant.
    live_matches = _match_plugins(grant, live_plugins)
    if len(live_matches) == 0:
        return _deny("live_plugin_missing")
    if len(live_matches) > 1:
        return _deny("live_plugin_duplicate")

    live_key, live_digest = live_matches[0]
    if not isinstance(live_digest, str) or not live_digest.strip():
        return _deny("empty_live_digest")

    # Digest must match exactly (version integrity).
    if live_digest != frozen_digest:
        return _deny("digest_mismatch")

    return PermissionDecision(True, "allowed")


def _strings(values):
    if isinstance(values, (str, bytes, Mapping)):
        return None
    try:
        items = tuple(values)
    except TypeError:
        return None
    if any(not isinstance(x, str) or not x.strip() for x in items):
        return None
    return frozenset(items)


def _match_plugins(grant: str, plugins: Sequence[Any]) -> list[tuple[str, Any]]:
    """Count every record with the matching key, even malformed duplicates."""
    if not isinstance(plugins, (tuple, list)):
        return []
    results = []
    for p in plugins:
        if isinstance(p, Mapping):
            key, digest = p.get("key"), p.get("digest")
        else:
            key, digest = getattr(p, "key", None), getattr(p, "digest", None)
        if key == grant:
            results.append((key, digest))
    return results


def _deny(reason: str) -> PermissionDecision:
    """Construct a denied decision with a stable machine-readable code."""
    return PermissionDecision(False, reason)
