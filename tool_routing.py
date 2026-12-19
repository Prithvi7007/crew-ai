"""Deterministic, permission-bound first-stage automatic tool eligibility.

Routing retains explicit request/evidence contracts, but optional tool eligibility
in Auto mode is permission-based. The model selects optional tools from the
conversation and current request; historical receipts never confer permissions.
"""
import re
from artifact_contract import formats
import runtime_catalog

ARTIFACT = re.compile(r'\b(?:pdf|docx|xlsx|pptx|png|spreadsheet|excel|powerpoint|word document|chart|plot|downloadable file)\b', re.I)
ACTION = re.compile(r'\b(?:create|generate|make|build|export|convert|save|produce|give|send|download|render|write|prepare)\b', re.I)
COMPUTE = re.compile(r'\b(?:run python|execute (?:the )?(?:python|code)|calculate|compute|fit (?:a |the )?(?:model|regression)|analy[sz]e (?:the |this |my |these )?(?:data|dataset|spreadsheet|csv))\b', re.I)
WEB = re.compile(r'\b(?:search (?:the )?(?:web|internet|online)|look (?:it |this )?up online|browse (?:the )?(?:web|internet)|find (?:it |this )?online)\b', re.I)
FOLLOWUP = re.compile(r'^\s*(?:please\s+)?(?:can you (?:do|create|generate|make) (?:it|that|this)(?: now)?|do it(?: now)?|try again|yes|go ahead|please do)[.!?\s]*$', re.I)
NO_PYTHON = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|run\s+)?(?:python|code|tools?)\b", re.I)
INSTRUCTIONAL = re.compile(r'^\s*(?:how (?:to|do i|can i|should i)|explain how|what (?:is|are))\b', re.I)
NO_ARTIFACT = re.compile(r"\b(?:do not|don't|never)\s+(?:create|generate|make|build|export|convert|save|produce|send|render|write|prepare)\b", re.I)
GITHUB = re.compile(r'\b(?:github|repo(?:sitory|sitories|s)?|pull requests?|commits?|workflow runs?)\b', re.I)
GITHUB_INTENT = re.compile(r'\b(?:read|list|show|find|inspect|review|check|access|summarize|compare|fetch|pull|retrieve|search|look|what|which|can you|do you|latest|status|my|our)\b', re.I)
GITHUB_FOLLOWUP = re.compile(r'^\s*(?:and now|now|try again|do it(?: now)?|go ahead|please do)[.!?\s]*$', re.I)
NO_GITHUB = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|access\s+|read\s+)?(?:github|repos?|repositories|tools?)\b", re.I)
NO_WEB = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|search\s+|browse\s+)?(?:the\s+)?(?:web|internet|online|tools?)\b", re.I)


# Bounded, user-authored follow-ups. Do not make GitHub sticky for arbitrary turns.
GITHUB_CONTEXT_FOLLOWUP = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"how\s+(?:did|do|can|could|were|are)\s+you\s+(?:(?:actually|really)\s+)?(?:get|access|retrieve|fetch|pull|find|see|read|know|verify|obtain|able to access|able to get|able to retrieve|able to read|able to find)\b.*"
    r"|(?:did|do|can|could)\s+you\s+(?:(?:actually|really)\s+)?(?:get|access|retrieve|fetch|pull|find|see|read|verify|have access to)\s+(?:them|these|those|it|that|the list|the data|my account|my repos(?:itories)?|my github)\b.*"
    r"|(?:are|were)\s+(?:these|those|they|the results|the names|the list)\s+(?:(?:actually|really)\s+)?(?:real|accurate|verified|correct|from github|from my account)\b.*"
    r"|(?:where\s+did\s+(?:you\s+get|these\s+come\s+from|those\s+come\s+from|they\s+come\s+from)\b.*)"
    r"|(?:show|list|count|verify|refresh|check|read|inspect|summari[sz]e|tell me about)\s+(?:me\s+)?(?:all\s+)?(?:them|these|those|it|the first one|the second one|the list|the results)\b.*"
    r"|how\s+many(?:\s+(?:are there|do i have|of them|did you find))?"
    r"|which\s+(?:one|ones|of these|of those|of them)\b.*"
    r"|(?:what|how)\s+about\s+(?:the first one|the second one|them|these|those)\b.*"
    r")[.!?\s]*$", re.I)
PERSONAL_REPO_QUERY = re.compile(r"^\s*(?:what|which)\s+(?:are|were)\s+(?:all\s+)?(?:my|our)\s+(?:github\s+)?(?:repos|repositories)\b", re.I)

def github_intent(text):
    return bool(GITHUB.search(text) and GITHUB_INTENT.search(text)
                and (not INSTRUCTIONAL.search(text) or PERSONAL_REPO_QUERY.search(text))
                and not NO_GITHUB.search(text))

def github_followup(text, previous_user='', prior_verified=False):
    if NO_GITHUB.search(text) or INSTRUCTIONAL.search(text):
        return False
    # The previous user request or a successful receipt from the immediately
    # preceding assistant turn identifies the topic, not a new authorization.
    return bool((github_intent(previous_user) or prior_verified)
                and (GITHUB_FOLLOWUP.fullmatch(text) or GITHUB_CONTEXT_FOLLOWUP.fullmatch(text)))

