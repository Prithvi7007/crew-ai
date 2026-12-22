"""Version-token matching for independent live acceptance oracles only."""
import re


def version_pattern(version: str, *, postgres: bool = False) -> str:
    """Match the oracle version; qualify PostgreSQL's initial-release alias.

    PostgreSQL >= 10 uses major.minor version numbers. The project's own
    major-release announcements may name X.0 as PostgreSQL X. Once a minor
    update exists, X alone must no longer satisfy the exact latest oracle.
    Require an explicit product name for the shortened form, so e.g. a
    release date containing X cannot pass the evidence check.
    """
    # Reject extensions of a version (including prereleases) without
    # rejecting sentence-ending punctuation or ordinary prose.
    suffix = r"(?!\d|\.\d|[A-Za-z]|(?:[\s.-]+(?i:alpha|beta|rc|preview|pre[- ]?release|release candidate)\d*\b))"
    exact = r"(?<![\d.])" + re.escape(version) + suffix
    major = re.fullmatch(r"([1-9]\d*)\.0", version)
    if not postgres or not major or int(major[1]) < 10:
        return exact
    named = r"(?i:\bpostgres(?:ql)?\s+(?:(?:release|version)\s+)?(?:is\s+)?)" + major[1] + suffix
    return "(?:" + exact + "|" + named + ")"


def latest_claim_pattern(pattern: str) -> str:
    """Keep the live gate's existing explicit current-release assertion."""
    return (r"(?i)(?:\b(?:latest|newest|current)\b[^.!?]{0,110}?" + pattern
            + "|" + pattern + r"[^.!?]{0,90}?\b(?:is|as)\s+(?:the\s+)?(?:latest|newest|current)\b)")
