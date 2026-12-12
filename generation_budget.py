"""Bounded task-aware generation planning, without an additional model call."""
import os
import re

TIERS = (2048, 4096, 8192, 16384, 32768, 65536, 125000)
LONG = re.compile(r'\b(?:comprehensive|in.depth|detailed|full report|research paper|complete (?:application|code|implementation)|thorough|long.form)\b', re.I)
SHORT = re.compile(r'\b(?:briefly|concise|short answer|one sentence|just the answer)\b', re.I)


def server_cap():
    # A model's advertised maximum is not a measurement of local RAM/VRAM.
    return max(2048, min(125000, int(os.getenv('CREW_AUTO_CONTEXT_MAX', '16384'))))


def allocate(req, plan, *, history_bytes, model_limit=None, configured_cap=None):
    from research_chat import context_reserve
    ceiling = server_cap() if configured_cap is None else max(2048, min(125000, configured_cap))
    verified = type(model_limit) is int and model_limit > 0
    ceiling = min(ceiling, model_limit if verified else 4096)
    if ceiling < 2048:
        raise ValueError('The reported model context is below the supported minimum')
    is_tool_task = bool(req.python or req.web_search or req.file_ids or plan.get('github_repos'))
    query = req.content
    target = 8192 if LONG.search(query) else 4096 if is_tool_task else 1024 if SHORT.search(query) or len(query.encode()) < 120 else 2048
    if req.think:
        target = max(target, 4096)
    output = min(target, ceiling // 2)
    mandatory = len(query.encode()) + len(plan['instructions'].encode()) + context_reserve(req, plan) + 512
    # Leave at least 256 prediction tokens; never discard the current request.
    if mandatory > (ceiling - 256) * 3:
        raise ValueError('Current message and required tools exceed automatic context resources. Select a larger manual context or reduce input.')
    output = min(output, ceiling - (mandatory + 2) // 3)
    # Reserve headroom for memory, source excerpts and intermediate tool results.
    headroom = 2048 + (6144 if is_tool_task else 0)
    wanted = output + (mandatory + max(0, history_bytes) + headroom + 2) // 3
    candidates = sorted({t for t in TIERS if t <= ceiling} | {ceiling})
    context = next((t for t in candidates if t >= wanted), ceiling)
    return {'mode':'auto', 'context':context, 'output_tokens':output,
            'context_mode':'summary', 'model_context_limit':model_limit if verified else None,
            'auto_context_ceiling':ceiling, 'history_bytes':history_bytes,
            'target_output_tokens':target, 'estimate_label':'UTF-8 byte estimate, not measured tokens',
            'metadata_verified':verified}
