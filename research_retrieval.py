"""Deterministic lexical retrieval with source diversity and an exact UTF-8 budget."""
import re


def terms(query):
    stop = {'a', 'an', 'the', 'is', 'are', 'was', 'were', 'what', 'how', 'of', 'to',
            'for', 'and', 'in', 'on', 'with', 'this', 'that', 'please'}
    return set(re.findall(r'\w+', query.casefold())) - stop


def excerpt(text, query, budget):
    if budget <= 0:
        return ''
    raw, start = text.encode(), 0
    if len(raw) > budget:
        query_terms = terms(query)
        match = next((m for m in re.finditer(r'\w+', text) if m.group().casefold() in query_terms), None)
        if match:
            position = len(text[:match.start()].encode())
            start = max(0, min(position - budget // 4, len(raw) - budget))
    return raw[start:start+budget].decode('utf-8', errors='ignore')


def retrieve(chunks, query, budget):
    if budget <= 0:
        raise ValueError('Budget must be positive')
    query_terms = terms(query)
    unique, seen = [], set()
    for index, chunk in enumerate(chunks):
        key = (chunk['source_id'], chunk['locator'])
        if key in seen or not chunk['text'].strip():
            continue
        seen.add(key)
        words = set(re.findall(r'\w+', chunk['text'].casefold()))
        unique.append((len(query_terms & words), index, chunk))
    relevant = [x for x in unique if x[0]]
    candidates = sorted(relevant, key=lambda x: (-x[0], x[1])) if relevant else unique
    first, later, covered = [], [], set()
    for candidate in candidates:
        sid = candidate[2]['source_id']
        (later if sid in covered else first).append(candidate)
        covered.add(sid)
    result = []
    for _, _, chunk in first + later:
        text = excerpt(chunk['text'], query, budget)
        if text:
            result.append({**chunk, 'text': text})
            budget -= len(text.encode())
        if budget <= 0:
            break
    return result
