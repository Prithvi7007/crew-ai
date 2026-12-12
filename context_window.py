"""context_window.py — CREW AI v0.6 context window management.

Manages chat-history truncation against a UTF-8 byte budget so that
the assembled prompt fits within a model's context window.

Public API
----------
choose_history(messages, query, context, output_tokens,
               instructions='', mode='strict')
    -> (list[dict], dict)
"""

from __future__ import annotations


def choose_history(
    messages: list[dict],
    query: str,
    context: int,
    output_tokens: int,
    instructions: str = "",
    mode: str = "strict",
    reserve_bytes: int = 0,
) -> tuple[list[dict], dict]:
    """Select a context-window-fitting subset of *messages*.

    Parameters
    ----------
    messages : list[dict]
        Chat history where every dict has at least a ``"role"`` key
        (``"user"`` or ``"assistant"``) and a ``"content"`` key
        whose value is a ``str``.
    query : str
        The incoming user query that will be appended after history.
    context : int
        Model context length measured in tokens.
    output_tokens : int
        Tokens reserved for the model's response.
    instructions : str, optional
        System / instruction text prepended to the prompt.
    mode : str
        ``"strict"`` — raise :class:`ValueError` when the total
        UTF-8 content bytes of *all* messages exceed the remaining
        budget (after query + instructions overhead).
        ``"recent"`` — retain the most-recent complete
        user→assistant **pairs** that fit the budget, preserving
        chronological order.  Incomplete / unpaired trailing entries
        are excluded.

    Returns
    -------
    tuple[list[dict], dict]
        A new list of message copies and a metadata dict.
    """
    if mode == "summary":
        mode = "recent"
    # ── validate mode ──────────────────────────────────────────────
    if mode not in ("strict", "recent"):
        raise ValueError(f"Invalid mode {mode!r}; expected 'strict' or 'recent'")

    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        raise ValueError('Messages must be a list of objects')
    if not isinstance(query, str) or not isinstance(instructions, str):
        raise ValueError('Query and instructions must be text')
    if type(context) is not int or type(output_tokens) is not int:
        raise ValueError('Context and output must be integers')
    # ── validate content is str ────────────────────────────────────
    for msg in messages:
        c = msg.get("content")
        if not isinstance(c, str):
            raise ValueError(
                f"Message content must be str, got {type(c).__name__}"
            )

    # ── reject non-positive / invalid token budgets ────────────────
    if context <= 0 or output_tokens <= 0 or context <= output_tokens:
        raise ValueError(
            f"Invalid token parameters: context={context}, "
            f"output_tokens={output_tokens}; "
            f"require context > output_tokens > 0"
        )

    # ── compute budgets ────────────────────────────────────────────
    budget_bytes = (context - output_tokens) * 3
    overhead = len(query.encode("utf-8")) + len(instructions.encode("utf-8"))
    remaining = budget_bytes - overhead - reserve_bytes

    if remaining < 0:
        raise ValueError('Message and instructions exceed input budget')

    # ── encode every message's content ─────────────────────────────
    msg_bytes: list[int] = [len(m["content"].encode("utf-8")) for m in messages]

    # ── pair detection ─────────────────────────────────────────────
    is_user: list[bool] = [m.get("role") == "user" for m in messages]

    # Consecutive non-overlapping (user, assistant) pairs.
    pairs: list[tuple[int, int]] = []
    i = 0
    n = len(messages)
    while i < n:
        if (
            is_user[i]
            and i + 1 < n
            and not is_user[i + 1]
            and messages[i].get("role") == "user"
            and messages[i + 1].get("role") == "assistant"
        ):
            pairs.append((i, i + 1))
            i += 2
        else:
            i += 1

    paired_idx: set[int] = set()
    for ui, ai in pairs:
        paired_idx.add(ui)
        paired_idx.add(ai)

    excluded_count = sum(1 for j in range(n) if j not in paired_idx)

    # ── select retained messages ───────────────────────────────────
    selected: list[int] = []
    total_msg_bytes = 0

    if mode == "strict":
        for j, b in enumerate(msg_bytes):
            total_msg_bytes += b
        if total_msg_bytes > remaining:
            raise ValueError(
                f"All messages require {total_msg_bytes} bytes of content, "
                f"exceeding remaining budget of {remaining} bytes"
            )
        selected = list(range(n))

    else:  # recent
        running = 0
        for ui, ai in reversed(pairs):
            pair_bytes = msg_bytes[ui] + msg_bytes[ai]
            if running + pair_bytes <= remaining:
                selected.append(ui)
                selected.append(ai)
                running += pair_bytes
            else:
                break
        selected.sort()

    # ── build output (deep-enough copies) ──────────────────────────
    result = [dict(messages[j]) for j in selected]
    retained_bytes = sum(msg_bytes[j] for j in selected)

    metadata: dict = {
        "input_bytes": overhead + retained_bytes,
        "history_bytes": retained_bytes,
        "omitted_messages": n - len(selected),
        "budget_bytes": budget_bytes,
        "estimate_label": "UTF-8 byte estimate; not tokenizer tokens",
    }

    return result, metadata
