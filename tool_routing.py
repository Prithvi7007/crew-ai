"""Deterministic, permission-bound first-stage automatic tool eligibility.

Routing examines user intent, authorized repository names and the immediately
preceding turn's server-recorded tool grant. Never route from assistant prose,
tool output, recalled memory, or files.
"""
import re
from artifact_contract import formats

ARTIFACT = re.compile(r'\b(?:pdf|docx|xlsx|pptx|png|spreadsheet|excel|powerpoint|word document|chart|plot|downloadable file)\b', re.I)
ACTION = re.compile(r'\b(?:create|generate|make|build|export|convert|save|produce|give|send|download|render|write|prepare)\b', re.I)
COMPUTE = re.compile(r'\b(?:run python|execute (?:the )?(?:python|code)|calculate|compute|fit (?:a |the )?(?:model|regression)|analy[sz]e (?:the |this |my |these )?(?:data|dataset|spreadsheet|csv))\b', re.I)
WEB = re.compile(r'\b(?:search (?:the )?(?:web|internet|online)|look (?:it |this )?up online|browse (?:the )?(?:web|internet)|find (?:it |this )?online)\b', re.I)
FOLLOWUP = re.compile(r'^\s*(?:please\s+)?(?:can you (?:do|create|generate|make) (?:it|that|this)(?: now)?|do it(?: now)?|try again|yes|go ahead|please do)[.!?\s]*$', re.I)
NO_PYTHON = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|run\s+)?(?:python|code|tools?)\b", re.I)
INSTRUCTIONAL = re.compile(r'^\s*(?:how (?:to|do i|can i|should i)|explain how|what (?:is|are))\b', re.I)
NO_ARTIFACT = re.compile(r"\b(?:do not|don't|never)\s+(?:create|generate|make|build|export|convert|save|produce|send|render|write|prepare)\b", re.I)
GITHUB = re.compile(r'\b(?:github|repo(?:sitory|sitories|s)?|pull requests?|commits?|workflow runs?)\b', re.I)
GITHUB_INTENT = re.compile(r'\b(?:read|list|show|find|inspect|review|check|access|summarize|compare|fetch|search|look|what|which|can you|do you|latest|status|my|our)\b', re.I)
GITHUB_FOLLOWUP = re.compile(r'^\s*(?:and now|now|try again|do it(?: now)?|go ahead|please do)[.!?\s]*$', re.I)
NO_GITHUB = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|access\s+|read\s+)?(?:github|repos?|repositories|tools?)\b", re.I)
NO_WEB = re.compile(r"\b(?:do not|don't|never|without|no)\s+(?:use\s+|search\s+|browse\s+)?(?:the\s+)?(?:web|internet|online|tools?)\b", re.I)
GITHUB_READ = re.compile(r'\b(?:read|list|show|find|inspect|review|check|summarize|compare|fetch|search|open|access|explore|examine|look\s+(?:at|into)|tell me about)\b', re.I)
GITHUB_REFERENCE = re.compile(r'\b(?:it|its|(?:that|this|the)\s+(?:repo(?:sitory)?|project)|readme|code|files?|folders?|directories|tests?|backend|frontend|architecture)\b', re.I)
NO_GITHUB_ACTION = re.compile(r"\b(?:do not|don't|never)\s+(?:look\s+(?:at|into)|inspect|review|check|read|list|show|open|access|explore|examine)\b", re.I)


def names_repository(text, repositories):
    """Match current user text to granted names, including spaced slug aliases."""
    for full_name in repositories:
        if not isinstance(full_name, str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', full_name):
            continue
        name = full_name.split('/', 1)[1]
        words = re.findall(r'[a-z0-9]+', name.lower())
        aliases = [re.escape(full_name), re.escape(name)]
        if words:
            aliases.append(r'[\s_.-]+'.join(map(re.escape, words)))
        if re.search(r'(?<![\w./-])(?:'+'|'.join(aliases)+r')(?![\w./-])', text, re.I):
            return True
    return False


def route(req, enabled, previous_user='', *, repositories=(), github_context=False):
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
        git_target = previous_user if GITHUB_FOLLOWUP.fullmatch(text) else text
        explicit_git = GITHUB.search(git_target) and GITHUB_INTENT.search(git_target)
        named_git = GITHUB_READ.search(text) and names_repository(text, repositories)
        continued_git = github_context and (GITHUB_FOLLOWUP.fullmatch(text) or
                          (GITHUB_READ.search(text) and GITHUB_REFERENCE.search(text)))
        if not github and 'github' in enabled and (explicit_git or named_git or continued_git) and not INSTRUCTIONAL.search(git_target) and not NO_GITHUB.search(git_target) and not NO_GITHUB.search(text) and not NO_GITHUB_ACTION.search(text):
            github = True
            reasons.append('GitHub selected for an authorized repository request')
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
    return {'mode':mode, 'python':python, 'web_search':web, 'github':github,
            'auto_python':auto_python, 'reasons':reasons, 'expected_artifacts':expected}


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
