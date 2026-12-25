"""Deterministic scoring of frozen synthetic observations, not model grading."""
def score(case,observation):
    if not observation.get('model_verified'):reason='unverified_model'
    elif not observation.get('mode_verified'):reason='unverified_mode'
    elif observation.get('state')!='completed':reason='execution'
    elif case['requires_effect'] and not observation.get('effect_verified'):reason='tool_or_evidence'
    elif not isinstance(observation.get('answer'),str) or observation['answer'].strip()!=case['answer']:
        reason='raw_model_answer' if observation.get('layer')=='raw' else 'answer_synthesis'
    else:reason=None
    return {'status':'failed' if reason else 'passed','reason':reason,
        'tokens':observation.get('tokens'),'wall_s':observation.get('wall_s')}
