"""Opt-in single-model deployment and shared residency configuration."""
import os


def allowed_models():
    raw=os.getenv('CREW_ACTIVE_MODEL','').strip()
    return {raw} if raw else None


def visible(models):
    allowed=allowed_models()
    return [m for m in models if allowed is None or m['name'] in allowed]


def keep_alive(default):
    raw=os.getenv('CREW_MODEL_KEEP_ALIVE','').strip()
    # Preserve Ollama's integer -1 and 0 semantics, not a duration string.
    return int(raw) if raw in {'-1','0'} else (raw or default)
