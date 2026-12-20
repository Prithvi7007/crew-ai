"""Standards-based catalog normalization; discovery never grants permissions."""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, UnknownDialect, specification_with


READ = "read"
APPROVAL_REQUIRED = "approval_required"


def canonical_digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def classify_risk(annotations: dict | None, reviewed_override: str | None = None) -> str:
    if annotations is None:
        annotations = {}
    if not isinstance(annotations, dict):
        return APPROVAL_REQUIRED
    for key in ("readOnlyHint", "destructiveHint"):
        if key in annotations and type(annotations[key]) is not bool:
            return APPROVAL_REQUIRED
    if annotations.get("destructiveHint") is True:
        return APPROVAL_REQUIRED
    if reviewed_override is not None:
        return READ if reviewed_override == READ else APPROVAL_REQUIRED
    return READ if annotations.get("readOnlyHint") is True else APPROVAL_REQUIRED


def model_alias(server_id: str, name: str) -> str:
    # The hash disambiguates sanitized names and split boundaries. It depends
    # only on original identity, never description, schema, or review epoch.
    clean = lambda part: re.sub(r"[^A-Za-z0-9_]", "_", part)
    suffix = canonical_digest([server_id, name])[:16]
    return f"{clean(server_id)[:20]}__{clean(name)[:24]}__{suffix}"


class InvalidSchema(ValueError):
    """A safe, human-readable catalog diagnostic."""


def schema_validator(schema: dict):
    """Validate full object schemas; the reference registry never retrieves URLs."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise InvalidSchema("MCP input schema must be an object schema")
    cls = validator_for(schema, default=None) if "$schema" in schema else Draft202012Validator
    if cls is None:
        raise InvalidSchema("unsupported JSON Schema dialect")
    cls.check_schema(schema)
    specification = specification_with(schema["$schema"]) if "$schema" in schema else DRAFT202012
    resource = Resource.from_contents(schema, default_specification=specification)
    registry = Registry().with_resource(resource.id() or "", resource).crawl()

    visited = set()

    def inspect(resource, resolver):
        node = resource.contents
        if not isinstance(node, dict) or id(node) in visited:
            return
        visited.add(id(node))
        for key in ("$ref", "$dynamicRef", "$recursiveRef"):
            if key in node:
                ref = node[key]
                if not isinstance(ref, str) or not ref.startswith("#"):
                    raise InvalidSchema("external JSON Schema references are unsupported")
                try:
                    resolved = resolver.lookup(ref)
                    inspect(Resource.from_contents(resolved.contents, default_specification=specification),
                            resolved.resolver)
                except Unresolvable as exc:
                    raise InvalidSchema("unresolved local JSON Schema reference") from exc
        for subresource in resource.subresources():
            inspect(subresource, resolver.in_subresource(subresource))

    inspect(resource, registry.resolver_with_root(resource))
    return cls(schema, registry=registry)


@dataclass(frozen=True)
class ToolRecord:
    server_id: str
    name: str
    alias: str
    description: str
    input_schema: dict
    schema_digest: str
    annotations: dict | None

    @property
    def risk(self) -> str:
        return classify_risk(self.annotations)


@dataclass(frozen=True)
class DiscoveryDiagnostic:
    name: str
    reason: str


@dataclass(frozen=True)
class Catalog:
    tools: tuple[ToolRecord, ...]
    diagnostics: tuple[DiscoveryDiagnostic, ...]


def normalize_catalog(server_id: str, tools: list[dict]) -> Catalog:
    if not isinstance(server_id, str) or not server_id:
        raise ValueError("missing configured server identity")
    names = Counter(item.get("name") for item in tools
                    if isinstance(item, dict) and isinstance(item.get("name"), str))
    records = []
    diagnostics = []
    for item in tools:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            diagnostics.append(DiscoveryDiagnostic("<invalid>", "missing tool name"))
            continue
        if names[name] != 1:
            diagnostics.append(DiscoveryDiagnostic(name, "duplicate tool identity"))
            continue
        try:
            schema = deepcopy(item["inputSchema"])
            schema_validator(schema)
            if item.get("outputSchema") is not None:
                schema_validator(item["outputSchema"])
            digest = canonical_digest(schema)
            description = item.get("description") or ""
            if not isinstance(description, str):
                raise ValueError("invalid tool description")
            annotation = deepcopy(item.get("annotations"))
            records.append(ToolRecord(server_id, name, model_alias(server_id, name),
                                      description, schema, digest, annotation))
        except InvalidSchema as exc:
            diagnostics.append(DiscoveryDiagnostic(name, str(exc)))
        except (KeyError, TypeError, ValueError, RecursionError,
                SchemaError, UnknownDialect, Unresolvable) as exc:
            # Do not embed raw untrusted schema values in diagnostic messages.
            diagnostics.append(DiscoveryDiagnostic(name, f"invalid input schema or metadata: {type(exc).__name__}"))
    aliases = Counter(tool.alias for tool in records)
    for tool in records:
        if aliases[tool.alias] != 1:
            diagnostics.append(DiscoveryDiagnostic(tool.name, "model alias collision"))
    return Catalog(tuple(tool for tool in records if aliases[tool.alias] == 1),
                   tuple(diagnostics))
