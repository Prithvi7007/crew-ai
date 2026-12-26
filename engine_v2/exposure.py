"""Model-facing tool exposure from an already project-filtered RegistryView.

The caller supplies a policy ratio and verified remaining context. Byte estimates
are not exact token counts. This module does not grant or execute anything.
"""
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import re
from typing import Mapping

from .registry import GrantedTool, RegistryView


SEARCH_SCHEMA = {"type": "function", "function": {
    "name": "tool_search",
    "description": "Find additional tools already reviewed for this project. Search by what you need to do. This does not execute or enable a tool.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                   "required": ["query"], "additionalProperties": False},
}}


@dataclass(frozen=True)
class Exposure:
    schemas: tuple[dict, ...]
    selected_aliases: tuple[str, ...]
    hidden_count: int
    search_available: bool
    serialized_bytes: int
    diagnostic: str | None = None
    hinted_aliases: tuple[str, ...] = ()


def context_schema_budget(remaining_input_tokens: int, *, fraction: float, bytes_per_token: int) -> int:
    """Convert a caller-supplied context policy to the existing byte estimate."""
    if (type(remaining_input_tokens) is not int or remaining_input_tokens < 0
            or type(bytes_per_token) is not int or bytes_per_token <= 0
            or type(fraction) not in (int, float) or not math.isfinite(fraction)
            or not 0 <= fraction <= 1):
        raise ValueError("invalid context budget or policy fraction")
    return int(remaining_input_tokens * bytes_per_token * fraction)


def model_schema(granted: GrantedTool) -> dict:
    record = granted.tool
    return {"type": "function", "function": {"name": record.alias,
            "description": record.description, "parameters": deepcopy(record.input_schema)}}


def schema_bytes(schemas) -> int:
    # Match tool_context.request_size's JSON serialization. When no tools are
    # selected, the caller omits the tools field, not an empty array.
    return len(json.dumps(list(schemas), ensure_ascii=False).encode()) if schemas else 0


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _rank(query: str, tools, semantic_scores: Mapping[str, float] | None):
    words = _words(query)
    scores = semantic_scores or {}

    def key(granted):
        tool = granted.tool
        semantic = scores.get(tool.alias)
        valid = type(semantic) in (int, float) and math.isfinite(semantic)
        lexical = len(words & _words(tool.name + " " + tool.description))
        exact=any(re.search(r"(?<![\w])"+re.escape(name)+r"(?![\w])",query,re.I)
                  for name in (tool.alias,tool.name))
        return (-int(exact), -int(valid), -semantic if valid else 0, -lexical, tool.alias)
    return sorted(tools, key=key)


def _select(view: RegistryView, query: str, budget_bytes: int,
            semantic_scores: Mapping[str, float] | None, *, allow_meta: bool) -> Exposure:
    if type(budget_bytes) is not int or budget_bytes < 0:
        raise ValueError("schema budget must be a nonnegative integer")
    tools = tuple(_rank(query,view.tools,semantic_scores))
    candidates = [(g, model_schema(g)) for g in tools]
    all_schemas = tuple(s for _, s in candidates)
    if schema_bytes(all_schemas) <= budget_bytes:
        return Exposure(all_schemas, tuple(g.tool.alias for g in tools), 0, False, schema_bytes(all_schemas))

    # Reserve the search capability before packing ranked real tool schemas.
    meta = allow_meta and schema_bytes([SEARCH_SCHEMA]) <= budget_bytes
    selected = [deepcopy(SEARCH_SCHEMA)] if meta else []
    used = schema_bytes(selected)
    aliases = []
    schemas_by_alias = {g.tool.alias: s for g, s in candidates}
    for g in tools:
        schema = schemas_by_alias[g.tool.alias]
        # List serialization adds either brackets or ", " once per item.
        size = len(json.dumps(schema, ensure_ascii=False).encode()) + 2
        if used + size <= budget_bytes:
            selected.append(schema)
            aliases.append(g.tool.alias)
            used += size
    hidden = len(tools) - len(aliases)
    diagnostic = None
    if hidden and not meta:
        diagnostic = "not all reviewed tool schemas fit in the available budget"
    return Exposure(tuple(selected), tuple(aliases), hidden, meta, used, diagnostic)


def _with_hints(selection, budget_bytes, skill_hints):
    from dataclasses import replace
    schemas = list(selection.schemas)
    hinted = []
    for i, schema in enumerate(schemas):
        alias = schema["function"]["name"]
        hint = (skill_hints or {}).get(alias)
        if not hint or alias not in selection.selected_aliases:
            continue
        decorated = deepcopy(schema)
        decorated["function"]["description"] += "\nInstalled skill guidance: " + hint
        trial = schemas[:i] + [decorated] + schemas[i+1:]
        if schema_bytes(trial) <= budget_bytes:
            schemas = trial
            hinted.append(alias)
    return replace(selection, schemas=tuple(schemas), serialized_bytes=schema_bytes(schemas),
                   hinted_aliases=tuple(hinted))


def select(view: RegistryView, query: str, budget_bytes: int, *,
           semantic_scores: Mapping[str, float] | None = None, skill_hints=None,
           prompt_bytes: int | None = None) -> Exposure:
    """Progressively expose reviewed tools when the caller supplies prompt size.

    Keep schema overhead proportional to the actual non-native request, not
    the model's advertised maximum context. Reserve enough for the best-ranked
    reviewed tool and discovery, subject to the hard context budget. There is
    no tool-count ceiling; larger requests can naturally expose more tools.
    """
    if type(budget_bytes) is not int or budget_bytes < 0:
        raise ValueError("schema budget must be a nonnegative integer")
    hint_reserve = 0
    if prompt_bytes is not None:
        if type(prompt_bytes) is not int or prompt_bytes < 0:
            raise ValueError("prompt size must be a nonnegative integer")
        ranked = _rank(query, view.tools, semantic_scores)
        floor = 0
        if ranked:
            top = model_schema(ranked[0])
            floor = schema_bytes([SEARCH_SCHEMA, top])
            hint = (skill_hints or {}).get(ranked[0].tool.alias)
            if hint:
                decorated = deepcopy(top)
                decorated["function"]["description"] += "\nInstalled skill guidance: " + hint
                hinted_floor = schema_bytes([SEARCH_SCHEMA, decorated])
                if hinted_floor <= budget_bytes:
                    hint_reserve = hinted_floor - floor
                    floor = hinted_floor
        budget_bytes = min(budget_bytes, max(prompt_bytes, floor))
    return _with_hints(_select(view, query, budget_bytes - hint_reserve, semantic_scores, allow_meta=True), budget_bytes, skill_hints)


def search(view: RegistryView, query: str, budget_bytes: int, *,
           semantic_scores: Mapping[str, float] | None = None) -> Exposure:
    """Search only the caller's refreshed, authorized registry; never dispatch."""
    return _select(view, query, budget_bytes, semantic_scores, allow_meta=False)
