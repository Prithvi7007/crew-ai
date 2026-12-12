"""memory_grounding.py – ground memory candidates against the current user message."""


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