def route(req, enabled, previous_user='', prior_github=False, *, infer_repository_github=True):
    mode = getattr(req, 'tool_mode', 'manual')
    python = bool(req.python)
    web = bool(req.web_search)
    github = bool(getattr(req, 'github', False))
    auto_python = False
    expected = []
    reasons = []
    if mode == 'off':
        return {'mode': mode, 'python': False, 'web_search': False, 'github': False,
                'auto_python': False, 'reasons': ['Tools disabled for this message']}
    text = req.content
    target = previous_user if mode == 'auto' and FOLLOWUP.fullmatch(text) else text
    if mode == 'auto':
        continuation = github_followup(text, previous_user, prior_github)
        if infer_repository_github and not github and 'github' in enabled and (github_intent(text) or continuation):
            github = True
            reasons.append('GitHub selected for an authorized repository follow-up' if continuation else 'GitHub selected for an authorized repository request')
        if not python and 'python' in enabled and not NO_PYTHON.search(text) and not NO_PYTHON.search(target):
            if not INSTRUCTIONAL.search(target) and not NO_ARTIFACT.search(target) and ((ARTIFACT.search(target) and ACTION.search(target)) or COMPUTE.search(target)):
                python = auto_python = True
                reasons.append('Offline Python selected for a document or computation request')
        # Do not infer external web consent from earlier messages or private history.
        if not web and 'web' in enabled and WEB.search(text) and not NO_WEB.search(text):
            web = True
            reasons.append('Web selected from an explicit search request')
    if python and 'python' in enabled and ACTION.search(target) and not INSTRUCTIONAL.search(target) and not NO_ARTIFACT.search(target) and not NO_PYTHON.search(text) and not NO_PYTHON.search(target):
        expected = formats(target)
        if not expected and re.search(r'\b(?:chart|plot)\b',target,re.I):expected=['png']
    decision={'mode':mode, 'python':python, 'web_search':web, 'github':github,
            'auto_python':auto_python, 'reasons':reasons, 'expected_artifacts':expected}
    if mode=='auto':
        decision['selection_policy']='native-context-v2'
    if mode=='auto' and github and continuation:
        decision['github_followup']=True
    return decision


# Auto mode offers authorized native functions even when the current message is
# a pronoun, a short follow-up, or has no recognized topic keywords. Explicit
# negative consent, Manual/Chat only, project grants and resource checks still apply.
# Enabled web and installed custom plugins can also be offered without dispatch.
NO_MCP = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+)?(?:mcp|external\s+tools|remote\s+tools|tools?)\b", re.I)

NO_WRITE = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:make\s+|propose\s+|perform\s+)?(?:write|edit|change|mutat)",re.I)

# An evidence obligation is different from optional tool eligibility. Require
# a pending record only for an explicit positive proposal request; never infer
# an authorization to write, or choose a particular connector.
PROPOSAL_REQUEST = re.compile(
    r'\b(?:prepare|create|draft|generate|make|use|call|invoke)\b[^.!?]{0,100}\b(?:mcp\s+)?(?:write|edit|change|mutation)\s+proposal\b', re.I)
NO_PROPOSAL = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:prepare|create|draft|generate|make|use|call|invoke|submit)\s+(?:a\s+|an\s+|the\s+|any\s+)?(?:pending\s+)?(?:mcp\s+)?(?:write|edit|change|mutation)?\s*proposal", re.I)

def write_proposal_requested(req):
    text = req.content
    return bool(getattr(req, 'tool_mode', 'manual') == 'auto'
                and PROPOSAL_REQUEST.search(text) and not INSTRUCTIONAL.search(text)
                and not NO_MCP.search(text) and not NO_WRITE.search(text)
                and not NO_PROPOSAL.search(text))


def semantic_candidates(req, enabled, routing, plugins=(), mcp_tools=(), write_proposals=()):
    # Negative consent stays a separate authorization decision, never topic routing.
    text = req.content
    blocked = {grant for grant, pattern in (
        ('python', NO_PYTHON), ('github', NO_GITHUB), ('web', NO_WEB))
        if pattern.search(text)}
    if NO_PYTHON.search(text):
        blocked.update(p['key'] for p in plugins)
    if NO_MCP.search(text):blocked.update(t['key'] for t in mcp_tools)
    if NO_MCP.search(text) or NO_WRITE.search(text) or NO_PROPOSAL.search(text):blocked.update(t['key'] for t in write_proposals)
    return runtime_catalog.optional(enabled, routing, blocked, plugins, mcp_tools, write_proposals)


def effective(req, plan):
    routing = plan.get('routing')
    updates={}
    if routing is not None:
        updates.update(python=routing['python'],web_search=routing['web_search'],
                       file_ids=[] if routing['mode']=='off' else req.file_ids)
    generation=plan.get('generation')
    if generation is not None:
        updates.update({key:generation[key] for key in ('context','output_tokens','context_mode')})
    return req.model_copy(update=updates) if updates else req  # older frozen runs
