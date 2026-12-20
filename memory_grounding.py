"""memory_grounding.py – ground memory candidates against the current user message."""
import re


def ground_candidates(payload, user_text):
    """Return a list of grounded {'key': str, 'quote': str} dicts.

    A candidate memory is accepted only when:
      * the top-level *payload* is a dict with key ``'memories'``
        whose value is a list,
      * every entry is a dict with exactly the keys ``'key'`` and
        ``'quote'``, both values being ``str``,
      * the normalised key (stripped + casefolded) is non-empty and
        no longer than 120 characters,
      * the quote is an **exact**, non-blank substring of *user_text*,
      * the normalised key has not already been seen (first wins).

    On any structural problem at the top level the function returns ``[]``.
    Individual malformed entries are silently skipped.
    """
    # ── guard against non-string user text ──────────────────────────
    if not isinstance(user_text, str) or not user_text.strip():
        return []

    # ── validate top-level shape ────────────────────────────────────
    if not isinstance(payload, dict):
        return []

    memories = payload.get("memories")
    if not isinstance(memories, list):
        return []

    result = []
    seen_keys: set[str] = set()

    for entry in memories:
        # each entry must be a dict with exactly two string values
        if not isinstance(entry, dict):
            continue
        if set(entry.keys()) != {"key", "quote"}:
            continue

        key = entry["key"]
        quote = entry["quote"]
        if not isinstance(key, str) or not isinstance(quote, str):
            continue

        # normalise key
        norm = key.strip().casefold()
        if not norm:
            continue
        if len(norm) > 120:
            continue

        # deduplicate (first wins)
        if norm in seen_keys:
            continue

        # quote must be a non-blank exact substring of user_text
        if not quote.strip():
            continue
        if quote not in user_text:
            continue

        seen_keys.add(norm)
        result.append({"key": norm, "quote": quote})

    return result


# Exact source quotes are necessary but not sufficient: the extraction model
# can select a genuine fragment of a one-off task and label it a lasting fact.
# This conservative scope check is independent of tool and connector names.

_TEMPORARY = re.compile(
    r"\b(?:"
    r"(?:this|the current|the next|the present)\s+"
    r"(?:run|test|check|task|request|turn|answer|reply|response|session|chat|conversation|step|attempt|operation|demo|exercise)\b"
    r"|(?:just|only)\s+(?:for\s+)?(?:this|today|now|once|one time)\b"
    r"|(?:for now|right now|this time|today only|temporarily|one[- ]off|test only)\b"
    r")", re.I)
_DURABLE = re.compile(
    r"\b(?:remember|always|never again|from now on|going forward|by default|"
    r"standing (?:rule|policy|preference)|permanent(?:ly)?|long[- ]term|every time|"
    r"(?:i|we)\s+(?:prefer|usually|typically|generally)|"
    r"(?:my|our)\s+(?:preference|policy|default)\b)\b", re.I)
_IMPERATIVE = re.compile(
    r"^\s*(?:please[,\s]+)?(?:do\s+(?:not\b)|don['’]t\b|"
    r"never\b|only\b|avoid\b|use\b|read\b|write\b|check\b|run\b|"
    r"keep\b|show\b|make\b|create\b|send\b|save\b|summari[sz]e\b|analy[sz]e\b|"
    r"inspect\b|review\b|explain\b|list\b|find\b|look\b|update\b|change\b|"
    r"modify\b|delete\b|publish\b|deploy\b)", re.I)
_FRAGMENT = re.compile(r"^\s*(?:read[- ]only(?:\s+(?:mode|access))?|no (?:[\w-]+\s+){0,3}(?:access|changes?|writes?|deployments?))\s*[.!?]?\s*$", re.I)


def durable_quote(quote, source=None):
    """Reject clearly task-scoped directives and unsafe clipped directives.

    Unknown ordinary declarative facts remain eligible for model extraction.
    A durable marker in the surrounding statement permits an imperative (e.g.
    "Remember: use concise answers") but cannot turn a one-off scope into a
    standing preference. A stored imperative must include that durable marker
    in its exact quote, not rely on context that will be absent during recall.
    Some semantic ambiguity still needs the model.
    """
    if not isinstance(quote, str) or not quote.strip():
        return False
    if _TEMPORARY.search(quote):
        return False
    source = quote if source is None else source
    if not isinstance(source, str) or quote not in source:
        return False
    # Use the sentence containing the candidate, so extracting just
    # "read-only" cannot evade "for this test". Boundaries retain adjacent
    # clauses joined with a semicolon, which can share their scope.
    statements = re.split(r"(?<=[.!?])\s+|\n+", source)
    containing = [statement for statement in statements if quote in statement]
    context = containing[0] if containing else source
    if _TEMPORARY.search(context) or context.rstrip().endswith('?'):
        return False
    persistent = bool(_DURABLE.search(context))
    if _TEMPORARY.search(source) and not persistent:
        return False
    if (_IMPERATIVE.match(quote) or _IMPERATIVE.match(context) or _FRAGMENT.match(quote)) and not _DURABLE.search(quote):
        return False
    return True


def durable_candidates(payload, user_text):
    """Return grounded exact quotes that also pass the durable-scope check."""
    return [candidate for candidate in ground_candidates(payload, user_text)
            if durable_quote(candidate['quote'], user_text)]
