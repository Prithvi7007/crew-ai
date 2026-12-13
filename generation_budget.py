"""Full configured context by default; never infer actual memory from metadata."""
import os
import betelgeuse_backend

MAX_CONTEXT=betelgeuse_backend.MAX_CONTEXT if betelgeuse_backend.enabled() else 125000
OUTPUT_RESERVE=16384


def server_cap():
    # Retain the explicit operator ceiling for machines that cannot sustain 125K.
    return max(2048,min(MAX_CONTEXT,int(os.getenv('CREW_AUTO_CONTEXT_MAX',str(MAX_CONTEXT)))))


def allocate(req,plan,*,history_bytes,model_limit=None,configured_cap=None):
    from research_chat import context_reserve
    ceiling=server_cap() if configured_cap is None else max(2048,min(MAX_CONTEXT,configured_cap))
    verified=type(model_limit) is int and model_limit>0
    # Missing model metadata cannot establish support for a large context.
    context=min(ceiling,model_limit if verified else 4096)
    if context<2048:raise ValueError('Reported model context below supported minimum')
    mandatory=len(req.content.encode())+len(plan['instructions'].encode())+context_reserve(req,plan)+512
    if mandatory>(context-256)*3:
        raise ValueError('Current message and required tools exceed verified context resources.')
    output=min(OUTPUT_RESERVE,context//2,context-(mandatory+2)//3)
    return {'mode':'auto','policy':'full-capacity','context':context,'output_tokens':output,
            'context_mode':'summary','model_context_limit':model_limit if verified else None,
            'auto_context_ceiling':context,'history_bytes':history_bytes,
            'target_output_tokens':OUTPUT_RESERVE,'estimate_label':'UTF-8 byte estimate, not measured tokens',
            'metadata_verified':verified}
