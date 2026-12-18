"""Server-owned adapter metadata shared by capability, permission and dispatch code.

Adding an adapter requires reviewed server code and an explicit associated policy.
A tool schema, user-installed plugin or model response cannot register an adapter.
No network MCP adapter is registered; future connectors must define their own
resource scope, authorization and acknowledgement semantics before activation.
"""
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class AdapterPolicy:
    key: str
    receipt_kind: str
    builtin_grant: str
    frozen_scope: str | None = None
    custom_plugins: bool = False


_POLICIES = MappingProxyType({
    'isolated_python': AdapterPolicy('isolated_python','python','python',custom_plugins=True),
    'github_read': AdapterPolicy('github_read','github','github','github_repos'),
    'search': AdapterPolicy('search','search','web'),
})

BUILTIN_ADAPTERS = MappingProxyType({p.builtin_grant: p.key for p in _POLICIES.values()})


def policy(key: str) -> AdapterPolicy | None:
    return _POLICIES.get(key) if isinstance(key,str) else None


def supported_adapter_names() -> frozenset[str]:
    return frozenset(_POLICIES)
