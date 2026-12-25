"""Small deterministic response boundary for unavailable recall review."""
import answer_grounding


def recall_review_fallback(answer,memory):
    """Do not erase prior work when only optional recall reconciliation fails.

    This is deliberately a partial result, not a verification of recalled facts,
    current external state, claims of execution, or a second model attempt.
    """
    if not isinstance(answer,str) or not answer.strip() or answer_grounding.denial(answer,memory):
        return ('I found recalled context, but could not reliably determine which details apply. '
                'The recalled details are not verified for this request.',
                'recall_review_unavailable')
    return ('**Unverified draft — recalled details and any reported actions are not verified.** '
            'I could not complete the recall check; do not treat the draft as evidence of an external result.\n\n'
            +answer,'partial_recall_review_unavailable')
